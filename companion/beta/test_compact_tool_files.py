"""Exercise Windows tool compression against disposable filesystem fixtures."""

import ctypes as ct
from ctypes import wintypes as win
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import gettempdir
import unittest
from uuid import uuid4


@unittest.skipUnless(os.name == "nt", "Windows WOF")
class CompactToolFilesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(gettempdir()).resolve() / f"camp-atlas-compression-{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, "\\\\?\\" + str(self.root))
        self.script = self.root / "test-compact-tools.ps1"
        self.script.write_text(
            """param($Helper, $Stage, $Layout)
$ErrorActionPreference = 'Stop'
. $Helper
Optimize-CampAtlasTools $Stage -Layout $Layout -Verbose
""",
            encoding="ascii",
        )
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.kernel.GetVolumeInformationW.argtypes = [
            win.LPCWSTR, win.LPWSTR, win.DWORD, win.LPVOID, win.LPVOID,
            win.LPVOID, win.LPWSTR, win.DWORD,
        ]
        filesystem = ct.create_unicode_buffer(32)
        if not self.kernel.GetVolumeInformationW(
            self.root.anchor, None, 0, None, None, None, filesystem, len(filesystem)
        ) or filesystem.value != "NTFS":
            self.skipTest("requires an NTFS test directory")
        self.kernel.GetCompressedFileSizeW.argtypes = [win.LPCWSTR, ct.POINTER(win.DWORD)]
        self.kernel.GetCompressedFileSizeW.restype = win.DWORD
        self.kernel.CreateFileW.argtypes = [
            win.LPCWSTR, win.DWORD, win.DWORD, win.LPVOID, win.DWORD, win.DWORD, win.HANDLE,
        ]
        self.kernel.CreateFileW.restype = win.HANDLE
        self.kernel.CloseHandle.argtypes = [win.HANDLE]
        self.payload = b"Camp Atlas test fixture\0" * 32768

    def optimize(self, stage, layout):
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        helper = Path(__file__).resolve().with_name("Compact-ToolFiles.ps1")
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-File", self.script,
             "-Helper", helper, "-Stage", str(stage), "-Layout", layout],
            capture_output=True, text=True, errors="replace", check=True, timeout=30,
        )
        self.assertNotIn("Windows file compression unavailable", result.stdout)

    def create(self, path, content=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.payload if content is None else content)
        return path

    def backed_by_wof(self, path):
        high = win.DWORD()
        size = self.kernel.GetCompressedFileSizeW(str(path) + ":WofCompressedData:$DATA", ct.byref(high))
        return size != 0xFFFFFFFF

    def test_optimizes_only_large_binaries_in_expected_python_directories(self):
        stage = self.root / "r"
        candidates = [
            self.create(stage / "python313.dll"),
            self.create(stage / "packages/PIL/_imaging.pyd"),
        ]
        untouched = [
            self.create(stage / "small.exe", b"MZ" * 4096),
            self.create(stage / "python313.zip"),
            self.create(stage / "data.pak"),
            self.create(stage / "packages/other_package/unused.dll"),
            self.create(stage / "saved/map.dll"),
        ]
        before = {path: hashlib.sha256(path.read_bytes()).digest() for path in candidates + untouched}
        self.optimize(stage, "python")
        for path in candidates:
            self.assertTrue(self.backed_by_wof(path), path.name)
        for path in untouched:
            self.assertFalse(self.backed_by_wof(path), path.name)
        for path, digest in before.items():
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).digest(), path.name)

    def test_does_not_follow_junction_or_compress_hardlinked_file(self):
        stage = self.root / "r"
        outside = self.root / "unmanaged"
        external = self.create(outside / "outside.dll")
        eligible = self.create(stage / "Packed/managed.dll")
        hardlink = stage / "Packed/hardlink.dll"
        os.link(external, hardlink)
        junction = stage / "Packed/Tools"
        subprocess.run(
            [os.environ["ComSpec"], "/d", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True, check=True, timeout=10,
        )
        self.optimize(stage, "LSLib")
        self.assertTrue(self.backed_by_wof(eligible))
        self.assertFalse(self.backed_by_wof(external))
        self.assertFalse(self.backed_by_wof(hardlink))
        self.optimize(junction, "LSLib")
        self.assertFalse(self.backed_by_wof(external))
        self.assertEqual(self.payload, external.read_bytes())

    def test_a_write_denied_leaf_does_not_stop_other_tools(self):
        stage = self.root / "r"
        locked = self.create(stage / "locked.dll")
        eligible = self.create(stage / "eligible.dll")
        # Hold a read handle without concurrent write sharing.
        handle = self.kernel.CreateFileW(str(locked), 0x80000000, 1, None, 3, 0, None)
        self.assertNotEqual(handle, ct.c_void_p(-1).value)
        try:
            self.optimize(stage, "Python")
            self.assertFalse(self.backed_by_wof(locked))
            self.assertTrue(self.backed_by_wof(eligible))
        finally:
            self.kernel.CloseHandle(handle)
        self.assertEqual(self.payload, locked.read_bytes())

    def test_dotnet_supports_long_unicode_literal_paths(self):
        stage = Path("\\\\?\\" + str(self.root / ("a" * 108) / ("b" * 108) / "extração 日本"))
        managed = self.create(stage / "shared/Microsoft.NETCore.App/10.0.15/System.Private.CoreLib.dll")
        unmanaged = self.create(stage / "shared/Microsoft.NETCore.App/userdata/unmanaged.dll")
        self.assertGreater(len(str(managed)), 260)
        self.optimize(stage, "DotNet")
        self.assertTrue(self.backed_by_wof(managed))
        self.assertFalse(self.backed_by_wof(unmanaged))
        self.assertEqual(self.payload, managed.read_bytes())


if __name__ == "__main__":
    unittest.main()
