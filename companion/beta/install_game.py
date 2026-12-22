"""Install the Camp Atlas exporter into an existing Windows BG3 profile."""

import argparse
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from uuid import UUID, uuid4
from urllib.request import urlopen
from xml.etree import ElementTree as ET
from zipfile import ZipFile


APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from exporter_identity import BUNDLED_RELEASES, EXPORTER_SHA256
from path_support import display_path, native_path

EXPORTER = "BG3CompanionExporter"
PAK = EXPORTER + ".pak"
EXPORTER_PACKAGE = APP / "game" / PAK
EXPORTER_UUID = "8740760b-3d14-41cb-ac9d-e39827312168"
EXPORTER_NAME = "BG3 Companion Exporter"
EXPORTER_VERSION = "36028797018963968"
CAMPAIGN_UUID = "cb555efe-2d9e-131f-8195-a89329d218ea"  # Patch 8 GustavX
BUILTIN_FOLDERS = {"gustav", "gustavdev", "gustavx", "shared", "shareddev", "honour"}
EXPORTER_HASH = EXPORTER_SHA256
# Update-Exporter.ps1 supports these exact predecessors. The sizes avoid hashing unrelated PAKs.
SUPPORTED_EXPORTERS = {
    **BUNDLED_RELEASES,
    27264: "0a71d276dd45c205924d3c8f7f51f45cfd1e9bfa731540de3d9538b0c59bf0ce",
    27072: "b2d4afe0b9f5d36287df4e432a9c657001fbff56a8eff811c0685f62381f76f5",
    26944: "f96095483ae4767b1096dce815bc1c412153488c90a2fb26788571c32c16de6c",
}
NORBYTE_RELEASE = "https://github.com/Norbyte/bg3se/releases/tag/v33"
NORBYTE_ARCHIVE = "https://github.com/Norbyte/bg3se/releases/download/v33/BG3SE-Updater-20261012.zip"
NORBYTE_ARCHIVE_HASH = "edc6cf20d5ee4e2529390251fa5783cfd0f1f378650ecced3d5d7f39e6b47c8f"
NORBYTE_DLL_HASH = "69352751162bf7e2adcd6f8ba2eed38ab4a150a605926d2cc44eb650e188ec31"
KNOWN_LAUNCHERS = {
    NORBYTE_DLL_HASH,
    "8f3c0782461cc280cab4adfc270979549211f6cac91ad851baa2b2716118ecb0",  # official v32
    "25151fb060cdad69fc322bb338edbf822d77291ef75661958a72df186d1a2fcb",  # official v31
    "eea17a5427124d0407c54a2e734ebaa5142a37494ae7ec3db760f3e6334f870a",  # updater-20240430
    "fcbdaeec2a44a7ac624fbbcb12c4e30350fa28b483f90cff1fc4a728f484fcaf",  # updater-20240328
}
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
GAME_PROCESSES = {"bg3.exe", "bg3_dx11.exe", "bg3modmanager.exe"}


class InstallError(ValueError):
    """The game integration cannot be installed safely in its current state."""


