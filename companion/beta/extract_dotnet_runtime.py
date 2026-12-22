"""Restore the files in Microsoft's pinned Windows x64 .NET runtime bundle.

The EXE and its MSI packages are data inputs. Windows Installer opens each database
read-only so Windows' cabinet expander can restore its files without installing it.
"""

import argparse
from hashlib import sha256, sha512
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys

try:
    import ctypes
    from ctypes import wintypes
except ImportError:
    ctypes = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from path_support import native_path


PINS = Path(__file__).with_name("dotnet-10.0.15-files.json")
BLOCK_SIZE = 1024 * 1024
UNSUPPORTED = 4
LOCAL_MISMATCH = 5


class UnsupportedExtractor(Exception):
    """The host cannot use Microsoft's bundled cabinet transport."""


def copy_installed(source, target, pins):
    """Copy a complete, byte-identical runtime without depending on the donor after setup."""
    try:
        source = source.resolve(strict=True)
    except OSError:
        return False
    if os.name == "nt" and source.drive.startswith("\\\\"):
        return False
    source, target = native_path(source), native_path(target)
    files = {}
    for package in pins["packages"].values():
        for relative, digest in package["files"].values():
            path = PureWindowsPath(relative)
            if path.drive or path.root or ".." in path.parts or path in files:
                raise ValueError(f"Invalid pinned runtime path: {relative}")
            files[path] = digest
    try:
        lengths = {path: source.joinpath(*path.parts).stat().st_size for path in files}
    except OSError:
        return False
    if sum(lengths.values()) != pins["installedBytes"]:
        return False

    target.mkdir()
    for path, digest in files.items():
        try:
            stream = source.joinpath(*path.parts).open("rb")
        except OSError:
            return False
        with stream:
            destination = target.joinpath(*path.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            checksum = sha256()
            remaining = lengths[path]
            with destination.open("xb") as output:
                while True:
                    try:
                        block = stream.read(min(BLOCK_SIZE, remaining + 1))
                    except OSError:
                        return False
                    if not block:
                        break
                    remaining -= len(block)
                    if remaining < 0:
                        return False
                    checksum.update(block)
                    output.write(block)
            if remaining or checksum.hexdigest() != digest:
                return False
    return True


def windows_extractors(stage):
    # expand.exe and Windows Installer still use MAX_PATH for some input names.
    # Leave room for the staging folder and Windows Installer's cabinet member names.
    if len(str(stage).encode("utf-16-le")) // 2 > 200:
        raise UnsupportedExtractor("The tool stage is too long for Windows cabinet extraction.")
    if ctypes is None:
        raise UnsupportedExtractor("This Python runtime cannot access the Windows Installer APIs.")
    system = Path(os.environ["SystemRoot"]) / "System32"
    expand = system / "expand.exe"
    if not expand.is_file():
        raise UnsupportedExtractor("Windows cabinet extraction is unavailable.")
    try:
        msi = ctypes.WinDLL(str(system / "msi.dll"))
        uint = wintypes.UINT
        uint_ptr = ctypes.POINTER(uint)
        msi.MsiOpenDatabaseW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, uint_ptr]
        msi.MsiDatabaseOpenViewW.argtypes = [uint, wintypes.LPCWSTR, uint_ptr]
        msi.MsiViewExecute.argtypes = [uint, uint]
        msi.MsiViewFetch.argtypes = [uint, uint_ptr]
        msi.MsiRecordReadStream.argtypes = [uint, uint, ctypes.c_void_p, uint_ptr]
        msi.MsiCloseHandle.argtypes = [uint]
    except (AttributeError, OSError) as exc:
        raise UnsupportedExtractor("Read-only Windows Installer APIs are unavailable.") from exc
    return msi, expand


def verify_file(path, expected, algorithm):
    digest = algorithm()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(BLOCK_SIZE), b""):
            digest.update(block)
    if digest.hexdigest().lower() != expected.lower():
        raise ValueError(f"{algorithm().name.upper()} mismatch in {path.name}.")


def check_status(status):
    if status:
        raise ValueError(f"Could not read the Microsoft MSI database (Windows Installer error {status}).")


def read_msi_cabinet(msi, package, destination, length):
    database = wintypes.UINT()
    view = wintypes.UINT()
    record = wintypes.UINT()
    opened = msi.MsiOpenDatabaseW(str(package), None, ctypes.byref(database))
    if opened in (5, 1619):
        raise UnsupportedExtractor(f"Windows Installer could not open the local MSI (error {opened}).")
    check_status(opened)
    try:
        # The signed bundle's three pinned MSI databases each contain this cabinet stream.
        query = "SELECT Data FROM _Streams WHERE Name='cab1.cab'"
        check_status(msi.MsiDatabaseOpenViewW(database, query, ctypes.byref(view)))
        check_status(msi.MsiViewExecute(view, 0))
        check_status(msi.MsiViewFetch(view, ctypes.byref(record)))
        buffer = ctypes.create_string_buffer(BLOCK_SIZE)
        count = 0
        with destination.open("xb") as output:
            while True:
                size = wintypes.UINT(BLOCK_SIZE)
                check_status(msi.MsiRecordReadStream(record, 1, buffer, ctypes.byref(size)))
                if size.value == 0:
                    break
                count += size.value
                if count > length:
                    raise ValueError("The Microsoft MSI cabinet exceeds its pinned size.")
                output.write(buffer.raw[:size.value])
        if count != length:
            raise ValueError("The Microsoft MSI cabinet has an unexpected size.")
    finally:
        for handle in (record, view, database):
            if handle.value:
                msi.MsiCloseHandle(handle)


