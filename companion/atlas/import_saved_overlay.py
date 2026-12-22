"""Read a BG3 checkpoint's exploration and visible pins for the Rivington exterior."""

import argparse
from base64 import b64decode
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import ceil, floor, isfinite
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from uuid import UUID, uuid4
from xml.etree import ElementTree as ET

from PIL import Image, ImageOps

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from companion import game_tools
from companion.assets.item_details import loca_entries, plain_text
from companion.atlas.build_atlas import DIVINE, HERE, LEVELS, STEAM_DATA, attributes, divine_run, extract, resource
from companion.path_support import display_path
from companion.saved.camp_roster import LSLIB

REGION = "BGO_Main_A"
LAYER = "native-rivington"
CACHE = HERE / "cache"
JOURNAL = "Mods/GustavDev/Story/Journal"
MARKERS = f"{JOURNAL}/Markers"
TYPES = {"QuestMarker": "quest", "LocationMarker": "location"}
DYNAMIC_QUEST_TARGETS = ("Character", "Item")
GRID_HEADER = struct.Struct("<iiii")
CELL = 8
PARTY_TARGET = str(UUID(int=0))
SUBREGION_STORY = "Mods/GustavDev/Story/RawFiles/Goals/Act3_Subregions.txt"
SUBREGION_MARKER = re.compile(r'^\s*DB_Subregion\([^,\r\n]+,\s*"([^"\r\n]+)",\s*1\s*,\s*\d+\s*\)\s*;', re.M)
WAYPOINT_STRINGS = "Mods/GustavDev/Localization/Waypointshrines2.lsf"
WAYPOINT_ID = re.compile(r"WAYP_[A-Za-z0-9_]{1,155}")


def save_identity(save, divine, work):
    tree = resource(divine, save, "meta.lsf", work)
    fields = attributes(tree.find("./region/node/children/node[@id='MetaData']"))
    if fields["Level"] != REGION:
        raise ValueError(f"The supported checkpoint must be in {REGION}")
    sequence = int(fields["SaveTime"])
    saved_at = datetime.fromtimestamp(sequence, timezone.utc).isoformat().replace("+00:00", "Z")
    info = json.loads(extract(divine, save, "SaveInfo.json", work / "save-info.json").read_bytes())
    if info["Current Level"] != REGION:
        raise ValueError("The checkpoint summary disagrees with its level metadata")
    return {
        "campaignId": str(UUID(fields["GameID"])),
        "saveSessionId": "save:" + str(UUID(fields["GameSessionID"])),
        "region": REGION,
        "layerId": LAYER,
        "sequence": sequence,
        "savedAt": saved_at,
        "saveLabel": info["Save Name"],
    }


def shroud(raw, bounds):
    min_x, min_z, max_x, max_z = GRID_HEADER.unpack_from(raw)
    width, height = ceil((max_x - min_x) / CELL), ceil((max_z - min_z) / CELL)
    if width < 1 or height < 1 or len(raw) != GRID_HEADER.size + width * height:
        raise ValueError("Saved shroud bounds and byte count disagree")
    x0 = floor((bounds["minX"] - min_x) / CELL)
    x1 = ceil((bounds["maxX"] - min_x) / CELL)
    z0 = floor((bounds["minZ"] - min_z) / CELL)
    z1 = ceil((bounds["maxZ"] - min_z) / CELL)
    if not (0 <= x0 < x1 <= width and 0 <= z0 < z1 <= height):
        raise ValueError("Saved shroud does not cover the native exterior bounds")
    cells = Image.frombytes("L", (width, height), raw[GRID_HEADER.size:]).crop((x0, z0, x1, z1))
    # Source rows increase in world Z. North is the top of the displayed map.
    alpha = ImageOps.invert(cells.transpose(Image.Transpose.FLIP_TOP_BOTTOM))
    image = Image.new("RGBA", alpha.size)
    image.putalpha(alpha)
    return image, {"minX": min_x + x0 * CELL, "maxX": min_x + x1 * CELL,
                   "minZ": min_z + z0 * CELL, "maxZ": min_z + z1 * CELL}


