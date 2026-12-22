"""Focused regressions for snapshot refresh, saved locations and identities."""

from datetime import datetime, timezone
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch
from uuid import UUID
import xml.etree.ElementTree as ET

import import_save as importer
import prepare_campaign as onboarding
from companion.exporter_identity import EXPORTER_UUID
from newage import NewAge, owner_links


def frame(session, day, game_id):
    return {
        "sessionId": f"save:{session}",
        "savedAt": f"2026-11-{day:02}T00:00:00Z",
        "campaignId": game_id,
    }


class ImportSaveTests(TestCase):
    def test_session_refresh_follows_a_changed_game_id(self):
        with importer.scratch_directory() as scratch:
            story = scratch / "Story"
            story.mkdir()
            old = story / "old.lsv"
            newer = story / "newer.lsv"
            unrelated = story / "latest-other-session.lsv"
            saves = {
                old: ("wanted", "game-old", 21),
                newer: ("wanted", "game-new", 23),
                unrelated: ("other", "different-game", 24),
            }
            for save in saves:
                save.touch()

            def extract(_, save, output, _pattern):
                session, game_id, day = saves[save]
                date = datetime(2026, 11, day, tzinfo=timezone.utc)
                fields = {"GameSessionID": session, "GameID": game_id, "SaveTime": str(int(date.timestamp()))}
                node = ET.Element("node")
                for key, value in fields.items():
                    ET.SubElement(node, "attribute", id=key, value=value)
                ET.ElementTree(node).write(output / "meta.lsx")

            def read_meta(output, _):
                return ET.parse(output / "meta.lsx").getroot()

            with patch.object(importer, "STORY", story), patch.object(importer, "extract", extract), \
                    patch.object(importer, "read_metadata", read_meta):
                selected, moment = importer.newest_matching_save(
                    Path("unused"), scratch, "GameSessionID", "wanted"
                )
            self.assertEqual(selected, newer)
            self.assertEqual(moment, datetime(2026, 11, 23, tzinfo=timezone.utc))

    def test_named_output_protects_session_and_timestamp(self):
        with importer.scratch_directory() as scratch:
            output = scratch / "selected.json"
            with patch.object(importer, "CACHE", scratch / "default.json"):
                importer.write_snapshot(frame("wanted", 30, "game-new"), output, protect=True)
                previous = output.read_bytes()
                with self.assertRaisesRegex(ValueError, "is newer"):
                    importer.write_snapshot(frame("wanted", 23, "game-old"), output, protect=True)
                with self.assertRaisesRegex(ValueError, "different or unknown game session"):
                    importer.write_snapshot(frame("other", 30, "other-game"), output,
                                            protect=True, allow_older=True)
                self.assertEqual(previous, output.read_bytes())
                importer.write_snapshot(frame("wanted", 23, "game-old"), output,
                                        protect=True, allow_older=True)
                self.assertIn(b"2026-11-23", output.read_bytes())

    def test_named_refresh_uses_the_configured_installation(self):
        session = str(UUID(int=7))
        moment = datetime(2026, 11, 23, tzinfo=timezone.utc)
        snapshot = {**frame(session, 23, "game-new"), "sequence": int(moment.timestamp()),
                    "saveLabel": "Checkpoint", "region": "WLD_Main_A", "party": [{}]}
        with importer.scratch_directory() as scratch:
            output = scratch / "selected.json"
            tools = scratch / "private tools"
            tools.mkdir()
            divine, library = tools / "Divine.exe", tools / "LSLib.dll"
            divine.touch()
            library.touch()
            data = scratch / "private game" / "Data"
            data.mkdir(parents=True)
            save = scratch / "Checkpoint.lsv"
            save.touch()
            environment = {"CAMP_ATLAS_LSLIB": str(tools), "CAMP_ATLAS_GAME_DATA": str(data)}
            args = ["import_save", "--session-id", session, "--output", str(output)]
            with (patch.dict(os.environ, environment), patch.object(sys, "argv", args),
                  patch.object(importer, "newest_matching_save", return_value=(save, moment)),
                  patch.object(importer, "read_snapshot", return_value=snapshot) as read,
                  redirect_stdout(StringIO())):
                self.assertEqual(importer.main(), 0)
            self.assertEqual(read.call_args.args[:3], (save.resolve(), divine.resolve(), data.resolve()))
            self.assertEqual(read.call_args.kwargs["library"], library.resolve())
            self.assertTrue(read.call_args.kwargs["include_roster"])
            self.assertEqual(json.loads(output.read_bytes()), snapshot)


