"""Register a local BG3 save and prepare its private native artwork inputs."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
from uuid import UUID, uuid4
import xml.etree.ElementTree as ET

if __package__:
    from . import import_save as importer
else:
    here = Path(__file__).resolve().parent
    sys.path[:0] = [str(here), str(here.parents[1])]
    import import_save as importer

from companion import game_tools
from companion.exporter_identity import exporter_dependency, is_bundled_exporter

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_longlong) for name in
                    ("creation", "access", "last_write", "change")] + [("attributes", wintypes.DWORD)]

    query_file_info = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    query_file_info.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    query_file_info.restype = wintypes.BOOL


def verified_guid(value, label):
    try:
        normalized = UUID(value)
        if normalized.int:
            return str(normalized)
    except (AttributeError, TypeError, ValueError):
        pass
    raise ValueError(f"The save has no valid {label}.")


def verified_modules(rows):
    modules = []
    identifiers, folders = set(), set()
    for row in rows:
        identifier = verified_guid(row.get("UUID"), "module UUID")
        folder, version = row.get("Folder"), row.get("Version64")
        if (not folder or folder in {".", ".."} or not re.fullmatch(r"[^\\/\x00-\x1f]+", folder)
                or not re.fullmatch(r"-?[0-9]+", version or "")):
            raise ValueError("The save includes a module without a valid folder and version.")
        key = folder.casefold()
        if identifier in identifiers or key in folders:
            raise ValueError("The save includes duplicate module identities or folders.")
        identifiers.add(identifier)
        folders.add(key)
        modules.append({"Folder": folder, "UUID": identifier, "Version64": version})
    return modules


def write_module_order(path, modules, *, session=None):
    document = ET.Element("save")
    region = ET.SubElement(document, "region", id="MetaData")
    meta = ET.SubElement(ET.SubElement(ET.SubElement(region, "node"), "children"), "node", id="MetaData")
    if session:
        ET.SubElement(meta, "attribute", id="GameSessionID", type="guid", value=session)
    mods = ET.SubElement(ET.SubElement(ET.SubElement(meta, "children"), "node", id="Mods"), "children")
    for module in modules:
        entry = ET.SubElement(mods, "node", id="ModuleShortDesc")
        for key, value in module.items():
            ET.SubElement(entry, "attribute", id=key, type={"UUID": "guid", "Version64": "int64"}.get(
                key, "LSString"), value=value)
    ET.indent(document)
    ET.ElementTree(document).write(path, encoding="utf-8", xml_declaration=True)


def fingerprint(path):
    result = path.stat()
    return result.st_size, result.st_mtime_ns


def stream_signature(stream):
    # NTFS change time covers in-place edits even when a copier restores LastWriteTime.
    # Reading metadata through a handle also keeps file identity and timestamps together.
    result = os.fstat(stream.fileno())
    changed_at = result.st_ctime_ns
    if os.name == "nt":
        times = FileBasicInfo()
        if not query_file_info(msvcrt.get_osfhandle(stream.fileno()), 0,
                               ctypes.byref(times), ctypes.sizeof(times)):
            raise ctypes.WinError(ctypes.get_last_error())
        changed_at = times.change
    if not result.st_ino or not changed_at:
        raise OSError("The filesystem does not report a stable file identity and change time.")
    return [result.st_dev, result.st_ino, result.st_size, result.st_mtime_ns, changed_at]


def file_signature(path, *, include_contents=False):
    try:
        with path.open("rb") as stream:
            before = stream_signature(stream)
            if not include_contents:
                return before
            digest = digest_stream(stream)
            if stream_signature(stream) != before:
                raise OSError(f"Tool contents changed during verification: {path.name}")
    except FileNotFoundError:
        return None
    if file_signature(path) != before:
        raise OSError(f"Tool was replaced during verification: {path.name}")
    # Storage compression may change NTFS ChangeTime while preserving the
    # underlying tool bytes, last-write time and file identity.
    return [*before[:-1], digest]


def signed_files(paths, *, include_contents=False):
    return {str(importer.display_path(path)): file_signature(path, include_contents=include_contents)
            for path in sorted(set(paths))}


def content_signatures(paths):
    """Identify bundled inputs by name and bytes across installer version directories."""
    result = {}
    for path in paths:
        if path.name in result:
            raise ValueError(f"Bundled inputs have the same name: {path.name}")
        evidence = file_signature(path, include_contents=True)
        if evidence is None:
            raise FileNotFoundError(f"Required input is missing: {path}")
        result[path.name] = evidence[-1]
    return result


def checkpoint_inputs(save, divine, library, data):
    try:
        bridge = game_tools.dependency_files()
        tool_files = {divine, library, Path(sys.executable)}
        for folder in {divine.parent, library.parent}:
            tool_files.update(path for path in folder.iterdir() if path.is_file()
                              and path.suffix.lower() in {".dll", ".exe", ".json", ".config"})
            tool_files.update(folder.glob("runtimes/*/native/*.dll"))
        labels = {data / "Shared.pak", data / "Localization" / "English.pak"}
        labels.update(data.glob("Shared_*.pak"))
        labels.update((data / "Localization").glob("English_*.pak"))
        script_files = [Path(__file__).with_name(name) for name in
                        ("prepare_campaign.py", "import_save.py", "camp_roster.py", "newage.py")]
        script_files.extend(Path(__file__).parents[1] / name for name in ("exporter_identity.py", "path_support.py"))
        bundled = content_signatures([*script_files, Path(game_tools.__file__), *bridge])
        files = signed_files({save, *labels})
        files.update(signed_files(tool_files, include_contents=True))
        if any(files[str(importer.display_path(path))] is None for path in (save, divine, library)):
            return None
        source, converter, assembly, game = map(importer.display_path, (save, divine, library, data))
        return {"source": str(source), "divine": str(converter), "library": str(assembly),
                "data": str(game), "python": sys.version, "files": files, "bundled": bundled}
    except OSError:
        return None


def mod_inputs(mods, *, needs_exporter=True, previous=None):
    try:
        packages = signed_files(mods.glob("*.pak"))
        if not needs_exporter:
            previous_packages = previous["packages"] if previous is not None else {}
            for name, signature in list(packages.items()):
                # Reuse older receipts that already included this file only
                # when the recorded file identity and metadata still match.
                if signature is None or signature == previous_packages.get(name):
                    continue
                path = importer.native_path(name)
                if is_bundled_exporter(path, signature[2]):
                    if file_signature(path) != signature:
                        return None
                    del packages[name]
        return {"directory": str(importer.display_path(mods)), "packages": packages}
    except OSError:
        return None


def digest_stream(stream):
    digest = sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def digest_file(path):
    with path.open("rb") as stream:
        return digest_stream(stream)


def host_sources(divine, scratch, mods, modules):
    wanted = [row for row in modules if row["Folder"].casefold() not in importer.BUILT_IN_MODULES]
    installed = importer.identify_mod_packages(divine, scratch, mods) if wanted else {}
    archives, hashes, entries = {}, {}, []

    def checked_digest(path):
        if path not in hashes:
            before = fingerprint(path)
            digest = digest_file(path)
            if fingerprint(path) != before:
                raise ValueError(f"Installed package changed during hashing: {path.name}")
            hashes[path] = digest
        return hashes[path]

    for module in wanted:
        candidates = {}
        for path, target, metadata in installed.get(module["UUID"], ()):
            if metadata.get("Folder") == module["Folder"] and metadata.get("Version64") == module["Version64"]:
                candidates[path] = target
        digests = {checked_digest(path) for path in candidates}
        row = {"folder": module["Folder"], "uuid": module["UUID"], "version": module["Version64"]}
        if len(digests) == 1:
            package = next(iter(candidates))
            archives[package] = candidates[package]
            row.update(status="host-sha256", name=package.name, sha256=hashes[package])
        else:
            row["status"] = "ambiguous" if candidates else "not-present"
        entries.append(row)
    receipt = {
        "packages": [{"name": path.name, "sha256": hashes[path]} for path in archives],
        "modules": entries,
    }
    return archives, receipt


def existing_profiles(path):
    try:
        profiles = json.loads(importer.native_path(path).read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(profiles, dict):
        raise ValueError("The existing private campaign registry is not an object.")
    sessions, files = set(), set()
    for slug, profile in profiles.items():
        if (not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or not isinstance(profile, dict)
                or not isinstance(profile.get("file"), str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]+\.json", profile["file"])
                or not isinstance(profile.get("name"), str) or not profile["name"].strip()
                or not isinstance(profile.get("sessionId"), str) or not profile["sessionId"]
                or not isinstance(profile.get("avatars"), list) or not profile["avatars"]
                or any(not isinstance(actor, str) or not actor for actor in profile["avatars"])
                or ("legacyAvatars" in profile and (not isinstance(profile["legacyAvatars"], list)
                                                    or any(actor not in profile["avatars"]
                                                           for actor in profile["legacyAvatars"])))):
            raise ValueError("The existing private campaign registry contains an invalid entry.")
        session = profile["sessionId"].casefold()
        file = profile["file"].casefold()
        if session in sessions or file in files:
            raise ValueError("The existing private campaign registry contains duplicate sessions or snapshots.")
        sessions.add(session)
        files.add(file)
    return profiles


def published_files(checkpoint, snapshot, previous=None):
    portraits = checkpoint / "portraits"
    files = [snapshot, checkpoint / "profiles.json", checkpoint / "receipt.json", checkpoint / "module-order.lsx",
             checkpoint / "host-paks.json", portraits / "portraits.json", *sorted(portraits.glob("*.webp"))]
    paths = {path.relative_to(checkpoint.parent).as_posix(): path for path in files}
    sizes = {name: path.stat().st_size for name, path in paths.items()}
    if previous is not None and sizes != {name: row["bytes"] for name, row in previous.items()}:
        return None
    return {name: {"bytes": sizes[name], "sha256": digest_file(path)} for name, path in paths.items()}


def registry_view(checkpoint, receipt, profiles):
    if existing_profiles(Path(receipt["profiles"])) == profiles:
        return receipt
    # A different campaign may have been registered since this save was imported.
    # Publish only a new immutable registry view while keeping all checkpoint inputs.
    key = sha256(json.dumps(profiles, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    profiles_path = checkpoint / f"profiles-{key}.json"
    receipt_path = checkpoint / f"receipt-{key}.json"
    updated = dict(receipt, profiles=str(importer.display_path(profiles_path)),
                   receipt=str(importer.display_path(receipt_path)))
    for path, contents in ((profiles_path, profiles), (receipt_path, updated)):
        if not path.exists():
            importer.write_json(contents, path)
        elif json.loads(path.read_bytes()) != contents:
            raise ValueError("A saved registry view disagrees with its published contents.")
    return updated


def reusable_receipt(output, profiles, common, mods, name):
    if common is None:
        return None
    output = importer.native_path(output)
    for slug, entry in profiles.items():
        if name and name != entry["name"]:
            continue
        snapshot = output / entry["file"]
        checkpoint = snapshot.with_suffix("")
        try:
            evidence = json.loads((checkpoint / "inputs.json").read_bytes())
            if evidence["version"] != 1 or evidence["common"] != common:
                continue
            saved_mods = evidence["mods"]
            host = json.loads((checkpoint / "host-paks.json").read_bytes())
            needs_exporter = exporter_dependency((row.get("uuid", ""), row.get("folder", ""))
                                                 for row in host["modules"])
            if saved_mods is not None and saved_mods != mod_inputs(mods, needs_exporter=needs_exporter,
                                                                   previous=saved_mods):
                continue
            if evidence["files"] != published_files(checkpoint, snapshot, evidence["files"]):
                continue
            receipt = json.loads((checkpoint / "receipt.json").read_bytes())
            if (receipt["snapshot"] != str(importer.display_path(snapshot)) or receipt["campaign"] != slug
                    or receipt["sourceSave"] != common["source"] or receipt["sessionId"] != entry["sessionId"]
                    or bool(host["modules"]) != (saved_mods is not None)):
                continue
            if saved_mods is not None and saved_mods != mod_inputs(mods, needs_exporter=needs_exporter,
                                                                   previous=saved_mods):
                continue
            return dict(registry_view(checkpoint, receipt, profiles), reused=True)
        except (OSError, AttributeError, KeyError, TypeError, ValueError):
            # An incomplete or edited checkpoint needs a fresh generation.
            continue
    return None


def register(output, snapshot, modules, host_paks, portraits, *, save, name=None, allow_older=False,
             inputs=None, mods=None):
    output = importer.native_path(output).resolve()
    session = verified_guid(snapshot["sessionId"].removeprefix("save:"), "GameSessionID")
    snapshot["sessionId"] = "save:" + session
    identifier = output / "campaigns.json"
    with importer.lock_snapshot_output(identifier, lock_dir=output):
        profiles = existing_profiles(identifier)
        if inputs:
            receipt = reusable_receipt(output, profiles, inputs["common"], mods, name)
            if receipt:
                return receipt
        slug = next((key for key, profile in profiles.items() if profile["sessionId"].casefold() == session),
                    f"campaign-{session}")
        previous = profiles.get(slug)
        if previous:
            if previous["sessionId"].casefold() != session:
                raise ValueError("The generated campaign key is already assigned to a different session.")
            importer.verify_previous_snapshot(output / previous["file"], snapshot, allow_older)

        # Each checkpoint's inputs stay together. The registry is the last write and publishes
        # only a complete generation. Running viewers can keep reading their previous snapshot.
        checkpoint = output / f"{slug}-{uuid4().hex[:12]}"
        saved = checkpoint.with_suffix(".json")
        if saved.exists():
            raise ValueError("The chosen snapshot path already exists.")
        checkpoint.mkdir()
        portrait_dir = checkpoint / "portraits"
        module_order = checkpoint / "module-order.lsx"
        host_receipt = checkpoint / "host-paks.json"
        serve_profiles = checkpoint / "profiles.json"
        receipt_path = checkpoint / "receipt.json"
        paths = {"snapshot": saved, "profiles": serve_profiles, "campaignRegistry": identifier,
                 "moduleOrder": module_order, "hostPaks": host_receipt, "portraits": portrait_dir / "portraits.json",
                 "receipt": receipt_path, "sourceSave": save}
        receipt = {
            **{key: str(importer.display_path(path)) for key, path in paths.items()},
            "campaign": slug, "sessionId": session,
            "savedAt": snapshot["savedAt"], "region": snapshot["region"],
            "activeMembers": len(snapshot["party"]), "campMembers": len(snapshot["camp"]),
            "customPortraits": len(portraits), "verifiedMods": len(host_paks["packages"]),
            "unresolvedModules": sum(row["status"] != "host-sha256" for row in host_paks["modules"]),
        }
        write_module_order(module_order, modules, session=session)
        importer.write_json(host_paks, host_receipt)
        importer.write_portraits(portrait_dir, portraits)
        importer.write_snapshot(snapshot, saved)
        profiles[slug] = {
            "name": name or (previous or {}).get("name") or (snapshot.get("campaignName") or "").strip() or "Campaign",
            "sessionId": session, "file": saved.name, "avatars": snapshot["liveAvatarIds"],
            "legacyAvatars": snapshot["customAvatarIds"],
        }
        importer.write_json(profiles, serve_profiles)
        importer.write_json(receipt, receipt_path)
        if inputs:
            importer.write_json(dict(inputs, files=published_files(checkpoint, saved)), checkpoint / "inputs.json")
        importer.write_json(profiles, identifier)
    return dict(receipt, reused=False)


def prepare(args, save):
    divine = importer.native_path(args.divine).resolve()
    library = importer.native_path(args.library or divine.parent).resolve() / "LSLib.dll"
    if not divine.is_file() or not library.is_file():
        raise ValueError("Supply Divine.exe and the directory containing LSLib.dll from the same LSLib release.")
    data = importer.native_path(args.game_data).resolve()
    if not data.is_dir():
        raise ValueError("Supply the installed Baldur's Gate 3 Data directory.")
    output = importer.native_path(args.output).resolve()
    mods = importer.native_path(args.mods).resolve()
    name = args.name.strip() if args.name else None
    with importer.scratch_directory(output) as scratch:
        selected_at = None
        if args.session_id:
            save, selected_at = importer.newest_matching_save(divine, scratch, "GameSessionID",
                                                              str(args.session_id), story=args.story, log=sys.stderr)
        if save is None or save.suffix.lower() != ".lsv":
            raise ValueError("Supply an existing Baldur's Gate 3 .lsv save.")
        save = importer.native_path(save).resolve()
        if not save.is_file():
            raise ValueError("Supply an existing Baldur's Gate 3 .lsv save.")
        before = fingerprint(save)
        common = checkpoint_inputs(save, divine, library, data)
        registry = output / "campaigns.json"
        if common and registry.is_file():
            with importer.lock_snapshot_output(registry, lock_dir=output):
                receipt = reusable_receipt(output, existing_profiles(registry), common, mods, name)
                if receipt and common == checkpoint_inputs(save, divine, library, data):
                    return receipt
        metadata, modules = importer.unpack_save(save, divine, scratch)
        session = verified_guid(metadata.get("GameSessionID"), "GameSessionID")
        if selected_at and (session != str(args.session_id) or importer.embedded_time(metadata) != selected_at):
            raise ValueError("The selected save changed after metadata lookup. Run the import again.")
        modules = verified_modules(modules)
        modded = any(row["Folder"].casefold() not in importer.BUILT_IN_MODULES for row in modules)
        needs_exporter = exporter_dependency((row["UUID"], row["Folder"]) for row in modules)
        pak_inputs = mod_inputs(mods, needs_exporter=needs_exporter) if modded else None
        archives, host_paks = host_sources(divine, scratch, mods, modules)
        mod_roots = importer.extract_mod_resources(divine, archives)
        portraits = {}
        snapshot = importer.read_snapshot(save, divine, data, scratch, portraits=portraits,
                                          unpacked=(metadata, modules), library=library, mod_roots=mod_roots,
                                          verify_roster=True)
        if fingerprint(save) != before:
            raise ValueError("The source save changed during import. Run the import again.")
        if ((common is not None and common != checkpoint_inputs(save, divine, library, data))
                or (pak_inputs is not None and pak_inputs != mod_inputs(mods, needs_exporter=needs_exporter))):
            raise ValueError("A save, converter, or installed package changed during import. Run the import again.")
        inputs = {"version": 1, "common": common, "mods": pak_inputs} if common and (pak_inputs or not modded) else None
    return register(output, snapshot, modules, host_paks, portraits, save=save, name=name,
                    allow_older=args.save is not None, inputs=inputs, mods=mods)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--save", type=Path, help="an existing .lsv checkpoint")
    selection.add_argument("--session-id", type=UUID, help="newest save in this registered game session")
    parser.add_argument("--story", type=Path, default=importer.STORY, help="Story save folder")
    parser.add_argument("--mods", type=Path, default=importer.MODS, help="installed BG3 Mods directory")
    parser.add_argument("--divine", type=Path, required=True, help="LSLib Divine.exe")
    parser.add_argument("--library", type=Path, help="directory containing LSLib.dll, default beside Divine.exe")
    parser.add_argument("--game-data", type=Path, required=True, help="installed BG3 Data directory")
    parser.add_argument("--output", type=Path, required=True, help="private cache directory")
    parser.add_argument("--name", help="campaign name displayed in Camp Atlas")
    args = parser.parse_args()
    try:
        save = args.save
        if save is None and args.session_id is None:
            save = importer.newest_local_save(args.story)
            if save is None:
                print("No local .lsv save was found. Choose a save file or start the unregistered live view.",
                      file=sys.stderr)
                return 3
        receipt = prepare(args, save)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, ImportError, ET.ParseError,
            struct.error, subprocess.TimeoutExpired) as exc:
        print(f"Campaign preparation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(receipt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
