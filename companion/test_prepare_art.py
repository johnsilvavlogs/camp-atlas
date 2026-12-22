from hashlib import sha256
import os
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion import prepare_art as art
from companion.exporter_identity import EXPORTER_UUID
from companion.saved.import_save import scratch_directory
from companion.saved.prepare_campaign import write_module_order


class ArtworkCacheTests(unittest.TestCase):
    def test_rebuilds_beta_11_asset_recipe_then_reuses_the_new_catalog(self):
        def build(args, work, **kwargs):
            image = b"rendered portrait fixture"
            name = sha256(image).hexdigest()[:24] + ".png"
            (args.cache / name).write_bytes(image)
            art.save_json(args.cache / "index.json", {
                "version": 1, "icons": {}, "portraits": {"actor": name},
                "ui": {"components": {}, "fonts": {}}, "modules": [],
            })

        with scratch_directory() as root:
            cache = root / "assets"
            cache.mkdir()
            args = SimpleNamespace(assets_cache=cache, mods=root / "Mods", data=root / "Data",
                                   module_order=None, host_paks=None, portraits=None, divine=None, lslib=None)
            args.data.mkdir()
            hotfix = args.data / "Patch8_HotFix10.pak"
            hotfix.write_bytes(b"first fixture")

            def prepare():
                return art.prepare_assets(args, {}, [], [art.file_state(hotfix)])

            with (patch.object(art.assets, "build", side_effect=build) as rebuild,
                  patch.object(art.hud, "assemble"),
                  patch.object(art.descriptions, "add_descriptions"),
                  patch.object(art.items, "build_catalog")):
                with patch.object(art, "ASSET_RECIPE", 3):
                    old = prepare()
                    self.assertEqual(prepare(), old)
                rebuild.assert_called_once()
                new = prepare()
                self.assertNotEqual(new[art.STAMP], old[art.STAMP])
                self.assertEqual(prepare(), new)
                self.assertEqual(rebuild.call_count, 2)

                times = hotfix.stat()
                hotfix.write_bytes(b"other fixture")
                os.utime(hotfix, ns=(times.st_atime_ns, times.st_mtime_ns))
                self.assertNotEqual(prepare()[art.STAMP], new[art.STAMP])
                self.assertEqual(rebuild.call_count, 3)

    def test_reuses_original_map_while_migrating_the_legacy_catalog(self):
        with scratch_directory() as root:
            region = "SCL_Main_A"
            data, cache = root / "Data", root / "atlas"
            data.mkdir()
            cache.mkdir()
            packages = [data / "Gustav.pak", data / "VirtualTextures.pak"]
            for package in packages:
                package.write_bytes(b"package fixture")
            image = b"native artwork"
            overview = f"native-floor-{sha256(image).hexdigest()[:12]}.webp"
            detail = f"native-detail-{sha256(image).hexdigest()}.webp"
            for name in (overview, detail):
                (cache / name).write_bytes(image)
            legacy_image = cache / "comparison.webp"
            legacy_image.write_bytes(b"comparison artwork")
            key = art.signature("map", region, [art.file_state(path) for path in packages], [])
            floor = {"kind": "game-art", "id": "native-last-light-inn-upper", "terrainId": "last-light-inn-upper",
                     "image": overview, "minY": 7, "worldToPixel": [1, 0, 0, 0, -1, 64],
                     "detailTiles": {"levels": [{"tiles": [detail, None]}]}}
            footprint = [[0, 0], [2, 0], [2, 3]]
            art.save_json(cache / "index.json", {"version": 1, "regions": {
                region: {"name": "Shadow-Cursed Lands", art.STAMP: key, "layers": [
                    {"id": "last-light-inn-upper", "image": legacy_image.name, "minY": 6,
                     "maxY": 10, "footprint": footprint},
                    None, floor,
                ]},
                "CHI_AcrossTheRiver": {"layers": [{"kind": "terrain", "id": "siege-camp", "image": "siege.webp"}]},
                "broken": {"layers": None},
            }})
            legacy_manifest = (cache / "index.json").read_bytes()
            projection = art.atlas_index(cache)
            self.assertTrue(art.remove_terrain_layers(projection))
            self.assertEqual((cache / "index.json").read_bytes(), legacy_manifest)
            self.assertFalse(art.remove_terrain_layers(projection))

            args = SimpleNamespace(atlas_cache=cache, data=data, tool_files=[])
            with patch.object(art.native, "write_native") as rebuild:
                self.assertEqual(art.prepare_region(args, region, None), key)
                migrated = (cache / "index.json").read_bytes()
                self.assertEqual(art.prepare_region(args, region, None), key)
                self.assertEqual((cache / "index.json").read_bytes(), migrated)
                rebuild.assert_not_called()

            regions = art.atlas_index(cache)["regions"]
            self.assertEqual(set(regions), {region})
            expected = dict(floor, floorId="last-light-inn-upper", maxY=10, footprint=footprint)
            del expected["terrainId"]
            self.assertEqual(regions[region]["layers"], [expected])
            self.assertEqual(projection["regions"][region]["layers"], [expected])
            self.assertEqual((cache / detail).read_bytes(), image)
            self.assertTrue(legacy_image.is_file())

    def test_prepares_only_original_art_for_a_new_region(self):
        with scratch_directory() as root:
            region = "BGO_Main_A"
            data, cache = root / "Data", root / "atlas"
            data.mkdir()
            cache.mkdir()
            for name in ("Gustav.pak", "VirtualTextures.pak"):
                (data / name).write_bytes(b"package fixture")
            args = SimpleNamespace(atlas_cache=cache, data=data, tool_files=[], divine=None, lslib=None)

            def build(_divine, _data, _library, stage, levels):
                self.assertEqual(levels, [region])
                expected = b"Rivington original artwork"
                image = f"native-rivington-{sha256(expected).hexdigest()[:12]}.webp"
                (stage / image).write_bytes(expected)
                art.save_json(stage / "index.json", {"version": 1, "regions": {region: {"layers": [{
                    "id": "native-rivington", "floorId": "rivington", "kind": "game-art", "image": image,
                    "worldToPixel": [1, 0, 0, 0, -1, 64],
                }]}}})

            with patch.object(art.native, "write_native", side_effect=build) as rebuild:
                art.prepare_region(args, region, None)
                rebuild.assert_called_once()
            layers = art.atlas_index(cache)["regions"][region]["layers"]
            self.assertEqual([(layer["id"], layer["floorId"], layer["kind"]) for layer in layers],
                             [("native-rivington", "rivington", "game-art")])

    def test_map_reuses_identical_tools_across_releases_and_repairs_changed_inputs(self):
        with scratch_directory() as root:
            data, cache, library = (root / name for name in ("Data", "atlas", "tools"))
            for folder in (data, cache, library):
                folder.mkdir()
            texture = data / "VirtualTextures.pak"
            for path in (data / "Gustav.pak", texture, library / "Divine.exe", library / "LSLib.dll"):
                path.write_bytes(b"package fixture")
            first, second = (root / name for name in ("0.1.0-beta.13-a", "0.1.0-beta.14-b"))
            first.mkdir()
            second.mkdir()
            bridge, wrapper = "CampAtlas.GameTools.dll", "game_tools.py"
            for name in (bridge, wrapper):
                (first / name).write_bytes(b"build-one")
                copyfile(first / name, second / name)
            region = "BGO_Main_A"
            args = SimpleNamespace(data=data, atlas_cache=cache, divine=library / "Divine.exe", lslib=library)
            image = b"original bg3 fixture"
            filename = f"native-rivington-{sha256(image).hexdigest()[:12]}.webp"

            def build(_divine, _data, _library, stage, _levels):
                (stage / filename).write_bytes(image)
                art.save_json(stage / "index.json", {"version": 1, "regions": {region: {"layers": [{
                    "id": "native-rivington", "floorId": "rivington", "kind": "game-art",
                    "image": filename, "worldToPixel": [1, 0, 0, 0, -1, 64],
                }]}}})

            def prepare(release):
                with (patch.object(art.game_tools, "__file__", str(release / wrapper)),
                      patch.object(art.game_tools, "dependency_files", return_value=(release / bridge,))):
                    args.tool_files = art.tool_signatures(args.divine, library)
                return art.prepare_region(args, region, None)

            with patch.object(art.native, "write_native", side_effect=build) as rebuild:
                original = prepare(first)
                self.assertEqual(prepare(second), original)
                rebuild.assert_called_once()
                self.assertNotEqual(art.file_state(first / bridge), art.file_state(second / bridge))

                (cache / filename).write_bytes(b"corrupted cached map")
                self.assertEqual(prepare(second), original)
                self.assertEqual((cache / filename).read_bytes(), image)
                self.assertEqual(rebuild.call_count, 2)

                binary = second / bridge
                times = binary.stat()
                binary.write_bytes(b"build-two")
                os.utime(binary, ns=(times.st_atime_ns, times.st_mtime_ns))
                updated = prepare(second)
                self.assertNotEqual(updated, original)
                self.assertEqual(rebuild.call_count, 3)

                times = texture.stat()
                texture.write_bytes(b"changed fixture")
                os.utime(texture, ns=(times.st_atime_ns, times.st_mtime_ns))
                self.assertNotEqual(prepare(second), updated)
                self.assertEqual(rebuild.call_count, 4)

                art.save_json(cache / "index.json", {"version": 1, "regions": []})
                prepare(second)
                self.assertEqual(rebuild.call_count, 5)

    def test_saved_portrait_identity_uses_bytes_instead_of_checkpoint_path(self):
        with scratch_directory() as root:
            versions = []
            image = b"portrait fixture"
            for name in ("old", "new"):
                directory = root / name
                directory.mkdir()
                portrait, receipt = directory / "actor.webp", directory / "portraits.json"
                portrait.write_bytes(image)
                art.save_json(receipt, {"actor": {"path": str(portrait), "sha256": sha256(image).hexdigest()}})
                versions.append(receipt)
            self.assertEqual(art.portrait_inputs(versions[0]), art.portrait_inputs(versions[1]))
            portrait.write_bytes(b"modified portrait")
            with self.assertRaisesRegex(ValueError, "differs from its save receipt"):
                art.portrait_inputs(versions[1])

    def test_reuses_catalog_after_only_unreferenced_bundled_exporter_is_added(self):
        foreign = {"Folder": "Foreign", "UUID": "deadcafe-0000-4000-8000-000000000017", "Version64": "1"}
        exporter = {"Folder": "BG3CompanionExporter", "UUID": EXPORTER_UUID, "Version64": "36028797018963968"}
        bundled = (Path(__file__).parent / "game/BG3CompanionExporter.pak").read_bytes()

        def build(args, work, **kwargs):
            image = b"rendered fixture"
            name = sha256(image).hexdigest()[:24] + ".png"
            (args.cache / name).write_bytes(image)
            art.save_json(args.cache / "index.json", {
                "version": 1, "icons": {"icon": name}, "portraits": {},
                "ui": {"components": {}, "fonts": {}}, "modules": [],
            })

        with scratch_directory() as root:
            args = SimpleNamespace(assets_cache=root / "assets", mods=root / "Mods", module_order=root / "mods.lsx",
                                   host_paks=root / "host.json", portraits=None, divine=None, lslib=None,
                                   data=root / "Data")
            args.mods.mkdir()
            args.assets_cache.mkdir()
            art.save_json(args.host_paks, {"packages": []})
            write_module_order(args.module_order, [foreign])
            installed = args.mods / "Foreign.pak"
            installed.write_bytes(b"foreign mod")
            with (patch.object(art.assets, "build", side_effect=build) as rebuild,
                  patch.object(art.hud, "assemble"),
                  patch.object(art.descriptions, "add_descriptions"),
                  patch.object(art.items, "build_catalog")):
                original = art.prepare_assets(args, {}, [], [])
                package = args.mods / "Imported with another name.pak"
                package.write_bytes(bundled)
                warm = art.prepare_assets(args, {}, [], [])
                self.assertEqual(warm[art.STAMP], original[art.STAMP])
                self.assertEqual(rebuild.call_count, 1)

                package.write_bytes(b"X" + bundled[1:])
                unknown = art.prepare_assets(args, {}, [], [])
                self.assertNotEqual(unknown[art.STAMP], original[art.STAMP])
                self.assertEqual(rebuild.call_count, 2)

                write_module_order(args.module_order, [foreign, exporter])
                before = art.prepare_assets(args, {}, [], [])
                package.write_bytes(bundled)
                after = art.prepare_assets(args, {}, [], [])
                self.assertNotEqual(after[art.STAMP], before[art.STAMP])
                self.assertEqual(rebuild.call_count, 4)

    def test_shared_package_reads_validate_campaign_inputs(self):
        for package_kind in ("inactive mod", "active mod", "base game"):
            with self.subTest(package_kind=package_kind), scratch_directory() as root:
                args = SimpleNamespace(assets_cache=root / "assets", mods=root / "Mods",
                                       module_order=root / "order.lsx", host_paks=root / "host.json",
                                       portraits=None, divine=None, lslib=None, data=root / "Data")
                for folder in (args.assets_cache, args.mods, args.data):
                    folder.mkdir()
                art.save_json(args.host_paks, {"packages": []})
                module = {"Folder": "Foreign" if package_kind == "active mod" else "Shared",
                          "UUID": "deadcafe-0000-4000-8000-000000000017", "Version64": "1"}
                write_module_order(args.module_order, [module])
                package = args.data / "Shared.pak" if package_kind == "base game" else args.mods / "Foreign.pak"
                package.write_bytes(b"previous")
                before = package.stat()

                def mutate_and_build(args, work, *, packages):
                    self.assertIsNotNone(packages)
                    package.write_bytes(b"modified")
                    os.utime(package, ns=(before.st_atime_ns, before.st_mtime_ns))
                    image = b"fixture artwork"
                    name = sha256(image).hexdigest()[:24] + ".png"
                    (args.cache / name).write_bytes(image)
                    art.save_json(args.cache / "index.json", {
                        "version": 1, "icons": {"icon": name}, "portraits": {},
                        "ui": {"components": {}, "fonts": {}}, "modules": [],
                    })

                with (patch.object(art.assets, "build", side_effect=mutate_and_build),
                      patch.object(art.hud, "assemble"), patch.object(art.descriptions, "add_descriptions"),
                      patch.object(art.items, "build_catalog")):
                    if package_kind == "inactive mod":
                        art.prepare_assets(args, {}, [], [])
                        self.assertTrue((args.assets_cache / "index.json").is_file())
                    else:
                        with self.assertRaisesRegex(ValueError, "packages changed while preparing artwork"):
                            art.prepare_assets(args, {}, [], [])
                        self.assertFalse((args.assets_cache / "index.json").exists())


if __name__ == "__main__":
    unittest.main()
