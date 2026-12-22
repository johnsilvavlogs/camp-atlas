import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install_game as game


OTHER_UUID = "deadcafe-0000-4000-8000-000000000017"
ORDER = f"""<?xml version="1.0" encoding="UTF-8"?>
<save><version major="4" minor="8" revision="0" build="100"/>
<region id="ModuleSettings"><node id="root"><children><node id="Mods"><children>
<node id="ModuleShortDesc"><attribute id="Folder" type="LSString" value="GustavX"/>
<attribute id="UUID" type="guid" value="{game.CAMPAIGN_UUID}"/></node>
<!-- preserve interleaved state and module metadata -->
<node id="ModuleShortDesc"><attribute id="Folder" type="LSString" value="Another Mod"/>
<attribute id="UUID" type="guid" value="{OTHER_UUID}"/>
<attribute id="MD5" type="LSString" value="abc123"/></node>
</children></node></children></node></region></save>""".encode("utf-8")
MIRROR = {"Order": [{"UUID": OTHER_UUID, "Name": "Another Mod", "UserNote": "keep"}], "Saved": True}


class InstallTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = game.native_path(scratch.name)
        self.data = root / "game" / "Data"
        self.bin = self.data.parent / "bin"
        self.data.mkdir(parents=True)
        self.bin.mkdir()
        for file in ("Gustav.pak", "GustavX.pak", "VirtualTextures.pak"):
            (self.data / file).touch()
        (self.bin / "bg3.exe").touch()
        self.loader = self.bin / "DWrite.dll"
        self.profile = root / "profile"
        self.settings = self.profile / "PlayerProfiles/Public/modsettings.lsx"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_bytes(ORDER)
        self.pak = self.profile / "Mods" / game.PAK
        self.mirror = root / "LastExported.json"
        self.mirror.write_text(json.dumps(MIRROR), encoding="utf-8")
        self.backups = root / "backups"
        self.addCleanup(patch.stopall)
        patch.object(game, "assert_closed").start()
        patch.object(game, "norbyte_payload", return_value=b"verified launcher fixture").start()
        patch.object(game, "KNOWN_LAUNCHERS", {game.sha256(b"verified launcher fixture").hexdigest()}).start()

    def install(self, **options):
        return game.install(self.data, self.profile, self.backups, manager_order=self.mirror, **options)

    def test_adds_exporter_preserves_entries_and_is_idempotent(self):
        self.assertEqual(self.install(check=True)["status"], "needs-install")
        self.assertFalse(self.pak.exists())
        self.assertFalse(self.backups.exists())
        install = self.install()
        self.assertEqual((install["status"], install["loader"], install["manager"]),
                         ("installed", "installed", "updated"))
        self.assertEqual(self.pak.read_bytes(), game.EXPORTER_PACKAGE.read_bytes())
        original = ET.fromstring(ORDER).findall(".//node[@id='ModuleShortDesc']")
        output = self.settings.read_bytes()
        nodes = ET.fromstring(output).findall(".//node[@id='ModuleShortDesc']")
        self.assertEqual([ET.tostring(node).strip() for node in original],
                         [ET.tostring(node).strip() for node in nodes[:-1]])
        self.assertIn(b"preserve interleaved state", output)
        self.assertEqual(game.field_value(nodes[-1], "UUID"), game.EXPORTER_UUID)
        self.assertEqual(game.field_value(nodes[-1], "MD5"), "")
        mirrored = json.loads(self.mirror.read_text(encoding="utf-8"))
        self.assertEqual(mirrored["Order"][:-1], MIRROR["Order"])
        self.assertEqual(mirrored["Order"][-1]["UUID"], game.EXPORTER_UUID)
        backup = Path(install["backup"])
        self.assertEqual((backup / self.settings.name).read_bytes(), ORDER)
        self.assertEqual((backup / self.mirror.name).read_text(encoding="utf-8"), json.dumps(MIRROR))
        self.assertEqual(self.install()["status"], "already-installed")
        self.assertEqual(self.settings.read_bytes(), output)
        self.assertEqual([game.display_path(path) for path in self.backups.iterdir()], [backup])

    def test_missing_profile_requires_native_initialization(self):
        self.settings.unlink()
        with self.assertRaisesRegex(game.InstallError, "Launch BG3 once"):
            self.install()
        self.assertFalse(self.loader.exists())
        self.assertFalse(self.pak.exists())

    def test_current_exporter_and_stale_manager_are_preserved(self):
        self.pak.parent.mkdir()
        self.pak.write_bytes(game.EXPORTER_PACKAGE.read_bytes())
        self.loader.write_bytes(b"verified launcher fixture")
        old_mirror = json.dumps({"Order": [], "Saved": "another order"}).encode()
        self.mirror.write_bytes(old_mirror)
        result = self.install()
        self.assertEqual((result["loader"], result["manager"]), ("existing", "preserved-different-order"))
        self.assertEqual(self.mirror.read_bytes(), old_mirror)
        game.norbyte_payload.assert_not_called()

    def test_unknown_launcher_and_unknown_exporter_are_left_in_place(self):
        self.loader.write_bytes(b"unrecognized DWrite")
        with self.assertRaisesRegex(game.InstallError, "unrecognized launcher"):
            self.install()
        self.assertEqual(self.loader.read_bytes(), b"unrecognized DWrite")
        self.loader.unlink()
        self.pak.parent.mkdir()
        self.pak.write_bytes(b"different exporter build")
        with self.assertRaisesRegex(game.InstallError, "different exporter package"):
            self.install()
        self.assertEqual(self.pak.read_bytes(), b"different exporter build")
        self.assertEqual(self.settings.read_bytes(), ORDER)
        self.assertFalse(self.backups.exists())

    def test_open_manager_blocks_writes(self):
        game.assert_closed.side_effect = game.InstallError("Close BG3 Mod Manager")
        self.assertEqual(self.install(check=True)["status"], "needs-install")
        with self.assertRaisesRegex(game.InstallError, "Close BG3 Mod Manager"):
            self.install()
        self.assertFalse(self.loader.exists())
        self.assertFalse(self.backups.exists())

    def test_locked_active_file_restores_existing_mirror_and_removes_new_files(self):
        original_commit = game.commit

        def locked(change, temporary):
            if change.path == self.settings:
                raise PermissionError("fixture has an active lock")
            original_commit(change, temporary)

        with patch.object(game, "commit", side_effect=locked):
            with self.assertRaisesRegex(game.InstallError, "restored the previous game files"):
                self.install()
        self.assertFalse(self.loader.exists())
        self.assertFalse(self.pak.exists())
        self.assertEqual(self.settings.read_bytes(), ORDER)
        self.assertEqual(json.loads(self.mirror.read_bytes()), MIRROR)
        self.assertFalse(list(self.profile.rglob(".camp-atlas-*.tmp")))

    def test_protected_bin_cancellation_restores_every_unprivileged_write(self):
        original_stage = game.stage

        def stage(path, data):
            if path == self.loader:
                raise PermissionError("fixture denies bin writes")
            return original_stage(path, data)

        def cancel(source, change):
            self.assertEqual(source.read_bytes(), change.after)
            self.assertTrue(self.pak.exists())
            self.assertFalse(self.loader.exists())
            raise game.InstallError("Windows permission was cancelled")

        with patch.object(game, "stage", side_effect=stage), patch.object(game, "copy_with_windows_permission",
                                                                          side_effect=cancel) as broker:
            with self.assertRaisesRegex(game.InstallError, "Windows permission was cancelled"):
                self.install()
            broker.assert_called_once()
        self.assertFalse(self.loader.exists())
        self.assertFalse(self.pak.exists())
        self.assertEqual(self.settings.read_bytes(), ORDER)
        self.assertEqual(json.loads(self.mirror.read_bytes()), MIRROR)

    def test_renamed_supported_package_upgrades_at_its_existing_path(self):
        self.install()
        preserved = {path: path.read_bytes() for path in (self.settings, self.mirror, self.loader)}
        before = b"fixture representing a supported prior exporter"
        installed = self.pak.with_name("Managed importer name.pak")
        self.pak.rename(installed)
        installed.write_bytes(before)
        with patch.dict(game.SUPPORTED_EXPORTERS, {len(before): game.sha256(before).hexdigest()}):
            result = self.install()
        self.assertFalse(self.pak.exists())
        self.assertEqual(installed.read_bytes(), game.EXPORTER_PACKAGE.read_bytes())
        self.assertEqual((Path(result["backup"]) / installed.name).read_bytes(), before)
        self.assertEqual({path: path.read_bytes() for path in preserved}, preserved)

    def test_unknown_renamed_package_is_identified_by_its_pak_member(self):
        self.pak.parent.mkdir()
        installed = self.pak.with_name("Managed importer name.pak")
        installed.write_bytes(b"unrecognized release with exporter metadata path")
        fake_tools = self.backups.parent / "tools"
        fake_tools.mkdir()
        (fake_tools / "LSLib.dll").touch()
        (fake_tools / "Divine.exe").touch()
        listing = subprocess.CompletedProcess([], 0, "Mods/BG3CompanionExporter/meta.lsx\t100\t0\n", "")
        with patch.object(game.subprocess, "run", return_value=listing):
            with self.assertRaisesRegex(game.InstallError, "different exporter package"):
                self.install(lslib=fake_tools)
        self.assertFalse(self.pak.exists())
        self.assertEqual(self.settings.read_bytes(), ORDER)

    def test_ambiguous_order_is_rejected_before_loader_install(self):
        repeated = ORDER.replace(b"</children></node>", b'<node id="ModuleShortDesc"><attribute id="UUID" '
                                 b'type="guid" value="' + OTHER_UUID.encode() + b'"/></node></children></node>', 1)
        self.settings.write_bytes(repeated)
        with self.assertRaisesRegex(game.InstallError, "duplicate module IDs"):
            self.install()
        self.assertFalse(self.loader.exists())
        self.assertEqual(self.settings.read_bytes(), repeated)


if __name__ == "__main__":
    unittest.main()