def saved_fog(save, divine, work, bounds):
    level = resource(divine, save, f"LevelCache/{REGION}.lsf", work)
    node = level.find("./region[@id='ShroudManager']/node")
    if attributes(node).get("ShroudEnabled", "").casefold() != "true":
        return None, None
    field = node.find("./children/node[@id='Shroud']/attribute[@id='ShroudData']")
    if field is None or field.get("type") != "ScratchBuffer":
        raise ValueError("Missing saved shroud buffer")
    return shroud(b64decode(field.attrib["value"], validate=True), bounds)


def visible_markers(globals_tree):
    nodes = globals_tree.findall("./region[@id='MarkerManager']/node/children/"
                                "node[@id='ActiveVisibleMarkers']/children/node[@id='Markers']/"
                                "children/node[@id='Marker']")
    return {fields["MarkerID"] for node in nodes if (fields := attributes(node)).get("MarkerID")
            and fields.get("RequestedDeactivate", "").casefold() == "false"}


def marker_definitions(divine, gustav, work, visible):
    # Divine combines archive member paths with forward slashes before writing.
    divine_run(divine, "-a", "extract-package", "-s", gustav, "-d", display_path(work),
               "-x", rf"^{MARKERS}/[0-9a-fA-F-]+\.lsx$", "--use-regex")
    definitions = {}
    seen, ambiguous = set(), set()
    for path in (work / MARKERS).glob("*.lsx"):
        for node in ET.parse(path).findall("./region[@id='Markers']//node[@id='Marker']"):
            fields = attributes(node)
            key = fields.get("MarkerID")
            if key not in visible:
                continue
            if key in seen:
                ambiguous.add(key)
            seen.add(key)
            display = node.find("./attribute[@id='DisplayText']")
            if display is not None:
                definitions[key] = (fields, display.get("handle"), int(display.get("version", "1")))
    return {key: (fields, handle, version) for key, (fields, handle, version) in definitions.items()
            if key not in ambiguous and fields.get("MarkerLevel") == REGION and handle
            and uuid_value(fields.get("MarkerTargetObjectUUID"))
            and ((fields.get("MarkerTargetObjectType") == "Trigger" and fields.get("MarkerIcon") in TYPES)
                 or (fields.get("MarkerTargetObjectType") in DYNAMIC_QUEST_TARGETS
                     and fields.get("MarkerIcon") == "QuestMarker"))}


def unambiguous_rows(records):
    rows = {}
    for key, row in records:
        if key in rows and rows[key] != row:
            rows[key] = None
        else:
            rows[key] = row
    return rows


def uuid_value(value):
    if isinstance(value, str) and len(value) == 36:
        try:
            return str(UUID(value))
        except ValueError:
            pass
    return None


def story_uuid(value):
    return uuid_value(value[-36:]) if isinstance(value, str) else None


def saved_actor_aliases(globals_tree, party):
    factory = globals_tree.find("./region[@id='Characters']/node/children/node[@id='CharacterFactory']")
    if factory is None:
        return {}
    creators = factory.findall("./children/node[@id='Creators']/children/node")
    characters = factory.findall("./children/node[@id='Characters']/children/node")
    if len(creators) != len(characters):
        return {}
    actors = []
    for creator_node, char_node in zip(creators, characters, strict=True):
        creator = attributes(creator_node)
        entity = uuid_value(creator.get("Entity"))
        if entity and entity != PARTY_TARGET:
            preferred = uuid_value(creator.get("UUID"))
            if not preferred and creator.get("TemplateType") == "1":
                preferred = uuid_value(attributes(char_node).get("CurrentTemplate"))
            actors.append((entity, preferred if preferred and preferred != PARTY_TARGET else entity))

    owners = {}
    unique_actors = unambiguous_rows(actors)
    for entity, preferred in unique_actors.items():
        if preferred is None:
            continue
        for alias in {entity, preferred}:
            owners.setdefault(alias, set()).add(entity)

    current = set()
    for actor in party:
        matches = owners.get(story_uuid(actor), ())
        if len(matches) == 1:
            current.update(matches)
    canonical = {}
    for alias, linked in owners.items():
        if len(linked) == 1 and (entity := next(iter(linked))) in current:
            preferred = unique_actors[entity]
            if len(owners[preferred]) == 1:
                canonical[alias] = preferred
            elif len(owners[entity]) == 1:
                canonical[alias] = entity
    return canonical