class CampaignPreparationTests(TestCase):
    SESSION = str(UUID(int=1))
    AVATAR = str(UUID(int=2))

    def test_import_scratch_reads_and_removes_deep_mod_localization(self):
        with importer.scratch_directory() as scratch:
            mod = scratch / ("private campaign cache " * 4 + "test")
            english = mod / "Mods" / ("BetterTooltips_" + "x" * 37) / "Localization" / "English"
            english.mkdir(parents=True)
            locale = english / ("__MT_GEN_LOCA_" + "x" * 36 + ".loca")
            handle, label = "h" + "a" * 32, b"Verified label\0"
            header = struct.pack("<4sII", b"LOCA", 1, 12 + importer.LOCA_ENTRY.size)
            entry = importer.LOCA_ENTRY.pack(handle.encode("ascii"), 1, len(label))
            locale.write_bytes(header + entry + label)
            self.assertGreater(len(str(importer.display_path(locale))), 260)
            self.assertEqual(importer.labels_for(None, scratch / "Data", scratch, [mod], {handle}),
                             {handle: "Verified label"})
        self.assertFalse(scratch.exists())

    def test_empty_profile_returns_no_save_without_creating_cache(self):
        with importer.scratch_directory() as scratch:
            output = scratch / "private"
            args = ["prepare_campaign", "--story", str(scratch / "missing-story"),
                    "--divine", "unused", "--game-data", "unused", "--output", str(output)]
            with patch.object(sys, "argv", args), redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()):
                self.assertEqual(onboarding.main(), 3)
            self.assertEqual(stdout.getvalue(), "")
            self.assertFalse(output.exists())

    def test_nested_honour_save_uses_one_globals_read_and_keeps_published_cache_on_failure(self):
        with importer.scratch_directory() as scratch:
            story = scratch / "Story"
            honour = story / f"{self.SESSION}__HonourMode" / "HonourMode.lsv"
            honour.parent.mkdir(parents=True)
            honour.write_bytes(b"read-only save fixture")
            other = story / "Earlier.lsv"
            other.touch()
            os.utime(other, ns=(0, 0))
            data = scratch / "Data"
            data.mkdir()
            divine = scratch / "Divine.exe"
            divine.touch()
            (scratch / "LSLib.dll").touch()
            bridge = scratch / "CampAtlas.GameTools.dll"
            bridge.write_bytes(b"bridge fixture")
            output = scratch / "private"
            args = SimpleNamespace(divine=divine, library=None, game_data=data, story=story, mods=scratch / "Mods",
                                   output=output, session_id=None, save=None, name="Tester")
            metadata = ET.Element("node", id="MetaData")
            fields = {"GameSessionID": self.SESSION, "Level": "WLD_Main_A", "GameID": str(UUID(int=3)),
                      "LeaderName": "Tester", "SaveTime": "1783094400"}
            for key, value in fields.items():
                ET.SubElement(metadata, "attribute", id=key, value=value)

            def extract(_, source, target, _pattern):
                self.assertEqual(source, honour.resolve())
                summary = {"Current Level": "WLD_Main_A", "Save Name": "Honour Mode",
                           "Active Party": {"Characters": [{"Origin": "Generic", "Level": 2}]}}
                (target / "SaveInfo.json").write_text(json.dumps(summary), encoding="utf-8")

            def convert(_, action, source, target):
                self.assertEqual((action, source.name), ("convert-resource", "Globals.lsf"))
                target.write_text("<save/>", encoding="utf-8")

            def enrich(snapshot, *_args, custom_ids, **_kwargs):
                snapshot["party"][0].update(id=self.AVATAR, name="Tester", region="WLD_Main_A")
                custom_ids.add(self.AVATAR)

            selected = importer.newest_local_save(story)
            self.assertEqual(selected, honour)
            with patch.object(importer, "extract", side_effect=extract) as unpack, \
                    patch.object(importer, "read_metadata", return_value=metadata), \
                    patch.object(importer, "divine_run", side_effect=convert) as convert_mock, \
                    patch.object(importer, "enrich", side_effect=enrich), \
                    patch.object(onboarding.game_tools, "dependency_files", return_value=(bridge,)), \
                    patch("camp_roster.story_roster_ids", return_value=(set(), {self.AVATAR})):
                receipt = onboarding.prepare(args, selected)
                entries = sorted(output.iterdir())
                args.save = honour
                args.mods.mkdir()
                (args.mods / "unrelated.pak").touch()
                previous_inputs = onboarding.checkpoint_inputs(honour, divine, scratch / "LSLib.dll", data)
                original_signature = onboarding.file_signature(bridge)
                times = bridge.stat()
                os.utime(bridge, ns=(times.st_atime_ns - 1_000_000_000, times.st_mtime_ns))
                changed_signature = onboarding.file_signature(bridge)
                self.assertEqual(original_signature[:-1], changed_signature[:-1])
                self.assertNotEqual(original_signature[-1], changed_signature[-1])
                self.assertEqual(previous_inputs, onboarding.checkpoint_inputs(honour, divine, scratch / "LSLib.dll", data))
                next_version = scratch / "next installer version"
                next_version.mkdir()
                bridge_copy = next_version / bridge.name
                bridge_copy.write_bytes(bridge.read_bytes())
                wrapper = Path(onboarding.game_tools.__file__)
                wrapper_copy = next_version / wrapper.name
                wrapper_copy.write_bytes(wrapper.read_bytes())
                with (patch.object(onboarding.game_tools, "dependency_files", return_value=(bridge_copy,)),
                      patch.object(onboarding.game_tools, "__file__", str(wrapper_copy))):
                    moved_inputs = onboarding.checkpoint_inputs(honour, divine, scratch / "LSLib.dll", data)
                    self.assertEqual(previous_inputs, moved_inputs)
                    repeated = onboarding.prepare(args, honour)
                bridge.write_bytes(b"update fixture")
                os.utime(bridge, ns=(times.st_atime_ns, times.st_mtime_ns))
                current_inputs = onboarding.checkpoint_inputs(honour, divine, scratch / "LSLib.dll", data)
                self.assertEqual(original_signature[:-1], onboarding.file_signature(bridge)[:-1])
                self.assertIsNotNone(current_inputs)
            self.assertNotEqual(previous_inputs, current_inputs)
            self.assertEqual((unpack.call_count, convert_mock.call_count), (1, 1))
            self.assertFalse(receipt["reused"])
            self.assertTrue(repeated["reused"])
            self.assertEqual(repeated["snapshot"], receipt["snapshot"])
            self.assertEqual(repeated["receipt"], receipt["receipt"])
            self.assertEqual(sorted(output.iterdir()), entries)
            self.assertEqual(Path(receipt["sourceSave"]), importer.display_path(honour.resolve()))
            self.assertEqual(receipt["region"], "WLD_Main_A")
            before_registry = Path(receipt["profiles"]).read_bytes()
            before_snapshot = Path(receipt["snapshot"]).read_bytes()
            snapshot = json.loads(before_snapshot)
            profiles = json.loads(before_registry)
            self.assertEqual(profiles[receipt["campaign"]]["avatars"], [self.AVATAR])
            order = ET.parse(importer.native_path(receipt["moduleOrder"]))
            self.assertEqual(order.find(".//attribute[@id='GameSessionID']").get("value"), self.SESSION)
            self.assertEqual(json.loads(Path(receipt["hostPaks"]).read_bytes()), {"packages": [], "modules": []})
            self.assertEqual(honour.read_bytes(), b"read-only save fixture")
            with patch.object(importer, "write_portraits", side_effect=OSError("fixture portrait failure")):
                with self.assertRaisesRegex(OSError, "fixture portrait failure"):
                    onboarding.register(output, snapshot, [], {"packages": [], "modules": []}, {}, save=honour)
            self.assertEqual(Path(receipt["profiles"]).read_bytes(), before_registry)
            self.assertEqual(Path(receipt["campaignRegistry"]).read_bytes(), before_registry)
            self.assertEqual(Path(receipt["snapshot"]).read_bytes(), before_snapshot)
            next_receipt = onboarding.register(output, snapshot, [], {"packages": [], "modules": []}, {}, save=honour)
            self.assertEqual(next_receipt["campaign"], receipt["campaign"])
            self.assertNotEqual(next_receipt["snapshot"], receipt["snapshot"])
            self.assertEqual(Path(receipt["profiles"]).read_bytes(), before_registry)
            latest_profiles = json.loads(Path(receipt["campaignRegistry"]).read_bytes())
            self.assertEqual(latest_profiles[receipt["campaign"]]["file"], Path(next_receipt["snapshot"]).name)

    def test_mod_receipt_uses_exact_order_identity_version_and_installed_bytes(self):
        with importer.scratch_directory() as scratch:
            core, first, second, missing = (
                {"Folder": folder, "UUID": str(UUID(int=index)), "Version64": "1"}
                for index, folder in enumerate(("Honour", "First", "Second", "Missing"), 1)
            )
            archives = [scratch / name for name in ("z-first.pak", "a-second.pak", "other-second.pak", "old.pak")]
            for index, path in enumerate(archives):
                path.write_bytes(bytes([index]))
            installed = {
                first["UUID"]: [(archives[0], scratch / "first", first)],
                second["UUID"]: [(archives[1], scratch / "second", second),
                                 (archives[2], scratch / "other", second)],
                missing["UUID"]: [(archives[3], scratch / "old", dict(missing, Version64="0"))],
            }
            modules = onboarding.verified_modules([core, first, second, missing])
            with patch.object(importer, "identify_mod_packages", return_value=installed):
                selected, receipt = onboarding.host_sources(None, scratch, scratch, modules)
            self.assertEqual(list(selected), [archives[0]])
            self.assertEqual(receipt["packages"], [{"name": archives[0].name, "sha256": sha256(b"\0").hexdigest()}])
            self.assertEqual([row["status"] for row in receipt["modules"]],
                             ["host-sha256", "ambiguous", "not-present"])
            order = scratch / "test-order.lsx"
            onboarding.write_module_order(order, modules)
            self.assertEqual([importer.attributes(node) for node in ET.parse(order).iter("node")
                              if node.get("id") == "ModuleShortDesc"], modules)

    def test_reuse_verifies_published_artifacts_and_detects_package_rewrites(self):
        with importer.scratch_directory() as scratch:
            save = scratch / "Save.lsv"
            mods = scratch / "Mods"
            mods.mkdir()
            package = mods / "Local.pak"
            package.write_bytes(b"First")
            snapshot = {"sessionId": f"save:{self.SESSION}", "savedAt": "2026-07-03T16:00:00Z",
                        "region": "WLD_Main_A", "party": [{"id": self.AVATAR}], "camp": [],
                        "liveAvatarIds": [self.AVATAR], "customAvatarIds": [self.AVATAR]}
            common = {"source": str(importer.display_path(save))}
            inputs = {"version": 1, "common": common, "mods": onboarding.mod_inputs(mods)}
            host_paks = {"packages": [], "modules": [{"status": "not-present"}]}
            receipt = onboarding.register(scratch, snapshot, [], host_paks, {},
                                          save=save, inputs=inputs, mods=mods)
            profiles = onboarding.existing_profiles(Path(receipt["campaignRegistry"]))
            self.assertTrue(onboarding.reusable_receipt(scratch, profiles, common, mods, None)["reused"])

            bundled = (Path(__file__).parents[1] / "game/BG3CompanionExporter.pak").read_bytes()
            exporter = mods / "BG3CompanionExporter.pak"
            exporter.write_bytes(bundled)
            self.assertEqual(onboarding.reusable_receipt(scratch, profiles, common, mods, None)["snapshot"],
                             receipt["snapshot"])
            exporter.rename(mods / "Imported in Mod Manager.pak")
            self.assertEqual(onboarding.reusable_receipt(scratch, profiles, common, mods, None)["snapshot"],
                             receipt["snapshot"])

            exporter.write_bytes(b"X" + bundled[1:])  # Same size, different content, familiar filename.
            self.assertIsNone(onboarding.reusable_receipt(scratch, profiles, common, mods, None))
            exporter.rename(scratch / "different-exporter.pak")

            other = dict(snapshot, sessionId=f"save:{UUID(int=3)}")
            onboarding.register(scratch, other, [], host_paks, {}, save=scratch / "Other.lsv")
            profiles = onboarding.existing_profiles(Path(receipt["campaignRegistry"]))
            view = onboarding.reusable_receipt(scratch, profiles, common, mods, None)
            self.assertEqual(view["snapshot"], receipt["snapshot"])
            self.assertNotEqual(view["profiles"], receipt["profiles"])
            self.assertEqual(len(onboarding.existing_profiles(Path(receipt["profiles"]))), 1)
            self.assertEqual(len(onboarding.existing_profiles(Path(view["profiles"]))), 2)

            module_order = Path(receipt["moduleOrder"])
            original = module_order.read_bytes()
            module_order.write_bytes(original + b"changed")
            self.assertIsNone(onboarding.reusable_receipt(scratch, profiles, common, mods, None))
            module_order.write_bytes(original)

            times = package.stat()
            package.write_bytes(b"Other")
            os.utime(package, ns=(times.st_atime_ns, times.st_mtime_ns))
            self.assertIsNone(onboarding.reusable_receipt(scratch, profiles, common, mods, None))

    def test_save_which_lists_exporter_needs_changed_host_evidence(self):
        with importer.scratch_directory() as scratch:
            save = scratch / "Save.lsv"
            mods = scratch / "Mods"
            mods.mkdir()
            snapshot = {**frame(self.SESSION, 3, str(UUID(int=1))), "region": "WLD_Main_A",
                        "party": [{"id": self.AVATAR}], "camp": [],
                        "liveAvatarIds": [self.AVATAR], "customAvatarIds": [self.AVATAR]}
            common = {"source": str(importer.display_path(save))}
            module = {"UUID": EXPORTER_UUID, "Folder": "BG3CompanionExporter",
                      "Version64": "36028797018963968"}
            inputs = {"version": 1, "common": common, "mods": onboarding.mod_inputs(mods)}
            host = {"packages": [], "modules": [{"uuid": module["UUID"], "folder": module["Folder"],
                                               "version": module["Version64"], "status": "not-present"}]}
            receipt = onboarding.register(scratch, snapshot, [module], host, {}, save=save, inputs=inputs, mods=mods)
            profiles = onboarding.existing_profiles(Path(receipt["campaignRegistry"]))
            self.assertTrue(onboarding.reusable_receipt(scratch, profiles, common, mods, None)["reused"])
            bundled = (Path(__file__).parents[1] / "game/BG3CompanionExporter.pak").read_bytes()
            (mods / "Imported in Mod Manager.pak").write_bytes(bundled)
            self.assertIsNone(onboarding.reusable_receipt(scratch, profiles, common, mods, None))


