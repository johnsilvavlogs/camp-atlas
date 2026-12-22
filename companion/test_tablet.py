"""End-to-end request tests on two local loopback listeners with synthetic game state."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection, HTTPSConnection, RemoteDisconnected
import io
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import socket
import ssl
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from uuid import uuid4

from server import Feed
from screen_control import access_path
from tablet import (CERTIFICATE_ROUTE, COOKIE, SECURE_COOKIE, Pairing,
                    PhoneTLS, TabletListener, listener_identity, main, running_listener, select_adapter,
                    selected_phone, tablet_campaigns)


TEST_MEMBER = "deadcafe-0000-4000-8000-000000000024"
OTHER_MEMBER = "deadcafe-0000-4000-8000-000000000025"
TEST_ICON = "a16bf2f0cc7ab10ab05cd692.webp"
CAMPAIGN = "arlen-ash"


class TabletTests(unittest.TestCase):
    def setUp(self):
        self.time = 1000
        self.pairing = Pairing(clock=lambda: self.time)
        self.campaign = CAMPAIGN
        profile = {"sessionId": "test-arlen", "avatars": [TEST_MEMBER], "name": "Arlen"}
        self.feed = Feed(Path("unused-live"), Path("unused-save"), campaign=profile)
        self.feed.live.read = Mock(return_value=False)
        self.feed.saved.read = Mock(return_value=True)
        self.feed.saved.snapshot = {
            "sessionId": "save:test-arlen", "schemaVersion": 1, "sequence": 1,
            "savedAt": "2026-12-06T12:00:00Z", "party": [{"id": TEST_MEMBER, "name": "Arlen", "level": 6,
                "abilities": {"DEX": 14, "diagnostic": "private"},
                "equipment": [{"name": "Test blade", "slot": "MeleeMainHand", "sourceFile": "private.lsv"}],
                "inventory": [{"id": "fixture", "name": "Test potion", "count": 2, "containerId": "fixture-pouch"}],
                "portraitFile": "private.webp", "savedStatusIds": ["FIXTURE_EFFECT"]}],
            "camp": [{"id": "reserve"}], "focusId": TEST_MEMBER, "region": "BGO_Main_A",
            "saveLabel": "private.lsv", "campaignId": "other-private-identifier", "diagnostics": "private",
        }
        self.selection = {"bind": "127.0.0.2", "network": "127.0.0.0/30", "adapter": "fixture", "index": 1}
        with patch("socket.getfqdn", side_effect=AssertionError("Local screens must not depend on DNS")):
            self.start_listeners(self.pairing)

    def start_listeners(self, state, port=0, phone=None):
        self.admin = TabletListener("127.0.0.1", port, self.selection, state, self.feed, campaign=self.campaign,
                                    admin=True, phone=phone)
        self.lan = TabletListener("127.0.0.2", self.admin.server_port, self.selection, state, self.feed,
                                  campaign=self.campaign, admin=False, phone=phone)
        servers = [self.admin, self.lan]
        for listener in servers:
            self.addCleanup(listener.server_close)
        if phone:
            self.cert = TabletListener("127.0.0.2", self.admin.server_port + 1, self.selection, None, None,
                                       campaign=None, admin=False, phone=phone, certificate_only=True)
            self.addCleanup(self.cert.server_close)
            servers.append(self.cert)
        for listener in servers:
            thread = threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            self.addCleanup(listener.shutdown)

    def origin(self, *, admin=False):
        server = self.admin if admin else self.lan
        scheme = "https" if server.secure else "http"
        return f"{scheme}://{server.authority}"

    def request(self, path, *, method="GET", admin=False, cookie=None, form=None, headers=None, peer=None,
                certificate=False):
        server = self.cert if certificate else (self.admin if admin else self.lan)
        options = {"timeout": 3, "source_address": (peer, 0) if peer else None}
        if server.secure:
            connection = HTTPSConnection(*server.server_address, context=self.client_context, **options)
        else:
            connection = HTTPConnection(*server.server_address, **options)
        sent = dict(headers or {})
        if cookie:
            sent["Cookie"] = cookie
        if form is not None:
            sent.setdefault("Origin", self.origin(admin=admin))
            sent["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            connection.request(method, path, urlencode(form) if form is not None else None, sent)
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def pair(self, invitation=None, peer=None):
        status, headers, body = self.request("/connect", method="POST", peer=peer,
            form={"action": "invite", "invitation": invitation or self.pairing.invitation})
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")
        cookie = headers["Set-Cookie"]
        self.assertTrue(cookie.startswith((SECURE_COOKIE if self.lan.secure else COOKIE) + "="))
        if self.lan.secure:
            self.assertIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Path=/", cookie)
        self.assertNotIn("Domain=", cookie)
        return cookie.split(";", 1)[0]

    def controls(self, **form):
        status, _, data = self.request("/api/screens", admin=True, method="POST" if form else "GET",
                                       form=form or None, headers={"X-Camp-Atlas": "screens"})
        self.assertEqual(status, 200)
        return json.loads(data)

    def test_unpaired_browser_and_pc_only_page(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Connect this screen", body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn(b"<input", body)
        self.assertNotIn(self.pairing.invitation.encode(), body)
        self.assertEqual(self.request("/pair.css")[0], 200)
        self.assertEqual(self.request("/camp-atlas.png")[0], 200)
        for path in ("/api/status", "/api/%73tatus", f"/api/character?id={TEST_MEMBER}", "/atlas/index.json",
                     "/assets/index.json", f"/assets/{TEST_ICON}", "/favicon.ico", "/app.js", "/app.webmanifest"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 401)
        for path in ("/identity", "/renew", "/revoke", "/api/identity", "/api/screens", "/screens.js",
                     "/screens/qr.png", "/saved/cache/campaigns.json"):
            self.assertEqual(self.request(path)[0], 404)
        admin = self.request("/", admin=True)[2]
        self.assertIn(b"/screens.js", admin)
        self.assertEqual(self.request("/api/screens", admin=True)[0], 403)
        state = self.controls()
        self.assertEqual(state["name"], "Arlen")
        self.assertEqual(state["link"], self.origin() + "/#join=" + self.pairing.invitation + "&view=atlas")
        qr = "/screens/qr.png?v=" + state["qrVersion"]
        status, headers, raw = self.request(qr, admin=True)
        self.assertEqual((status, headers["Content-Type"]), (200, "image/png"))
        self.assertTrue(raw.startswith(b"\x89PNG"))
        self.assertEqual(self.request(qr)[0], 404)
        self.assertEqual(self.request(qr, admin=True, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertNotIn(b"Arlen", body)
        self.assertEqual(self.request("/api/status", admin=True)[0], 404)
        expected = listener_identity(self.selection, self.campaign, self.feed)
        self.assertTrue(running_listener(self.admin.server_port, expected))
        different_adapter = dict(self.selection, bind="127.0.0.4")
        self.assertFalse(running_listener(self.admin.server_port,
                                          listener_identity(different_adapter, self.campaign, self.feed)))
        self.assertFalse(running_listener(self.admin.server_port, dict(expected, campaign="other")))
        self.assertFalse(running_listener(self.admin.server_port, dict(expected, version=1)))

    def test_static_revalidation_never_bypasses_a_revoked_session(self):
        cookie = self.pair()
        status, headers, body = self.request("/app.js", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertTrue(body)
        self.assertEqual(headers["Cache-Control"], "private, no-cache, must-revalidate")
        validator = {"If-None-Match": headers["ETag"]}
        status, headers, body = self.request("/app.js", cookie=cookie, headers=validator)
        self.assertEqual((status, body), (304, b""))
        self.assertEqual(self.request("/api/status", cookie=cookie)[1]["Cache-Control"], "no-store")
        self.controls(action="disconnect", id=self.controls()["devices"][0]["id"])
        self.assertEqual(self.request("/app.js", cookie=cookie, headers=validator)[0], 401)

    def test_paired_views_assets_and_privacy(self):
        cookie = self.pair()
        status, headers, app = self.request("/?campaign=arlen-ash", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn(b"Camp Atlas", app)
        self.assertIn(b"/app.js", app)
        self.assertEqual(headers["Cache-Control"], "no-store")
        status, _, body = self.request("/app.js", cookie=cookie, method="HEAD")
        self.assertEqual((status, body), (200, b""))
        cache = Path(__file__).resolve().with_name(f"tablet-test-{uuid4().hex}")
        cache.mkdir()
        self.addCleanup(cache.rmdir)
        atlas = cache / "atlas"
        atlas.mkdir()
        self.addCleanup(atlas.rmdir)
        manifest = {"version": 1, "icons": {"TEST": TEST_ICON}, "sourceFile": "private.pak"}
        layer = {"id": "native-cellar", "kind": "game-art", "floorId": "cellar", "image": TEST_ICON}
        maps = {"version": 1, "regions": {"BGO_Main_A": {"layers": [layer]}}}
        for path, content in ((cache / "index.json", json.dumps(manifest).encode()),
                              (atlas / "index.json", json.dumps(maps).encode()),
                              (cache / TEST_ICON, b"fixture asset"), (atlas / TEST_ICON, b"fixture asset")):
            self.addCleanup(path.unlink, missing_ok=True)
            path.write_bytes(content)
        with patch("server.ATLAS", atlas), patch("server.ASSETS", cache):
            for route in ("/atlas", "/assets"):
                self.assertEqual(self.request(route + "/index.json", cookie=cookie)[0], 200)
                self.assertEqual(self.request(route + "/" + TEST_ICON, cookie=cookie)[2], b"fixture asset")
            assets = json.loads(self.request("/assets/index.json", cookie=cookie)[2])
            self.assertEqual(assets["icons"], {"TEST": TEST_ICON})
            self.assertNotIn("sourceFile", assets)
        for route in ("/api/status", "/api/%73tatus?campaign=arlen-ash", "/api/status?campaign=arlen%2Dash"):
            state = json.loads(self.request(route, cookie=cookie)[2])
            self.assertEqual(state["campaigns"], {CAMPAIGN: "Arlen"})
            self.assertEqual(state["source"], "save")
            self.assertEqual(state["snapshot"]["party"][0]["abilities"], {"DEX": 14})
            self.assertEqual(state["snapshot"]["party"][0]["equipment"], [{"name": "Test blade", "slot": "MeleeMainHand"}])
            self.assertEqual(state["snapshot"]["camp"], [{"id": "reserve"}])
            self.assertNotIn("inventory", state["snapshot"]["party"][0])
            self.assertNotIn("saveLabel", state["snapshot"])
            self.assertNotIn("diagnostics", state["snapshot"])
            self.assertTrue(re.fullmatch(r"[a-f0-9]{32}", state["snapshot"]["sessionId"]))
        route = f"/api/character?campaign=arlen-ash&id={TEST_MEMBER}"
        detail = json.loads(self.request(route, cookie=cookie)[2])
        self.assertEqual(detail["inventorySource"], "save")
        self.assertEqual(detail["member"]["inventory"], [{"id": "fixture", "name": "Test potion", "count": 2,
                                                        "containerId": "fixture-pouch"}])
        self.assertEqual(detail["member"]["savedStatusIds"], ["FIXTURE_EFFECT"])
        self.assertNotIn("portraitFile", detail["member"])
        for route in ("/?campaign=eastshire", "/api/status?campaign=eastshire",
                      "/api/status?campaign=arlen-ash&campaign=arlen-ash", "/api/status?file=private.lsv",
                      "/api/status?campaign=", "/api/status?campaign=arlen-ash&",
                      f"/api/character?id={TEST_MEMBER}&campaign=eastshire",
                      f"/api/character?id={TEST_MEMBER}&id={TEST_MEMBER}",
                      "/api/character?id=private.lsv", "/api/character?id=deadcafe-0000-4000-8000-000000000025",
                      "/assets/index.json?campaign=arlen-ash", "/saved/cache/arlen-ash.json"):
            self.assertEqual(self.request(route, cookie=cookie)[0], 404)

    def campaign_fixture(self):
        directory = Path(__file__).resolve().with_name(f"tablet-test-{uuid4().hex}")
        directory.mkdir()
        self.addCleanup(directory.rmdir)

        def write(filename, value):
            path = directory / filename
            if not path.exists():
                self.addCleanup(path.unlink, missing_ok=True)
            path.write_text(json.dumps(value), encoding="utf-8")
            return path

        return directory, write

    def live_frame(self, actor, name, session, **details):
        return {"sessionId": session, "schemaVersion": 1, "sequence": 1, "focusId": actor,
                "party": [{"id": actor, "name": name}], "region": "BGO_Main_A", **details}

    def test_current_game_can_only_restore_access_for_a_fresh_matching_game(self):
        directory, write = self.campaign_fixture()
        first = self.live_frame(TEST_MEMBER, "Hero", "export-one", gameSessionId="game-one")
        live = write("state.json", first)

        def binding():
            feeds, slug = tablet_campaigns(live, directory / "default.json", None)
            current = feeds[slug]
            current.state()
            return access_path(self.selection, slug, current, 48744, "")

        original = binding()
        self.assertIsNotNone(original)
        write("state.json", dict(first, sessionId="export-two"))
        self.assertEqual(binding(), original)
        write("state.json", dict(first, gameSessionId="game-two"))
        self.assertNotEqual(binding(), original)
        os.utime(live, (1000, 1000))
        self.assertIsNone(binding())
        write("state.json", self.live_frame(TEST_MEMBER, "Hero", "unknown-game"))
        self.assertIsNone(binding())

    def test_current_game_without_registry_shares_only_first_fresh_live_session(self):
        directory, write = self.campaign_fixture()
        live = write("state.json", self.live_frame(OTHER_MEMBER, "Stale", "previous-export"))
        os.utime(live, (1000, 1000))
        saved = write("snapshot.json", self.feed.saved.snapshot)
        feeds, self.campaign = tablet_campaigns(live, saved, None)
        self.feed = feeds[self.campaign]
        self.start_listeners(self.pairing)
        with (patch("tablet.discover_adapter", side_effect=AssertionError("campaign list used adapters")),
              patch("sys.argv", ["tablet.py", "--list-campaigns", "--saved-file", str(directory / "snapshot.json")]),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(main(), 0)
        self.assertEqual(json.loads(output.getvalue()), {"default": "default", "campaigns": {"default": "Current game"}})
        cookie = self.pair()
        self.assertEqual(json.loads(self.request("/api/status", cookie=cookie)[2])["source"], "waiting")
        write("state.json", self.live_frame(TEST_MEMBER, "First hero", "ready-export"))
        response = json.loads(self.request("/api/status?campaign=default", cookie=cookie)[2])
        self.assertEqual((response["campaigns"], response["source"]), ({"default": "Current game"}, "live"))
        self.assertEqual(response["snapshot"]["party"][0]["name"], "First hero")
        write("state.json", self.live_frame(OTHER_MEMBER, "Different hero", "new-export"))
        response = json.loads(self.request("/api/status", cookie=cookie)[2])
        self.assertEqual((response["source"], response["snapshot"]["party"][0]["id"]), ("lastSeen", TEST_MEMBER))
        self.assertEqual(self.request(f"/api/character?id={OTHER_MEMBER}", cookie=cookie)[0], 404)
        self.assertEqual(self.request("/api/status?campaign=other", cookie=cookie)[0], 404)
        self.assertEqual(self.request("/api/saved-map?campaign=default", cookie=cookie)[2],
                         b'{"campaign":"default","overlay":null}')

    def test_named_registry_serves_only_selected_campaign_and_reopens_exact_scope(self):
        _, write = self.campaign_fixture()
        saved = write("snapshot.json", dict(self.feed.saved.snapshot, sessionId="save:one"))
        write("other.json", self.live_frame(OTHER_MEMBER, "Unshared hero", "save:two",
                                           savedAt="2026-12-06T12:00:00Z"))
        live = write("state.json", self.live_frame(TEST_MEMBER, "Mixed", "mixed-export",
                                                   party=[{"id": TEST_MEMBER}, {"id": OTHER_MEMBER}]))
        profiles = {"first": {"name": "First", "file": saved.name, "sessionId": "one", "avatars": [TEST_MEMBER]},
                    "second": {"name": "Second", "file": "other.json", "sessionId": "two", "avatars": [OTHER_MEMBER]}}
        registry = write("selected-registry.json", profiles)
        feeds, self.campaign = tablet_campaigns(live, saved, registry)
        with patch("tablet.SAVED", saved), patch.dict(os.environ, {"CAMP_ATLAS_PROFILES": str(registry)}):
            configured, default = tablet_campaigns(live, saved, None)
            self.assertEqual((list(configured), default), (["first", "second"], "first"))
            unregistered, default = tablet_campaigns(live, saved.with_name("other.json"), None)
            self.assertEqual((list(unregistered), default), (["default"], "default"))
        self.feed = feeds[self.campaign]
        self.start_listeners(self.pairing)
        cookie = self.pair()
        response = json.loads(self.request("/api/status", cookie=cookie)[2])
        self.assertEqual((response["campaigns"], response["source"]), ({"first": "First"}, "save"))
        self.assertEqual(self.request("/?campaign=second", cookie=cookie)[0], 404)
        self.assertEqual(self.request(f"/api/character?campaign=first&id={OTHER_MEMBER}", cookie=cookie)[0], 404)
        write("state.json", self.live_frame(TEST_MEMBER, "First live hero", "first-export", gameSessionId="one"))
        response = json.loads(self.request("/api/status?campaign=first", cookie=cookie)[2])
        self.assertEqual((response["source"], response["snapshot"]["party"][0]["name"]), ("live", "First live hero"))

        args = ["tablet.py", "--state-file", str(live), "--saved-file", str(saved), "--profiles", str(registry),
                "--port", str(self.admin.server_port)]
        with patch("tablet.discover_adapter", return_value=self.selection), redirect_stdout(io.StringIO()) as output:
            with patch("sys.argv", args + ["--list-campaigns"]):
                self.assertEqual(main(), 0)
            self.assertEqual(json.loads(output.getvalue()), {"default": "first",
                                                            "campaigns": {"first": "First", "second": "Second"}})
        with patch("tablet.discover_adapter", return_value=self.selection):
            with patch("sys.argv", args + ["--campaign", "first"]), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(), 0)
            self.assertIn("already running", output.getvalue())
            for campaign in ("second", "unknown"):
                with patch("sys.argv", args + ["--campaign", campaign]), redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as failure:
                        main()
                    self.assertEqual(failure.exception.code, 2)

        # A changed registry must not reopen the previous sharing session under the same URL key.
        profiles["first"]["name"] = "Renamed"
        write(registry.name, profiles)
        revised, _ = tablet_campaigns(live, saved, registry)
        self.assertFalse(running_listener(self.admin.server_port,
                                          listener_identity(self.selection, "first", revised["first"])))
        profiles["second"]["sessionId"] = "one"
        write(registry.name, profiles)
        with self.assertRaisesRegex(ValueError, "shares a session or snapshot"):
            tablet_campaigns(live, saved, registry)

    def test_incremental_reads_stay_scoped_to_authorized_route(self):
        cookie = self.pair()
        url = f"/api/character?campaign=arlen-ash&id={TEST_MEMBER}"
        headers = {"X-Atlas-Delta": "1"}
        code, first, body = self.request(url, headers=headers, cookie=cookie)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["member"]["id"], TEST_MEMBER)
        self.assertNotIn("X-Atlas-Delta", first)
        headers["X-Atlas-Base"] = first["X-Atlas-Revision"]
        code, same, body = self.request(url, headers=headers, cookie=cookie)
        self.assertEqual((code, same["X-Atlas-Delta"], same["Cache-Control"]), (200, "1", "no-store"))
        self.assertEqual(json.loads(body), {"base": headers["X-Atlas-Base"], "revision": same["X-Atlas-Revision"], "ops": []})
        code, different, body = self.request("/api/status?campaign=arlen-ash", headers=headers, cookie=cookie)
        self.assertEqual(code, 200)
        self.assertNotIn("X-Atlas-Delta", different)
        self.assertIn("snapshot", json.loads(body))
        self.assertEqual(self.request(url, headers=headers)[0], 401)

    def test_portrait_catalogue_only_serves_requested_icons_after_pairing(self):
        route = "/assets/map-index.json?icon=Fallback&icon=Unknown"
        self.assertEqual(self.request(route)[0], 401)
        document = {"version": 1, "icons": {"Fallback": TEST_ICON, "Spell": "other.png"},
                    "portraits": {"fixture": TEST_ICON}, "items": {"private": {}}}
        with patch("server.presentation_snapshot", return_value=(document, ("portrait-test", 1))):
            cookie = self.pair()
            code, headers, body = self.request(route, cookie=cookie)
            self.assertEqual((code, headers["Cache-Control"]), (200, "no-store"))
            self.assertEqual(json.loads(body), {"version": 1, "icons": {"Fallback": TEST_ICON},
                                               "portraits": {"fixture": TEST_ICON}})
            self.assertEqual(self.request(route, headers={"If-None-Match": headers["ETag"]}, cookie=cookie)[0], 304)
            self.assertEqual(self.request(route, headers={"If-None-Match": headers["ETag"]})[0], 401)

    def test_host_origin_scope_and_attempts(self):
        with redirect_stderr(io.StringIO()) as captured:
            self.assertEqual(self.request("/", headers={"Host": "fixture.invalid"})[0], 403)
            self.assertEqual(self.request("/", admin=True, headers={"Host": self.origin().split("//", 1)[1]})[0], 403)
            self.assertEqual(self.request("/", peer="127.0.0.5")[0], 403)
            for route, admin in (("/connect", False), ("/api/screens", True)):
                self.assertEqual(self.request(route, method="POST", form={"action": "request"}, admin=admin,
                    headers={"Origin": "http://fixture.invalid", "X-Camp-Atlas": "screens"})[0], 403)
            for _ in range(6):
                self.assertEqual(self.request("/connect", method="POST",
                    form={"action": "invite", "invitation": "x"*43})[0], 403)
            status, headers, _ = self.request("/connect", method="POST",
                                             form={"action": "invite", "invitation": "invalid"})
            self.assertEqual((status, headers["Retry-After"]), (429, "60"))
            cookie = self.pair()
        self.assertEqual(captured.getvalue(), "")
        self.assertEqual(self.request("/api/status", cookie=cookie, peer="127.0.0.2")[0], 401)
        self.assertEqual(self.request("/connect?invitation=ignored", method="POST", form={"action": "request"})[0], 404)
        self.assertEqual(self.request("/connect", method="POST", form={"action":"invite", "code":"123456"})[0], 400)
        self.assertEqual(self.request("/pair", method="POST", form={"code":"123456"})[0], 404)

    def test_reusable_link_survives_restart_and_device_removal(self):
        directory, _ = self.campaign_fixture()
        path = directory / "screens.json"
        self.addCleanup(path.unlink, missing_ok=True)
        self.pairing = Pairing(path=path, clock=lambda: self.time)
        self.start_listeners(self.pairing)
        invite = self.pairing.invitation
        first = self.pair(invite)
        self.time += 35 * 24 * 60 * 60
        second = self.pair(invite, peer="127.0.0.2")
        self.assertNotEqual(first, second)
        self.assertEqual(self.request("/api/status", cookie=first)[0], 200)
        self.pairing = Pairing(path=path, clock=lambda: self.time)
        self.start_listeners(self.pairing)
        self.assertEqual(self.pairing.invitation, invite)
        self.assertEqual(self.request("/api/status", cookie=first)[0], 200)
        self.assertEqual(self.request("/api/status", cookie=second, peer="127.0.0.2")[0], 200)
        current = self.controls()
        self.assertEqual(len(current["devices"]), 2)
        self.controls(action="disconnect", id=current["devices"][0]["id"])
        self.assertEqual(self.request("/api/status", cookie=first)[0], 401)
        self.assertEqual(self.request("/api/status", cookie=second, peer="127.0.0.2")[0], 200)
        self.assertEqual(self.controls()["link"], current["link"])
        reset = self.controls(action="reset")
        self.assertNotEqual(current["link"], reset["link"])
        self.assertEqual(self.request("/screens/qr.png?v="+current["qrVersion"], admin=True)[0], 404)
        self.assertEqual(self.request("/api/status", cookie=second, peer="127.0.0.2")[0], 401)
        self.assertEqual(self.request("/connect", method="POST", form={"action":"invite","invitation":invite})[0], 403)
        self.assertEqual(self.controls()["devices"], [])

    def test_plain_address_connects_multiple_browsers_without_an_invitation_or_approval(self):
        before = self.controls()
        self.assertTrue(before["direct"])
        self.assertIn(b'data-direct="true"', self.request("/")[2])
        sessions = []
        for browser in ("iPad Safari", "Windows Chrome", "Android Chrome"):
            status, headers, _ = self.request("/connect", method="POST", form={"action": "request"},
                                             headers={"User-Agent": browser})
            self.assertEqual(status, 204)
            sessions.append(headers["Set-Cookie"].split(";", 1)[0])
        self.assertEqual(len(set(sessions)), 3)
        self.assertEqual(self.controls()["pending"], [])
        self.assertEqual(self.request("/api/status")[0], 401)
        for cookie in sessions:
            self.assertEqual(self.request("/api/status", cookie=cookie)[0], 200)
            self.assertEqual(self.request("/api/screens", cookie=cookie)[0], 404)
        self.assertTrue(self.controls(action="reset")["direct"])
        for cookie in sessions:
            self.assertEqual(self.request("/api/status", cookie=cookie)[0], 401)

    def test_address_approval_cancel_and_trusted_connect(self):
        self.assertFalse(self.controls(action="direct-off")["direct"])
        def act(name, cookie=None):
            return self.request("/connect", method="POST", form={"action": name}, cookie=cookie)
        def ask():
            status, headers, _ = act("request")
            self.assertEqual(status, 202)
            return headers["Set-Cookie"].split(";", 1)[0]
        cancelled = ask()
        self.assertEqual(act("cancel", cancelled)[0], 204)
        self.assertEqual(self.controls()["pending"], [])
        rejected = ask()
        self.controls(action="deny", id=self.controls()["pending"][0]["id"])
        self.assertEqual(act("claim", rejected)[0], 403)
        waiting = ask()
        self.assertEqual(act("claim", waiting)[0], 202)
        self.assertEqual(self.request("/api/status", cookie=waiting)[0], 401)
        self.controls(action="allow", id=self.controls()["pending"][0]["id"])
        status, headers, _ = act("claim", waiting)
        self.assertEqual(status, 204)
        session = headers["Set-Cookie"].split(";", 1)[0]
        self.assertEqual(self.request("/api/status", cookie=session)[0], 200)
        self.assertEqual(act("claim", waiting)[0], 403)
        self.assertEqual(act("leave", session)[0], 204)
        self.assertEqual(self.request("/api/status", cookie=session)[0], 401)
        in_progress = ask()
        self.assertTrue(self.controls(action="direct-on")["direct"])
        self.assertEqual(act("claim", in_progress)[0], 204)
        self.assertEqual(act("request")[0], 204)
        self.assertFalse(self.controls(action="direct-off")["direct"])
        self.assertFalse(self.controls(action="reset")["direct"])
        self.assertEqual(act("request")[0], 202)

    def test_saved_map_routes_require_pairing_and_obscure_the_session_id(self):
        payload = {"campaign": CAMPAIGN, "overlay": {"sessionId": "save:private-session", "region": "BGO_Main_A"}}

        def fixture_route(handler, body):
            handler.send_json(payload if handler.path.startswith("/api/saved-map?") else {"fixture": "image"}, body)

        with patch("server.CompanionHandler.serve", fixture_route):
            for route in ("/api/saved-map", "/api/saved-map-image"):
                self.assertEqual(self.request(route + "?campaign=arlen-ash")[0], 401)
            cookie = self.pair()
            for route in ("/api/saved-map", "/api/saved-map-image"):
                self.assertEqual(self.request(route + "?campaign=another", cookie=cookie)[0], 404)
                self.assertEqual(self.request(route + "?campaign=arlen-ash&name=private", cookie=cookie)[0], 404)
            state = json.loads(self.request("/api/saved-map?campaign=arlen-ash", cookie=cookie)[2])
            self.assertEqual(state["overlay"]["sessionId"], self.pairing.display_id("save:private-session"))
            self.assertEqual(payload["overlay"]["sessionId"], "save:private-session")
            self.assertEqual(self.request("/api/saved-map-image", cookie=cookie)[0], 200)

    def fixture_certificates(self):
        try:
            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.x509.oid import NameOID
        except ImportError:
            self.skipTest("cryptography builds the optional synthetic TLS fixture")
        now = datetime.now(timezone.utc)
        directory = Path(__file__).resolve().with_name(f"tablet-test-{uuid4().hex}")
        directory.mkdir()
        self.addCleanup(directory.rmdir)

        def builder(name, key):
            return (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1)))

        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_label = "Camp Atlas Loopback Fixture CA"
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ca_label)])
        ca = (builder(ca_label, ca_key).issuer_name(ca_name)
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .sign(ca_key, hashes.SHA256()))
        server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        server = (builder("127.0.0.2", server_key).issuer_name(ca.subject)
                  .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.2"))]),
                                 critical=False).sign(ca_key, hashes.SHA256()))
        contents = {"server.pem": server.public_bytes(serialization.Encoding.PEM),
                    "server-key.pem": server_key.private_bytes(serialization.Encoding.PEM,
                                                              serialization.PrivateFormat.PKCS8,
                                                              serialization.NoEncryption()),
                    "camp-atlas.cer": ca.public_bytes(serialization.Encoding.DER)}
        for name, data in contents.items():
            path = directory / name
            self.addCleanup(path.unlink, missing_ok=True)
            path.write_bytes(data)
        return directory

    def test_phone_tls_pairing_and_isolated_certificate_route(self):
        base_selection = dict(self.selection)
        directory = self.fixture_certificates()
        peer = "127.0.0.1"
        phone = PhoneTLS(directory, peer, "127.0.0.2")
        with self.assertRaises(ssl.SSLCertVerificationError):
            PhoneTLS(directory, peer, "127.0.0.3")
        self.client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.client_context.load_verify_locations(cadata=phone.authority)
        self.assertEqual(phone.context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.selection.update(peer=peer, tls=phone.summary)
        self.start_listeners(self.pairing, phone=phone)
        with patch("tablet.discover_adapter", return_value=dict(base_selection)), redirect_stdout(io.StringIO()) as output:
            with patch("sys.argv", ["tablet.py", "--discover", "--peer", peer, "--tls-dir", str(directory)]):
                self.assertEqual(main(), 0)
        self.assertEqual(json.loads(output.getvalue()), self.selection)
        self.assertTrue(running_listener(self.admin.server_port,
                                         listener_identity(self.selection, self.campaign, self.feed)))
        self.assertFalse(running_listener(self.admin.server_port,
                                          listener_identity(base_selection, self.campaign, self.feed)))

        with socket.create_connection(self.lan.server_address, timeout=3, source_address=(peer, 0)):
            # A peer stalled before its TLS handshake cannot block a second valid request.
            self.assertEqual(self.request("/")[0], 200)
        with self.assertRaises((OSError, RemoteDisconnected)):
            self.request("/", peer="127.0.0.3")
        with self.assertRaises((OSError, RemoteDisconnected)):
            self.request(CERTIFICATE_ROUTE, certificate=True, peer="127.0.0.3")
        plain = HTTPConnection(*self.lan.server_address, timeout=3)
        try:
            with self.assertRaises((OSError, RemoteDisconnected)):
                plain.request("GET", "/")
                plain.getresponse()
        finally:
            plain.close()

        status, headers, body = self.request(CERTIFICATE_ROUTE, certificate=True)
        self.assertEqual(status, 200)
        self.assertEqual(body, phone.authority)
        self.assertEqual(headers["Content-Type"], "application/x-x509-ca-cert")
        self.assertEqual(headers["Content-Disposition"], 'attachment; filename="camp-atlas.cer"')
        self.assertEqual(self.request(CERTIFICATE_ROUTE, certificate=True, method="HEAD")[2], b"")
        for path in ("/", "/identity", "/api/status", "/assets/index.json", CERTIFICATE_ROUTE + "?x=1"):
            self.assertEqual(self.request(path, certificate=True)[0], 404)
        self.assertEqual(self.request(CERTIFICATE_ROUTE, certificate=True, headers={"Host": "foreign.invalid"})[0], 403)

        state = self.controls()
        self.assertEqual(state["address"], self.origin()+"/")
        self.assertEqual(state["phone"]["fingerprint"], phone.fingerprint)
        self.assertEqual(state["phone"]["certificateUrl"], f"http://{self.cert.authority}{CERTIFICATE_ROUTE}")
        self.assertEqual(self.request(CERTIFICATE_ROUTE)[0], 404)
        self.assertEqual(self.request("/api/status")[0], 401)
        self.assertEqual(self.request("/", headers={"Host": "foreign.invalid"})[0], 403)
        self.assertEqual(self.request("/connect", method="POST", form={"action": "request"},
                                      headers={"Origin": self.origin().replace("https:", "http:")})[0], 403)
        cookie = self.pair()
        self.assertEqual(self.request("/api/status", cookie=cookie)[0], 200)
        self.assertEqual(self.request("/api/status", cookie=cookie.replace(SECURE_COOKIE, COOKIE))[0], 401)


class AdapterSelectionTests(unittest.TestCase):
    def test_automatic_selection_requires_a_unique_physical_private_default(self):
        wifi = {"bind": "192.168.100.10", "prefix": 24, "adapter": "Wi-Fi", "index": 13,
                "physical": True, "gateways": ["192.168.100.1"]}
        virtual = {"bind": "172.25.128.1", "prefix": 20, "adapter": "Virtual", "index": 8,
                   "physical": False, "gateways": ["172.25.128.2"]}
        other = dict(wifi, bind="10.10.0.10", gateways=["10.10.0.1"], index=2)
        self.assertEqual(select_adapter([virtual, wifi])["network"], "192.168.100.0/24")
        with self.assertRaises(ValueError):
            select_adapter([virtual, wifi, other])
        self.assertEqual(select_adapter([virtual, wifi, other], "192.168.100.10", "192.168.100.0/24")["index"], 13)
        with self.assertRaises(ValueError):
            select_adapter([wifi], "192.168.100.10", "192.168.0.0/16")
        with self.assertRaises(ValueError):
            select_adapter([other], "0.0.0.0", "0.0.0.0/0")
        with self.assertRaises(ValueError):
            select_adapter([virtual], "172.25.128.1", "172.25.128.0/20", require_physical=True)

    def test_phone_address_must_be_an_eligible_distinct_peer(self):
        selection = {"bind": "192.168.100.10", "network": "192.168.100.0/24"}
        self.assertEqual(selected_phone("192.168.100.8", selection), "192.168.100.8")
        for peer in ("192.168.100.0", "192.168.100.255", "192.168.100.10", "192.168.101.8", "::1"):
            with self.subTest(peer=peer), self.assertRaises(ValueError):
                selected_phone(peer, selection)

    def test_legacy_single_screen_remains_an_explicit_restriction(self):
        pairing = Pairing(single_screen=True)
        first, second = "127.0.0.1", "127.0.0.2"
        self.assertIsNone(pairing.connect(second, "wrong")[1])
        _, token = pairing.connect(first, pairing.invitation)
        self.assertTrue(pairing.authorized(first, token))
        self.assertFalse(pairing.allows(second))
        self.assertIsNone(pairing.connect(second, pairing.invitation)[1])
        self.assertFalse(pairing.authorized(second, token))
        pairing.reset()
        self.assertIsNotNone(pairing.connect(second, pairing.invitation)[1])


if __name__ == "__main__":
    unittest.main()
