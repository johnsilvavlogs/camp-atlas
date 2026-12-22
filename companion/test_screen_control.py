"""Keep the PC monitor path independent from the optional network listener."""

from email.message import Message
from http import HTTPStatus
from io import BytesIO
import json
from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import screen_control as control


class DesktopScreensTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.root = root
        storage = patch.object(control, "connection_directory", return_value=root / "screens")
        storage.start()
        self.addCleanup(storage.stop)
        self.feed = SimpleNamespace(
            campaign={"name": "Test", "sessionId": "session-a", "avatars": ["first"]},
            live=SimpleNamespace(path=root / "custom-live"), saved=SimpleNamespace(path=root / "custom-save"))
        self.desktop = SimpleNamespace(
            feeds={"one": self.feed}, selected_campaign="one", package_id="package",
            server_port=48666, campaign_names={"one": "Test"},
            shared_inputs={"CAMP_ATLAS_SCREEN_STATE_FILE": str(self.feed.live.path),
                           "CAMP_ATLAS_SNAPSHOT": str(self.feed.saved.path), "CAMP_ATLAS_PROFILES": ""})
        self.hub = control.DesktopScreens(self.desktop)
        self.network = {"bind": "192.168.2.4", "network": "192.168.2.0/24"}
        self.scope = "a" * 64
        self.identity = {"application": control.APPLICATION, "version": control.VERSION, "campaign": "one",
                         "packageId": "package", "scope": self.scope, "feed": self.hub.keys["one"]}

    def test_attached_monitor_is_ready_without_a_network_or_with_a_foreign_listener(self):
        target = "http://127.0.0.1:48666/?campaign=one#atlas"
        with patch.object(control, "_port_free", return_value=True), patch.object(self.hub, "_request") as request:
            self.assertEqual(self.hub.status(), {"phase": "off", "campaign": "one", "name": "Test", "desktopUrl": target})
            request.assert_not_called()
        for changed in ({"version": 1}, {"packageId": "stale"}, {"feed": "other"}, {"campaign": "two"}):
            with (self.subTest(changed=changed), patch.object(control, "_port_free", return_value=False),
                  patch.object(self.hub, "_request", return_value=dict(self.identity, **changed)) as request):
                state = self.hub.action({"action": "stop"})
                self.assertEqual((state["phase"], state["desktopUrl"]), ("error", target))
                self.assertTrue(all(call.args == ("/identity",) for call in request.call_args_list))

    def test_start_uses_only_valid_campaign_and_network_selections(self):
        with patch.object(self.hub, "start") as start, patch.object(self.hub, "_identity", return_value=None):
            for extra in ({"campaign": "new"}, {"bind": "10.0.0.5"}, {"network": "192.168.2.0/24"},
                          dict(self.network, bind="10.0.0.5"), {"argument": "-OtherOption"}):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    self.hub.action({"action": "start", **extra})
            start.assert_not_called()
            self.hub.action({"action": "start", **self.network})
            start.assert_called_once_with("one", self.network)

    def test_power_saver_updates_locally_with_or_without_sharing(self):
        enabled = False

        def save(new_value):
            nonlocal enabled
            enabled = new_value

        self.feed.power_saver = lambda: enabled
        self.feed.set_power_saver = Mock(side_effect=save)
        form = {"action": control.POWER_SAVER_ACTION, "enabled": "true"}
        ready = {"phase": "ready", "devices": [{"active": True}], "powerSaver": False}
        with (patch.object(self.hub, "_identity", return_value=None) as identify,
              patch.object(self.hub, "_request", return_value=ready) as request):
            state = self.hub.status()
            self.assertEqual(state["phase"], "off")
            self.assertIs(state["powerSaver"], False)
            identify.reset_mock()
            self.assertEqual(self.hub.action(form), {"powerSaver": True})
            self.assertEqual(self.hub.state, {"phase": "off"})
            identify.assert_not_called()
            request.assert_not_called()

            identify.return_value = self.identity
            self.assertEqual(self.hub.status()["devices"], ready["devices"])
            self.assertIs(self.hub.status()["powerSaver"], True)
            identify.reset_mock()
            request.reset_mock()
            self.assertEqual(self.hub.action(dict(form, enabled="false")), {"powerSaver": False})
            identify.assert_not_called()
            request.assert_not_called()
        self.assertEqual([call.args for call in self.feed.set_power_saver.call_args_list], [(True,), (False,)])

    def test_unsupported_feed_ignores_listener_setting_and_rejects_mutation(self):
        self.feed.power_saver = lambda: None
        self.feed.set_power_saver = Mock()
        with (patch.object(self.hub, "_identity", return_value=self.identity),
              patch.object(self.hub, "_request", return_value={"phase": "ready", "powerSaver": True})):
            self.assertNotIn("powerSaver", self.hub.status())
        with self.assertRaises(ValueError):
            self.hub.action({"action": control.POWER_SAVER_ACTION, "enabled": "true"})
        self.feed.set_power_saver.assert_not_called()

    def post_control(self, controller, *, form=b"action=power-saver&enabled=true", peer="127.0.0.1",
                     origin="http://127.0.0.1:48666", marker="screens"):
        headers = Message()
        headers["Host"] = "127.0.0.1:48666"
        headers["Origin"] = origin
        headers[control.CONTROL_HEADER] = marker
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["Content-Length"] = str(len(form))
        handler = Mock(command="POST", headers=headers, rfile=BytesIO(form), wfile=BytesIO(),
                       client_address=(peer, 5000), server=SimpleNamespace(secure=False))
        handler.accepts_host.return_value = True
        control.serve_control(handler, controller)
        return handler

    def test_unreadable_preference_does_not_block_other_screen_controls(self):
        self.feed.power_saver = Mock(side_effect=OSError("unavailable"))
        self.feed.set_power_saver = Mock()
        with patch.object(self.hub, "_identity", return_value=None):
            info = self.hub.status()
        self.assertEqual(info["phase"], "off")
        self.assertIn("desktopUrl", info)
        self.assertNotIn("powerSaver", info)

    def test_power_saver_requires_valid_desktop_control_request(self):
        self.feed.power_saver = lambda: False
        self.feed.set_power_saver = Mock()
        tablet = Mock()
        for controller, changes in ((tablet, {}), (self.hub, {"peer": "192.168.2.9"}),
                                    (self.hub, {"origin": "http://other.example"}), (self.hub, {"marker": "wrong"})):
            with self.subTest(changes=changes, desktop=controller is self.hub):
                response = self.post_control(controller, **changes)
                response.send_error.assert_called_once_with(HTTPStatus.FORBIDDEN)
        tablet.action.assert_not_called()
        with self.assertRaises(ValueError):
            control.check_management_form({"action": control.POWER_SAVER_ACTION, "enabled": "true"})
        for body in (b"action=power-saver", b"action=power-saver&enabled=yes",
                     b"action=power-saver&enabled=true&enabled=false", b"action=power-saver&enabled=true&campaign=one"):
            with self.subTest(body=body):
                self.post_control(self.hub, form=body).send_response.assert_called_once_with(HTTPStatus.BAD_REQUEST)
        self.feed.set_power_saver.assert_not_called()

        def save(enabled):
            self.feed.power_saver = lambda: enabled

        self.feed.set_power_saver.side_effect = save
        response = self.post_control(self.hub)
        response.send_response.assert_called_once_with(HTTPStatus.OK)
        self.assertEqual(json.loads(response.wfile.getvalue()), {"powerSaver": True})
        self.feed.set_power_saver.side_effect = PermissionError("read-only configuration")
        response = self.post_control(self.hub, form=b"action=power-saver&enabled=false")
        response.send_response.assert_called_once_with(HTTPStatus.SERVICE_UNAVAILABLE)
        self.assertIn("Power Saver", json.loads(response.wfile.getvalue())["message"])

    def test_resume_requires_named_campaign_and_the_same_approved_scope(self):
        with patch.object(self.hub, "start") as start:
            self.hub.resume()
            control.remember_network("two", self.network, self.scope)
            self.hub.resume()
            control.remember_network("one", self.network, "invalid")
            self.hub.resume()
            control.remember_network("one", self.network, self.scope)
            with patch.object(self.feed, "campaign", None):
                self.hub.resume()
            start.assert_not_called()
            self.hub.resume()
            start.assert_called_once_with("one", self.network, self.scope)
            control.forget_network("one", self.scope)
            self.hub.resume()
            self.assertEqual(start.call_count, 1)

    def test_remembered_devices_follow_a_game_identity_and_network_across_upgrades(self):
        def path(scope=self.scope):
            return control.access_path(self.network, "one", self.feed, control.PORT, scope)
        original = path()
        self.feed.live.path /= "updated"
        self.assertEqual(original, path())
        self.assertNotEqual(original, path("b" * 64))
        self.feed.campaign["sessionId"] = "different"
        self.assertNotEqual(original, path())
        self.feed.campaign = None
        self.assertIsNone(path())

    def test_resume_rechecks_exact_inputs_without_opening_a_prompt(self):
        result = subprocess.CompletedProcess([], 0, json.dumps({"status": "started", "scope": self.scope}))
        with (patch.object(self.hub, "_identity", return_value=self.identity),
              patch.object(control.subprocess, "run", return_value=result) as launch):
            self.hub._launch("one", self.network, self.scope)
            options = launch.call_args.args[0]
            self.assertIn("-Resume", options)
            self.assertEqual(options[options.index("-ExpectedScope") + 1], self.scope)
            self.assertNotIn("-OpenAdmin", options)
            environment = launch.call_args.kwargs["env"]
            for key, expected in self.desktop.shared_inputs.items():
                self.assertEqual(environment[key], expected)
            self.assertEqual(environment["CAMP_ATLAS_EXPECTED_FEED"], self.hub.keys["one"])

    def test_decline_and_automatic_resume_failure_keep_the_monitor_available(self):
        with (patch.object(self.hub, "_identity", return_value=None),
              patch.object(control.subprocess, "run", return_value=subprocess.CompletedProcess([], 3))):
            self.hub._start("one", self.network, None)
            self.assertEqual(self.hub.status()["phase"], "declined")
            self.hub._start("one", self.network, self.scope)
            self.assertEqual(self.hub.status()["phase"], "off")
            self.assertIn("desktopUrl", self.hub.status())

    def test_refresh_of_installed_cache_can_handoff_only_the_same_named_campaign(self):
        slug = "campaign-session-a"
        self.desktop.feeds = {slug: self.feed}
        self.desktop.campaign_names = {slug: "Test"}
        self.desktop.selected_campaign = slug
        cache = self.root / "saved"
        cache.mkdir()
        old = cache / (slug + "-111111111111.json")
        old.touch()
        self.feed.saved.path = cache / (slug + "-222222222222.json")
        self.feed.saved.path.touch()
        hub = control.DesktopScreens(self.desktop)
        prior = dict(self.identity, campaign=slug, packageId="1" * 64, selection=self.network,
                     feed=control.feed_key(self.feed, snapshot=old))
        state = {"phase": "ready", "campaign": slug, "direct": True, "devices": [{"active": True}], "pending": []}
        calls = []
        busy = True

        def request(route, form=None):
            nonlocal busy
            if route == "/identity":
                return prior
            if form:
                calls.append(form)
                busy = False
                return {"phase": "stopped"}
            return state.copy()

        with (patch.object(control, "_port_free", side_effect=lambda port: not busy),
              patch.object(hub, "_request", side_effect=request),
              patch.object(control, "installed_update", return_value=True),
              patch.object(hub, "_launch", return_value={"phase": "off"}) as launch):
            self.assertEqual(hub._identity(), {})
            for wrong in ({"scope": "f" * 64}, {"feed": "1" * 64}, {"packageId": self.desktop.package_id}):
                with patch.dict(prior, wrong):
                    hub._start(slug, self.network, self.scope)
                    self.assertIsNone(hub.previous)
            with patch.dict(self.feed.campaign, avatars=["different"]):
                self.assertEqual(hub._identity(check_version=False), {})
            with patch.object(self.feed.live, "path", self.root / "unrelated"):
                self.assertEqual(hub._identity(check_version=False), {})
            old.rename(old.with_suffix(".bak"))
            self.assertEqual(hub._identity(check_version=False), {})
            old.with_suffix(".bak").rename(old)
            hub._start(slug, self.network, self.scope)
            self.assertTrue(hub.status()["previousVersion"])
            self.assertEqual(calls, [])
            launch.assert_not_called()
            state["devices"].clear()
            hub._start(slug, self.network, self.scope)
            self.assertEqual(calls, [{"action": "stop"}])
            launch.assert_called_once_with(slug, self.network, self.scope)

    def test_quiet_upgrade_requires_matching_installed_version_campaign_and_scope(self):
        old = self.root / "versions/0.1.0-beta.13-first"
        new = self.root / "versions/0.1.0-beta.13-second"
        old.mkdir(parents=True)
        new.mkdir()
        (old / "SHA256SUMS.txt").write_bytes(b"old")
        (self.root / "current-map.json").write_text(json.dumps(
            {"configRoot": str(self.root), "versionDirectory": new.name, "packageId": self.desktop.package_id}))
        prior = dict(self.identity, selection=self.network, packageId=sha256(b"old").hexdigest())
        state = {"phase": "ready", "campaign": "one", "direct": False, "devices": [], "pending": []}
        stop = []
        busy = True

        def request(route, form=None):
            nonlocal busy
            if route == "/identity":
                return prior
            self.assertEqual(route, control.CONTROL_PATH)
            if not form:
                return state.copy()
            stop.append(form)
            busy = False
            return {"phase": "stopped"}

        with (patch.object(control, "ROOT", new / "companion"),
              patch.object(control, "_port_free", side_effect=lambda port: not busy),
              patch.object(self.hub, "_request", side_effect=request),
              patch.object(self.hub, "_launch", return_value={"phase": "off"}) as launch):
            for change in ({"scope": "b"*64}, {"version": 1}, {"packageId": "f"*64},
                           {"feed": "another"}, {"campaign": "another"}, {"selection": None}):
                with self.subTest(change=change), patch.dict(prior, change):
                    self.hub._start("one", self.network, self.scope)
                    self.assertEqual(self.hub.status()["phase"], "error")
                    self.assertFalse(stop)
            for active in ({"devices": [{"active": True}]}, {"pending": [{"id": "waiting"}]}, {"direct": "unknown"}):
                with self.subTest(active=active), patch.dict(state, active):
                    self.hub._start("one", self.network, self.scope)
                    self.assertTrue(self.hub.status()["previousVersion"])
                    self.assertFalse(stop)
            launch.assert_not_called()
            state["direct"] = True
            self.hub._start("one", self.network, self.scope)
            self.assertEqual(stop, [{"action": "stop"}])
            launch.assert_called_once_with("one", self.network, self.scope)
            self.assertEqual(json.loads(control._resume_file().read_bytes())["scope"], self.scope)