class SavedLocationsTests(TestCase):
    def test_factory_excludes_duplicate_entity_records_without_losing_unique_rows(self):
        xml = ET.fromstring('''<save><region id="Characters"><node><children>
            <node id="CharacterFactory"><children>
                <node id="Creators"><children>
                    <node><attribute id="Entity" value="actor-a"/></node>
                    <node><attribute id="Entity" value="actor-b"/></node>
                    <node><attribute id="Entity" value="ACTOR-A"/></node>
                </children></node>
                <node id="Characters"><children>
                    <node><attribute id="Level" value="BGO_Main_A"/></node>
                    <node><attribute id="Level" value="WLD_Main_A"/></node>
                    <node><attribute id="Level" value="CTY_Main_A"/></node>
                </children></node>
            </children></node></children></node></region></save>''')
        records = importer.factory_data(xml, "Characters", "CharacterFactory")
        self.assertEqual(set(records), {"actor-b"})
        self.assertEqual(records["actor-b"][1], {"Level": "WLD_Main_A"})

    def test_enrich_uses_each_actors_world_and_leaves_uncertain_rows_unplaced(self):
        # Actors 1 and 2 occupy identical coordinates in distinct worlds, but have
        # different progression data. Actors 4 and 5 cannot be distinguished.
        rows = [
            ("BGO_Main_A", [4, 5, 6], 10, 300),
            ("CTY_Main_A", [4, 5, 6], 7, 125),
            ("", [1, 2, 3], 7, 125),
            ("WLD_Main_A", [8, 9, 10], 7, 125),
            ("CTY_Main_A", [8, 9, 10], 7, 125),
            ("BGO_Main_A", [4, 15, 6], 10, 300),
            ("SCL_Main_A", [2, 3, 4], 11, 400),
        ]
        ecs_ids = {index: str(UUID(int=index)) for index in range(1, len(rows) + 1)}
        shared_root = str(UUID(int=100))
        xml = ET.fromstring('''<save>
            <region id="NewAge"><node><attribute id="NewAge" value="test"/></node></region>
            <region id="Characters"><node><children><node id="CharacterFactory"><children>
                <node id="Creators"><children/></node><node id="Characters"><children/></node>
            </children></node></children></node></region>
        </save>''')
        factory = xml.find("./region[@id='Characters']/node/children/node/children")
        creators, characters = [node.find("children") for node in factory]
        for index, (world, position, _, _) in enumerate(rows, 1):
            creator = ET.SubElement(creators, "node")
            ET.SubElement(creator, "attribute", id="Entity", value=ecs_ids[index])
            if index in (1, 2):  # Reused root GUID is not either actor's unique identity.
                ET.SubElement(creator, "attribute", id="UUID", value=shared_root)
            record = ET.SubElement(characters, "node")
            ET.SubElement(record, "attribute", id="Level", value=world)
            ET.SubElement(record, "attribute", id="Translate", value=" ".join(map(str, position)))

        def summary_row(row):
            _, position, level, xp = row
            return {"Position": position, "Level": level, "Experience Points (Total)": xp}

        # Duplicate summary claims on actor 7 do not create duplicate IDs or pins.
        summary = [summary_row(row) for row in (*rows[:4], *rows[5:], rows[-1])]
        snapshot = {"region": "BGO_Main_A", "party": [
            {"id": f"save-party-{i}", "region": None} for i in range(1, len(summary) + 1)
        ]}
        components = {
            "game.v0.PlayerComponent": ecs_ids,
            "game.stats.v0.LevelComponent": {i: struct.pack("<i", row[2]) for i, row in enumerate(rows, 1)},
            "game.experience.v0.ExperienceComponent": {i: struct.pack("<i", row[3]) for i, row in enumerate(rows, 1)},
        }
        ecs = Mock()
        ecs.entity_id.side_effect = ecs_ids.__getitem__
        ecs.rows.side_effect = lambda name, _: components.get(name, {})
        ecs.inventory_containers.return_value = {}
        ecs.equipment.return_value = {}
        ecs.icons.return_value = []
        ecs.display_handles.return_value = []
        ecs.stack_counts.return_value = {}
        with patch.object(importer, "NewAge", return_value=ecs), \
                patch.object(importer, "saved_mod_resources", return_value=[]), \
                patch.object(importer, "class_definitions", return_value={}), \
                patch.object(importer, "labels_for", return_value={}):
            importer.enrich(snapshot, summary, xml, None, None, None)

        self.assertEqual(snapshot["region"], "BGO_Main_A")
        first, second, unknown_level, ambiguous_world, upper, duplicate, duplicate_again = snapshot["party"]
        self.assertEqual(first, {"id": ecs_ids[1], "region": "BGO_Main_A", "x": 4, "y": 5, "z": 6})
        self.assertEqual(second, {"id": ecs_ids[2], "region": "CTY_Main_A", "x": 4, "y": 5, "z": 6})
        self.assertEqual(upper, {"id": ecs_ids[6], "region": "BGO_Main_A", "x": 4, "y": 15, "z": 6})
        self.assertEqual(unknown_level, {"id": ecs_ids[3], "region": None})
        self.assertEqual(ambiguous_world, {"id": "save-party-4", "region": None})
        self.assertEqual(duplicate, {"id": "save-party-6", "region": None})
        self.assertEqual(duplicate_again, {"id": "save-party-7", "region": None})

    def test_unavailable_globals_cannot_supply_a_focus_pin_from_summary_alone(self):
        with importer.scratch_directory() as scratch:
            (scratch / "SaveInfo.json").write_text(json.dumps({
                "Current Level": "BGO_Main_A", "Save Name": "test",
                "Active Party": {"Characters": [{"Origin": "Shadowheart", "Level": 8,
                                                  "Position": [4, 5, 6], "Subregion": "WYR_Rivington_SUB"}]},
            }), encoding="utf-8")
            metadata = ET.Element("node")
            for key, value in {"Level": "BGO_Main_A", "GameSessionID": "test",
                               "SaveTime": "1796000196", "LeaderName": "Shadowheart"}.items():
                ET.SubElement(metadata, "attribute", id=key, value=value)
            with patch.object(importer, "extract"), patch.object(importer, "read_metadata", return_value=metadata), \
                    patch.object(importer, "divine_run", side_effect=ValueError("Globals unavailable")):
                snapshot = importer.read_snapshot(Path("unused.lsv"), None, None, scratch)
            self.assertEqual(snapshot["region"], "BGO_Main_A")
            self.assertEqual(snapshot["focusId"], "save-party-1")
            self.assertNotIn("subregion", snapshot)
            self.assertEqual(snapshot["party"], [{"id": "save-party-1", "region": None,
                                                  "name": "Shadowheart", "level": 8,
                                                  "subregion": "WYR_Rivington_SUB"}])


