"""Append missing native icons reported by the local BG3 Script Extender."""

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4
from xml.etree import ElementTree as ET

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_assets import (
    DATA, DIVINE, HERE, LIBRARY, MODS, Packages, catalog_update, digest,
    effects_of, export_icons, items_of, members_of, module_order, native_icons,
    package_members, resolve_lslib, shipped_packages, uuid,
)
from companion import game_tools
from companion.path_support import native_path

PROFILE_ROOT = MODS.parent
LIVE_DETAILS = PROFILE_ROOT / "Script Extender/BG3Companion/details.json"
MODULE_SETTINGS = PROFILE_ROOT / "PlayerProfiles/Public/modsettings.lsx"
CACHE = HERE / "cache"
MAX_DETAILS_BYTES = 12 * 1024 * 1024
MAX_ICON_BATCH = 512
COOLDOWN_SECONDS = 10
ICON_NAME = re.compile(r"[A-Za-z0-9_.:() \-]{1,200}")


def read_snapshot(path, kind):
    with path.open("rb") as stream:
        raw = stream.read(MAX_DETAILS_BYTES + 1)
    if len(raw) > MAX_DETAILS_BYTES:
        raise ValueError(f"The local {kind} snapshot exceeds 12 MB")
    data = json.loads(raw.decode("utf-8-sig"))
    if (not isinstance(data, dict) or data.get("schemaVersion") != 1
            or not uuid(data.get("sessionId"))
            or type(data.get("sequence")) is not int or data["sequence"] < 1):
        raise ValueError(f"The file is not a Camp Atlas live {kind} snapshot")
    party = data.get("party")
    if not isinstance(party, list) or not party or not all(
        isinstance(member, dict) and uuid(member.get("id")) for member in party
    ):
        raise ValueError(f"The local {kind} snapshot has no valid active party")
    return data


def repertoire_icon_keys(path, details):
    try:
        repertoire = read_snapshot(path, "repertoire")
    except (OSError, ValueError):
        # Preserve regular item and effect refresh when the optional stream is missing or mid-write.
        return set()
    if uuid(repertoire["sessionId"]) != uuid(details["sessionId"]):
        return set()

    active = {uuid(member["id"]) for member in details["party"]}
    keys = set()
    for member in repertoire["party"]:
        if uuid(member["id"]) not in active:
            continue
        value = member.get("repertoire")
        groups = value.get("groups") if isinstance(value, dict) else None
        if not isinstance(groups, dict):
            continue
        for rows in groups.values():
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                variants = row.get("variants")
                entries = [row, *(variants if isinstance(variants, list) else [])]
                for entry in entries:
                    key = entry.get("icon") if isinstance(entry, dict) else None
                    if isinstance(key, str) and ICON_NAME.fullmatch(key):
                        keys.add(key)
    return keys


def live_icon_keys(path, repertoire_path=None):
    data = read_snapshot(path, "detail")
    keys = [row.get("icon") for member in members_of(data) for row in items_of(member, False)]
    keys.extend(row.get("icon") for _, row in effects_of(data))
    icons = {key for key in keys if isinstance(key, str) and ICON_NAME.fullmatch(key)}
    icons.update(repertoire_icon_keys(repertoire_path or path.with_name("repertoire.json"), data))
    return icons, data["sequence"]


def current_sources(catalog, data, mods, settings):
    base = shipped_packages(data)
    approved = {
        (m.get("folder"), uuid(m.get("uuid")), m.get("version")): m
        for m in catalog.get("modules", []) if m.get("status") == "host-sha256"
    }
    try:
        active = module_order(settings) if settings.is_file() else []
    except (OSError, ET.ParseError):
        active = []
    sources = dict.fromkeys(base, None)
    for mod in active:
        receipt = approved.get((mod["Folder"], uuid(mod.get("UUID")), mod.get("Version64")))
        if not receipt:
            continue
        name, sha = receipt.get("package"), receipt.get("sha256")
        if (not isinstance(name, str) or not re.fullmatch(r"[^/\\:]+\.pak", name, re.I)
                or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha, re.I)):
            continue
        path = mods / name
        if path.is_file():
            sources[path] = sha.lower()
    return sources


def source_signature(sources, tool_files):
    files = []
    for path, expected in sources.items():
        st = path.stat()
        files.append([str(path), st.st_size, st.st_mtime_ns, expected])
    for path in tool_files:
        st = path.stat()
        files.append([str(path), st.st_size, st.st_mtime_ns])
    return hashlib.sha256(json.dumps(files).encode("utf-8")).hexdigest()


def ready_sources(sources):
    paks = []
    skipped = []
    for path, expected in sources.items():
        if expected and digest(path) != expected:
            skipped.append(path.name)
        else:
            paks.append(path)
    return paks, skipped


