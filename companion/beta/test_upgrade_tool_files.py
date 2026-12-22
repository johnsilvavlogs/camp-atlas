"""Verify the managed runtime upgrade against isolated Windows filesystem cases."""

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as win
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import gettempdir
import unittest
from uuid import uuid4


class BasicInfo(ct.Structure):
    _fields_ = [
        ("created", ct.c_longlong), ("accessed", ct.c_longlong),
        ("written", ct.c_longlong), ("changed", ct.c_longlong), ("attributes", win.DWORD),
    ]


class FileIdInfo(ct.Structure):
    _fields_ = [("volume", ct.c_ulonglong), ("file_id", ct.c_ubyte * 16)]


@unittest.skipUnless(os.name == "nt", "Windows WOF")
class UpgradeToolFilesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(gettempdir()).resolve() / f"camp-atlas-upgrade-{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, "\\\\?\\" + str(self.root))
        self.runtime = self.root / "tools/python-3.13.17-embed"
        self.runtime.mkdir(parents=True)
        self.marker = self.runtime / "storage-wof-v1.done"
        self.payload = b"Camp Atlas controlled upgrade fixture\0" * 8192
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.helper = self.root / "Compact-ToolFiles.ps1"
        shutil.copyfile(Path(__file__).with_name(self.helper.name), self.helper)
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateFileW.argtypes = [
            win.LPCWSTR, win.DWORD, win.DWORD, win.LPVOID, win.DWORD, win.DWORD, win.HANDLE,
        ]
        self.kernel.CreateFileW.restype = win.HANDLE
        self.kernel.GetFileInformationByHandleEx.argtypes = [win.HANDLE, ct.c_int, win.LPVOID, win.DWORD]
        self.kernel.CloseHandle.argtypes = [win.HANDLE]
        self.script = self.root / "run.ps1"
        self.script.write_text(
            """param($Tools, $Runtime)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Compact-ToolFiles.ps1')
Optimize-CampAtlasInstalledTools -ToolsRoot $Tools -Python (Join-Path $Runtime 'python.exe') -Verbose
""",
            encoding="ascii",
        )

    def optimize(self, paths):
        (self.root / "python-3.13.17-compressible-files.json").write_text(
            json.dumps(dict.fromkeys(paths, self.digest)), encoding="ascii"
        )
        return self.powershell(self.script, self.runtime.parent, self.runtime)

    def powershell(self, script, *arguments):
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        return subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-File", script, *arguments],
            capture_output=True, text=True, errors="replace", check=True, timeout=30,
        ).stdout

    @contextmanager
    def open_handle(self, path, access, sharing):
        handle = self.kernel.CreateFileW(str(path), access, sharing, None, 3, 0x00200000, None)
        if handle == ct.c_void_p(-1).value:
            raise ct.WinError(ct.get_last_error())
        try:
            yield handle
        finally:
            self.kernel.CloseHandle(handle)

    def read_state(self, path):
        basic = BasicInfo()
        identity = FileIdInfo()
        with self.open_handle(path, 0x80, 7) as handle:
            for info_class, target in ((0, basic), (18, identity)):
                if not self.kernel.GetFileInformationByHandleEx(
                    handle, info_class, ct.byref(target), ct.sizeof(target)
                ):
                    raise ct.WinError(ct.get_last_error())
        return basic.changed, basic.written, identity.volume, bytes(identity.file_id), hashlib.sha256(path.read_bytes()).digest()

    def make_file(self, path, contents=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.payload if contents is None else contents)
        return path

    def compressed(self, path):
        return (path.parent / (path.name + ":WofCompressedData")).exists()

    def test_upgrade_changes_only_verified_files_and_skips_completed_roots(self):
        selected = self.make_file(self.runtime / "python313.dll")
        timestamps = selected.stat()
        changed_content = self.make_file(self.runtime / "libcrypto-3.dll", self.payload[::-1])
        unknown = self.make_file(self.runtime / "unlisted.dll")
        external = self.make_file(self.root / "external/linked.dll")
        os.link(external, self.runtime / "libssl-3.dll")
        junction_target = self.make_file(self.root / "external/_imaging.pyd")
        (self.runtime / "packages").mkdir()
        subprocess.run(
            [os.environ["ComSpec"], "/d", "/c", "mklink", "/J",
             self.runtime / "packages/PIL", junction_target.parent],
            capture_output=True, check=True, timeout=10,
        )
        paths = ("python313.dll", "libcrypto-3.dll", "libssl-3.dll", "packages/PIL/_imaging.pyd")
        first = self.optimize(paths)
        self.assertIn("completed for 1 installed Python files", first)
        self.assertEqual(self.payload, selected.read_bytes())
        self.assertEqual(timestamps.st_ctime_ns, selected.stat().st_ctime_ns)
        self.assertEqual(timestamps.st_mtime_ns, selected.stat().st_mtime_ns)
        self.assertTrue(self.compressed(selected))
        self.assertFalse(any(self.compressed(p) for p in (changed_content, unknown, external, junction_target)))
        self.assertTrue(self.marker.is_file())

        changed_content.write_bytes(self.payload)
        second = self.optimize(paths)
        self.assertEqual("", second)
        self.assertFalse(self.compressed(changed_content))

    def test_staged_receipt_and_missing_receipt_preserve_ntfs_file_identity(self):
        stage = self.root / "stage"
        self.make_file(stage / "Packed/Tools/Divine.dll")
        script = self.root / "lslib.ps1"
        script.write_text(
            """param($Stage, $Tools, $Library)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Compact-ToolFiles.ps1')
if ($Stage -ne 'existing') { Optimize-CampAtlasTools $Stage -Layout LSLib -Verbose }
else { Optimize-CampAtlasInstalledTools -ToolsRoot $Tools -Library $Library -Verbose }
""",
            encoding="ascii",
        )
        (self.root / "lslib-1.20.4-sha256.json").write_text(
            json.dumps(dict.fromkeys(("Divine.dll", "LSLib.dll"), self.digest)), encoding="ascii"
        )
        runtime = self.runtime.parent / "lslib-1.20.4"
        library = runtime / "Packed/Tools"
        arguments = (self.runtime.parent, library)
        self.assertIn("completed for 1 LSLib tool files", self.powershell(script, stage, *arguments))
        self.assertTrue((stage / self.marker.name).is_file())
        stage.rename(runtime)
        receipt = runtime / self.marker.name
        divine = library / "Divine.dll"
        self.assertTrue(self.compressed(divine))
        original = self.read_state(divine)

        self.assertEqual("", self.powershell(script, "existing", *arguments))
        self.assertEqual(original, self.read_state(divine))
        receipt.rename(self.root / "retained-stage-receipt")
        locked = self.make_file(library / "LSLib.dll")
        locked_state = self.read_state(locked)
        with self.open_handle(locked, 0x80000000, 1):
            gated = self.powershell(script, "existing", *arguments)
            self.assertIn("completed for 0 installed LSLib files", gated)
            self.assertEqual(original, self.read_state(divine))
            self.assertEqual(locked_state, self.read_state(locked))
            self.assertFalse(receipt.exists())
        upgraded = self.powershell(script, "existing", *arguments)
        self.assertIn("completed for 1 installed LSLib files", upgraded)
        self.assertTrue(receipt.exists())
        self.assertEqual(original, self.read_state(divine))
        self.assertEqual(locked_state[1:], self.read_state(locked)[1:])
        self.assertTrue(self.compressed(locked))


if __name__ == "__main__":
    unittest.main()