class NativeItemTests(TestCase):
    def test_container_key_is_equipment_slot_even_when_saved_item_index_is_different(self):
        ecs = object.__new__(NewAge)
        data = bytearray(128)
        struct.pack_into("<H", data, 8, 17)  # native vanity-body slot
        struct.pack_into("<Q", data, 24, 48)
        struct.pack_into("<QII", data, 48, 96, 5, 504)  # internal container index
        ecs.data = memoryview(data)
        with patch.object(ecs, "entity_ref", side_effect={96: "appearance-item"}.get):
            row = struct.pack("<4Q", 8, 10, 24, 32)
            self.assertEqual(ecs.inventory_entries(row), [(17, "appearance-item")])

    def test_stack_member_quantities_add_for_same_index(self):
        ecs = object.__new__(NewAge)
        data = bytearray(160)
        struct.pack_into("<4Q", data, 16, 48, 64, 64, 88)
        struct.pack_into("<2Q", data, 48, 100, 120)
        struct.pack_into("<HHIHHIHHI", data, 64, 0, 123, 5, 0, 123, 2, 1, 123, 3)
        ecs.data = memoryview(data)
        with patch.object(ecs, "rows", return_value={7: struct.pack("<Q", 16)}), \
                patch.object(ecs, "entity_ref", side_effect={100: "first", 120: "second"}.get):
            self.assertEqual(ecs.stack_counts(), {"first": 7, "second": 3})


