"""Read BG3 map calibration and floor metadata from the locally installed game."""

import math
import os
from pathlib import Path
import subprocess
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
STEAM_DATA = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / (
    "Steam/steamapps/common/Baldurs Gate 3/Data"
)
DIVINE = HERE.parents[1] / "tools/ExportTool-v1.19.5/Packed/Tools/Divine.exe"
LEVELS = "Mods/GustavDev/Levels"
MAPS = {
    "TUT_Avernus_C": ("Nautiloid", (
        ("nautiloid-avernus", "Nautiloid and Avernus", "20fbabba-e0b5-41ea-9745-42ce8ca41065"),
        ("nautiloid-upper", "Nautiloid · Upper deck", "9b26737e-6f32-4225-aa84-0a30f2210ebb"),
        ("nautiloid-lower", "Nautiloid · Lower deck", "ddb1ac1e-57c2-4491-ace5-daef5c8c8a01"),
        ("nautiloid-aft", "Nautiloid · Aft chamber", "c0bf886a-9fee-493f-872a-e93d39670a35"),
    )),
    "SCL_Main_A": ("Shadow-Cursed Lands", (
        ("shadow-cursed-lands", "Shadow-Cursed Lands", "2e7eb872-999f-4f5a-9930-f65ff803498f"),
        ("last-light-inn-ground", "Last Light Inn · Ground floor", "9b4f8b50-3eba-41e2-8e40-52b198c4110d"),
        ("last-light-inn-upper", "Last Light Inn · Upper floor", "2e6e2434-929a-4950-b5b4-ba86e88e3c8f"),
        ("last-light-inn-basement", "Last Light Inn · Basement", "8cb2d372-7791-4715-9d18-da177843762b"),
    )),
    "WLD_Main_A": ("Wilderness", (
        ("wilderness", "Wilderness", "94df118d-9257-420c-8a4c-a068cbc057c0"),
        ("grymforge", "Grymforge", "2ff59248-8141-cc2a-a145-2bff6b9f7ff5"),
        ("underdark", "Underdark", "a5cd2cc3-b78d-f81a-9f6c-2c66847d639e"),
    )),
    "BGO_Main_A": ("Rivington and Wyrm’s Crossing", (
        ("rivington", "Rivington and Wyrm’s Crossing", "bac3ca4e-9ca5-4e01-9404-96fc82b0e7fa"),
        ("wyrms-crossing-under-bridge", "Wyrm’s Crossing · Beneath the bridge", "4871a294-ac99-47bc-bccb-06ffffc97859"),
        ("rivington-camp", "Rivington Campsite", "1e568412-4050-410e-a955-1704cc462d05"),
    )),
    "CTY_Main_A": ("Baldur’s Gate", (
        ("lower-city", "Lower City", "15d1b673-e1d5-49c6-ab0d-365719aca6bc"),
        ("city-sewers", "Lower City Sewers", "3e9c7f81-0dc1-4eef-8c41-039d685cb1cd"),
    )),
}


def divine_run(divine, *args):
    result = subprocess.run([divine, "-g", "bg3", *args], capture_output=True,
                            encoding="utf-8", errors="replace", check=False)
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)


def extract(divine, package, member, target):
    target.unlink(missing_ok=True)
    divine_run(divine, "-a", "extract-single-file", "-s", package, "-f", member, "-d", target)
    if not target.is_file():
        raise ValueError(f"{package.name} does not contain {member}")
    return target


def resource(divine, package, member, work):
    raw = extract(divine, package, member, work / "resource.lsf")
    xml = raw.with_suffix(".lsx")
    xml.unlink(missing_ok=True)
    divine_run(divine, "-a", "convert-resource", "-s", raw, "-d", xml)
    return ElementTree.parse(xml)


def attributes(node):
    return {attr.get("id"): attr.get("value") for attr in node.findall("attribute")}


def floor_triggers(tree, map_keys):
    floors = {}
    for node in tree.findall('.//node[@id="GameObjects"]'):
        fields = attributes(node)
        if (fields.get("MapKey") not in map_keys or not fields.get("BuildingUUID")
                or fields.get("IsRoof") != "False"):
            continue
        transform = attributes(node.find('./children/node[@id="Transform"]'))
        if transform["RotationQuat"] != "0 0 0 1" or transform["Scale"] != "1":
            raise ValueError(f"Unexpected transform for floor trigger {fields['MapKey']}")
        x, y, z = map(float, transform["Position"].split())
        polygon = []
        for point in node.findall('./children/node[@id="Points"]'):
            local_x, local_z = map(float, attributes(point)["Object"].split())
            polygon.append([x + local_x, z + local_z])
        if len(polygon) >= 3 and "Height" in fields:
            floors[fields["MapKey"]] = (y, y + float(fields["Height"]), polygon)
        elif not polygon and "Extents" in fields:
            dx, dy, dz = map(float, fields["Extents"].split())
            if not all(math.isfinite(value) and value > 0 for value in (dx, dy, dz)):
                raise ValueError(f"Invalid extents for floor trigger {fields['MapKey']}")
            corners = [[x - dx, z - dz], [x + dx, z - dz], [x + dx, z + dz], [x - dx, z + dz]]
            floors[fields["MapKey"]] = (y - dy, y + dy, corners)
        else:
            raise ValueError(f"Floor trigger {fields['MapKey']} has no usable footprint")
    return floors


def atlas_floors(divine, package, levels, work):
    trigger_prefixes = {
        "SCL_Main_A": (f"{LEVELS}/SCL_RuinsBattlefield_G",),
        "BGO_Main_A": (f"{LEVELS}/BGO_WyrmsCrossing_C",),
        "TUT_Avernus_C": ("Mods/Gustav/Levels/TUT_Avernus_C", f"{LEVELS}/TUT_Avernus_C"),
    }
    floors = {}
    for level in levels:
        keys = {key for _, _, key in MAPS[level][1]}
        for prefix in trigger_prefixes.get(level, ()):
            source = f"{prefix}/Triggers/_merged.lsf"
            floors.update(floor_triggers(resource(divine, package, source, work), keys))
    return floors



def remove_terrain_layers(catalog):
    """Keep original artwork and carry over calibration from older comparison catalogs."""
    if not isinstance(catalog, dict):
        return False
    regions = catalog.get("regions")
    if not isinstance(regions, dict):
        catalog["regions"] = {}
        return True

    changed = False
    for name, entry in list(regions.items()):
        layers = entry.get("layers") if isinstance(entry, dict) else None
        if not isinstance(layers, list):
            del regions[name]
            changed = True
            continue

        identified = [layer for layer in layers if isinstance(layer, dict) and isinstance(layer.get("id"), str)]
        terrain = {layer["id"]: layer for layer in identified if layer.get("kind") in (None, "terrain")}
        remaining = [layer for layer in identified if layer.get("kind") == "game-art"
                     and isinstance(layer.get("image"), str)]
        for layer in remaining:
            floor_id = layer.get("floorId")
            old_id = None
            if "terrainId" in layer:
                old_id = layer.pop("terrainId")
                changed = True
            if not isinstance(floor_id, str) or not floor_id:
                floor_id = old_id if isinstance(old_id, str) and old_id else layer["id"].removeprefix("native-")
                layer["floorId"] = floor_id
                changed = True
            paired = terrain.get(floor_id)
            if paired:
                for key in ("minY", "maxY", "footprint"):
                    if key not in layer and key in paired:
                        layer[key] = paired[key]
                        changed = True
        if not remaining:
            del regions[name]
            changed = True
        elif len(remaining) != len(layers):
            entry["layers"] = remaining
            changed = True
    return changed
