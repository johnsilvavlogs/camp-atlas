from hashlib import sha256, sha512
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import extract_dotnet_runtime as runtime


class DotNetBundleTests(unittest.TestCase):
    def test_local_runtime_must_match_every_publisher_file_and_remains_independent(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "installed"
            source.mkdir()
            (source / "dotnet.exe").write_bytes(b"host")
            framework = source / "shared"
            framework.mkdir()
            library = framework / "core.dll"
            library.write_bytes(b"core")
            pins = {"installedBytes": 8, "packages": {"runtime": {"files": {
                "a": ["dotnet.exe", sha256(b"host").hexdigest()],
                "b": ["shared/core.dll", sha256(b"core").hexdigest()],
            }}}}
            copy = root / "private"
            self.assertTrue(runtime.copy_installed(source, copy, pins))
            library.write_bytes(b"else")
            self.assertFalse(runtime.copy_installed(source, root / "rejected", pins))
            self.assertEqual((copy / "shared/core.dll").read_bytes(), b"core")
            library.unlink()
            self.assertFalse(runtime.copy_installed(source, root / "missing", pins))
            self.assertFalse((root / "missing").exists())

    def test_every_publisher_file_has_a_unique_private_target(self):
        pins = json.loads(runtime.PINS.read_text(encoding="utf-8"))
        members = [file for package in pins["packages"].values() for file in package["files"].values()]
        paths = {path.lower() for path, _ in members}
        self.assertEqual(len(members), len(paths))
        self.assertEqual(len(paths), 193)
        self.assertIn("dotnet.exe", paths)
        self.assertIn("license.txt", paths)
        self.assertIn("thirdpartynotices.txt", paths)
        self.assertTrue(all(len(bytes.fromhex(digest)) == 32 for _, digest in members))

    def test_legacy_cabinet_path_limits_are_checked_before_download(self):
        with self.assertRaisesRegex(runtime.UnsupportedExtractor, "too long"):
            runtime.windows_extractors(Path("stage") / ("é" * 201))

    def test_python_without_ctypes_can_use_the_official_zip(self):
        with patch.object(runtime, "ctypes", None), self.assertRaisesRegex(runtime.UnsupportedExtractor, "Python"):
            runtime.windows_extractors(Path("stage"))

    @unittest.skipUnless(os.name == "nt" and os.getenv("CAMP_ATLAS_DOTNET_TEST_ARTIFACTS"),
                         "Set CAMP_ATLAS_DOTNET_TEST_ARTIFACTS to a scratch folder with the official EXE and ZIP.")
    def test_microsoft_bundle_restores_the_official_zip_and_rejects_a_changed_cabinet(self):
        from uuid import uuid4

        artifacts = Path(os.environ["CAMP_ATLAS_DOTNET_TEST_ARTIFACTS"]).resolve()
        with ZipFile(artifacts / "dotnet-runtime-10.0.15-win-x64.zip") as archive:
            official = {name: sha256(archive.read(name)).hexdigest()
                        for name in archive.namelist() if not name.endswith("/")}
        pins = json.loads(runtime.PINS.read_text(encoding="utf-8"))
        bundle = artifacts / "dotnet-runtime-10.0.15-win-x64.exe"
        runtime.verify_file(bundle, pins["bundle"]["sha512"], sha512)

        leaf = f"Provisão com espaços {uuid4().hex[:8]}"
        units = len(str(artifacts / leaf).encode("utf-16-le")) // 2
        long_leaf = leaf.ljust(len(leaf) + 200 - units, "x")
        for extension in ("exe", "cab"):
            with self.subTest(transport=extension):
                stage = artifacts / (long_leaf[:-3] + extension)
                stage.mkdir()
                if extension == "exe":
                    copyfile(bundle, stage / "bundle.exe")
                else:
                    with bundle.open("rb") as stream:
                        stream.seek(pins["bundle"]["cabinetOffset"])
                        body = stream.read(pins["bundle"]["cabinetBytes"])
                    (stage / "bundle.cab").write_bytes(body)
                runtime.extract(stage, *runtime.windows_extractors(stage))
                output = runtime.native_path(stage / "r")
                actual = {path.relative_to(output).as_posix(): sha256(path.read_bytes()).hexdigest()
                          for path in output.rglob("*") if path.is_file()}
                self.assertEqual(actual, official)

        damaged_stage = artifacts / f"Damaged bundle {uuid4().hex[:8]}"
        damaged_stage.mkdir()
        damaged = damaged_stage / "bundle.exe"
        copyfile(bundle, damaged)
        with damaged.open("r+b") as stream:
            stream.seek(pins["bundle"]["cabinetOffset"])
            stream.write(b"!!!")
        with self.assertRaisesRegex(ValueError, "SHA512 mismatch"):
            runtime.extract(damaged_stage, *runtime.windows_extractors(damaged_stage))
        self.assertFalse((damaged_stage / "r").exists())


if __name__ == "__main__":
    unittest.main()