class OwnerLinkTests(TestCase):
    def test_joins_saved_actor_ownership_by_entity_id(self):
        from uuid import UUID
        actor = [str(UUID(int=i)) for i in range(1, 9)]
        entity = [str(UUID(int=i)) for i in range(101, 109)]
        owners = [None, None, None, None, 0, 0, 1, 1]
        roster = [(entity[i], actor[i], entity[owner] if owner is not None else None)
                  for i, owner in enumerate(owners)]
        self.assertEqual(owner_links(roster), {
            actor[4]: actor[0], actor[5]: actor[0], actor[6]: actor[1], actor[7]: actor[1],
        })

    def test_omits_external_ambiguous_self_and_cycles(self):
        from uuid import UUID
        def uid(index):
            return str(UUID(int=index))
        rows = [
            (uid(10), uid(1), uid(11)), # Cycle.
            (uid(11), uid(2), uid(10)),
            (uid(12), uid(3), uid(10)), # Points into the cycle.
            (uid(13), uid(4), uid(99)), # Missing owner.
            (uid(14), uid(5), uid(14)), # Self.
            (uid(15), uid(6), uid(17)), # Duplicate owner actor with distinct entities.
            (uid(17), uid(8), None),
            (uid(18), uid(8), None),
            (uid(19), uid(9), None),
            (uid(20), uid(7), uid(19)), # Unambiguous outside the invalid chains.
        ]
        self.assertEqual(owner_links(rows), {uid(7): uid(9)})


if __name__ == "__main__":
    main()
