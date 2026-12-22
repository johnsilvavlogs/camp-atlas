"""Prepare private Camp Atlas artwork and item data from an installed copy of BG3."""

import argparse
from contextlib import ExitStack, contextmanager, nullcontext
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import shutil
import stat
import sys
import time
from uuid import uuid4
from xml.etree import ElementTree as ET


HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE / "assets"), str(HERE / "atlas"), str(HERE.parent)]

from companion import game_tools, region_preparation
from companion.atlas.build_atlas import MAPS, remove_terrain_layers
from companion.exporter_identity import exporter_dependency, is_bundled_exporter
from companion.path_support import display_path, native_path
from companion.saved.prepare_campaign import content_signatures, file_signature, signed_files

try:
    import build_assets as assets
    import build_descriptions as descriptions
    import build_expansion_atlas as expansion
    import build_item_effects as items
    import build_native_atlas as native
    import build_ui_assets as hud
    from PIL import __version__ as pillow_version
    from companion.atlas import import_saved_overlay as overlays
except ModuleNotFoundError as error:
    if error.name != "PIL":
        raise
    raise SystemExit("Camp Atlas preparation requires Pillow. Run the Windows beta setup first.") from error


RECIPE = 1
ASSET_RECIPE = 4
STAMP = "_campAtlasPreparation"
REGIONS = (*MAPS, expansion.WILDS)
FILE_NAME = re.compile(r"(?:[a-zA-Z0-9_-]+-)?([a-f0-9]{12}|[a-f0-9]{24}|[a-f0-9]{64})\.(?:png|webp|ttf)")


