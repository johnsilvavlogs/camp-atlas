"""Import the active party from one local BG3 save into Camp Atlas."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import dist, isfinite
import os
import re
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4
import xml.etree.ElementTree as ET

if __package__:
    from .newage import ABILITIES, SLOTS, NewAge, owner_links
    from ..path_support import display_path, native_path
else:
    here = Path(__file__).resolve().parent
    sys.path[:0] = [str(here), str(here.parents[1])]
    from newage import ABILITIES, SLOTS, NewAge, owner_links
    from companion.path_support import display_path, native_path


HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
CACHE = HERE / "cache" / "snapshot.json"
DIVINE = WORKSPACE / "tools" / "ExportTool-v1.19.5" / "Packed" / "Tools" / "Divine.exe"
STORY = (Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
         / "Larian Studios" / "Baldur's Gate 3" / "PlayerProfiles" / "Public" / "Savegames" / "Story")
GAME_DATA = (Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
             / "Steam" / "steamapps" / "common" / "Baldurs Gate 3" / "Data")
MODS = STORY.parents[3] / "Mods"
BUILT_IN_MODULES = {"shared", "shareddev", "gustav", "gustavdev", "gustavx", "honour"}
LOCA_ENTRY = struct.Struct("<64sHI")
MOD_RESOURCE = (r"(?i)^(?:Public/[^/]+/ClassDescriptions/[^/]+\.lsx|"
                r"(?:Mods/[^/]+/)?Localization/English/[^/]+\.(?:loca|xml))$")


def attributes(node):
    return {field.get("id"): field.get("value", field.get("handle")) for field in node.findall("attribute")}


def divine_run(divine, action, source, output, *options):
    # .NET normalizes package member separators on ordinary absolute paths.
    # An extended Windows path disables that normalization inside Divine.
    result = subprocess.run([str(divine), "-g", "bg3", "-a", action, "-s", str(display_path(source)),
                             "-d", str(display_path(output)), *options], capture_output=True, timeout=30)
    if result.returncode:
        detail = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
        raise ValueError(f"Divine {action} failed ({result.returncode}). {detail}")


def extract(divine, source, output, pattern):
    divine_run(divine, "extract-package", source, output, "-x", pattern, "--use-regex")


def read_metadata(scratch, divine):
    xml = scratch / "meta.lsx"
    divine_run(divine, "convert-resource", scratch / "meta.lsf", xml)
    metadata = ET.parse(xml).find("./region/node/children/node[@id='MetaData']")
    if metadata is None:
        raise ValueError("Missing embedded save metadata")
    return metadata


def embedded_time(metadata):
    seconds = int(metadata["SaveTime"])
    moment = datetime.fromtimestamp(seconds, timezone.utc)
    if moment.year < 2023:
        raise ValueError("Invalid embedded save time")
    return moment


def newest_matching_save(divine, scratch, key, wanted_id, *, story=None, log=sys.stdout):
    candidates = sorted(native_path(story or STORY).rglob("*.lsv"))
    probe = scratch / "candidates"
    probe.mkdir()

    def check(candidate):
        index, save = candidate
        work = probe / str(index)
        work.mkdir()
        try:
            extract(divine, save, work, r"^meta\.lsf$")
            fields = attributes(read_metadata(work, divine))
            if (fields.get(key) or "").lower() != wanted_id:
                return None, False
            return (embedded_time(fields), save), False
        except (OSError, ValueError, KeyError, TypeError, OverflowError, ET.ParseError,
                subprocess.TimeoutExpired):
            return None, True

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(check, enumerate(candidates)))
    errors = sum(failed for _, failed in results)
    if errors:
        print(f"Could not read embedded metadata or save time for {errors} of {len(candidates)} saves.",
              file=sys.stderr)
    matches = [candidate for candidate, _ in results if candidate is not None]
    if not matches:
        raise ValueError(f"No local save with a valid embedded timestamp and {key} {wanted_id}")
    moment, save = max(matches)
    print(f"Selected {save.parent.name}/{save.name} from {len(matches)} matching saves"
          f" ({len(candidates)} inspected).", file=log, flush=True)
    return save, moment


def positions(values):
    if isinstance(values, (list, tuple)) and len(values) == 3 and all(
            type(v) in (float, int) and isfinite(v) for v in values):
        return tuple(values)
    return None


def unique_records(entries):
    entries = list(entries)
    counts = Counter(key for key, _ in entries)
    return {key: entry for key, entry in entries if key and counts[key] == 1}


def factory_data(globals_xml, region, factory):
    container = globals_xml.find(f"./region[@id='{region}']/node/children/node[@id='{factory}']")
    if container is None:
        return {}
    creators = container.findall("children/node[@id='Creators']/children/node")
    objects = container.findall(f"children/node[@id='{region}']/children/node")
    if len(creators) != len(objects):
        return {}
    pairs = zip(map(attributes, creators), objects, strict=True)
    return unique_records(((creator.get("Entity") or "").lower(), (creator, attributes(obj), obj))
                          for creator, obj in pairs)


def factory_position(record):
    try:
        return positions(tuple(map(float, (record.get("Translate") or "").split())))
    except ValueError:
        return None


def set_saved_location(member, record, position):
    # CharacterFactory.Level is the actor's world. SaveInfo.Level is an integer character level.
    region = (record.get("Level") or "").strip()
    member["region"] = region or None
    if region and position:
        member.update(zip(("x", "y", "z"), position, strict=True))


def match_active_characters(summary, active, characters, levels, experience):
    # Compare all active worlds, using the full 3D position across both serialized sources.
    candidates = []
    for entity_id, entity in active.items():
        if entity_id not in characters:
            continue
        creator, record, node = characters[entity_id]
        if translated := factory_position(record):
            level = struct.unpack("<i", levels[entity])[0] if entity in levels else None
            xp = struct.unpack_from("<i", experience[entity])[0] if entity in experience else None
            candidates.append(((entity_id, entity, creator, record, node), translated, level, xp))

    matches = []
    for saved in summary:
        position = positions(saved.get("Position"))
        level = saved.get("Level")
        xp = saved.get("Experience Points (Total)")
        matched = [candidate for candidate, translated, actor_level, actor_xp in candidates
                   if position is not None and dist(translated, position) < 0.001
                   and (type(level) is not int or actor_level is None or actor_level == level)
                   and (type(xp) is not int or actor_xp is None or actor_xp == xp)]
        matches.append(matched[0] if len(matched) == 1 else None)

    counts = Counter(match[0] for match in matches if match)
    return [match if match and counts[match[0]] == 1 else None for match in matches]


def roster_ids(roster):
    preferred = {}
    for _, (entity_id, _, creator, record, _), _ in roster:
        root_id = creator.get("UUID")
        if not root_id and creator.get("TemplateType") == "1":
            root_id = record.get("CurrentTemplate")
        preferred[entity_id] = (root_id or entity_id).lower()
    counts = Counter(preferred.values())
    # A reused template/root GUID cannot replace a character's unique saved identity.
    return {
        entity_id: (root_id if counts[root_id] == 1 and (root_id not in preferred or root_id == entity_id)
                    else entity_id)
        for entity_id, root_id in preferred.items()
    }


def localization(path, handles):
    if not handles:
        return {}
    size = path.stat().st_size
    with path.open("rb") as source:
        magic, count, text_start = struct.unpack("<4sII", source.read(12))
        if magic != b"LOCA" or text_start != 12 + count * LOCA_ENTRY.size or text_start > size:
            raise ValueError("Invalid game localization table")
        matches = {}
        offset = text_start
        for raw_handle, _, length in struct.iter_unpack(LOCA_ENTRY.format, source.read(text_start - 12)):
            if raw_handle.rstrip(b"\x00") in handles:
                matches[raw_handle.rstrip(b"\x00")] = (offset, length)
            offset += length
        if offset != size:
            raise ValueError("Invalid game localization text block")
        labels = {}
        for raw_handle, (offset, length) in matches.items():
            source.seek(offset)
            text = source.read(length).rstrip(b"\x00").decode("utf-8").strip()
            if text and text.isprintable():
                labels[raw_handle.decode("ascii")] = text
        return labels


def identify_mod_packages(divine, scratch, mods):
    def identify(package):
        index, archive = package
        target = scratch / f"m{index}"
        try:
            extract(divine, archive, target, r"(?i)^Mods/[^/]+/meta\.lsx$")
            return [(archive, target, attributes(entry)) for meta in target.glob("Mods/*/meta.lsx")
                    for entry in ET.parse(meta).findall(".//node[@id='ModuleInfo']")]
        except (OSError, ValueError, ET.ParseError, subprocess.TimeoutExpired):
            return []

    packages = sorted(mods.glob("*.pak"))
    installed = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for descriptions in pool.map(identify, enumerate(packages)):
            for archive, target, details in descriptions:
                if identifier := details.get("UUID"):
                    installed.setdefault(identifier.lower(), []).append((archive, target, details))
    return installed


def extract_mod_resources(divine, archives):
    def read(package):
        archive, target = package
        try:
            extract(divine, archive, target, MOD_RESOURCE)
            return target
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"Could not read labels from {archive.name}: {exc}", file=sys.stderr)
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        return [root for root in pool.map(read, archives.items()) if root is not None]


def saved_mod_resources(divine, scratch, modules):
    if not modules:
        return []
    installed = identify_mod_packages(divine, scratch, native_path(MODS))
    archives = {}
    for module in modules:
        matches = installed.get((module.get("UUID") or "").lower(), [])
        exact = [candidate for candidate in matches if candidate[2].get("Version64") == module.get("Version64")]
        candidates = exact or matches
        if len(candidates) == 1:
            archive, target, _ = candidates[0]
            archives[archive] = target
    return extract_mod_resources(divine, archives)


def class_definitions(divine, data, scratch, mod_roots):
    archive = data / "Shared.pak"
    if archive.is_file():
        extract(divine, archive, scratch, r"^Public/Shared(?:Dev)?/ClassDescriptions/ClassDescriptions\.lsx$")
    definitions = {}
    for root in (scratch, *mod_roots):
        for source in sorted((root / "Public").glob("*/ClassDescriptions/*.lsx")):
            for node in ET.parse(source).getroot().iter("node"):
                if node.get("id") == "ClassDescription":
                    fields = attributes(node)
                    if fields.get("UUID") and fields.get("Name"):
                        definitions[fields["UUID"]] = fields
    return definitions


def labels_for(divine, data, scratch, mod_roots, handles):
    needed = {handle.encode("ascii") for handle in handles if handle and handle.isascii()}
    if not needed:
        return {}
    labels = {}
    archive = data / "Localization" / "English.pak"
    if archive.is_file():
        extract(divine, archive, scratch, r"^Localization/English/english\.loca$")
        labels.update(localization(scratch / "Localization" / "English" / "english.loca", needed))
    for root in mod_roots:
        for pattern in ("Localization/English/*", "Mods/*/Localization/English/*"):
            for source in sorted(root.glob(pattern)):
                try:
                    if source.suffix.lower() == ".loca":
                        labels.update(localization(source, needed))
                    elif source.suffix.lower() == ".xml":
                        for entry in ET.parse(source).getroot().iter("content"):
                            handle = entry.get("contentuid")
                            if handle in handles:
                                label = "".join(entry.itertext()).strip()
                                if label and label.isprintable():
                                    labels[handle] = label
                except (OSError, ValueError, ET.ParseError, struct.error) as exc:
                    print(f"Could not read localization from {source.name}: {exc}", file=sys.stderr)
    return labels


def portrait_icon(icons):
    for icon in icons:
        if icon == "CustomIconSet":
            continue
        alias = re.fullmatch(r"[0-9a-fA-F-]{36}-.*\(([^()]+)\)", icon)
        return alias.group(1) if alias else icon
    return None


def item_id(entity_id, items):
    creator, _, _ = items.get(entity_id, ({}, {}, None))
    return creator.get("UUID") or entity_id


def carried_items(owner_id, containers, equipped):
    found = {}
    seen = {owner_id}

    def visit(current, parent=None):
        for primary, entries in containers.get(current, ()):
            if not primary:
                continue
            for _, item in sorted(entries):
                if item in seen or item in equipped:
                    continue
                seen.add(item)
                found[item] = parent
                visit(item, item)

    visit(owner_id)
    return found


def write_portraits(output, portraits):
    output = native_path(output)
    output.mkdir(parents=True, exist_ok=True)
    catalog = {}
    for identifier, (member, data) in portraits.items():
        filename = member["portraitFile"]
        path = output / filename
        if path.is_file():
            if sha256(path.read_bytes()).hexdigest() != member["portraitSha256"]:
                raise ValueError(f"Unexpected bytes in existing portrait {path}")
        else:
            with path.open("xb") as stream:
                stream.write(data)
        catalog[identifier] = {
            "name": member.get("name"), "path": str(display_path(path.resolve())), "bytes": len(data),
            "sha256": member["portraitSha256"], "source": "Globals.lsf/NewAge/CharacterCreationCustomIconComponent",
        }
    (output / "portraits.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8")


def enrich(snapshot, summary, globals_xml, divine, data, scratch, modules=(), camp_ids=(),
           portraits=None, *, mod_roots=None, custom_ids=None):
    data_node = globals_xml.find("./region[@id='NewAge']/node/attribute[@id='NewAge']")
    if data_node is None:
        return
    ecs = NewAge(data_node.get("value"))
    names = ecs.rows("game.character_creation.v1.CharacterCreationStatsComponent", 88)
    health = ecs.rows("game.stats.v0.HealthComponent", 32)
    stats = ecs.rows("game.stats.v3.StatsComponent", 36)
    levels = ecs.rows("game.stats.v0.LevelComponent", 4)
    experience = ecs.rows("game.experience.v0.ExperienceComponent", 12)
    classes = ecs.rows("game.stats.v0.ClassesComponent", 16)
    display = ecs.rows("game.display_names.v2.Component", 40)
    characters = factory_data(globals_xml, "Characters", "CharacterFactory")
    items = factory_data(globals_xml, "Items", "ItemFactory")
    ecs_entities = unique_records((ecs.entity_id(entity), entity) for entity in levels)
    active_rows = [(ecs.entity_id(entity), entity) for entity in ecs.rows("game.v0.PlayerComponent", 1)]
    active_ids = {entity_id for entity_id, _ in active_rows}
    connected = match_active_characters(summary, unique_records(active_rows), characters, levels, experience)
    roster = []
    for member, saved, candidate in zip(snapshot["party"], summary, connected, strict=True):
        if candidate:
            set_saved_location(member, candidate[3], positions(saved.get("Position")))
            roster.append((member, candidate, saved))
    camp_options = {}
    for entity_id, (ids, record, node) in characters.items():
        template = ids.get("TemplateID")
        entity = ecs_entities.get(entity_id)
        if (entity is not None and entity_id not in active_ids and template in camp_ids
                and ids.get("TemplateType") == "1" and template == record.get("CurrentTemplate")):
            camp_options.setdefault(template, []).append((entity_id, entity, ids, record, node))

    for template in sorted(camp_options):
        candidates = camp_options[template]
        if len(candidates) != 1:
            continue
        candidate = candidates[0]
        record = candidate[3]
        member = {"id": template, "level": struct.unpack("<i", levels[candidate[1]])[0]}
        set_saved_location(member, record, factory_position(record))
        snapshot.setdefault("camp", []).append(member)
        roster.append((member, candidate, {}))

    member_ids = roster_ids(roster)
    for member, candidate, _ in roster:
        member["id"] = member_ids[candidate[0]]

    if mod_roots is None:
        mod_roots = saved_mod_resources(divine, scratch, modules)
    definitions = class_definitions(divine, data, scratch, mod_roots)
    containers = ecs.inventory_containers()
    equipment = ecs.equipment({candidate[0]: candidate[1] for _, candidate, _ in roster}, containers)
    icon_rows = ecs.rows("game.icons.v2.Component", 16)
    portrait_rows = ecs.rows("game.icon.v0.CharacterCreationCustomIconComponent", 16)
    inventory_data = ecs.rows("game.v0.InventoryItemDataPopulatedComponent", 1)
    camp_supplies = ecs.rows("game.camp.v0.SupplyComponent", 4)
    template_rows = ecs.rows("game.templates.v0.TemplateComponent", 24)
    stack_members = ecs.rows("game.inventory.v0.StackMemberComponent", 8)
    counts = ecs.stack_counts()
    native_wearers = {ecs.entity_id(item): ecs.entity_ref(struct.unpack("<Q", row)[0])
                      for item, row in ecs.rows("game.inventory.v0.WieldingComponent", 8).items()}

    def item_record(entity_id, slot=None, parent=None):
        entity = ecs.entity_indices.get(entity_id)
        if entity is None or (entity_id not in items and entity not in inventory_data):
            return None
        _, details, _ = items.get(entity_id, ({}, {}, None))
        entry = {"id": item_id(entity_id, items), "entityId": entity_id, "source": "save"}
        template = details.get("CurrentTemplate")
        if not template and entity in template_rows:
            template = ecs.string(template_rows[entity])
        if template:
            entry["templateId"] = template
        if stats_id := details.get("Stats"):
            entry["statsId"] = stats_id
        if icons := ecs.icons(icon_rows.get(entity)):
            entry["icon"] = icons[0]
        if entity_id in counts:
            if counts[entity_id] is not None:
                entry["count"] = counts[entity_id]
        elif entity not in stack_members:
            entry["count"] = 1
        if slot is not None:
            entry["slot"] = slot
        if parent is not None:
            entry["containerId"] = item_id(parent, items)
        if any(primary for primary, _ in containers.get(entity_id, ())):
            entry["isContainer"] = True
        if entity in camp_supplies and struct.unpack("<i", camp_supplies[entity])[0] > 0:
            entry["isCampSupply"] = True
        return entry
    class_ids = {identifier: fields["Name"] for identifier, fields in definitions.items()}
    class_handles = {fields["Name"]: fields.get("DisplayName") for fields in definitions.values()}
    display_queue = []
    positions_by_item = Counter()
    wearer_items = {}
    reserved_equipment = set(native_wearers)
    for _, (entity_id, entity, _, _, _), _ in roster:
        reserved_equipment.update(ecs.entity_id(item) for candidates in equipment.get(entity, {}).values()
                                  for item in candidates)
        belongings = carried_items(entity_id, containers, reserved_equipment)
        wearer_items[entity] = belongings
        positions_by_item.update(belongings.keys())
    for member, (_, entity, ids, record, char_node), saved in roster:
        entries = char_node.findall("children/node[@id='StatusManager']/children/node[@id='StatusMeta']")
        status_ids = [identifier for entry in entries if (identifier := attributes(entry).get("ID"))]
        if status_ids:
            member["savedStatusIds"] = list(dict.fromkeys(status_ids))
        if template := record.get("CurrentTemplate"):
            member["templateId"] = template
        if template := ids.get("TemplateID"):
            member["originTemplateId"] = template
        icons = ecs.icons(icon_rows.get(entity))
        if icon := portrait_icon(icons):
            member["portraitIcon"] = icon
            member["portraitIconKeys"] = icons
        if entity in names and (name := ecs.string(names[entity], 56)):
            member["name"] = name
            if custom_ids is not None and saved.get("Origin") == "Generic":
                custom_ids.add(member["id"])
            if image := ecs.character_portrait(portrait_rows.get(entity)):
                digest = sha256(image).hexdigest()
                member["portraitSha256"] = digest
                if portraits is not None:
                    member["portraitFile"] = f"{UUID(member['id'])}-{digest[:12]}.webp"
                    portraits[member["id"]] = (member, image)
        else:
            display_queue.append((member, "name", ecs.display_handles(display.get(entity)), member.get("name")))
        if entity in health:
            current, maximum = struct.unpack_from("<2i", health[entity])
            if 0 <= current <= maximum and maximum > 0:
                member["hp"], member["maxHp"] = current, maximum
        if entity in stats:
            scores = struct.unpack_from("<6i", stats[entity], 8)
            if all(0 <= score <= 40 for score in scores):
                member["abilities"] = dict(zip(ABILITIES, scores, strict=True))
        if "level" in member and (decoded := ecs.classes(classes.get(entity), class_ids, member["level"])):
            member["classes"] = decoded
            saved_subclasses = {row["Main"]: row.get("Sub") for row in (saved.get("Classes") or ())}
            for row in decoded:
                subclass = row.get("subclass") or saved_subclasses.get(row["name"])
                if subclass:
                    display_queue.append((row, "subclass", [class_handles.get(subclass)], subclass))

        seen = set()
        for slot, candidates in sorted(equipment.get(entity, {}).items()):
            if len(candidates) != 1:
                continue
            item = candidates[0]
            uid = ecs.entity_id(item)
            if uid in seen:
                continue
            seen.add(uid)
            if entry := item_record(uid, slot=SLOTS[slot]):
                member.setdefault("equipment", []).append(entry)
                display_queue.append((entry, "name", ecs.display_handles(display.get(item)), entry.get("statsId")))

        for uid, parent in wearer_items.get(entity, {}).items():
            if uid in reserved_equipment or positions_by_item[uid] != 1:
                continue
            if entry := item_record(uid, parent=parent):
                member.setdefault("inventory", []).append(entry)
                handles = ecs.display_handles(display.get(ecs.entity_indices[uid]))
                display_queue.append((entry, "name", handles, entry.get("statsId")))

    # OwnerCharacter refers to a saved entity GUID. Resolve it to the roster ID.
    # Join only to another active roster entity. FollowCharacter and recruitment
    # fields do not describe ownership.
    owners = owner_links((entity_id, member["id"], record.get("OwnerCharacter"))
                         for member, (entity_id, _, _, record, _), saved in roster if saved)
    for member in snapshot["party"]:
        if owner := owners.get(member["id"]):
            member["ownerId"] = owner

    handles = {handle for _, _, options, _ in display_queue for handle in options if handle}
    labels = labels_for(divine, data, scratch, mod_roots, handles)
    for member, key, options, fallback in display_queue:
        label = next((labels[handle] for handle in options if handle in labels), fallback)
        if label:
            member[key] = label


def unpack_save(save, divine, scratch):
    extract(divine, save, scratch, r"^(SaveInfo\.json|meta\.lsf|Globals\.lsf)$")
    save_node = read_metadata(scratch, divine)
    modules = [attributes(node) for node in save_node.iter("node") if node.get("id") == "ModuleShortDesc"]
    return attributes(save_node), modules


def read_snapshot(save, divine, data, scratch, include_roster=False, portraits=None, *,
                  unpacked=None, library=None, mod_roots=None, verify_roster=False):
    metadata, modules = unpacked if unpacked is not None else unpack_save(save, divine, scratch)
    camp_ids, avatar_ids = set(), set()
    if include_roster or verify_roster:
        try:
            if __package__:
                from .camp_roster import story_roster_ids
            else:
                from camp_roster import story_roster_ids
            camp_ids, avatar_ids = story_roster_ids(save, library) if library else story_roster_ids(save)
        except (ImportError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            if verify_roster:
                raise
            print(f"Some camp or avatar data is unavailable: {exc}", file=sys.stderr)
    info = json.loads((scratch / "SaveInfo.json").read_bytes())
    summary = info["Active Party"]["Characters"]
    region = info["Current Level"]
    if not (isinstance(region, str) and region and region == metadata["Level"] and summary):
        raise ValueError("The save does not contain a consistent active-party summary")

    # SaveTime is a Unix timestamp. Older saves can be missing this field.
    try:
        moment = embedded_time(metadata)
        time_source = "embedded"
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        moment = datetime.fromtimestamp(save.stat().st_mtime, timezone.utc)
        time_source = "file-modified"
    seconds = int(moment.timestamp())
    snapshot = {"schemaVersion": 1, "sessionId": f"save:{metadata['GameSessionID']}",
                # Legacy field preserves the embedded GameID for inspection. Match campaigns by sessionId.
                "campaignId": metadata.get("GameID"), "campaignName": metadata.get("LeaderName"),
                "sequence": seconds, "region": region,
                "savedAt": moment.isoformat().replace("+00:00", "Z"),
                "savedTimeSource": time_source, "saveLabel": info["Save Name"], "party": []}
    for number, saved in enumerate(summary, 1):
        member = {"id": f"save-party-{number}", "region": None}
        if (origin := saved.get("Origin")) and origin != "Generic":
            member["name"] = origin
        if isinstance(subregion := saved.get("Subregion"), str) and subregion:
            member["subregion"] = subregion
        if type(saved.get("Level")) is int:
            member["level"] = saved["Level"]
        snapshot["party"].append(member)

    custom_ids = set() if verify_roster else None
    try:
        divine_run(divine, "convert-resource", scratch / "Globals.lsf", scratch / "Globals.lsx")
        enrich(snapshot, summary, ET.parse(scratch / "Globals.lsx").getroot(), divine, data, scratch,
               modules, camp_ids, portraits, mod_roots=mod_roots, custom_ids=custom_ids)
    except (KeyError, ValueError, ET.ParseError, struct.error) as exc:
        if verify_roster:
            raise
        print(f"Some character sheet fields are unavailable: {exc}", file=sys.stderr)
    leader = metadata.get("LeaderName")
    focus = next((m for m in snapshot["party"] if m.get("name") == leader and leader), snapshot["party"][0])
    snapshot["focusId"] = focus["id"]
    if avatar_ids:
        snapshot["liveAvatarIds"] = [m["id"] for m in snapshot["party"] if m["id"] in avatar_ids]
    if verify_roster:
        if not snapshot.get("liveAvatarIds"):
            raise ValueError("Could not verify an active avatar against the saved story roster.")
        snapshot["customAvatarIds"] = [actor for actor in snapshot["liveAvatarIds"] if actor in custom_ids]
        snapshot.setdefault("camp", [])
    if focus.get("region") == region and "subregion" in focus:
        snapshot["subregion"] = focus["subregion"]
    roster = snapshot["party"] + snapshot.get("camp", [])
    if len({m["id"] for m in roster}) != len(roster):
        raise ValueError("Duplicate saved roster member IDs")
    return snapshot


@contextmanager
def lock_snapshot_output(output, *, lock_dir=None):
    # A separate lock is necessary because os.replace changes the output's inode.
    # Keep the advisory lock file in the ignored cache so a crash only releases the lock.
    lock_dir = native_path(lock_dir or CACHE.parent)
    lock_dir.mkdir(parents=True, exist_ok=True)
    path_key = os.path.normcase(str(display_path(native_path(output).resolve()))).encode("utf-8")
    lock_path = lock_dir / f".output-{sha256(path_key).hexdigest()}.lock"
    with lock_path.open("a+b") as handle:
        try:
            if os.name == "nt":
                from msvcrt import LK_NBLCK, locking
                handle.seek(0)
                locking(handle.fileno(), LK_NBLCK, 1)
            else:
                from fcntl import LOCK_EX, LOCK_NB, flock
                flock(handle.fileno(), LOCK_EX | LOCK_NB)
        except OSError as exc:
            raise ValueError(f"Another import is writing to {output}.") from exc
        yield


def verify_previous_snapshot(output, snapshot, allow_older):
    output = native_path(output)
    try:
        previous = json.loads(output.read_bytes())
    except FileNotFoundError:
        return
    except ValueError as exc:
        raise ValueError(f"Existing output {output} is not a readable saved snapshot.") from exc
    session = previous.get("sessionId") if isinstance(previous, dict) else None
    if not isinstance(session, str) or session != snapshot["sessionId"]:
        raise ValueError(f"Existing output {output} belongs to a different or unknown game session.")
    if not allow_older:
        try:
            saved_at = datetime.fromisoformat(previous["savedAt"])
            new_saved_at = datetime.fromisoformat(snapshot["savedAt"])
            if saved_at.tzinfo is None or new_saved_at.tzinfo is None:
                raise ValueError("Save timestamp has no time zone")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Existing output {output} has no usable save timestamp.") from exc
        if saved_at > new_saved_at:
            raise ValueError(f"Existing output {output} is newer ({previous['savedAt']})"
                             f" than the matching local save ({snapshot['savedAt']}).")


def write_snapshot(snapshot, output=CACHE, *, protect=False, allow_older=False):
    output = native_path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with lock_snapshot_output(output) if protect else nullcontext():
        if protect:
            verify_previous_snapshot(output, snapshot, allow_older)
        write_json(snapshot, output)


def write_json(contents, output):
    output = native_path(output)
    with NamedTemporaryFile("w", encoding="utf-8", dir=output.parent, delete=False) as pending:
        temporary_path = Path(pending.name)
        try:
            json.dump(contents, pending, ensure_ascii=False, allow_nan=False, indent=2)
            pending.write("\n")
            pending.close()
            os.replace(temporary_path, output)
        finally:
            pending.close()
            temporary_path.unlink(missing_ok=True)


@contextmanager
def scratch_directory(parent=None):
    # Python 3.13's 0700 temporary directory ACL denies the Windows worker.
    parent = native_path(parent or CACHE.parent).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    scratch = parent / f"import-{uuid4().hex[:12]}"
    scratch.mkdir()
    try:
        yield scratch
    finally:
        resolved = scratch.resolve()
        if resolved.parent == parent and resolved == scratch:
            shutil.rmtree(resolved)


def newest_local_save(story):
    return max(native_path(story).rglob("*.lsv"), key=lambda path: (path.stat().st_mtime_ns, path),
               default=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--save", type=Path, help="use this .lsv instead of the newest locally modified save")
    selection.add_argument("--game-id", "--campaign-id", type=UUID,
                           help="filter by the exact embedded GameID (can change on later saves)")
    selection.add_argument("--session-id", type=UUID,
                           help="newest save with this embedded GameSessionID")
    parser.add_argument("--output", type=Path, help="write the snapshot to this JSON file")
    parser.add_argument("--portrait-dir", type=Path, help="export exact saved portraits and their manifest here")
    parser.add_argument("--divine", type=Path, help="path to LSLib Divine.exe")
    parser.add_argument("--game-data", type=Path, default=os.environ.get("CAMP_ATLAS_GAME_DATA") or GAME_DATA,
                        help="game Data folder for English labels")
    args = parser.parse_args()
    output = native_path(args.output or CACHE).resolve()
    identity = args.game_id or args.session_id
    if identity and output == native_path(CACHE).resolve():
        parser.error("Use --output with a separate JSON file when selecting a game or session ID.")
    if output.suffix.lower() != ".json":
        parser.error("--output must be a JSON filename.")
    configured = os.environ.get("CAMP_ATLAS_LSLIB")
    default_divine = Path(configured) / "Divine.exe" if configured else DIVINE
    divine = native_path(args.divine or default_divine).resolve()
    if not divine.is_file():
        parser.error("Divine.exe is unavailable. Use --divine to supply the LSLib tool.")
    library = divine.with_name("LSLib.dll") if args.divine or configured else None

    portraits = {} if args.portrait_dir else None
    try:
        with scratch_directory() as scratch:
            selected_at = None
            save = native_path(args.save) if args.save else None
            if identity:
                source_field = "GameID" if args.game_id else "GameSessionID"
                save, selected_at = newest_matching_save(divine, scratch, source_field, str(identity))
            if save is None:
                save = newest_local_save(STORY)
            if save is None or save.suffix.lower() != ".lsv" or not save.is_file():
                raise ValueError("No .lsv found in the local Public profile. Use --save to supply one.")
            save = save.resolve()
            before = save.stat()
            snapshot = read_snapshot(save, divine, native_path(args.game_data).resolve(), scratch,
                                     include_roster=bool(identity or args.save), portraits=portraits, library=library)
            after = save.stat()
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                raise ValueError("The source save changed during import. Run the import again.")
            if identity:
                saved_identity = (snapshot["campaignId"] if args.game_id
                                  else snapshot["sessionId"].removeprefix("save:"))
                if saved_identity.lower() != str(identity) or snapshot["sequence"] != int(selected_at.timestamp()):
                    raise ValueError("The selected save changed after metadata lookup. Run the import again.")
        if portraits is not None:
            write_portraits(args.portrait_dir, portraits)
        write_snapshot(snapshot, output, protect=args.output is not None, allow_older=args.save is not None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, ET.ParseError,
            subprocess.TimeoutExpired) as exc:
        print(f"Save import failed: {exc}", file=sys.stderr)
        return 1
    print(f"Imported {snapshot['saveLabel']} ({snapshot['savedAt']})"
          f" from {snapshot['region']} with {len(snapshot['party'])} active members to {display_path(output)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