def checked_path(path):
    """Reject links and junctions at mutable paths, including their parent directories."""
    for part in reversed((path, *path.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise InstallError(f"Use a regular file or folder for {display_path(part)}.")
    return path


def read_optional(path):
    try:
        return checked_path(path).read_bytes()
    except FileNotFoundError:
        return None


def expect_bytes(path, expected):
    if read_optional(path) != expected:
        raise InstallError(f"{display_path(path)} changed during setup. Close BG3 and BG3 Mod Manager and retry.")


def assert_closed():
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
            ("exe", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    for enumerate_process in (kernel.Process32FirstW, kernel.Process32NextW):
        enumerate_process.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
        enumerate_process.restype = wintypes.BOOL
    processes = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not processes or processes == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ProcessEntry(size=ctypes.sizeof(ProcessEntry))
        if not kernel.Process32FirstW(processes, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        while True:
            if entry.exe.casefold() in GAME_PROCESSES:
                raise InstallError("Close Baldur's Gate 3 and BG3 Mod Manager normally, then run setup again.")
            if not kernel.Process32NextW(processes, ctypes.byref(entry)):
                if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                    raise ctypes.WinError(ctypes.get_last_error())
                break
    finally:
        kernel.CloseHandle(processes)


@contextmanager
def installation_owner(target):
    if os.name != "nt":
        yield
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    # Use the same owner as the standalone exporter updater.
    identity = sha256(str(display_path(target)).upper().encode("utf-8")).hexdigest().upper()
    mutex = kernel.CreateMutexW(None, False, "Local\\CampAtlasExporter-" + identity)
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(mutex, 0) not in (0, 0x80):
            raise InstallError("An exporter update is already in progress. Wait for it to finish and retry.")
        try:
            yield
        finally:
            kernel.ReleaseMutex(mutex)
    finally:
        kernel.CloseHandle(mutex)


def module_uuid(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise InstallError("An entry in the BG3 load order has an invalid module ID.") from None


def indexed(entries, get_uuid):
    modules = {}
    for entry in entries:
        identity = module_uuid(get_uuid(entry))
        if identity in modules:
            raise InstallError("The BG3 load order has duplicate module IDs. Repair the active order before setup.")
        modules[identity] = entry
    return modules


def attributes(node):
    fields = {}
    for field in node.findall("attribute"):
        name = field.get("id")
        if name in fields:
            raise InstallError("The BG3 load order has a module with duplicate fields.")
        fields[name] = field
    return fields


def field_value(node, name):
    field = attributes(node).get(name)
    return None if field is None else field.get("value")


def patch_order(raw):
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    try:
        root = ET.fromstring(raw, parser=parser)
    except ET.ParseError as exc:
        raise InstallError("The Public BG3 load order could not be read. Repair modsettings.lsx before setup.") from exc
    sections = root.findall("./region[@id='ModuleSettings']/node[@id='root']/children")
    if root.tag != "save" or len(sections) != 1:
        raise InstallError("The Public BG3 load order has an unrecognized structure.")
    section = sections[0]
    containers = section.findall("node[@id='Mods']/children")
    if len(containers) != 1:
        raise InstallError("The Public BG3 load order has no recognized Mods list.")
    container = containers[0]
    entries = indexed(container.findall("node[@id='ModuleShortDesc']"), lambda entry: field_value(entry, "UUID"))
    if CAMPAIGN_UUID not in entries or field_value(entries[CAMPAIGN_UUID], "Folder") != "GustavX":
        raise InstallError("Open the current Patch 8 or newer BG3 to its main menu and normally quit. "
                           "Setup needs the game's Public load order with its GustavX campaign.")
    if any(identity != EXPORTER_UUID and (field_value(entry, "Folder") or "").casefold() == EXPORTER.casefold()
           for identity, entry in entries.items()):
        raise InstallError("An installed module uses the Camp Atlas exporter folder with a different ID.")
    exporter = entries.get(EXPORTER_UUID)
    changed = exporter is None
    if exporter is None:
        exporter = entries[EXPORTER_UUID] = ET.SubElement(container, "node", {"id": "ModuleShortDesc"})
    elif (field_value(exporter, "Folder") or "").casefold() != EXPORTER.casefold():
        raise InstallError("The active Camp Atlas exporter ID is associated with a different module folder.")
    # The native profile accepted by BG3 uses the blank MD5 from this local mod's meta.lsx.
    # The installer independently pins the package bytes by SHA-256.
    for name, lsx_type, value in (("Folder", "LSString", EXPORTER), ("MD5", "LSString", ""),
                                  ("Name", "LSString", EXPORTER_NAME), ("PublishHandle", "uint64", "0"),
                                  ("UUID", "guid", EXPORTER_UUID), ("Version64", "int64", EXPORTER_VERSION)):
        field = attributes(exporter).get(name)
        if field is None:
            field = ET.SubElement(exporter, "attribute", {"id": name, "type": lsx_type})
        if field.get("value") != value:
            field.set("value", value)
            changed = True

    # The current game writes descriptor order alone. Keep an explicit legacy order aligned when one exists.
    active = [identity for identity, entry in entries.items()
              if (field_value(entry, "Folder") or "").casefold() not in BUILTIN_FOLDERS]
    legacy = section.findall("node[@id='ModOrder']")
    if len(legacy) > 1:
        raise InstallError("The Public BG3 load order has multiple ModOrder lists.")
    if legacy:
        listed = legacy[0].find("children")
        explicit = indexed(legacy[0].findall("children/node[@id='Module']"), lambda entry: field_value(entry, "UUID"))
        if explicit:
            if any(identity not in entries for identity in explicit):
                raise InstallError("The explicit BG3 mod order contains IDs missing from the Mods list.")
            if [key for key in explicit if key != EXPORTER_UUID and key in active] != [
                    key for key in active if key != EXPORTER_UUID]:
                raise InstallError("The explicit BG3 order disagrees with the Mods list. Repair it before setup.")
        if EXPORTER_UUID not in explicit and (explicit or len(active) == 1):
            if listed is None:
                listed = ET.SubElement(legacy[0], "children")
            node = ET.Element("node", {"id": "Module"})
            ET.SubElement(node, "attribute", {"id": "UUID", "type": "guid", "value": EXPORTER_UUID})
            slot = next((key for key in active[active.index(EXPORTER_UUID) + 1:] if key in explicit), None)
            listed.insert(list(listed).index(explicit[slot]) if slot else len(listed), node)
            changed = True
    output = ET.tostring(root, encoding="UTF-8", xml_declaration=True) + b"\n" if changed else raw
    return output, active


def patch_manager(raw, active):
    if raw is None:
        return raw, "absent"
    try:
        mirror = json.loads(raw)
        order = mirror["Order"]
        if not isinstance(order, list):
            return raw, "preserved-unrecognized"
        entries = indexed(order, lambda entry: entry["UUID"])
    except (TypeError, KeyError, ValueError):
        return raw, "preserved-unrecognized"
    if [key for key in entries if key != EXPORTER_UUID] != [key for key in active if key != EXPORTER_UUID]:
        return raw, "preserved-different-order"
    exporter = entries.get(EXPORTER_UUID, {"UUID": EXPORTER_UUID, "Name": EXPORTER_NAME})
    intended = [exporter if key == EXPORTER_UUID else entries[key] for key in active]
    if intended == order:
        return raw, "aligned"
    mirror["Order"] = intended
    return (json.dumps(mirror, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), "updated"


def find_exporter(mods, lslib):
    candidates, other = [], []
    for pak in checked_path(mods).glob("*.pak"):
        if pak.name.casefold().startswith(EXPORTER.casefold()):
            candidates.append(pak)
        elif checked_path(pak).stat().st_size in SUPPORTED_EXPORTERS and (
                sha256(pak.read_bytes()).hexdigest() == SUPPORTED_EXPORTERS[pak.stat().st_size]):
            candidates.append(pak)
        else:
            other.append(pak)
    if other:
        if lslib is None:
            raise InstallError("Setup needs its prepared LSLib tools to check the installed BG3 packages.")
        divine = next((root / name for root in (lslib, lslib / "Packed", lslib.parent)
                       for name in ("Tools/Divine.exe", "Divine.exe")
                       if (root / "LSLib.dll").is_file() and (root / name).is_file()), None)
        if divine is None:
            raise InstallError("Setup could not find Divine in the prepared LSLib tools.")

        def contains_exporter(pak):
            member = f"mods/{EXPORTER.casefold()}/meta.lsx"
            try:
                result = subprocess.run([str(divine), "-g", "bg3", "-a", "list-package", "-s", str(pak),
                                         "-x", "Mods/*/meta.lsx"], timeout=30, capture_output=True,
                                        text=True, encoding="utf-8", errors="replace")
            except subprocess.TimeoutExpired as exc:
                raise InstallError(f"Reading the BG3 package {display_path(pak)} timed out. Check it and retry.") from exc
            if result.returncode:
                raise InstallError(f"Setup could not read the BG3 package {display_path(pak)}. Check that package and retry.")
            return any(line.split("\t", 1)[0].replace("\\", "/").casefold() == member
                       for line in result.stdout.splitlines())

        with ThreadPoolExecutor(max_workers=4) as pool:
            candidates.extend(pak for pak, matches in zip(other, pool.map(contains_exporter, other)) if matches)
    if len(candidates) > 1:
        raise InstallError("Multiple Camp Atlas exporter packages were found: "
                           + ", ".join(str(display_path(path)) for path in candidates))
    if not candidates:
        return mods / PAK, None
    installed = candidates[0]
    size = checked_path(installed).stat().st_size
    raw = installed.read_bytes() if size in SUPPORTED_EXPORTERS else b""
    if sha256(raw).hexdigest() != SUPPORTED_EXPORTERS.get(len(raw)):
        raise InstallError(f"A different exporter package is installed at {display_path(installed)}. "
                           "Keep a backup and review it.")
    return installed, raw


def norbyte_payload(archive, offline):
    if archive is None and offline:
        raise InstallError(f"Offline setup needs the Norbyte v33 ZIP from {NORBYTE_RELEASE}. "
                           "Run setup with that archive or install the official launcher and retry.")
    try:
        with (archive.open("rb") if archive is not None else urlopen(NORBYTE_ARCHIVE, timeout=45)) as stream:
            data = stream.read(MAX_ARCHIVE_BYTES + 1)
    except OSError as exc:
        raise InstallError(f"Setup could not open the Norbyte v33 ZIP. Get it from {NORBYTE_RELEASE} and retry.") from exc
    if sha256(data).hexdigest() != NORBYTE_ARCHIVE_HASH:
        raise InstallError(f"The Norbyte v33 ZIP failed verification. Get a new copy from {NORBYTE_RELEASE}.")
    with ZipFile(BytesIO(data)) as bundle:
        dll = bundle.read("DWrite.dll")
    if sha256(dll).hexdigest() != NORBYTE_DLL_HASH:
        raise InstallError("The official Script Extender launcher failed verification.")
    return dll


@dataclass(frozen=True)
class Change:
    path: Path
    before: bytes | None
    after: bytes


def stage(path, data):
    checked_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".camp-atlas-{uuid4().hex}.tmp")
    with temporary.open("xb") as out:
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            temporary.unlink(missing_ok=True)
            raise
    return temporary


def commit(change, temporary):
    expect_bytes(change.path, change.before)
    if change.before is not None:
        os.replace(temporary, change.path)
    elif os.name == "nt":
        os.rename(temporary, change.path)  # Windows rename without replacement.
    else:
        os.link(temporary, change.path)


# This fixed Windows PowerShell command has one job. It reads and verifies the
# publisher DLL, then moves that file into the selected BG3 bin without replacement.
# It receives literal paths encoded as data and runs without loading user profiles.
PROTECTED_COPY = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
function From-Base64($value) {
    [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($value))
}
function Assert-Regular($path) {
    for ($item = [IO.DirectoryInfo]::new($path); $item; $item = $item.Parent) {
        if ([IO.File]::GetAttributes($item.FullName) -band [IO.FileAttributes]::ReparsePoint) { exit 4 }
    }
}
try {
    $source = From-Base64 '@SOURCE@'
    $bin = From-Base64 '@BIN@'
    $target = [IO.Path]::Combine($bin, 'DWrite.dll')
    Assert-Regular $source
    Assert-Regular $bin
    $game = [IO.DirectoryInfo]::new($bin).Parent.FullName
    if ([IO.Path]::GetFileName($bin) -ne 'bin') { exit 4 }
    foreach ($name in 'Gustav.pak', 'GustavX.pak', 'VirtualTextures.pak') {
        $pak = [IO.Path]::Combine($game, 'Data', $name)
        if (![IO.File]::Exists($pak)) { exit 4 }
        Assert-Regular $pak
        $pakStream = [IO.File]::OpenRead($pak)
        try {
            $header = [byte[]]::new(4)
            if ($pakStream.Read($header, 0, 4) -ne 4 -or [Text.Encoding]::ASCII.GetString($header) -ne 'LSPK') {
                exit 4
            }
        } finally { $pakStream.Dispose() }
    }
    $signedGame = $false
    foreach ($name in 'bg3.exe', 'bg3_dx11.exe') {
        $exe = [IO.Path]::Combine($bin, $name)
        if (![IO.File]::Exists($exe)) { continue }
        Assert-Regular $exe
        $signature = Get-AuthenticodeSignature -LiteralPath $exe
        if ($signature.Status -eq 'Valid' -and $signature.SignerCertificate.GetNameInfo(
            [Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false) -eq 'Larian Studios Games Ltd.') {
            $signedGame = $true
            break
        }
    }
    if (!$signedGame) { exit 4 }
    $bytes = [IO.File]::ReadAllBytes($source)
    $hash = [Security.Cryptography.SHA256]::Create()
    if ([BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-', '') -ne '@HASH@') { exit 5 }
    if (Get-Process -Name bg3,bg3_dx11,BG3ModManager -ErrorAction SilentlyContinue) { exit 2 }
    if ([IO.File]::Exists($target) -or [IO.Directory]::Exists($target)) { exit 3 }
    $tmp = [IO.Path]::Combine($bin, '.camp-atlas-' + [guid]::NewGuid().ToString('N') + '.tmp')
    $stream = [IO.File]::Open($tmp, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    try {
        try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
        [IO.File]::Move($tmp, $target)
    } finally { [IO.File]::Delete($tmp) }
} catch { exit 6 }
"""


def protected_copy_command(source, loader):
    source64 = b64encode(str(source).encode("utf-8")).decode("ascii")
    bin64 = b64encode(str(loader.parent).encode("utf-8")).decode("ascii")
    command = PROTECTED_COPY.replace("@SOURCE@", source64).replace("@BIN@", bin64).replace("@HASH@", NORBYTE_DLL_HASH)
    return b64encode(command.encode("utf-16-le")).decode("ascii")


def copy_with_windows_permission(source, change):
    if os.name != "nt":
        raise InstallError(f"Permission is required to write {change.path.parent}.")
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetSystemDirectoryW.argtypes = (wintypes.LPWSTR, wintypes.UINT)
    kernel.GetSystemDirectoryW.restype = wintypes.UINT
    system_dir = ctypes.create_unicode_buffer(32768)
    length = kernel.GetSystemDirectoryW(system_dir, len(system_dir))
    if not 0 < length < len(system_dir):
        raise ctypes.WinError(ctypes.get_last_error())
    powershell = Path(system_dir.value) / "WindowsPowerShell/v1.0/powershell.exe"
    child = protected_copy_command(source, change.path)
    executable = str(powershell).replace("'", "''")
    # Start-Process delegates the one copy to the Windows Shell's normal runas prompt.
    # Its catch path distinguishes user cancellation (Win32 ERROR_CANCELLED) from other failures.
    broker = (
        "$env:PSModulePath=[IO.Path]::Combine($PSHOME,'Modules'); try { "
        f"$p=Start-Process -FilePath '{executable}' "
        f"-ArgumentList '-NoProfile -NonInteractive -EncodedCommand {child}' "
        "-Verb RunAs -WindowStyle Hidden -Wait -PassThru -ErrorAction Stop; exit $p.ExitCode "
        "} catch { $e=$_.Exception; while ($e) { "
        "if ($e.NativeErrorCode -eq 1223) { exit 7 }; $e=$e.InnerException }; exit 6 }"
    )
    target = display_path(change.path)
    print(f"Windows may request permission to copy the official Script Extender to {target}.", file=sys.stderr)
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", broker])
    if result.returncode == 7:
        raise InstallError("Windows permission was cancelled. Run setup again when ready to approve the one DLL copy.")
    if result.returncode == 2:
        raise InstallError("Close Baldur's Gate 3 and BG3 Mod Manager normally, then run setup again.")
    if result.returncode == 3:
        raise InstallError(f"{target} appeared during setup. Identify that DLL before retrying.")
    if result.returncode == 4:
        raise InstallError(f"Windows could not validate the signed Larian game and its Data files at {target.parent}.")
    if result.returncode == 5:
        raise InstallError("The file prepared for the Windows permission prompt failed the Norbyte hash check.")
    if result.returncode:
        raise InstallError(f"Windows could not copy the launcher into {target.parent}. Use File Explorer to copy "
                           f"only DWrite.dll from Norbyte's official v33 ZIP there and retry setup. {NORBYTE_RELEASE}")
    expect_bytes(change.path, change.after)


def apply_changes(changes, backup_root, settings, loader, expected):
    backup = backup_root / f"game-install-{uuid4().hex}"
    backup.mkdir(parents=True)
    (backup / "targets.json").write_text(json.dumps(
        {change.path.name: {"path": str(display_path(change.path)), "existed": change.before is not None}
         for change in changes},
        indent=2) + "\n", encoding="utf-8")
    for change in changes:
        if change.before is not None:
            original = backup / change.path.name
            original.write_bytes(change.before)
            expect_bytes(original, change.before)
    snapshots = [path for path in settings.parent.glob("modsettings.before*") if path.is_file()]
    if snapshots:
        latest = max(snapshots, key=lambda path: path.stat().st_mtime_ns)
        original = checked_path(latest).read_bytes()
        (backup / latest.name).write_bytes(original)
        expect_bytes(backup / latest.name, original)

    staged, committed = [], []
    protected_loader = None
    try:
        for change in changes:
            try:
                staged.append((change, stage(change.path, change.after)))
            except PermissionError as exc:
                if change.path == loader:
                    protected_loader = change
                    continue
                raise InstallError(f"Windows denied access to {display_path(change.path)}. "
                                   "Close anything using the file and check its permissions.") from exc
        assert_closed()
        for path, data in expected.items():
            expect_bytes(path, data)
        for change, temporary in staged:
            try:
                commit(change, temporary)
            except PermissionError as exc:
                if change.path == loader:
                    protected_loader = change
                    continue
                raise InstallError(f"Windows could not replace {display_path(change.path)}. "
                                   "Close anything using the file and check its permissions.") from exc
            committed.append(change)
            expect_bytes(change.path, change.after)
        for path, data in expected.items():
            expect_bytes(path, data)
        if protected_loader is not None:
            # Complete the privileged copy last so cancelled permission can
            # roll back every preceding write without further privileges.
            expect_bytes(loader, None)
            source = stage(backup / "DWrite.dll", protected_loader.after)
            try:
                copy_with_windows_permission(source, protected_loader)
            finally:
                source.unlink(missing_ok=True)
    except BaseException as exc:
        rollback_errors = []
        if committed:
            try:
                assert_closed()
            except (OSError, InstallError) as guard:
                raise InstallError(f"Setup stopped while the game files were in use. Close the running programs "
                                   f"and retry. Verified backups are in {display_path(backup)}. {exc}") from guard
        for change in reversed(committed):
            try:
                expect_bytes(change.path, change.after)
                if change.before is None:
                    change.path.unlink()
                else:
                    previous = stage(change.path, (backup / change.path.name).read_bytes())
                    try:
                        os.replace(previous, change.path)
                    finally:
                        previous.unlink(missing_ok=True)
                expect_bytes(change.path, change.before)
            except (OSError, InstallError) as rollback_error:
                rollback_errors.append(str(rollback_error))
        if rollback_errors:
            raise InstallError(f"Installation stopped and some files could not be restored. "
                               f"Verified backups are in {display_path(backup)}. " + " ".join(rollback_errors)) from exc
        if committed:
            raise InstallError(f"Installation stopped and restored the previous game files. {exc} "
                               f"Backups are in {display_path(backup)}.") from exc
        raise
    finally:
        for _, temporary in staged:
            temporary.unlink(missing_ok=True)
    return backup


def install(data, profile, backup_root, *, manager_order=None, lslib=None,
            norbyte_archive=None, offline=False, check=False):
    data, profile = native_path(display_path(data).resolve()), native_path(display_path(profile).resolve())
    bin_dir = checked_path(data.parent / "bin")
    if (data.name.casefold() != "data" or
            not all((data / file).is_file() for file in ("Gustav.pak", "GustavX.pak", "VirtualTextures.pak")) or
            not any((bin_dir / file).is_file() for file in ("bg3.exe", "bg3_dx11.exe"))):
        raise InstallError("Select a Windows BG3 Patch 8 or newer installation with its Data and bin folders.")
    settings = profile / "PlayerProfiles/Public/modsettings.lsx"
    loader = bin_dir / "DWrite.dll"
    if manager_order is None and os.environ.get("LOCALAPPDATA"):
        default_manager = Path(os.environ["LOCALAPPDATA"]) / "Programs/BG3ModManager/Orders/LastExported.json"
        larian = Path(os.environ["LOCALAPPDATA"]) / "Larian Studios/Baldur's Gate 3"
        if display_path(profile) == larian.resolve():
            manager_order = default_manager
    lock = installation_owner(profile / "Mods" / PAK)
    with lock:
        raw_order = read_optional(settings)
        if raw_order is None:
            raise InstallError(f"BG3 has not created {display_path(settings)}. Launch BG3 once to its main menu, quit normally, "
                               "and run setup again.")
        new_order, active = patch_order(raw_order)
        package = EXPORTER_PACKAGE.read_bytes()
        if sha256(package).hexdigest() != EXPORTER_HASH:
            raise InstallError("The bundled Camp Atlas exporter failed verification. Get a fresh installer.")
        old_loader = read_optional(loader)
        if old_loader is not None and sha256(old_loader).hexdigest() not in KNOWN_LAUNCHERS:
            raise InstallError(f"{display_path(loader)} contains an unrecognized launcher. Identify the existing DLL before setup. "
                               f"The official BG3 Script Extender release is at {NORBYTE_RELEASE}.")
        destination, old_package = find_exporter(profile / "Mods", Path(lslib) if lslib is not None else None)

        manager = native_path(manager_order) if manager_order is not None else None
        raw_mirror = read_optional(manager) if manager is not None else None
        new_mirror, mirror_status = patch_manager(raw_mirror, active)
        changes = [Change(path, before, after) for path, before, after in (
            (destination, old_package, package),
            (manager, raw_mirror, new_mirror),
            (settings, raw_order, new_order),
        ) if after != before]
        needs_install = changes or old_loader is None
        receipt = {"status": "needs-install" if needs_install else "already-installed",
                   "loader": "missing" if old_loader is None else "existing",
                   "manager": "needs-update" if check and mirror_status == "updated" else mirror_status,
                   "package": str(display_path(destination)), "order": str(display_path(settings)), "backup": None}
        if check or not needs_install:
            return receipt

        assert_closed()
        if old_loader is None:
            archive = native_path(norbyte_archive) if norbyte_archive is not None else None
            changes.insert(0, Change(loader, None, norbyte_payload(archive, offline)))
        untouched = {path: raw for path, raw in ((destination, old_package), (loader, old_loader),
                                                (settings, raw_order), (manager, raw_mirror))
                     if path is not None and all(change.path != path for change in changes)}
        backup = apply_changes(changes, native_path(display_path(backup_root).resolve()), settings, loader, untouched)
        receipt.update(status="installed", loader="installed" if old_loader is None else "existing",
                       backup=str(display_path(backup)))
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "profile", "backup-root"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    for name in ("manager-order", "lslib", "norbyte-archive"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--check", action="store_true")
    try:
        report = install(**vars(parser.parse_args()))
    except (OSError, InstallError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"Camp Atlas setup: {exc}\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