def expand_cabinet(expand, archive, output):
    output.mkdir()
    try:
        result = subprocess.run(
            [str(expand), "-r", archive.name, "-F:*", output.name],
            cwd=archive.parent, stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError as exc:
        if getattr(exc, "winerror", None) in (2, 3, 5, 50, 126, 193, 206, 740, 1260):
            raise UnsupportedExtractor("Windows could not start its cabinet expander.") from exc
        raise
    if result.returncode != 0:
        raise ValueError(f"The Microsoft cabinet could not be expanded (exit {result.returncode}).")


def restore_package(expand, msi, package, payload, target, work):
    verify_file(package, payload["sha512"], sha512)
    installer = package.with_suffix(".msi")
    package.rename(installer)
    cabinet = work / "msi.cab"
    members = work / "members"
    read_msi_cabinet(msi, installer, cabinet, payload["cabinetBytes"])
    installer.unlink()
    expand_cabinet(expand, cabinet, members)
    cabinet.unlink()
    expected = payload["files"]
    actual = {member.name.lower(): member for member in members.iterdir() if member.is_file()}
    if actual.keys() != expected.keys():
        raise ValueError("Unexpected runtime file list in a Microsoft MSI cabinet.")
    for name, (relative, digest) in expected.items():
        member = actual[name]
        verify_file(member, digest, sha256)
        path = PureWindowsPath(relative)
        if path.drive or path.root or ".." in path.parts or target.joinpath(path).exists():
            raise ValueError(f"Unexpected runtime path '{relative}'.")
        output = target / path
        output.parent.mkdir(parents=True, exist_ok=True)
        member.rename(output)
    members.rmdir()


def extract(stage, msi, expand):
    pins = json.loads(PINS.read_text(encoding="utf-8"))
    target = native_path(stage / "r")
    if target.exists():
        raise ValueError("The private .NET extraction stage is already occupied.")
    # The caller owns and cleans the unique stage. Inherit its Windows ACL for expand.exe.
    work = stage / "c"
    work.mkdir()
    cabinet = work / "bundle.cab"
    payloads = work / "packages"
    received = stage / "bundle.cab"
    if received.is_file():
        received.rename(cabinet)
    else:
        extract_bundle_cabinet(stage / "bundle.exe", cabinet, pins["bundle"])
    if cabinet.stat().st_size != pins["bundle"]["cabinetBytes"]:
        raise ValueError("The Microsoft cabinet has an unexpected size.")
    verify_file(cabinet, pins["bundle"]["cabinetSha512"], sha512)
    expand_cabinet(expand, cabinet, payloads)
    cabinet.unlink()
    target.mkdir()
    for name, package in pins["packages"].items():
        restore_package(expand, msi, payloads / name, package, target, work)
    payloads.rmdir()
    work.rmdir()


def extract_bundle_cabinet(bundle, cabinet, pins):
    if bundle.stat().st_size != pins["bytes"]:
        raise ValueError("The Microsoft runtime bundle has an unexpected size.")
    with bundle.open("rb") as source, cabinet.open("xb") as output:
        source.seek(pins["cabinetOffset"])
        remain = pins["cabinetBytes"]
        while remain:
            block = source.read(min(remain, BLOCK_SIZE))
            if not block:
                raise ValueError("The Microsoft runtime bundle is truncated.")
            output.write(block)
            remain -= len(block)
    bundle.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--extract", action="store_true")
    action.add_argument("--from-installed", type=Path, help="copy only files matching the pinned publisher hashes")
    parser.add_argument("stage", type=Path)
    args = parser.parse_args()
    try:
        if os.name != "nt":
            raise UnsupportedExtractor("The Microsoft cabinet transport requires Windows.")
        stage = args.stage.resolve(strict=True)
        if args.from_installed is not None:
            pins = json.loads(PINS.read_text(encoding="utf-8"))
            return 0 if copy_installed(args.from_installed, stage / "r", pins) else LOCAL_MISMATCH
        msi, expand = windows_extractors(stage)
        if args.extract:
            extract(stage, msi, expand)
    except UnsupportedExtractor as exc:
        print(exc, file=sys.stderr)
        return UNSUPPORTED
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