def location_visibility(locations, native_markers, grants, aliases):
    targets = {}
    for row in grants:
        if isinstance(row, dict) and isinstance(marker := row.get("marker"), str) and marker in locations:
            if target := story_uuid(row.get("target")):
                targets.setdefault(marker, set()).add(target)
    result = {}
    for marker, group in targets.items():
        if PARTY_TARGET in group:
            result[marker] = {"visibility": "party"}
        elif marker in native_markers:
            result[marker] = {"visibility": "actors", "visibleTo": sorted({aliases[key] for key in group if key in aliases})}
    return result


def saved_story_markers(save, markers, lslib):
    try:
        loaded = subprocess.run(game_tools.command(lslib, "markers", save.resolve()),
                                input=json.dumps(sorted(markers)),
                                check=True, capture_output=True, encoding="utf-8", timeout=30)
        rows = json.loads(loaded.stdout)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return {}
    return rows if isinstance(rows, dict) else {}


def saved_location_visibility(story, markers, aliases, divine, gustav, work):
    grants = story.get("grants")
    if not markers or not isinstance(grants, list):
        return {}
    try:
        subregions = extract(divine, gustav, SUBREGION_STORY, work / "subregions.txt")
        native = set(SUBREGION_MARKER.findall(subregions.read_text(encoding="utf-8-sig"))) & markers
    except (OSError, RuntimeError, ValueError):
        return {}
    return location_visibility(markers, native, grants, aliases)


def active_objectives(globals_tree):
    saved = []
    for progress in globals_tree.findall("./region[@id='Journal']//node[@id='QuestsProgress']"):
        quest_id = attributes(progress).get("MapKey")
        if not quest_id:
            continue
        for node in progress.findall("./children/node[@id='MapValue']/children/node[@id='Quest']"):
            fields = attributes(node)
            if objective_id := fields.get("ObjectiveID"):
                active = (fields.get("QuestUnlocked", "").casefold() == "true"
                          and fields.get("QuestDisabled", "").casefold() == "false")
                saved.append(((quest_id, objective_id), active))
    return {identity for identity, active in unambiguous_rows(saved).items() if active is True}


def translated_reference(node, field):
    attr = node.find(f"./attribute[@id='{field}']")
    if attr is None or not (handle := attr.get("handle")) or not handle.startswith("h"):
        return None
    version = attr.get("version", "1")
    return (handle, int(version)) if version.isdecimal() else None


def waypoint_grants(story, aliases):
    grants = {}
    rows = story.get("waypoints")
    if not isinstance(rows, list):
        return grants
    for row in rows:
        if not isinstance(row, dict) or not isinstance(ident := row.get("waypoint"), str):
            continue
        if WAYPOINT_ID.fullmatch(ident) and (actor := aliases.get(story_uuid(row.get("target")))):
            grants.setdefault(ident, set()).add(actor)
    return grants


def saved_world_point(fields, bounds):
    if fields.get("Level") != REGION:
        return None
    try:
        x, y, z = map(float, fields.get("Translate", "").split())
    except ValueError:
        return None
    if (all(map(isfinite, (x, y, z))) and bounds["minX"] <= x <= bounds["maxX"]
            and bounds["minZ"] <= z <= bounds["maxZ"]):
        return x, y, z
    return None


def saved_object_positions(globals_tree, kind, targets, bounds):
    factory = globals_tree.find(f"./region[@id='{kind}s']/node/children/node[@id='{kind}Factory']")
    if not targets or factory is None:
        return {}
    creators = factory.findall("./children/node[@id='Creators']/children/node")
    objects = factory.findall(f"./children/node[@id='{kind}s']/children/node")
    if len(creators) != len(objects):
        return {}
    positions = {}
    for creator, obj in zip(creators, objects, strict=True):
        fields = attributes(creator)
        target = uuid_value(fields.get("TemplateID"))
        # Type 1 is a level template. Root templates may have multiple spawned instances.
        if fields.get("TemplateType") == "1" and target in targets:
            positions[target] = None if target in positions else saved_world_point(attributes(obj), bounds)
    return positions