def find_live_icons(packages, paks, keys):
    entries, atlases, banks = {}, [], []
    for package, member in package_members(packages, paks):
        lower = member.lower()
        ref = (package, member)
        if lower.endswith(".dds"):
            entries[lower] = ref
        elif re.search(r"/gui/[^/]+\.lsx$", lower):
            atlases.append(ref)
        elif "/content/ui/" in lower and lower.endswith((".lsf", ".lsx")):
            banks.append(ref)
    return native_icons(packages, entries, atlases, banks, keys)


def read_state(path):
    if path.is_file():
        try:
            state = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        if (isinstance(state, dict) and isinstance(state.get("lastAttempt"), (int, float))
                and isinstance(state.get("unresolved"), list)):
            return state
    return {}


def write_json(target, value, work):
    stage = work / target.name
    stage.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    stage.replace(target)


def refresh(cache, details, settings, data=DATA, mods=MODS, divine=DIVINE, library=LIBRARY, *, repertoire_path=None):
    index = cache / "index.json"
    if not index.is_file():
        raise ValueError("Build the local Camp Atlas asset catalog before refreshing")
    keys, sequence = live_icon_keys(details, repertoire_path)
    with catalog_update(cache):
        catalog = json.loads(index.read_text("utf-8"))
        if catalog.get("version") != 1 or not all(isinstance(catalog.get(k), dict) for k in ("icons", "sources")):
            raise ValueError("The asset catalog has an unsupported schema")
        pending = keys - catalog["icons"].keys()
        if not pending:
            print(f"Frame {sequence}: all {len(keys)} reported icon keys are in the catalog.")
            return

        sources = current_sources(catalog, data, mods, settings)
        tool_files = (divine, library / "LSLib.dll", *game_tools.dependency_files(),
                      Path(game_tools.__file__), Path(__file__), HERE / "build_assets.py")
        signature = source_signature(sources, tool_files)
        state_file = cache / ".live-icon-refresh.json"
        state = read_state(state_file)
        unknown = (
            {key for key in state["unresolved"] if isinstance(key, str)}
            if signature == state.get("sourceSignature") else set()
        )
        pending -= unknown
        if not pending:
            print(f"Frame {sequence}: {len(keys & unknown)} icon keys remain unavailable from the verified sources.")
            return

        elapsed = time.time() - float(state.get("lastAttempt", 0))
        if 0 <= elapsed < COOLDOWN_SECONDS:
            remaining = COOLDOWN_SECONDS - int(elapsed)
            print(f"An asset scan just ran. Retry in {remaining} seconds to check the new keys.")
            return

        batch = set(sorted(pending)[:MAX_ICON_BATCH])
        work = cache / f"refresh-{uuid4().hex}"
        work.mkdir()
        try:
            # Record the attempt before resolving so repeat clicks cannot spin on failures.
            attempt = {"sourceSignature": signature, "lastAttempt": time.time(), "unresolved": sorted(unknown)}
            write_json(state_file, attempt, work)
            paks, skipped = ready_sources(sources)
            packages = Packages(divine, library, work)
            icons = find_live_icons(packages, paks, batch)
            export_icons(packages, catalog, icons, cache)
            added = batch & catalog["icons"].keys()
            if added:
                write_json(index, catalog, work)
            attempt["unresolved"] = sorted(unknown | (batch - added))
            write_json(state_file, attempt, work)
        finally:
            for file in work.iterdir():
                file.unlink()
            work.rmdir()
        print(f"Frame {sequence}: added {len(added)} of {len(batch)} new native icon keys.")
        if batch - added:
            print(f"{len(batch - added)} keys remain unavailable from the verified sources.")
        if skipped:
            print(f"Host SHA-256 mismatch for {', '.join(skipped)}. Their textures were skipped.")
        if pending - batch:
            print(f"{len(pending - batch)} keys remain for the next scan.")
        if added:
            print("Reload the Camp Atlas page to load the added icons.")


def main():
    details = native_path(LIVE_DETAILS)
    if not details.is_file():
        print("Open a campaign with the Camp Atlas detail exporter running, then refresh again.")
        raise SystemExit(1)
    try:
        home = os.environ.get("CAMP_ATLAS_DATA_DIR")
        cache = native_path(os.environ.get("CAMP_ATLAS_ASSETS") or (Path(home) / "assets" if home else CACHE))
        divine, library = (resolve_lslib(native_path(config).resolve()) if (config := os.environ.get("CAMP_ATLAS_LSLIB"))
                           else (DIVINE, LIBRARY))
        data = native_path(os.environ.get("CAMP_ATLAS_GAME_DATA") or DATA)
        mods = native_path(os.environ.get("CAMP_ATLAS_MODS") or MODS)
        refresh(cache, details, native_path(MODULE_SETTINGS), data, mods, divine, library)
    except (OSError, ValueError) as error:
        print(error)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