def read_object(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def signature(*inputs):
    return sha256(json.dumps((RECIPE, *inputs), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def file_state(path):
    try:
        evidence = file_signature(path)
    except OSError:
        # Some filesystems cannot prove an unchanged file. Allow preparation
        # there, but do not reuse a previously prepared catalog on that evidence.
        info = path.stat()
        evidence = [None, None, info.st_size, info.st_mtime_ns, uuid4().hex]
    if evidence is None:
        raise ValueError(f"Required file is missing: {path}")
    return [str(display_path(path)), *evidence]


def portrait_inputs(receipt):
    inputs = []
    for identifier, row in assets.portrait_rows(receipt).items():
        path = native_path(receipt.parent / (row.get("file") or row["path"]))
        actual = assets.digest(path)
        expected = row.get("sha256")
        if expected and actual != expected.lower():
            raise ValueError(f"Portrait data SHA-256 differs from its save receipt: {identifier}")
        inputs.append([identifier, actual])
    return inputs


@contextmanager
def work_directory(parent, prefix):
    parent = native_path(parent).resolve()
    work = parent / f"{prefix}-{uuid4().hex}"
    work.mkdir()
    try:
        yield work
    finally:
        if work.resolve().parent == parent:
            shutil.rmtree(work)


def toolchain(lslib):
    divine, library = assets.resolve_lslib(lslib)
    assets.run(game_tools.command(library, "probe"))
    return divine, library


def snapshot_inputs(args):
    if not args.snapshot:
        if args.details or args.portraits or args.save or args.host_paks or args.module_order:
            raise ValueError("Supply the prepared campaign snapshot and its matching save metadata for campaign artwork")
        return {}, []
    if not args.module_order:
        raise ValueError("Supply the same save's converted meta.lsx with --module-order")
    snapshot = read_object(args.snapshot)
    session = snapshot.get("sessionId", "")
    if (snapshot.get("schemaVersion") != 1 or not isinstance(session, str)
            or not session.startswith("save:") or not assets.uuid(session[5:])
            or not isinstance(snapshot.get("party"), list) or not snapshot["party"]):
        raise ValueError("Use a campaign snapshot produced from a BG3 save by Camp Atlas")
    profile = ET.parse(args.module_order).find(".//node[@id='MetaData']")
    if profile is not None:
        recorded = assets.properties(profile).get("GameSessionID")
        if recorded and assets.uuid(recorded) != assets.uuid(session[5:]):
            raise ValueError("The supplied meta.lsx is from another campaign")
    avatars = {key for value in snapshot.get("customAvatarIds", []) if (key := assets.uuid(value))}
    details = []
    for path in args.details:
        try:
            document = read_object(path)
            actual = document.get("gameSessionId")
            party = document.get("party")
            if (document.get("schemaVersion") != 1 or not assets.uuid(document.get("sessionId"))
                    or not isinstance(party, list) or not all(isinstance(row, dict) for row in party)):
                raise ValueError("expected a Camp Atlas live detail or repertoire snapshot")
            matched = (assets.uuid(actual) == assets.uuid(session[5:]) if actual else
                       bool(avatars.intersection(assets.uuid(row.get("id")) for row in party)))
            if not matched:
                raise ValueError("campaign identity could not be confirmed")
            if details and assets.uuid(details[0]["sessionId"]) != assets.uuid(document["sessionId"]):
                raise ValueError("exporter session differs from the first included live input")
        except (OSError, ValueError) as error:
            print(f"Skipping optional live input {path.name}: {error}", flush=True)
            continue
        details.append(document)
    return snapshot, details


def art_input(document):
    members = []
    for member in assets.members_of(document):
        identity = [member.get(field) for field in ("id", "originTemplateId", "portraitIcon", "portraitIconKeys")]
        inventory = [[row.get(field) for field in ("templateId", "statsId", "icon")]
                     for row in assets.items_of(member, False)]
        classes = [row.get("name") for row in member.get("classes", [])]
        members.append([identity, inventory, classes])
    effects = [[kind, row.get("id"), row.get("origin"), row.get("icon")]
               for kind, row in (*assets.effects_of(document), *assets.repertoire_effects(document))]
    return [members, effects]


def current_regions(snapshot, details):
    for document in (snapshot, *details):
        yield document.get("region")
        for member in document.get("party", []):
            if isinstance(member, dict):
                yield member.get("region")


def asset_files(catalog):
    yield from catalog["icons"].values()
    yield from catalog["portraits"].values()
    yield from (row["image"] for row in catalog["ui"]["components"].values())
    yield from (row["file"] for row in catalog["ui"]["fonts"].values())


def map_files(entry):
    for layer in entry["layers"]:
        yield layer["image"]
        for level in layer.get("detailTiles", {}).get("levels", []):
            yield from (name for name in level["tiles"] if name is not None)


def files_ready(cache, files):
    for name in set(files):
        match = FILE_NAME.fullmatch(name) if isinstance(name, str) else None
        if not match:
            return False
        path = cache / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        if not assets.digest(path).startswith(match[1]):
            return False
    return True


def publish(stage, cache, catalog, files):
    files = set(files)
    if not files or not files_ready(stage, files):
        raise ValueError("The prepared catalog references an incomplete artwork file set")
    for name in files:
        source, dest = stage / name, cache / name
        if files_ready(cache, (name,)):
            continue
        source.replace(dest)
    entry = stage / "index.json"
    save_json(entry, catalog)
    entry.replace(cache / "index.json")


def collect_mods(args, root, requested):
    if args.host_paks:
        return assets.host_pak_hashes(args.host_paks)
    packages = assets.Packages(args.divine, args.lslib, root)
    selected = assets.select_mods(packages, args.mods, requested, [], None)
    return {path.name.casefold(): assets.digest(path) for path in selected}


def asset_package_inputs(args, *, needs_mods):
    paths = [*assets.shipped_packages(args.data), args.data / "Localization/English.pak"]
    if needs_mods:
        paths.extend(args.mods.glob("*.pak"))
    return signed_files(paths)


def prepare_assets(args, snapshot, details, base_files):
    cache = args.assets_cache
    with work_directory(cache, "prepare") as stage:
        requested = assets.module_order(args.module_order)
        needs_mods = any(row["Folder"].casefold() not in assets.BUILTIN_MODULES for row in requested)
        host = collect_mods(args, stage, requested)
        portrait_files = portrait_inputs(args.portraits) if args.portraits else []
        mod_files = []
        if needs_mods:
            needs_exporter = exporter_dependency((row["UUID"], row["Folder"]) for row in requested)
            for path in sorted(args.mods.glob("*.pak")):
                state = file_state(path)
                if not needs_exporter and state[1] is not None and is_bundled_exporter(path, state[3]):
                    if file_state(path) != state:
                        raise ValueError(f"Installed package changed while checking artwork inputs: {path.name}")
                    continue
                mod_files.append(state)
        key = signature("assets", ASSET_RECIPE, base_files, mod_files, host,
                        snapshot.get("sessionId"), art_input(snapshot), [art_input(document) for document in details],
                        args.module_order.read_text(encoding="utf-8-sig") if args.module_order else None, portrait_files)
        try:
            catalog = read_object(cache / "index.json")
            if catalog["version"] == 1 and catalog.get(STAMP) == key:
                files = list(asset_files(catalog))
                if files and files_ready(cache, files):
                    print("Reusing native HUD, item data, and icon catalog.", flush=True)
                    return catalog
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

        inputs = stage / "inputs"
        inputs.mkdir()
        host_path = inputs / "host-paks.json"
        save_json(host_path, {"packages": [{"name": name, "sha256": digest} for name, digest in host.items()]})
        snapshot_path = inputs / "snapshot.json"
        save_json(snapshot_path, snapshot)
        live_paths = []
        for index, document in enumerate(details):
            path = inputs / f"live-{index}.json"
            save_json(path, document)
            live_paths.append(path)
        build_args = argparse.Namespace(data=args.data, mods=args.mods, divine=args.divine, lslib=args.lslib,
                                        cache=stage, snapshot=snapshot_path, details=live_paths, portraits=args.portraits,
                                        module_order=args.module_order, host_paks=host_path, item_details=bool(snapshot),
                                        equipment_only=False, icon_key=[], stat_id=[], worn_audit=None)
        stages = (("Resolving installed icons, portraits, and item details", assets.build),
                  ("Extracting the native keyboard HUD", hud.assemble),
                  ("Resolving localized class, ability, and spell descriptions", descriptions.add_descriptions),
                  ("Resolving item gameplay effects and use actions", items.build_catalog))
        try:
            package_inputs = asset_package_inputs(args, needs_mods=needs_mods)
        except OSError:
            # Filesystems without stable file identity keep stage-local reads.
            package_inputs = None
        with work_directory(stage, "assets") if package_inputs is not None else nullcontext() as shared:
            packages = assets.Packages(args.divine, args.lslib, shared, reuse_lists=True) if shared else None
            for label, build in stages:
                print(label + "…", flush=True)
                if build != assets.build:
                    build_args.details = [snapshot_path, *live_paths]
                options = {"allow_missing_ui_mods": True} if build == hud.assemble else {}
                with nullcontext(shared) if shared else work_directory(stage, "assets") as work:
                    try:
                        build(build_args, work, packages=packages, **options)
                    except (OSError, RuntimeError, ValueError, KeyError, ET.ParseError) as error:
                        raise ValueError(f"{label}: {error}") from error
            if shared and asset_package_inputs(args, needs_mods=needs_mods) != package_inputs:
                raise ValueError("Installed game packages changed while preparing artwork. Run setup again.")
        catalog = read_object(stage / "index.json")
        catalog[STAMP] = key
        publish(stage, cache, catalog, asset_files(catalog))
        for mod in catalog["modules"]:
            if mod["status"] != "host-sha256":
                print(f"Mod assets unavailable for {mod['folder']}: {mod['status']}", flush=True)
        return catalog


def atlas_index(cache, *, migrate=False):
    try:
        catalog = read_object(cache / "index.json")
        if catalog.get("version") != 1 or not isinstance(catalog.get("regions"), dict):
            raise ValueError(f"Invalid atlas catalog: {cache / 'index.json'}")
    except FileNotFoundError:
        return {"version": 1, "regions": {}}
    except ValueError:
        if not migrate:
            raise
        print(f"Rebuilding the unreadable local atlas index in {cache}.", flush=True)
        return {"version": 1, "regions": {}}
    if migrate and remove_terrain_layers(catalog):
        with work_directory(cache, "migrate") as work:
            updated = work / "index.json"
            save_json(updated, catalog)
            updated.replace(cache / "index.json")
    return catalog


def prepare_region(args, region, mod_package, *, locked_catalog=None):
    cache = args.atlas_cache
    if region in MAPS:
        sources = [args.data / "Gustav.pak", args.data / "VirtualTextures.pak",
                   *sorted(args.data.glob("VirtualTextures_*.pak"))]
    else:
        if mod_package is None:
            raise ValueError("The checkpoint's exact installed Act Two Expansion PAK could not be verified")
        sources = [mod_package]
    source_states = [file_state(path) for path in sources]
    key = signature("map", region, source_states, args.tool_files)
    with assets.catalog_update(cache) if locked_catalog is None else nullcontext():
        catalog = atlas_index(cache, migrate=True) if locked_catalog is None else locked_catalog
        previous = catalog["regions"].get(region)
        try:
            if (locked_catalog is None and previous and previous.get(STAMP) == key and
                    calibrated(previous) and files_ready(cache, map_files(previous))):
                print(f"Reusing prepared map {region}.", flush=True)
                return key
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        print(f"Preparing area {region} with its authored map calibration…", flush=True)
        with work_directory(cache, "prepare") as stage:
            if region in MAPS:
                native.write_native(args.divine, args.data, args.lslib, stage, [region])
            else:
                expansion.build(args.divine, mod_package, args.lslib, stage)
            entry = atlas_index(stage)["regions"][region]
            if not calibrated(entry):
                raise ValueError("The local area could not be calibrated")
            if locked_catalog is not None and not region_preparation.native_overviews(stage, region, entry):
                raise ValueError("The local area is missing an original base-game map")
            if all(state[1] is not None for state in source_states) and (
                    [file_state(path) for path in sources] != source_states):
                raise ValueError("Installed game packages changed while preparing the map. Run setup again.")
            entry[STAMP] = key
            catalog["regions"][region] = entry
            publish(stage, cache, catalog, map_files(entry))
    return key


def calibrated(entry):
    return bool(entry["layers"]) and all(
        layer.get("kind") == "game-art" and len(layer["worldToPixel"]) == 6
        and all(math.isfinite(value) for value in layer["worldToPixel"])
        for layer in entry["layers"]
    )


def prepare_overlay(args, snapshot, map_key):
    if snapshot.get("savedTimeSource") != "embedded":
        print("Saved exploration needs a Rivington checkpoint with an embedded save timestamp.", flush=True)
        return
    expected = {"saveSessionId": snapshot["sessionId"], "region": snapshot["region"],
                "sequence": snapshot["sequence"], "savedAt": snapshot["savedAt"]}
    story_library = args.lslib / "LSLib.dll"
    key = signature("overlay", file_state(args.save), file_state(args.data / "Localization/English.pak"),
                    expected, map_key, content_signatures([Path(overlays.__file__), HERE / "assets/item_details.py"]))
    root = args.atlas_cache / "saved-overlays"
    try:
        catalog = read_object(root / "index.json")
        for overlay in catalog["overlays"]:
            if (overlay.get(STAMP) == key and overlay.get("layerId") == overlays.LAYER
                    and all(overlay[name] == value for name, value in expected.items())
                    and files_ready(root, [overlay["fog"]["image"]] if "fog" in overlay else [])):
                print("Reusing saved Rivington exploration and pins.", flush=True)
                return
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    print("Reading saved Rivington exploration and visible pins…", flush=True)
    overlay = overlays.write_overlay(args.save, args.divine, args.data, args.atlas_cache, expected=expected,
                                     preparation=key, lslib=story_library)
    print(f"Saved Rivington overlay: {len(overlay['markers'])} supported pins, "
          f"exploration {'available' if 'fog' in overlay else 'disabled in the save'}.", flush=True)


def tool_signatures(divine, library):
    return [
        content_signatures([divine, library / "LSLib.dll", Path(game_tools.__file__), *game_tools.dependency_files()]),
        sys.version_info[:3], pillow_version,
    ]


def map_tool_signatures(tools):
    return [*tools, content_signatures(HERE / "atlas" / name for name in
            ("build_atlas.py", "build_native_atlas.py", "build_expansion_atlas.py"))]


def prepare_missing_region(args):
    region, cache = args.missing_region, args.atlas_cache
    if region not in MAPS:
        raise ValueError("Only original base-game regions can be prepared during play")
    protected = (args.data.parent, args.mods.parent, args.lslib, args.assets_cache)
    if any(cache.is_relative_to(path) for path in protected):
        raise ValueError("Choose a private map cache outside the game installation, Mods, item artwork and LSLib")
    if not (args.assets_cache / "index.json").is_file():
        raise ValueError("The installed item artwork cache is unavailable")
    cache.mkdir(parents=True, exist_ok=True)
    with ExitStack() as writer:
        try:
            writer.enter_context(assets.catalog_update(cache))
        except ValueError:
            return region_preparation.BUSY
        path = cache / region_preparation.RETRY_FILE
        try:
            records = read_object(path)
        except (OSError, ValueError):
            records = {}
        attempts, after = region_preparation.retry_record(records, region)
        if after > time.time() or attempts == len(region_preparation.RETRY_DELAYS):
            return region_preparation.BUSY

        def save_records():
            with work_directory(cache, "region-state") as stage:
                save_json(stage / path.name, records)
                (stage / path.name).replace(path)

        attempts += 1
        try:
            catalog = atlas_index(cache)
            entry = catalog["regions"].get(region)
            if (region_preparation.native_overviews(cache, region, entry) and
                    files_ready(cache, map_files(entry))):
                return 0
            records[region] = {"attempts": attempts, "retryAt": time.time() + region_preparation.CLAIM_SECONDS,
                               "running": True}
            save_records()
            args.divine, args.lslib = toolchain(args.lslib)
            args.tool_files = map_tool_signatures(tool_signatures(args.divine, args.lslib))
            prepare_region(args, region, None, locked_catalog=catalog)
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError, ET.ParseError):
            records[region] = {"attempts": attempts, "retryAt": time.time() + region_preparation.RETRY_DELAYS[attempts - 1]}
            save_records()
            raise
        del records[region]
        save_records()
        return 0


def prepare(args):
    snapshot, details = snapshot_inputs(args)
    args.divine, args.lslib = toolchain(args.lslib)
    tools = tool_signatures(args.divine, args.lslib)
    args.tool_files = map_tool_signatures(tools)
    asset_sources = (
        "build_assets.py", "build_ui_assets.py", "build_descriptions.py", "build_item_effects.py",
        "item_details.py", "effect_descriptions.py", "item_gameplay_effects.py", "item_effect_terms.py",
        "item_spell_effects.py",
    )
    asset_tools = content_signatures([HERE / "exporter_identity.py", *(HERE / "assets" / name for name in asset_sources)])
    base_files = [file_state(path) for path in (*assets.shipped_packages(args.data), args.data / "Localization/English.pak")]
    observed = list(dict.fromkeys(level for level in current_regions(snapshot, details) if isinstance(level, str) and level))
    regions = list(dict.fromkeys([*args.region, *(level for level in observed if level in REGIONS)]))
    unavailable = ["Rivington Outskirts" if level == "CHI_AcrossTheRiver" else level
                   for level in observed if level not in REGIONS]
    if unavailable:
        print(f"Original map preparation is unavailable for {', '.join(unavailable)}. Party and item views remain available.",
              flush=True)
    if args.assets_cache == args.atlas_cache:
        raise ValueError("Use separate --assets-cache and --atlas-cache directories")
    for output in (args.assets_cache, args.atlas_cache):
        if any(output == protected or protected in output.parents for protected in (args.data, args.mods, args.lslib)):
            raise ValueError("Choose private cache directories outside the game Data, Mods and LSLib folders")
        output.mkdir(parents=True, exist_ok=True)
    with assets.catalog_update(args.atlas_cache):
        atlas_index(args.atlas_cache, migrate=True)
    with assets.catalog_update(args.assets_cache):
        catalog = prepare_assets(args, snapshot, details, [*base_files, *tools, asset_tools])
    mod_package = next((args.mods / row["package"] for row in catalog["modules"]
                        if row.get("uuid") == expansion.MODULE.rsplit("_", 1)[1] and row["status"] == "host-sha256"), None)
    if mod_package and assets.digest(mod_package) != next(row["sha256"] for row in catalog["modules"]
                                                       if row.get("package") == mod_package.name):
        mod_package = None
    failed = []
    map_keys = {}
    for region in regions:
        try:
            map_keys[region] = prepare_region(args, region, mod_package)
        except (OSError, RuntimeError, ValueError, KeyError, ET.ParseError) as error:
            failed.append(f"{region}: {error}")
    if args.save and snapshot.get("region") == overlays.REGION and overlays.REGION in map_keys:
        try:
            prepare_overlay(args, snapshot, map_keys[overlays.REGION])
        except (OSError, RuntimeError, ValueError, KeyError, ET.ParseError) as error:
            failed.append(f"Saved Rivington overlay: {error}")
    if failed:
        raise ValueError("Some artwork could not be prepared. Completed work can be reused on retry.\n" + "\n".join(failed))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="Installed BG3 Data directory")
    parser.add_argument("--lslib", type=Path, required=True, help="Extracted LSLib release or its Packed directory")
    parser.add_argument("--pwsh", help=argparse.SUPPRESS)
    parser.add_argument("--mods", type=Path, default=assets.MODS, help="Player's BG3 Mods directory")
    parser.add_argument("--assets-cache", type=Path, required=True, help="Private native HUD/item artwork cache")
    parser.add_argument("--atlas-cache", type=Path, required=True, help="Private area map cache")
    parser.add_argument("--snapshot", type=Path, help="Prepared campaign snapshot JSON")
    parser.add_argument("--module-order", type=Path, help="Converted meta.lsx from the same save")
    parser.add_argument("--portraits", type=Path, help="That campaign's portrait receipt")
    parser.add_argument("--host-paks", type=Path, help="That campaign's verified PAK SHA-256 receipt")
    parser.add_argument("--details", type=Path, action="append", default=[], help="Matching live detail/repertoire JSON, repeatable")
    parser.add_argument("--region", choices=REGIONS, action="append", default=[], help="Additional supported area, repeatable")
    parser.add_argument("--missing-region", choices=MAPS, help="Prepare only one missing base-game area without reading saves or mods")
    parser.add_argument("--save", type=Path, help="Original .lsv for the selected Rivington checkpoint overlay")
    args = parser.parse_args(argv)
    for name in ("data", "lslib", "mods", "assets_cache", "atlas_cache", "snapshot",
                 "module_order", "portraits", "host_paks", "save"):
        if value := getattr(args, name):
            setattr(args, name, native_path(value).resolve())
    args.details = [native_path(path) for path in args.details]
    try:
        if args.missing_region:
            if any((args.region, args.snapshot, args.details, args.module_order, args.portraits, args.host_paks, args.save)):
                parser.error("--missing-region cannot be combined with campaign or additional region inputs")
            return prepare_missing_region(args)
        prepare(args)
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError, ET.ParseError) as error:
        print(f"Camp Atlas artwork preparation: {error}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
