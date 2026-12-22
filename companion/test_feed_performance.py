"""Regression coverage for cached feed projections and file generations."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from time import sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import server
from tablet import Pairing, display_status


class FeedPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parent / f"feed-fixture-{uuid4().hex}"
        self.directory.mkdir()
        self.addCleanup(self.directory.rmdir)
        for name, value in (("ASSETS", self.directory), ("_asset_index", {}), ("_asset_index_key", None),
                            ("_inventory_catalog", {}), ("_repertoire_name_index", {}), ("_overlay_files", server.OrderedDict())):
            patcher = patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        clock = patch.object(server.time, "time", return_value=1700000000)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def write(self, name, value, *, age=1):
        path = self.directory / name
        pending = self.directory / (name + ".pending")
        self.addCleanup(path.unlink, missing_ok=True)
        self.addCleanup(pending.unlink, missing_ok=True)
        raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        pending.write_bytes(raw)
        stamp = self.clock.return_value - age
        os.utime(pending, (stamp, stamp))
        for attempt in range(4):
            try:
                pending.replace(path)
                return path
            except PermissionError:
                # A Windows background file scan can briefly hold the fixture open.
                if attempt == 3:
                    raise
                sleep(0.01)

    def test_exact_subtrees_are_reused_without_weak_numeric_equality(self):
        marker = 'Nested JSON-looking text: "inventory":[], } in a quote'
        first = {"schemaVersion": 1, "sessionId": "run", "party": [{"id": "arlen", "inventory": [
            {"name": marker, "count": 1, "weight": -0.0, "children": [{"id": "misto", "name": "Bálbur"}]}
        ]}]}
        path = self.write("details.json", b"\xef\xbb\xbf" + json.dumps(first, ensure_ascii=False).encode())
        source = server.SnapshotFile(path, repeated_fields=("inventory",))
        self.assertTrue(source.read())
        old = source.snapshot["party"][0]["inventory"]
        first["party"][0]["sampleEpoch"] = 1700000000
        self.write("details.json", first)
        self.assertTrue(source.read())
        self.assertIs(source.snapshot["party"][0]["inventory"], old)
        self.assertEqual(source.snapshot, first)

        first["party"][0]["inventory"][0].update(count=True, weight=0.0)
        self.write("details.json", first)
        self.assertTrue(source.read())
        current = source.snapshot["party"][0]["inventory"]
        self.assertIsNot(old, current)
        self.assertIs(current[0]["count"], True)
        self.assertEqual(math.copysign(1, current[0]["weight"]), 1)

    def test_invalid_rewrites_preserve_last_complete_snapshot(self):
        prefix = b'{"schemaVersion":1,"sessionId":"run","party":[{"id":"arlen","inventory":[{"weight":'
        suffix = b'}]}]}'
        for sharing in ({}, {"repeated_fields": ("inventory",)}, {"stable_members": ("inventory",)}):
            with self.subTest(sharing=sharing):
                path = self.write("details.json", prefix + b"1" + suffix)
                source = server.SnapshotFile(path, **sharing)
                self.assertTrue(source.read())
                accepted = source.snapshot
                for invalid in (b"NaN", b"Infinity", b"-1e400", b"1]", b"1,"):
                    self.write("details.json", prefix + invalid + suffix)
                    self.assertFalse(source.read(), invalid)
                    self.assertIs(source.snapshot, accepted)

    def test_position_heartbeat_keeps_the_moved_and_unchanged_members(self):
        first = {"schemaVersion": 1, "sessionId": "run", "sequence": 1, "party": [
            {"id": "arlen", "x": 1.0, "equipment": [{"name": "Bow"}]},
            {"id": "kestrel", "x": 2.0, "equipment": [{"name": "Staff"}]},
        ]}
        source = server.SnapshotFile(self.write("state.json", first), stable_members=server.STATIC_POSITION_FIELDS)
        self.assertTrue(source.read())
        old_arlen, old_kestrel = source.snapshot["party"]

        first["party"][0]["x"] = 3.0
        self.write("state.json", dict(first, sequence=2))
        self.assertTrue(source.read())
        moved_arlen, steady_kestrel = source.snapshot["party"]
        self.assertEqual((old_arlen["x"], moved_arlen["x"]), (1.0, 3.0))
        self.assertIs(moved_arlen["equipment"], old_arlen["equipment"])
        self.assertIs(steady_kestrel, old_kestrel)

        self.clock.return_value += 1
        self.write("state.json", dict(first, sequence=3))
        decoded_members = []
        decode = server._decode_json

        def capture_member(text, index):
            value, end = decode(text, index)
            if isinstance(value, dict) and "id" in value:
                decoded_members.append(value["id"])
            return value, end

        with (patch.object(server, "_decode_json", capture_member),
              patch.object(server.json, "loads", wraps=server.json.loads) as decode_full):
            self.assertTrue(source.read())
        decode_full.assert_not_called()
        self.assertEqual(decoded_members, [])
        self.assertIs(source.snapshot["party"][0], moved_arlen)
        self.assertIs(source.snapshot["party"][1], steady_kestrel)
        self.assertEqual((source.snapshot["sequence"], source.stamp), (3, self.clock.return_value - 1))

    def write_party(self, sequence, *, measured_age=1, count=1):
        epoch = self.clock.return_value - 1
        def frame(member, **extra):
            return {"schemaVersion": 1, "sessionId": "run", "sequence": sequence,
                    "party": [{"id": "arlen", **member}], **extra}

        self.write("state.json", frame({"region": "Test"}, gameSessionId="save-id", region="Test", focusId="arlen"))
        self.write("details.json", frame({"sampleEpoch": epoch, "sampleSequence": sequence, "inventory": [
            {"id": "stack", "count": count, "statsId": "Potion"}
        ]}))
        self.write("inventory-ui.json", frame({"sampleEpoch": self.clock.return_value - measured_age,
                                               "sampleSequence": sequence, "items": [
            {"id": "stack", "count": count, "statsId": "Potion", "weight": 0.25}
        ]}), age=measured_age)
        self.write("repertoire.json", frame({"sampleEpoch": epoch, "sampleSequence": sequence, "repertoire": {
            "coverage": "complete", "groups": {"known": [{"id": "Spell", "name": "Spell"}]}
        }}))

    def test_shared_projections_keep_current_timestamps_and_measurement_eligibility(self):
        self.write("index.json", {"version": 1, "items": {"Potion": {"weightKg": 0.5}}})
        self.write_party(20)
        feed = server.Feed(self.directory / "state.json", self.directory / "saved.json",
                           campaign={"avatars": ["arlen"], "sessionId": "save-id"})
        first = feed.character("arlen")
        self.assertEqual(first["member"]["inventory"][0]["weight"], 0.25)

        self.clock.return_value += 4
        self.write_party(32)
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(feed.character, ["arlen"] * 8))
        for result in responses:
            self.assertIs(result["member"]["inventory"], first["member"]["inventory"])
            self.assertIs(result["member"]["repertoire"], first["member"]["repertoire"])
            for key in ("updatedAt", "detailsAt", "inventoryAt", "repertoireAt"):
                self.assertNotEqual(result[key], first[key])
            self.assertEqual(result["source"], "live")

        self.clock.return_value += 50
        self.write_party(35, measured_age=50)
        stale = feed.character("arlen")
        self.assertEqual(stale["member"]["inventory"][0]["weight"], 0.5)
        self.assertIsNot(stale["member"]["inventory"], first["member"]["inventory"])

        self.write_party(36, count=2)
        current = feed.character("arlen")
        self.assertEqual((current["member"]["inventory"][0]["count"], current["member"]["inventory"][0]["weight"]), (2, 0.25))

    def test_catalog_reload_publishes_one_generation_and_rejects_invalid_replacement(self):
        first = {"version": 1, "items": {"Potion": {"weightKg": 0.5}}}
        self.write("index.json", first)
        public, native, names = server.asset_views()
        index, revision = server.presentation_snapshot()
        self.assertIs(index, public)
        self.write("index.json", b'{"version":1,"items":{"Potion":{"weightKg":1e999}}}')
        for value, retained in zip(server.asset_views(), (public, native, names)):
            self.assertIs(value, retained)
        self.assertEqual(server.presentation_snapshot()[1], revision)

        first["items"]["Potion"]["weightKg"] = 0.9
        first["descriptions"] = {"spells": {"Spell": {"name": "Changed", "nameHandle": "deadcafe-0000-4000-8000-000000000021"}}}
        self.write("index.json", first)
        current, authored, labels = server.asset_views()
        self.assertIsNot(current, public)
        self.assertEqual(current["items"]["Potion"]["weightKg"], 0.9)
        self.assertEqual(authored["items"]["Potion"]["weightKg"], 0.9)
        self.assertEqual(native["items"]["Potion"]["weightKg"], 0.5)
        self.assertEqual(list(labels.values()), ["Changed"])
        index, next_revision = server.presentation_snapshot()
        self.assertIs(index, current)
        self.assertNotEqual(next_revision, revision)

    def test_character_session_comes_from_the_selected_frame_or_saved_reserve(self):
        self.write_party(20)
        self.write("saved.json", {"schemaVersion": 1, "sessionId": "save:save-id", "party": [{"id": "arlen"}],
                                  "savedAt": "2020-01-01T00:00:00Z", "camp": [{"id": "reserve"}]})
        feed = server.Feed(self.directory / "state.json", self.directory / "saved.json",
                           campaign={"avatars": ["arlen"], "sessionId": "save-id"})
        with patch.object(feed, "state", wraps=feed.state) as state:
            active, session = feed.character_with_session("arlen")
            self.assertEqual((active["source"], session), ("live", "run"))
            state.assert_called_once()
        reserve, session = feed.character_with_session("reserve")
        self.assertEqual((reserve["source"], session), ("save", "save:save-id"))
        self.assertEqual(feed.character_with_session("disappeared"), (None, None))

    def test_map_keeps_fresh_ownership_while_independent_exports_catch_up(self):
        names = ["arlen", "kestrel", "ari", "nia", "ghast-a", "ghast-b", "cub", "otter"]
        frame = {"schemaVersion": 1, "sessionId": "run", "sequence": 40,
                 "party": [{"id": name, "hp": 15, "region": "Test"} for name in names]}
        edges = dict(zip(names[4:], ["arlen", "arlen", "kestrel", "kestrel"]))
        relations = {"schemaVersion": 1, "sessionId": "run", "sequence": 40,
                     "sampleEpoch": self.clock.return_value - 1,
                     "relations": [{"id": child, "ownerId": owner} for child, owner in edges.items()]}
        self.write("state.json", frame)
        self.write("relations.json", relations)
        feed = server.Feed(self.directory / "state.json", self.directory / "saved.json")
        pairing = Pairing()

        def check(expected, *, source="live"):
            desktop = dict(feed.map_state(), campaign="arlen-ash", campaigns={"arlen-ash": "Arlen"}, viewerVersion=3)
            paired = display_status(desktop, pairing)
            for status in (desktop, paired):
                self.assertEqual((status["source"], status["viewerVersion"]), (source, 3))
                rows = status["snapshot"]["party"]
                self.assertEqual([(row["id"], row["hp"], row["region"]) for row in rows],
                                 [(row["id"], row["hp"], row["region"]) for row in frame["party"]])
                self.assertEqual({row["id"]: row["ownerId"] for row in rows if "ownerId" in row}, expected)

        check(edges)
        self.write("relations.json", b'{"relations":')
        check(edges)
        frame["sequence"] = 41
        self.write("state.json", frame)
        self.write("relations.json", dict(relations, sequence=41, relations=[]), age=-1)
        check(edges)
        self.write("relations.json", dict(relations, sequence=41, sampleEpoch=self.clock.return_value + 1, relations=[]))
        check(edges)
        self.write("relations.json", dict(relations, sequence=42, relations=[]))
        check(edges)
        self.write("state.json", b'{"party":')
        check(edges, source="lastSeen")

        frame["sequence"] = 42
        self.write("state.json", frame)
        check({})
        self.write("relations.json", relations)
        check({})
        self.clock.return_value += 10
        self.write("state.json", frame)
        self.write("relations.json", dict(relations, sampleEpoch=self.clock.return_value - 1))
        check({})
        self.write("relations.json", b'{"relations":')
        check({})
        frame.update(sessionId="new-run", sequence=1)
        self.write("state.json", frame)
        check({})

    def test_last_seen_ownership_is_bounded_by_the_matching_position_frame(self):
        frame = {"schemaVersion": 1, "sessionId": "run", "sequence": 40,
                 "party": [{"id": "arlen"}, {"id": "summon"}]}
        frame_at = self.clock.return_value - 2
        relations = {"schemaVersion": 1, "sessionId": "run", "sequence": 40, "sampleEpoch": frame_at + 1,
                     "relations": [{"id": "summon", "ownerId": "arlen"}]}
        self.write("state.json", frame, age=2)
        self.write("relations.json", relations)

        def new_feed():
            return server.Feed(self.directory / "state.json", self.directory / "saved.json")

        def check(feed, source, owner):
            state = feed.map_state()
            self.assertEqual(state["source"], source)
            self.assertEqual(state["snapshot"]["party"][1].get("ownerId"), owner)

        warm = new_feed()
        check(warm, "live", "arlen")
        frame["sequence"] = 41
        self.write("state.json", frame, age=2)
        self.clock.return_value += 300
        check(warm, "lastSeen", "arlen")
        check(new_feed(), "lastSeen", "arlen")
        self.write("relations.json", dict(relations, sequence=41, relations=[]),
                   age=self.clock.return_value - frame_at - 4)
        check(warm, "lastSeen", "arlen")

        for sample, written_at in (
            (dict(relations, sessionId="other-run"), frame_at + 1),
            (dict(relations, sequence=42), frame_at + 1),
            (dict(relations, sampleEpoch=frame_at - 9), frame_at + 1),
            (relations, frame_at - 9),
            (dict(relations, sampleEpoch=frame_at + 4), frame_at + 1),
            (relations, frame_at + 4),
        ):
            with self.subTest(sample=sample, written_at=written_at):
                self.write("relations.json", sample, age=self.clock.return_value - written_at)
                check(new_feed(), "lastSeen", None)

        self.write("relations.json", relations, age=self.clock.return_value - frame_at - 1)
        frame["sequence"] = 41
        self.write("state.json", frame)
        check(warm, "live", None)
        check(new_feed(), "live", None)

    def test_map_reuses_static_branches_through_movement_and_keeps_last_seen_ownership(self):
        saved = {"schemaVersion": 1, "sessionId": "save:save-id", "sequence": 5, "campaignId": "checkpoint",
                 "savedAt": "2020-01-01T00:00:00Z", "region": "Test", "saveLabel": "Original",
                 "party": [{"id": "arlen"}], "camp": [{"id": "reserve", "region": "Camp",
                 "equipment": [{"name": "Camp shield"}], "inventory": [{"id": "hidden-stack"}]}]}
        self.write("saved.json", saved)
        frame = {"schemaVersion": 1, "sessionId": "run", "gameSessionId": "save-id", "sequence": 40,
                 "region": "Test", "focusId": "arlen", "party": [{"id": "arlen", "region": "Test", "x": 1,
                 "equipment": [{"name": "Bow", "count": 1}], "classes": [{"name": "Bard", "level": 2}],
                 "abilities": {"DEX": 16, "CON": -0.0}, "portraitIconKeys": ["Icon"]},
                 {"id": "summon"}, {"id": "friend"}]}
        self.write("state.json", frame)
        relations = {"schemaVersion": 1, "sessionId": "run", "sequence": 40,
                     "sampleEpoch": self.clock.return_value - 1, "relations": [{"id": "summon", "ownerId": "arlen"}]}
        self.write("relations.json", relations)
        feed = server.Feed(self.directory / "state.json", self.directory / "saved.json",
                           campaign={"avatars": ["arlen"], "sessionId": "save-id"})
        first = feed.map_state()
        pairing = Pairing()

        def phone(result):
            response = {**result, "campaign": "arlen-ash", "campaigns": {"arlen-ash": "Arlen"}}
            cached = display_status(response, pairing)
            self.assertEqual(cached, display_status(response, SimpleNamespace(display_id=pairing.display_id)))
            return cached

        first_phone = phone(first)
        self.assertIs(first["snapshot"], feed.map_state()["snapshot"])
        self.assertIs(first_phone["snapshot"], phone(feed.map_state())["snapshot"])
        self.assertNotIn("gameSessionId", first_phone["snapshot"])
        self.assertEqual(first_phone["snapshot"]["sessionId"], pairing.display_id("run"))
        self.assertEqual(first["snapshot"]["party"][1]["ownerId"], "arlen")
        self.assertNotIn("inventory", first["savedCamp"]["members"][0])

        self.clock.return_value += 0.25
        frame["sequence"] += 1
        frame["party"][0]["x"] = 2
        relations["relations"][0]["ownerId"] = "friend"
        relations.update(sequence=frame["sequence"], sampleEpoch=self.clock.return_value - 1)
        self.write("state.json", frame)
        self.write("relations.json", relations)
        moved = feed.map_state()
        self.assertEqual(moved["snapshot"]["party"][0]["x"], 2)
        self.assertEqual(moved["snapshot"]["party"][1]["ownerId"], "friend")
        self.assertEqual(first["snapshot"]["party"][1]["ownerId"], "arlen")
        self.assertIs(moved["snapshot"]["party"][2], first["snapshot"]["party"][2])
        self.assertIs(moved["savedCamp"], first["savedCamp"])
        moved_phone = phone(moved)
        self.assertIs(moved_phone["savedCamp"], first_phone["savedCamp"])
        self.assertIs(moved_phone["snapshot"]["party"][2], first_phone["snapshot"]["party"][2])
        for key in server.STATIC_POSITION_FIELDS:
            self.assertIs(moved["snapshot"]["party"][0][key], first["snapshot"]["party"][0][key])

        frame["party"][0]["equipment"][0]["count"] = True
        frame["party"][0]["abilities"]["CON"] = 0.0
        frame["party"][0]["classes"][0]["level"] = 3
        frame["party"].append({"id": "reserve"})
        self.write("state.json", frame)
        changed = feed.map_state()
        actor = changed["snapshot"]["party"][0]
        self.assertIs(actor["equipment"][0]["count"], True)
        self.assertEqual(math.copysign(1, actor["abilities"]["CON"]), 1)
        self.assertEqual(actor["classes"][0]["level"], 3)
        self.assertEqual(changed["savedCamp"]["members"], [])
        self.assertEqual(phone(changed)["savedCamp"]["members"], [])
        self.assertEqual(first["savedCamp"]["members"][0]["id"], "reserve")

        self.clock.return_value += 10
        stale = feed.map_state()
        self.assertEqual(stale["source"], "lastSeen")
        self.assertEqual(stale["snapshot"]["party"][1]["ownerId"], "friend")
        self.assertNotIn("savedCheckpoint", stale)
        self.assertIs(stale["savedCamp"], changed["savedCamp"])
        self.assertEqual(phone(stale)["snapshot"]["party"][1]["ownerId"], "friend")

    def test_cached_overlay_mask_is_rechecked_on_same_size_atomic_replacement(self):
        data = server.PNG_SIGNATURE + b"verified"
        name = f"exploration-{sha256(data).hexdigest()[:24]}.png"
        path = self.write(name, data)
        self.assertEqual(server.overlay_resource(path, server.overlay_image), data)
        with patch.object(server, "overlay_file", wraps=server.overlay_file) as read:
            self.assertEqual(server.overlay_resource(path, server.overlay_image), data)
            read.assert_not_called()
            self.write(name, data[:-1] + b"x")
            with self.assertRaises(ValueError):
                server.overlay_resource(path, server.overlay_image)
            read.assert_called_once()


if __name__ == "__main__":
    unittest.main()
