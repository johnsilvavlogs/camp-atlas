"""Check the preparation boundaries around local assets and campaign inputs."""

from argparse import Namespace
from hashlib import sha256
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from companion import prepare_art as art


class PortableArtTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows long paths")
    def test_publish_and_reuse_from_a_long_campaign_cache(self):
        with art.work_directory(Path(tempfile.gettempdir()), "camp-atlas-test") as area:
            cache = area / ("campaign with spaces " + "a" * 105) / ("mod order " + "b" * 105)
            cache.mkdir(parents=True)
            payload = b"native map fixture"
            name = f"native-probe-{sha256(payload).hexdigest()[:12]}.webp"
            self.assertGreater(len(str(art.display_path(cache / name))), 260)
            with art.work_directory(cache, "build") as work:
                (work / name).write_bytes(payload)
                art.publish(work, cache, {"version": 1, "image": name}, [name])
            self.assertEqual(art.read_object(cache / "index.json")["image"], name)
            self.assertTrue(art.files_ready(cache, [name]))

    def test_empty_host_receipt_excludes_installed_override(self):
        with art.work_directory(Path(tempfile.gettempdir()), "camp-atlas-test") as area:
            pak = area / "Example.pak"
            pak.write_bytes(b"example mod")
            metadata = area / "module.lsx"
            attributes = {"Folder": "Example", "UUID": "deadcafe-0000-4000-8000-000000000011", "Version64": "1"}
            metadata.write_text("<save><node id='ModuleInfo'>" + "".join(
                f"<attribute id='{key}' value='{value}'/>" for key, value in attributes.items()) + "</node></save>")
            receipt = area / "host-paks.json"
            art.save_json(receipt, {"packages": []})
            packages = art.assets.Packages(None, None, area)
            with patch.object(packages, "list", return_value=["Mods/Example/meta.lsx"]), \
                    patch.object(packages, "read", side_effect=lambda refs: dict.fromkeys(refs, metadata)):
                evidence = []
                self.assertEqual(art.assets.select_mods(packages, area, [attributes], evidence,
                                                        art.assets.host_pak_hashes(receipt)), [])
                self.assertEqual(evidence[0]["status"], "host-sha-unavailable-or-different")
                expected = {pak.name.casefold(): sha256(pak.read_bytes()).hexdigest()}
                evidence.clear()
                self.assertEqual(art.assets.select_mods(packages, area, [attributes], evidence, expected), [pak])
                self.assertEqual(evidence[0]["status"], "host-sha256")

    def test_reuse_rejects_changed_image_and_stale_live_input(self):
        with art.work_directory(Path(tempfile.gettempdir()), "camp-atlas-test") as area:
            payload = b"published artwork"
            file = area / f"{sha256(payload).hexdigest()[:24]}.png"
            file.write_bytes(payload)
            self.assertTrue(art.files_ready(area, [file.name]))
            file.write_bytes(b"altered!! artwork")
            self.assertFalse(art.files_ready(area, [file.name]))

            actor = "deadcafe-0000-4000-8000-000000000012"
            campaign = "deadcafe-0000-4000-8000-000000000013"
            other = "deadcafe-0000-4000-8000-000000000011"
            snapshot, module_order, matching, stale = (area / name for name in ("save.json", "meta.lsx", "live.json", "stale.json"))
            module_order.write_text("<save/>")
            art.save_json(snapshot, {"schemaVersion": 1, "sessionId": f"save:{campaign}",
                                     "customAvatarIds": [actor], "party": [{"id": actor}]})
            frame = {"schemaVersion": 1, "sessionId": other, "party": [{"id": actor}]}
            art.save_json(matching, frame)
            art.save_json(stale, {**frame, "gameSessionId": other})
            args = Namespace(snapshot=snapshot, module_order=module_order, details=[matching, stale])
            self.assertEqual(art.snapshot_inputs(args)[1], [frame])

    def test_live_clocks_and_positions_do_not_invalidate_equivalent_art(self):
        item = {"statsId": "WPN_Longbow", "templateId": "longbow", "icon": "Item_Longbow"}
        before = {"sequence": 1, "sampledAt": 60, "party": [{"id": "actor", "inventory": [item], "x": 3}]}
        after = {"sequence": 2, "sampledAt": 61, "party": [{"id": "actor", "inventory": [item], "x": 7}]}
        changed = {"party": [{"id": "actor", "inventory": [{**item, "icon": "Item_Shortbow"}]}]}
        self.assertEqual(art.art_input(before), art.art_input(after))
        self.assertNotEqual(art.art_input(before), art.art_input(changed))

    def test_mismatched_overlay_checkpoint_never_reads_story_or_publishes(self):
        with art.work_directory(Path(tempfile.gettempdir()), "camp-atlas-test") as area:
            art.save_json(area / "index.json", {"regions": {art.overlays.REGION: {"layers": [
                {"id": art.overlays.LAYER, "kind": "game-art"},
            ]}}})
            with patch.object(art.overlays, "save_identity", return_value={"sequence": 5}), \
                    patch.object(art.overlays, "saved_fog") as fog, patch.object(art.overlays, "commit_overlay") as publish:
                with self.assertRaisesRegex(ValueError, "exact checkpoint"):
                    art.overlays.write_overlay(area / "sample.lsv", None, None, area, expected={"sequence": 4})
                fog.assert_not_called()
                publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