def saved_waypoint_positions(globals_tree, unlocked, bounds):
    registrations = globals_tree.findall("./region[@id='RegisteredWaypoints']/node/children/"
                                         "node[@id='RegisteredWaypoints']/children/node[@id='RegisteredWaypoint']")
    objects = unambiguous_rows((fields["WaypointName"], uuid_value(fields.get("WaypointObject")))
                               for node in registrations if (fields := attributes(node)).get("WaypointName") in unlocked)
    item_ids = {key for key in objects.values() if key and key != PARTY_TARGET}
    factory = globals_tree.find("./region[@id='Items']/node/children/node[@id='ItemFactory']")
    if not item_ids or factory is None:
        return {}
    creators = factory.findall("./children/node[@id='Creators']/children/node[@id='Creator']")
    items = factory.findall("./children/node[@id='Items']/children/node[@id='Item']")
    if len(creators) != len(items):
        return {}

    positions = []
    # RegisterWaypoint points at the shrine item. The teleport trigger is a separate object.
    for creator_node, item_node in zip(creators, items, strict=True):
        creator = attributes(creator_node)
        entity = uuid_value(creator.get("Entity"))
        if entity not in item_ids:
            continue
        item = attributes(item_node)
        point = None
        template = uuid_value(creator.get("TemplateID"))
        if template and template == uuid_value(item.get("CurrentTemplate")):
            point = saved_world_point(item, bounds)
        positions.append((entity, point))
    by_object = unambiguous_rows(positions)
    return {ident: point for ident, entity in objects.items() if (point := by_object.get(entity)) is not None}


def waypoint_references(shrines, positions):
    rows = []
    for node in shrines.findall("./region[@id='TranslatedStringKeys']//node[@id='TranslatedStringKey']"):
        ident = attributes(node).get("UUID")
        if ident in positions:
            rows.append((ident, translated_reference(node, "Content")))
    return {ident: ref for ident, ref in unambiguous_rows(rows).items() if ref}


def journal_marker_references(quests, objectives, active, quest_markers):
    quest_ids = {quest_id for quest_id, _ in active}
    titles = []
    for node in quests.findall("./region//node[@id='Quest']"):
        fields = attributes(node)
        if (quest_id := fields.get("QuestID")) in quest_ids:
            # Keep potentially overridden titles out until a saved effective title is available.
            override = any(translated_reference(step, "QuestTitleOverride")
                           for step in node.findall("./children/node[@id='QuestStep']"))
            title = translated_reference(node, "QuestTitle")
            visible = fields.get("QuestVisiblity", "").casefold() == "true"
            titles.append((quest_id, (fields.get("QuestGuid"), title, visible and not override)))
    title_rows = unambiguous_rows(titles)

    candidates = []
    for node in objectives.findall("./region//node[@id='Objective']"):
        fields = attributes(node)
        identity = (fields.get("QuestID"), fields.get("ObjectiveID"))
        if identity not in active:
            continue
        markers = frozenset(attr.get("value") for attr in node.findall(
            "./children/node[@id='Markers']/attribute[@id='Markers']") if attr.get("value"))
        candidates.append((identity, (fields.get("QuestObjectiveGuid"), translated_reference(node, "Description"), markers)))

    references = {}
    for (quest_id, objective_id), row in sorted(unambiguous_rows(candidates).items()):
        quest = title_rows.get(quest_id)
        if quest is None or row is None or not (quest[1] and quest[2] and row[1]):
            continue
        for marker in row[2] & quest_markers:
            references.setdefault(marker, []).append((quest_id, objective_id, quest[1], row[1]))
    return references


def saved_journal_references(globals_tree, quest_markers, divine, gustav, work):
    if not quest_markers or not (active := active_objectives(globals_tree)):
        return {}
    try:
        quests = ET.parse(extract(divine, gustav, f"{JOURNAL}/quest_prototypes.lsx", work / "quests.lsx"))
        objectives = ET.parse(extract(divine, gustav, f"{JOURNAL}/objective_prototypes.lsx", work / "objectives.lsx"))
    except (OSError, RuntimeError, ValueError, ET.ParseError):
        return {}
    return journal_marker_references(quests, objectives, active, quest_markers)


