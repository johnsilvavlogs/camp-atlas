"""Regression coverage for the live-only player assignment relay."""

import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

try:
    from . import server, tablet
    from .live_transport import LiveHistory
except ImportError:
    import server
    import tablet
    from live_transport import LiveHistory


AVATAR_A = "aaaa0000-0000-0000-0000-000000000001"
FOLLOWER_A = "aaaa0000-0000-0000-0000-000000000002"
AVATAR_B = "bbbb0000-0000-0000-0000-000000000001"
FOLLOWER_B = "bbbb0000-0000-0000-0000-000000000002"
RESERVE = "cccc0000-0000-0000-0000-000000000001"
SESSION = "local-exporter-session"
ROSTER = AVATAR_B, FOLLOWER_B, AVATAR_A, FOLLOWER_A


def group(avatar, *followers, active=None, **extra):
    return {"id": avatar, "activeId": active or avatar, "members": [avatar, *followers], **extra}


def waypoint(key="WAYP_WYR_Rivington", **extra):
    return {"id": key, "label": "Rivington", "region": "BGO_Main_A", "x": -8.6, "y": 54.5, "z": -118.4,
            "visibleTo": [AVATAR_A], **extra}


class PlayerAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.gettempdir()) / f"atlas-players-{uuid4().hex}"
        self.directory.mkdir()
        self.addCleanup(self.directory.rmdir)
        self.live = self.directory / "state.json"
        self.saved = self.directory / "saved.json"
        self.sidecar = self.directory / "players.json"
        self.waypoints = self.directory / "waypoints.json"
        self.now = 1700000000
        self.tick = 100
        self.writes = 0
        self.pairing = tablet.Pairing()
        clock = patch.object(server, "time", SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.tick))
        clock.start()
        self.addCleanup(clock.stop)

    def advance(self, seconds):
        self.now += seconds
        self.tick += seconds

    def write(self, path, value):
        self.addCleanup(path.unlink, missing_ok=True)
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        path.write_bytes(data)
        self.writes += 1
        stamp = int(self.now * 1e9) - 1_000_000 + 1000 * self.writes
        os.utime(path, ns=(stamp, stamp))

    def frame(self, **extra):
        return {"schemaVersion": 1, "sessionId": SESSION, "sequence": 7, "focusId": AVATAR_A, "region": "Test",
                "party": [{"id": actor, "x": i, "z": 0, "region": "Test"} for i, actor in enumerate(ROSTER)],
                "camp": [{"id": RESERVE}], **extra}

    def sidecar_frame(self, groups, **extra):
        return {"schemaVersion": 1, "sessionId": SESSION, "sampleEpoch": self.now, "players": groups, **extra}

    def waypoint_frame(self, rows, **extra):
        return {"schemaVersion": 1, "sessionId": SESSION, "sampleEpoch": self.now, "waypoints": rows, **extra}

    def feed(self, *, native=False):
        if native:
            with patch.object(server, "LIVE", self.live):
                feed = server.Feed(self.live, self.saved)
            # A native fixture exercises the normal reader flow without publishing leases or reseed requests.
            feed._freshness_lease = None
            feed.live.reseed = False
            return feed
        return server.Feed(self.live, self.saved)

    def phone(self, snapshot):
        return tablet.display_status(dict(snapshot, campaign="test", campaigns={"test": "Test"}), self.pairing)

    def test_legacy_summon_portrait_cache_tracks_id_and_session_without_repeated_detail_reads(self):
        from unittest.mock import Mock
        feed = self.feed(native=True)
        frame = self.frame()
        edges = [{"id": FOLLOWER_A, "ownerId": AVATAR_A}]
        feed.details.read = Mock(return_value=True)
        details = self.frame()
        details["party"] = [{"id": FOLLOWER_A, "portraitIcon": "ActualIcon"}]
        feed.details.snapshot = details
        icons = feed.legacy_portraits(frame, edges)
        self.assertEqual(icons, {FOLLOWER_A: "ActualIcon"})
        status = server.map_payload({"source": "live", "updatedAt": "2023-11-14T22:13:20Z", "snapshot": frame}, edges, icons=icons)
        summoned = next(m for m in self.phone(status)["snapshot"]["party"] if m["id"] == FOLLOWER_A)
        self.assertEqual(summoned["portraitIcon"], "ActualIcon")
        self.advance(120)
        self.assertIs(feed.legacy_portraits(frame, edges), icons)
        feed.details.read.assert_called_once()
        self.assertIsNone(feed.legacy_portraits(dict(frame, sessionId="other"), edges))
        self.assertIsNone(feed.legacy_portraits(dict(frame, players=[]), edges))
        self.assertNotIn("portraitIcon", frame["party"][-1])

    def test_inline_relay_normalizes_valid_groups_and_preserves_focus(self):
        groups = [group(AVATAR_B.upper(), FOLLOWER_B.upper(), active=FOLLOWER_B.upper(), userId=17),
                  {"id": AVATAR_A, "members": [FOLLOWER_A, AVATAR_A], "connection": {"id": 22}},
                  {"id": RESERVE, "members": [RESERVE]}, {"id": 11}, None]
        self.write(self.live, self.frame(players=groups))
        feed = self.feed()
        expected = [group(AVATAR_A, FOLLOWER_A), group(AVATAR_B, FOLLOWER_B, active=FOLLOWER_B)]
        status = feed.map_state()
        phone = self.phone(status)
        for view in (status, phone):
            self.assertEqual(view["snapshot"]["players"], expected)
            self.assertEqual(view["snapshot"]["focusId"], AVATAR_A)
        self.assertEqual(feed.live.snapshot["players"], groups)
        self.assertIsNot(status["snapshot"]["players"][0]["members"], phone["snapshot"]["players"][0]["members"])
        self.assertNotEqual(phone["snapshot"]["sessionId"], SESSION)
        self.assertIs(status["snapshot"], feed.map_state()["snapshot"])
        self.assertIs(phone["snapshot"], self.phone(status)["snapshot"])

    def test_conflicts_and_bad_rosters_do_not_surface_partial_local_player_sets(self):
        first, second = group(AVATAR_A, FOLLOWER_A), group(AVATAR_B, FOLLOWER_B)
        for label, groups in {
            "one group": [first], "overlap": [first, group(AVATAR_B, FOLLOWER_A)], "duplicate group": [first, first, second],
            "absent avatar": [first, {"id": AVATAR_B, "members": [FOLLOWER_B]}],
            "camp member": [first, group(AVATAR_B, RESERVE)], "duplicate member": [first, group(AVATAR_B, AVATAR_B.upper())],
            "non-guid member": [first, group(AVATAR_B, 42)], "invalid root": {"first": first, "second": second},
        }.items():
            with self.subTest(label=label):
                self.write(self.live, self.frame(players=groups))
                self.assertNotIn("players", self.feed().map_state()["snapshot"])
        self.write(self.live, self.frame(players=[first, second, group(FOLLOWER_A, FOLLOWER_B)]))
        self.assertNotIn("players", self.feed().map_state()["snapshot"])

        extras = [group(FOLLOWER_A), group(FOLLOWER_A), group(AVATAR_A, active=RESERVE), group(AVATAR_B, FOLLOWER_B)]
        self.write(self.live, self.frame(players=extras))
        self.assertEqual(self.feed().map_state()["snapshot"]["players"], [group(AVATAR_A), second])

    def test_saved_and_last_seen_frames_never_relay_players(self):
        groups = [group(AVATAR_A), group(AVATAR_B)]
        self.write(self.live, self.frame(players=groups))
        feed = self.feed()
        prior = feed.map_state()
        paired = self.phone(prior)
        self.advance(server.FRESH_SECONDS + 1)
        stale = feed.map_state()
        self.assertEqual(stale["source"], "lastSeen")
        self.assertNotIn("players", stale["snapshot"])
        self.assertNotIn("players", self.phone(stale)["snapshot"])
        self.assertNotIn("players", self.phone(dict(prior, source="lastSeen"))["snapshot"])

        self.write(self.saved, self.frame(players=groups, savedAt=server.utc_string(self.now)))
        saved = feed.map_state()
        self.assertEqual(saved["source"], "save")
        self.assertNotIn("players", saved["snapshot"])
        self.assertNotIn("players", self.phone(saved)["snapshot"])
        self.assertEqual(prior["snapshot"]["players"], groups)
        self.assertEqual(paired["snapshot"]["players"], groups)

    def test_sidecar_switch_revises_desktop_and_paired_views_with_stationary_positions(self):
        self.write(self.live, self.frame())
        groups = [group(AVATAR_A, FOLLOWER_A), group(AVATAR_B, FOLLOWER_B)]
        self.write(self.sidecar, self.sidecar_frame(groups))
        feed, history = self.feed(native=True), LiveHistory()
        before = feed.map_state()
        before_phone = self.phone(before)
        desktop_revision = history.reply("desktop", None, before, immutable=True).revision
        phone_revision = history.reply("paired", None, before_phone, immutable=True).revision
        original = feed.live.snapshot

        self.advance(0.25)
        self.write(self.sidecar, self.sidecar_frame([group(AVATAR_A, FOLLOWER_A, active=FOLLOWER_A), groups[1]]))
        after = feed.map_state()
        after_phone = self.phone(after)
        self.assertIs(feed.live.snapshot, original)
        for scope, revision, first, last in (("desktop", desktop_revision, before, after),
                                             ("paired", phone_revision, before_phone, after_phone)):
            self.assertIs(first["snapshot"]["party"][0], last["snapshot"]["party"][0])
            self.assertEqual(first["snapshot"]["players"][0]["activeId"], AVATAR_A)
            self.assertEqual(last["snapshot"]["players"][0]["activeId"], FOLLOWER_A)
            self.assertEqual(last["snapshot"]["focusId"], AVATAR_A)
            reply = history.reply(scope, revision, last, immutable=True)
            self.assertTrue(reply.delta)
            self.assertNotEqual(revision, reply.revision)
            self.assertEqual(reply.payload["ops"], [("set", ("snapshot", "players", 0, "activeId"), FOLLOWER_A)])

    def test_sidecar_expires_even_during_the_stat_cooldown_and_revalidates_roster(self):
        groups = [group(AVATAR_A), group(AVATAR_B, FOLLOWER_B)]
        self.write(self.live, self.frame())
        self.write(self.sidecar, self.sidecar_frame(groups, sampleEpoch=self.now - server.PLAYER_SAMPLE_SECONDS))
        feed = self.feed(native=True)
        self.assertEqual(feed.map_state()["snapshot"]["players"], groups)
        self.advance(0.01)
        expired = feed.map_state()
        self.assertEqual(expired["source"], "live")
        self.assertNotIn("players", expired["snapshot"])
        self.assertNotIn("players", self.phone(expired)["snapshot"])

        self.advance(0.25)
        self.write(self.sidecar, self.sidecar_frame(groups))
        self.assertEqual(feed.map_state()["snapshot"]["players"], groups)
        smaller_party = [row for row in self.frame()["party"] if row["id"] != FOLLOWER_B]
        self.write(self.live, self.frame(party=smaller_party))
        self.assertNotIn("players", feed.map_state()["snapshot"])

    def test_sidecar_invalid_generations_discard_cached_assignments(self):
        groups = [group(AVATAR_A), group(AVATAR_B)]
        for reason, invalid in (
            ("mismatched session", self.sidecar_frame(groups, sessionId=SESSION.upper())),
            ("schema", self.sidecar_frame(groups, schemaVersion=True)),
            ("future", self.sidecar_frame(groups, sampleEpoch=self.now + server.SAMPLE_CLOCK_JITTER + 30)),
            ("bad epoch", self.sidecar_frame(groups, sampleEpoch="now")),
            ("nonfinite", self.sidecar_frame(groups, sampleEpoch=float("inf"))),
            ("malformed", b'{"schemaVersion":1,'), ("oversized", b" " * (server.MAX_PLAYER_SIDECAR + 1)),
            ("deleted", None),
        ):
            with self.subTest(reason=reason):
                self.write(self.live, self.frame())
                feed = self.feed(native=True)
                self.advance(0.25)
                self.write(self.sidecar, self.sidecar_frame(groups))
                self.assertEqual(feed.map_state()["snapshot"]["players"], groups)
                self.advance(0.25)
                if invalid is not None:
                    self.write(self.sidecar, invalid)
                else:
                    self.sidecar.unlink()
                self.assertNotIn("players", feed.map_state()["snapshot"])

    def test_sidecar_rejects_links_without_reading_the_payload(self):
        self.write(self.live, self.frame())
        self.write(self.sidecar, self.sidecar_frame([group(AVATAR_A), group(AVATAR_B)]))
        lstat = Path.lstat
        for links, attributes in ((2, 0), (1, stat.FILE_ATTRIBUTE_REPARSE_POINT)):
            with self.subTest(links=links, attributes=attributes):
                def linked(path):
                    info = lstat(path)
                    if path == self.sidecar:
                        return SimpleNamespace(st_mode=info.st_mode, st_nlink=links, st_file_attributes=attributes)
                    return info

                feed = self.feed(native=True)
                with patch.object(Path, "lstat", linked):
                    self.assertNotIn("players", feed.map_state()["snapshot"])

    def test_sidecar_checks_are_throttled_and_skipped_by_inline_and_custom_feeds(self):
        groups = [group(AVATAR_A), group(AVATAR_B)]
        self.write(self.live, self.frame())
        native, custom = self.feed(native=True), self.feed()
        stat_path, read_file = Path.lstat, server.read_file
        probes, reads = [], []

        def stat(path, *args, **kwargs):
            if path == self.sidecar:
                probes.append(path)
            return stat_path(path, *args, **kwargs)

        def read(path, *args):
            if path == self.sidecar:
                reads.append(path)
            return read_file(path, *args)

        with patch.object(Path, "lstat", stat), patch.object(server, "read_file", read):
            for _ in range(10):
                self.assertNotIn("players", native.map_state()["snapshot"])
                self.advance(0.1)
            self.assertEqual(len(probes), 1)
            self.assertEqual(reads, [])

            self.advance(0.01)
            self.write(self.sidecar, self.sidecar_frame(groups))
            self.assertNotIn("players", custom.map_state()["snapshot"])
            self.assertEqual(len(probes), 1)
            for _ in range(7):
                self.assertEqual(native.map_state()["snapshot"]["players"], groups)
                self.advance(0.1)
            self.assertEqual(len(probes), 4)
            self.assertEqual(len(reads), 1)

            self.write(self.live, self.frame(party=[{"id": AVATAR_A}]))
            self.assertNotIn("players", native.map_state()["snapshot"])
            self.write(self.live, self.frame(players=[]))
            self.assertNotIn("players", native.map_state()["snapshot"])
            self.write(self.live, self.frame(players=groups))
            self.assertEqual(native.map_state()["snapshot"]["players"], groups)
            self.assertEqual(len(probes), 4)
            self.assertEqual(len(reads), 1)

    def test_waypoints_require_live_native_session_and_a_known_grant(self):
        rows = [waypoint("WAYP_WYR_Rivington", visibleTo=[RESERVE, AVATAR_A.upper(), 31, AVATAR_A], secret=42),
                waypoint("WAYP_WYR_Unknown", visibleTo=[RESERVE]), waypoint("WAYP_WYR_NoGrant", visibleTo=None),
                waypoint("WAYP_WYR_InvalidNumber", z=True), waypoint("WAYP_WYR_Unrepresentable", x=10**400),
                waypoint("WAYP_WYR_InvalidRegion", region="../private"),
                waypoint("WAYP_WYR_Conflict"), waypoint("WAYP_WYR_Conflict", y=13), None]
        self.write(self.live, self.frame())
        self.write(self.waypoints, self.waypoint_frame(rows))
        native, custom = self.feed(native=True), self.feed()
        live = native.map_state()
        self.assertEqual(live["snapshot"]["waypoints"], [waypoint()])
        self.assertEqual(self.phone(live)["snapshot"]["waypoints"], [waypoint()])
        self.assertNotIn("waypoints", custom.map_state()["snapshot"])

        custom_frame = dict(live, snapshot=dict(live["snapshot"], waypoints=rows))
        self.assertEqual(self.phone(custom_frame)["snapshot"]["waypoints"], [waypoint()])
        self.assertNotIn("waypoints", self.phone(dict(custom_frame, source="save"))["snapshot"])
        self.write(self.saved, self.frame(waypoints=rows, savedAt=server.utc_string(self.now)))
        self.advance(server.FRESH_SECONDS + 1)
        self.assertNotIn("waypoints", native.map_state()["snapshot"])

    def test_waypoint_heartbeats_preserve_projection_until_changes_and_expire(self):
        self.write(self.live, self.frame())
        self.write(self.waypoints, self.waypoint_frame([waypoint()]))
        native, history = self.feed(native=True), LiveHistory()
        status = native.map_state()
        paired = self.phone(status)
        revision = history.reply("desktop", None, status, immutable=True).revision

        self.advance(0.5)
        self.write(self.waypoints, self.waypoint_frame([]))
        self.assertIs(native.map_state()["snapshot"], status["snapshot"])
        self.advance(0.5)
        self.write(self.waypoints, self.waypoint_frame([waypoint()]))
        heartbeat = native.map_state()
        self.assertIs(heartbeat["snapshot"], status["snapshot"])
        self.assertIs(self.phone(heartbeat)["snapshot"], paired["snapshot"])
        self.assertEqual(history.reply("desktop", revision, heartbeat, immutable=True).revision, revision)

        self.advance(1)
        self.write(self.waypoints, self.waypoint_frame([], sampleEpoch=self.now - server.WAYPOINT_SAMPLE_SECONDS))
        empty = native.map_state()
        self.assertEqual(empty["snapshot"]["waypoints"], [])
        self.assertEqual(self.phone(empty)["snapshot"]["waypoints"], [])
        self.advance(0.1)
        expired = native.map_state()
        self.assertEqual(expired["source"], "live")
        self.assertNotIn("waypoints", expired["snapshot"])
        self.assertNotIn("waypoints", self.phone(expired)["snapshot"])

        self.advance(1)
        self.write(self.waypoints, self.waypoint_frame([waypoint()], sessionId="different"))
        self.assertNotIn("waypoints", native.map_state()["snapshot"])
