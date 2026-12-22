import json
from pathlib import Path
from subprocess import CompletedProcess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_bundle
import setup as beta


class BetaSetupTests(unittest.TestCase):
    def test_immediate_map_reuse_identifies_the_selected_campaign_and_storage(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            data, profile = root / "private", root / "profile"
            data.mkdir()
            settings = {"dataDir": str(data), "assetDir": str(data / "assets")}
            current = beta.default_desktop_launch(settings, profile)
            self.assertEqual((current["campaign"], current["explicitCampaign"]), ("default", False))
            snapshot, registry = data / "saved.json", data / "profiles.json"
            settings.update(campaign="one", snapshot=str(snapshot), profiles=str(registry))
            self.assertIsNone(beta.default_desktop_launch(settings, profile))
            snapshot.write_bytes(b"{}")
            registry.write_bytes(b"{}")
            named = beta.default_desktop_launch(settings, profile)
            self.assertEqual((named["campaign"], named["explicitCampaign"]), ("one", True))
            self.assertNotEqual(named["storageKey"], current["storageKey"])
            self.assertNotEqual(named["storageKey"], beta.default_desktop_launch(settings, root / "other")["storageKey"])
            settings["currentGameFirst"] = True
            self.assertEqual(beta.default_desktop_launch(settings, profile), current)
            (data / "current-game").mkdir()
            (data / "current-game/campaigns.json").write_bytes(b"{}")
            self.assertIsNone(beta.default_desktop_launch(settings, profile))

    def test_external_library_and_explicit_data_directory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            steam = root / "Store"
            (steam / "steamapps").mkdir(parents=True)
            library = root / "Saves and Games"
            data = library / "steamapps/common/Baldurs Gate 3/Data"
            data.mkdir(parents=True)
            for pak in ("Gustav.pak", "VirtualTextures.pak"):
                (data / pak).touch()
            escaped = str(library).replace("\\", "\\\\")
            (steam / "steamapps/libraryfolders.vdf").write_text(f'"0" {{ "path" "{escaped}" }}', encoding="utf-8")
            self.assertIn(library, beta.steam_libraries(steam))
            self.assertEqual(beta.find_game(data.parent), data.resolve())
            self.assertEqual(beta.find_game(data), data.resolve())
            with self.assertRaises(ValueError):
                beta.find_game(steam)

    def test_catalog_is_scoped_to_campaign_and_its_installed_mods(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            mod_order, host = root / "modules.lsx", root / "host.json"
            mod_order.write_bytes(b"<mods/>")
            host.write_bytes(b"[]")
            campaign = {"campaign":"first", "moduleOrder":str(mod_order), "hostPaks":str(host)}
            first = beta.campaign_art(root, campaign)
            host.write_bytes(b'["modified"]')
            self.assertNotEqual(first, beta.campaign_art(root, campaign))
            host.write_bytes(b"[]")
            self.assertEqual(first, beta.campaign_art(root, campaign))
            self.assertNotEqual(first, beta.campaign_art(root, {**campaign, "campaign":"second"}))
            self.assertNotEqual(first, beta.campaign_art(root, None))

    def test_rejects_unrelated_live_details_and_exporter_restarts(self):
        with TemporaryDirectory() as directory:
            profile = Path(directory)
            root = profile / "Script Extender/BG3Companion"
            root.mkdir(parents=True)
            def write(name, data):
                (root / name).write_text(json.dumps(data), encoding="utf-8")
            write("state.json", {"sessionId":"export-a","party":[{"id":"custom"}]})
            write("details.json", {"sessionId":"export-a"})
            write("repertoire.json", {"sessionId":"export-b"})
            campaign = {"sessionId":"campaign-a"}
            self.assertEqual(beta.live_art_inputs(profile, campaign, set()), [])
            self.assertEqual(beta.live_art_inputs(profile, campaign, {"custom"}), [root/"details.json"])
            write("state.json", {"sessionId":"export-a","gameSessionId":"campaign-b","party":[{"id":"custom"}]})
            self.assertEqual(beta.live_art_inputs(profile, campaign, {"custom"}), [])

    def test_only_a_saved_exporter_dependency_refreshes_after_activation(self):
        for depends_on_exporter, status, expected_generations in (
            (True, "installed", 2),
            (False, "installed", 1),
            (True, "already-installed", 1),
        ):
            with self.subTest(dependency=depends_on_exporter, installation=status), TemporaryDirectory() as directory:
                root = Path(directory)
                data = root / "BG3" / "Data"
                data.mkdir(parents=True)
                for pak in ("Gustav.pak", "VirtualTextures.pak"):
                    (data / pak).touch()
                save = root / "migrated.lsv"
                args = SimpleNamespace(
                    game_data=data, data_dir=root / "Cache", settings=root / "settings.json",
                    install_game=True, offline=True, check=False, save=save, all_maps=False, region=None,
                    lslib=root / "LSLib", divine=root / "Divine.exe", dotnet_root=None,
                )
                events, campaigns, art_directories = [], [], []

                def run(command, **options):
                    script = next(Path(arg).name for arg in command[1:] if str(arg).endswith(".py"))
                    if script == "prepare_campaign.py":
                        self.assertEqual(command[command.index("--save") + 1], str(save))
                        generation = root / f"checkpoint-{len(campaigns) + 1}"
                        generation.mkdir()
                        modules, host, profiles = (generation / name for name in ("modules.lsx", "host.json", "profiles.json"))
                        modules.write_bytes(b"<mods/>")
                        host.write_text(json.dumps({
                            "modules": [{"uuid": beta.EXPORTER_UUID.upper()}] if depends_on_exporter else [],
                            "packages": [generation.name],
                        }), encoding="utf-8")
                        profiles.write_text(json.dumps({"campaign": {"avatars": ["avatar"], "name": "Migrated"}}),
                                            encoding="utf-8")
                        campaign = {
                            "campaign": "campaign", "snapshot": str(generation / "snapshot.json"), "profiles": str(profiles),
                            "moduleOrder": str(modules), "hostPaks": str(host),
                        }
                        campaigns.append(campaign)
                        events.append("read save")
                        return CompletedProcess(command, 0, stdout=json.dumps(campaign))
                    self.assertEqual(script, "prepare_art.py")
                    self.assertEqual(command[command.index("--host-paks") + 1], campaigns[-1]["hostPaks"])
                    art_directories.append(command[command.index("--assets-cache") + 1])
                    events.append("prepare art")
                    return CompletedProcess(command, 0)

                def install(*unused, check=False, **options):
                    events.append("check exporter" if check else "activate exporter")
                    return {"status": "needs-install" if check and status == "installed" else status}

                with patch.dict("os.environ", LOCALAPPDATA=str(root / "LocalAppData")), \
                        patch("install_game.install", side_effect=install), patch("install_game.assert_closed"), \
                        patch.object(beta.subprocess, "run", side_effect=run), patch("builtins.print"):
                    beta.prepare(args)

                self.assertEqual(len(campaigns), expected_generations)
                expected = ["check exporter", "read save", "prepare art", "activate exporter"]
                if expected_generations == 2:
                    expected.extend(["read save", "prepare art"])
                    self.assertNotEqual(*art_directories)
                self.assertEqual(events, expected)
                settings = json.loads(args.settings.read_bytes())
                self.assertEqual(settings["snapshot"], campaigns[-1]["snapshot"])
                self.assertEqual(settings["profiles"], campaigns[-1]["profiles"])
                self.assertEqual(settings["assetDir"], art_directories[-1])

    def test_package_contains_only_the_distributable_app(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "CampAtlas.zip"
            with patch("builtins.print"):
                build_bundle.build(target)
            with ZipFile(target) as archive:
                names = set(archive.namelist())
                self.assertEqual(names, {build_bundle.PREFIX+name for name in build_bundle.inputs()} |
                                 {build_bundle.PREFIX+"SHA256SUMS.txt"})
                self.assertEqual([name for name in names if name.endswith(".pak")],
                                 ["Camp Atlas/companion/game/BG3CompanionExporter.pak"])
                self.assertFalse(any("/cache/" in name or name.endswith((".lsv",".lsf",".pem")) for name in names))
                for name in ("Setup Camp Atlas.cmd","Open Map.cmd","Share Screen.cmd"):
                    self.assertIn(b'companion\\beta\\Run-CampAtlas.ps1', archive.read("Camp Atlas/"+name))
                bridge = "companion/native/CampAtlas.GameTools.dll"
                self.assertEqual(archive.read(build_bundle.PREFIX + bridge), build_bundle.inputs()[bridge].read_bytes())


if __name__ == "__main__":
    unittest.main()