def saved_pins(save, divine, data, work, bounds, *, lslib=LSLIB):
    globals_tree = resource(divine, save, "Globals.lsf", work)
    visible = visible_markers(globals_tree)
    gustav = data / "Gustav.pak"
    definitions = marker_definitions(divine, gustav, work, visible) if visible else {}
    targets = {fields["MarkerTargetObjectUUID"] for fields, _, _ in definitions.values()
               if fields["MarkerTargetObjectType"] == "Trigger"}
    positions = {}
    duplicate_positions = set()
    if targets:
        triggers = resource(divine, gustav, f"{LEVELS}/{REGION}/Triggers/_merged.lsf", work)
        for node in triggers.findall(".//node[@id='GameObjects']"):
            fields = attributes(node)
            key = fields.get("MapKey")
            if key not in targets or fields.get("Type") != "trigger":
                continue
            point = node.find("./children/node[@id='Transform']/attribute[@id='Position']")
            if point is not None:
                if key in positions:
                    duplicate_positions.add(key)
                positions[key] = tuple(map(float, point.attrib["value"].split()))
    quest_markers = {key for key, (fields, _, _) in definitions.items() if fields["MarkerIcon"] == "QuestMarker"}
    journal = saved_journal_references(globals_tree, quest_markers, divine, gustav, work)
    locations = {key for key, (fields, _, _) in definitions.items() if fields["MarkerIcon"] == "LocationMarker"}
    dynamic = {key for key in quest_markers if definitions[key][0]["MarkerTargetObjectType"] in DYNAMIC_QUEST_TARGETS}
    story = saved_story_markers(save, locations | dynamic, lslib)
    party = story.get("party")
    aliases = saved_actor_aliases(globals_tree, party) if isinstance(party, list) else {}
    visibility = saved_location_visibility(story, locations, aliases, divine, gustav, work)
    marker_grants = story.get("grants")
    if dynamic and isinstance(marker_grants, list):
        visibility.update(location_visibility(dynamic, dynamic, marker_grants, aliases))
    dynamic_targets = {}
    for key in dynamic:
        scope = visibility.get(key)
        if not scope or scope.get("visibleTo") == []:
            del definitions[key]
            continue
        fields = definitions[key][0]
        dynamic_targets.setdefault(fields["MarkerTargetObjectType"], set()).add(
            uuid_value(fields["MarkerTargetObjectUUID"]))
    object_positions = {
        kind: saved_object_positions(globals_tree, kind, target_ids, bounds)
        for kind, target_ids in dynamic_targets.items()
    }
    grants = waypoint_grants(story, aliases)
    shrines = saved_waypoint_positions(globals_tree, grants, bounds)
    waypoint_refs = {}
    if shrines:
        try:
            translations = resource(divine, gustav, WAYPOINT_STRINGS, work)
            waypoint_refs = waypoint_references(translations, shrines)
        except (OSError, RuntimeError, ValueError, ET.ParseError):
            pass
    handles = {handle for _, handle, _ in definitions.values()}
    handles.update(ref[0] for rows in journal.values() for _, _, title, objective in rows for ref in (title, objective))
    handles.update(ref[0] for ref in waypoint_refs.values())
    if not handles:
        return []
    english = extract(divine, data / "Localization/English.pak", "Localization/English/english.loca",
                      work / "english.loca")
    labels = dict(loca_entries(english, handles))
    pins = []
    for key, (fields, handle, version) in sorted(definitions.items()):
        target = fields["MarkerTargetObjectUUID"]
        label = labels.get((handle, version), "").strip()
        kind = fields["MarkerTargetObjectType"]
        if kind == "Trigger":
            point = None if target in duplicate_positions else positions.get(target)
        else:
            point = object_positions[kind].get(uuid_value(target))
        if not label or point is None or len(point) != 3 or not all(map(isfinite, point)):
            continue
        x, y, z = point
        if bounds["minX"] <= x <= bounds["maxX"] and bounds["minZ"] <= z <= bounds["maxZ"]:
            pin = {"id": key, "type": TYPES[fields["MarkerIcon"]], "label": label, "x": x, "y": y, "z": z}
            entries = []
            for quest_id, objective_id, title_ref, description_ref in journal.get(key, ()):
                title = plain_text(labels.get(title_ref, ""))
                objective = plain_text(labels.get(description_ref, ""))
                if title and objective:
                    entries.append({"questId": quest_id, "objectiveId": objective_id, "title": title, "objective": objective})
            if entries:
                pin["journal"] = entries
                pin["visibility"] = "journal"
            if key in visibility:
                pin.update(visibility[key])
            pins.append(pin)
    for key, ref in sorted(waypoint_refs.items()):
        label = plain_text(labels.get(ref, ""))
        if label and len(label) <= 240 and label.isprintable():
            x, y, z = shrines[key]
            pins.append({"id": key, "type": "waypoint", "label": label, "x": x, "y": y, "z": z,
                         "visibility": "actors", "visibleTo": sorted(grants[key])})
    return pins


def commit_overlay(overlay, image, fog, out, work):
    index = out / "index.json"
    with (out / ".catalog-lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            from msvcrt import LK_NBLCK, locking
            locking(lock.fileno(), LK_NBLCK, 1)
        else:
            from fcntl import LOCK_EX, LOCK_NB, flock
            flock(lock.fileno(), LOCK_EX | LOCK_NB)
        catalog = json.loads(index.read_bytes()) if index.is_file() else {"version": 1, "overlays": []}
        if catalog["version"] != 1:
            raise ValueError("Existing saved overlay catalog has a different schema")
        key = ("saveSessionId", "region", "layerId")
        identity = tuple(overlay[k] for k in key)
        existing = [row for row in catalog["overlays"] if tuple(row[k] for k in key) == identity]
        if any(row["sequence"] > overlay["sequence"] for row in existing):
            raise ValueError("Existing overlay comes from a newer checkpoint")
        if image is not None:
            png = work / "fog.png"
            image.save(png)
            name = f"exploration-{sha256(png.read_bytes()).hexdigest()[:24]}.png"
            png.replace(out / name)
            overlay["fog"] = {"image": name, **fog}
        catalog["overlays"] = [row for row in catalog["overlays"] if row not in existing] + [overlay]
        output = work / "index.json"
        output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        output.replace(index)


def write_overlay(save, divine, data, cache, *, expected=None, preparation=None, lslib=LSLIB):
    atlas = json.loads((cache / "index.json").read_bytes())
    layer = next(layer for layer in atlas["regions"][REGION]["layers"]
                 if layer["id"] == LAYER and layer["kind"] == "game-art")
    out = (cache / "saved-overlays").resolve()
    out.mkdir(exist_ok=True)
    work = out / f"import-{uuid4().hex}"
    work.mkdir()
    try:
        overlay = save_identity(save, divine, work)
        if expected and any(overlay[key] != value for key, value in expected.items()):
            raise ValueError("The selected .lsv does not match the campaign snapshot's exact checkpoint")
        if preparation:
            overlay["_campAtlasPreparation"] = preparation
        image, fog = saved_fog(save, divine, work, layer["bounds"])
        overlay["markers"] = saved_pins(save, divine, data, work, layer["bounds"], lslib=lslib)
        commit_overlay(overlay, image, fog, out, work)
    finally:
        if work.resolve().parent == out:
            shutil.rmtree(work)
    return overlay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", type=Path, required=True, help="The local .lsv checkpoint")
    parser.add_argument("--divine", type=Path, default=DIVINE)
    parser.add_argument("--data", type=Path, default=STEAM_DATA)
    args = parser.parse_args()
    overlay = write_overlay(args.save.resolve(), args.divine.resolve(), args.data.resolve(), CACHE)
    print(f"{overlay['region']} saved {overlay['savedAt']}: {len(overlay['markers'])} verified pins, "
          f"exploration {'available' if 'fog' in overlay else 'disabled'}")


if __name__ == "__main__":
    main()
