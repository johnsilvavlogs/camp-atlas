"""Extract individual BG3 keyboard UI assets into the private companion cache."""

import argparse
import json
from pathlib import Path
import re
import sys
from uuid import uuid4
from xml.etree import ElementTree as ET

from PIL import ImageFont

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_assets import (
    DATA, DIVINE, HERE, LIBRARY, MODS, Packages, catalog_update, digest,
    host_pak_hashes, module_order, open_texture, properties, select_mods,
    write_picture,
)

CORE = "Public/Game/GUI/"
KEYBOARD = CORE + "Library/CharacterSheetTemplates_k.xaml"
PORTRAITS = CORE + "Library/DataTemplates_k.xaml"
RARITY = CORE + "Library/DataTemplates.xaml"
IMAGES = CORE + "Library/Images.xaml"
JOURNAL = CORE + "Library/JournalTemplates.xaml"
NAVIGATION = CORE + "Library/NavButtons_k.xaml"
MAP_VIEW = "Mods/MainUI/GUI/Pages/JournalMap.xaml"
MINIMAP_VIEW = "Mods/MainUI/GUI/Pages/Minimap.xaml"
PARTY_PANEL = "Mods/MainUI/GUI/Pages/PartyPanel.xaml"
FONTS = CORE + "Theme/Keyboard.Fonts.xaml"
STYLE = CORE + "Theme/DefaultTheme.Styles.xaml"
SHARED_STYLE = CORE + "Theme/DefaultShared.Styles.xaml"
TILE_SCALE = CORE + "Theme/Scaling/ScaledMedium.xaml"

BETTER_INVENTORY = "6b585be8-ed73-7347-2c58-73146e22b7d4"
BETTER_TOOLTIPS = "bc1081b4-e2a9-ce49-8b60-6f64b7eecce4"

# Each is a complete native DDS. The source XAML names the same virtual texture as a PNG.
COMPONENTS = {
    "inventorySlot": ("CharacterPanel/invSlot", KEYBOARD, "InventorySlotsTileImage"),
    "equipmentSlot": ("CharacterPanel/EquipSlots/EQ_blank", KEYBOARD, "EquipmentSlogBgImageStyle"),
    "equipmentSlotActive": ("Equipment/activeSlot_overlay_h_selected", KEYBOARD, "ActiveSlot_h_img"),
    "portraitActive": ("PlayerPortraits/portrait_frame_active_d", PORTRAITS, "Frame"),
    "portraitInactive": ("PlayerPortraits/portrait_frame_inactive_d", PORTRAITS, "Frame"),
    "portraitActiveHover": ("PlayerPortraits/portrait_frame_active_h", PORTRAITS, "FrameHighlight"),
    "portraitInactiveHover": ("PlayerPortraits/portrait_frame_inactive_h", PORTRAITS, "FrameHighlight"),
    "portraitFollower": ("PlayerPortraits/portrait_frame_summon_d", PORTRAITS, "Frame"),
    "portraitFollowerHover": ("PlayerPortraits/portrait_frame_summon_h", PORTRAITS, "FrameHighlight"),
    "portraitFollowerActive": ("PlayerPortraits/portrait_frame_summon_active_d", PORTRAITS, "Frame"),
    "portraitFollowerActiveHover": ("PlayerPortraits/portrait_frame_summon_active_h", PORTRAITS, "FrameHighlight"),
    "tooltipBorder": ("Tooltips/TT_full_bg", STYLE, "DefaultTooltip9Slice"),
    "panelBorder": ("CharacterPanel/genericFaded_bg", SHARED_STYLE, "Generic9SliceBGFaded"),
    "inventorySearchIcon": ("CharacterPanel/ico_search", KEYBOARD, "FilterHolderTemplate"),
    "inventoryClearIcon": ("Buttons/ico_cancel", KEYBOARD, "ClearFilter"),
    "inventoryClearButton": ("Buttons/btn_small_round_d", IMAGES, "BtnSmallRound"),
    "inventoryClearButtonHover": ("Buttons/btn_small_round_h", KEYBOARD, "ClearFilter"),
    "inventoryClearButtonPressed": ("Buttons/btn_small_round_p", KEYBOARD, "ClearFilter"),
    "inventorySortIcon": ("CharacterPanel/ico_sort", STYLE, "SortToggleButtonTemplate"),
    "inventorySortButton": ("CharacterPanel/btn_round_d", IMAGES, "btnRoundImg"),
    "inventorySortButtonHover": ("CharacterPanel/btn_round_h", STYLE, "SortToggleButtonTemplate"),
    "inventorySortButtonPressed": ("CharacterPanel/btn_round_p", STYLE, "SortToggleButtonTemplate"),
    "inventorySortPopup": ("CharacterPanel/sorting_bg", STYLE, "PopoutBg"),
    "scrollThumb": ("Scrollbars/scroll_btnSelected_d", STYLE, "GoldScrollThumb"),
    "scrollThumbHover": ("Scrollbars/scroll_btnSelected_h", STYLE, "GoldScrollThumb"),
    "mapQuestPin": ("Map/mapSelector_quest", IMAGES, "MarkerQuest"),
    "mapQuestPinHover": ("Map/mapSelector_selected", IMAGES, "MarkerQuestHighlight"),
    "mapLocationPin": ("Map/ico_POI", IMAGES, "MarkerPoI"),
    "mapLocationPinHover": ("Map/ico_POI_h", IMAGES, "MarkerPoIHighlight"),
    "mapWaypointPin": ("Map/ico_waypoint", IMAGES, "MarkerWaypoint"),
    "mapBannerBackground": ("Map/map_banner", MAP_VIEW, "MapBannerBg"),
    "mapBanner": ("Map/map_banner_2", MAP_VIEW, "MapBanner"),
    "mapLegendFrame": ("Map/map_legend", MAP_VIEW, "MapLegend"),
    "mapNavIcon": ("BottomBar/ico_map_d", JOURNAL, "IconDefault"),
    "mapNavIconHover": ("BottomBar/ico_map_h", JOURNAL, "IconHighlight"),
    "journalNavIcon": ("Shared/ico_journal_inactive", JOURNAL, "IconDefault"),
    "journalNavIconHover": ("Shared/ico_journal_active", JOURNAL, "IconHighlight"),
    "inventoryNavIcon": ("BottomBar/ico_inventory_d", PARTY_PANEL, "Icon"),
    "spellbookNavIcon": ("BottomBar/ico_spells_d", PARTY_PANEL, "Icon"),
    "characterNavIcon": ("BottomBar/ico_identity_d", PARTY_PANEL, "Icon"),
    "navTabDefault": ("Buttons/tabNav_default_d", NAVIGATION, "BackgroundDefault"),
    "navTabSelected": ("Buttons/tabNav_selected_d", NAVIGATION, "BackgroundDefault"),
    "mapZoomInIcon": ("Minimap/ico_plus_d", MINIMAP_VIEW, "IconNormal"),
    "mapZoomOutIcon": ("Minimap/ico_minus_d", MINIMAP_VIEW, "IconNormal"),
    "mapCenterIcon": ("Minimap/ico_centerCam_d", MINIMAP_VIEW, "IconNormal"),
    "mapNorthIcon": ("Minimap/dir_north", MINIMAP_VIEW, "MinimapNorth"),
}
# The character tooltip places these symbols beside the Health and Armour Class values.
CHARACTER_STAT_ICONS = {
    "healthIcon": ("Shared/ico_health", "IconHealth"),
    "armourClassIcon": ("Tooltips/ico_AC_character", "IconArmorClassCharacter"),
}
SLICED_COMPONENTS = {
    "panelBorder": "Generic9SliceBG",
    "inventorySortPopup": "PopoutNineSliceStyle",
    "scrollThumb": "GoldScrollThumb",
    "scrollThumbHover": "GoldScrollThumb",
}
SLOTS = {
    "slotHelmet": "head", "slotCloak": "cloak", "slotChest": "chest",
    "slotGloves": "gloves", "slotBoots": "feet", "slotLightSource": "torch",
    "slotCampClothes": "shirt", "slotCampFootwear": "shoes", "slotUnderwear": "underwear",
    "slotAmulet": "amulet", "slotRing": "ring01", "slotRing2": "ring02",
    "slotInstrument": "instrument", "slotMeleeMain": "melee_mainhand",
    "slotMeleeOff": "melee_offhand", "slotRangedMain": "ranged_mainhand",
    "slotRangedOff": "ranged_offhand",
}
RARITIES = {
    "uncommon": "Uncommon", "rare": "Rare", "veryrare": "VeryRare",
    "legendary": "Legendary", "story": "Story",
}
FONT_FILES = {
    "keyboardRegular": "QuadraatOffcPro.ttf", "keyboardBold": "QuadraatOffcPro-Bold.ttf",
    "keyboardItalic": "QuadraatOffcPro-Italic.ttf",
}


def binding(files, ref, asset, role=None, *, require_key=False):
    token = f"Assets/{asset}.png"
    lines = files[ref].read_text(encoding="utf-8-sig").splitlines()
    resource_key = f'="{role}"' if asset.startswith("PlayerPortraits/") else ""
    if require_key or ref[1] in (IMAGES, JOURNAL, NAVIGATION, MAP_VIEW, MINIMAP_VIEW, PARTY_PANEL):
        resource_key = f'x:Key="{role}"'
    matches = [i for i, line in enumerate(lines, 1) if token in line and resource_key in line]
    if not matches or (role and not any(role in line for line in lines)):
        raise ValueError(f"Expected binding {asset} in {ref[1]} was not found")
    return {"package": ref[0].name, "member": ref[1], "line": matches[0], "key": role,
            "resource": token}


def slices(files, ref, resource, *, inline_image=False):
    text = files[ref].read_text(encoding="utf-8-sig")
    if inline_image:
        value = re.search(r'<ls:LSNineSliceImage\b[^>]*\bImageSource="\{StaticResource '
                          + re.escape(resource) + r'\}"[^>]*\bSlices="([\d, ]+)"', text)
    else:
        match = re.search(r'<Style\s+[^>]*x:Key="' + re.escape(resource) + r'"[^>]*>(.*?)</Style>',
                          text, flags=re.S)
        value = re.search(r'(?:<Setter\s+Property="Slices"\s+Value|<ls:LSNineSliceImage\b[^>]*\bSlices)'
                          r'="([\d, ]+)"', match[1]) if match else None
    edges = [int(edge) for edge in value[1].split(",")] if value else []
    if len(edges) == 1:
        return edges * 4
    if len(edges) == 4:
        left, top, right, bottom = edges
        return [top, right, bottom, left]
    raise ValueError(f"Expected one or four native slice widths for {resource}")


def approved_overrides(packages, args, *, allow_missing=False):
    order = [node for node in module_order(args.module_order)
             if node["UUID"].lower() in (BETTER_INVENTORY, BETTER_TOOLTIPS)]
    known = host_pak_hashes(args.host_paks)
    if order and known is None:
        raise ValueError("Provide the host SHA-256 receipt to use the installed UI mods")
    evidence = []
    selected = select_mods(packages, args.mods, order, evidence, known)
    wrappers = {}
    for m in evidence:
        if m["status"] != "host-sha256":
            if allow_missing:
                print(f"Using base keyboard art for {m['folder']}: {m['status']}", flush=True)
                continue
            raise ValueError(f"Active UI mod failed host-byte validation: {m['folder']}")
        path = next(p for p in selected if p.name == m["package"])
        wrappers[m["uuid"]] = (path, f"Mods/{m['folder']}/GUI", m["sha256"])
    return wrappers


def assemble(args, work, *, allow_missing_ui_mods=False, packages=None):
    packages = packages if packages is not None else Packages(args.divine, args.lslib, work)
    game = args.data / "Game.pak"
    index = args.cache / "index.json"
    catalog = json.loads(index.read_text(encoding="utf-8"))
    if catalog.get("version") != 1:
        raise ValueError("The asset catalog has an unsupported schema")
    mods = approved_overrides(packages, args, allow_missing=allow_missing_ui_mods)
    inventory = mods.get(BETTER_INVENTORY)
    tooltip = mods.get(BETTER_TOOLTIPS)
    source = (game, KEYBOARD)
    rarity_source = (game, RARITY)
    dictionaries = {(game, path) for path in (RARITY, FONTS, TILE_SCALE)}
    dictionaries.update((game, xaml) for _, xaml, _ in COMPONENTS.values())
    if inventory:
        source = rarity_source = (inventory[0], f"{inventory[1]}/Library/Lib_Keyboard.xaml")
        dictionaries.update((source, (inventory[0], f"{inventory[1]}/metadata.lsf")))
    if tooltip:
        dictionaries.add((tooltip[0], f"{tooltip[1]}/Library/Lib_Keyboard.xaml"))
    files = packages.read(sorted(dictionaries))
    ui = {"components": {}, "fonts": {}, "rarity": {}}
    assets = {}
    for key, (uri, xaml, role) in COMPONENTS.items():
        ref = source if key == "equipmentSlot" else (game, xaml)
        origin = binding(files, ref, uri, role)
        details = {}
        if key == "tooltipBorder":
            details["slice"] = slices(files, (game, STYLE), role)
            if tooltip:
                override = (tooltip[0], f"{tooltip[1]}/Library/Lib_Keyboard.xaml")
                lines = files[override].read_text(encoding="utf-8-sig").splitlines()
                binding_lines = [i for i, line in enumerate(lines, 1) if f"StaticResource {role}" in line]
                if not binding_lines:
                    raise ValueError("Better Tooltips no longer references the standard tooltip background")
                origin["consumer"] = {"package": override[0].name, "member": override[1],
                                      "line": binding_lines[0], "sha256": tooltip[2]}
        elif key in SLICED_COMPONENTS:
            details["slice"] = slices(files, ref, SLICED_COMPONENTS[key])
        elif key == "mapBanner":
            details["slice"] = slices(files, ref, role, inline_image=True)
        elif key == "inventorySlot":
            scale = ET.parse(files[game, TILE_SCALE]).getroot()
            keys = {node.get("{http://schemas.microsoft.com/winfx/2006/xaml}Key"): node.text
                    for node in scale}
            slot_side = float(keys["ScaledSlotSize"])
            _, _, tile_w, tile_h = map(float, keys["ScaledTileViewport"].split(","))
            if (tile_w, tile_h) != (slot_side * 2, slot_side * 2):
                raise ValueError("Expected native 2 by 2 inventory tile")
            details.update(repeat="tile", tileGrid=[2, 2])
            origin["scaleBinding"] = TILE_SCALE
        assets[key] = ((game, f"{CORE}Assets/{uri}.DDS"), origin, details)

    game_members = set(packages.list(game))
    for key, (uri, role) in CHARACTER_STAT_ICONS.items():
        member = f"{CORE}Assets/{uri}.DDS"
        if member not in game_members:
            continue
        try:
            origin = binding(files, (game, STYLE), uri, role, require_key=True)
        except ValueError:
            continue
        assets[key] = ((game, member), origin, {})

    for key, slot in SLOTS.items():
        uri = f"CharacterPanel/EquipSlots/EQ_{slot}"
        origin = binding(files, source, uri, "EquipmentSlogBgImageStyle")
        assets[key] = ((game, f"{CORE}Assets/{uri}.DDS"), origin, {})

    registration = set()
    if inventory:
        member = files[inventory[0], f"{inventory[1]}/metadata.lsf"]
        registration = {properties(node).get("MapKey") for node in ET.parse(packages.xml(member)).iter("node")}
    for rarity, label in RARITIES.items():
        ui["rarity"][rarity] = {}
        for layer, role in (("back", "Background"), ("front", "Foreground")):
            name = f"rarity{label}{layer.title()}"
            uri = f"Shared/rarityFrame_{rarity}_{layer}"
            xaml = binding(files, rarity_source, uri, f"RarityFrame{role}ImageStyle")
            ref = game, f"{CORE}Assets/{uri}.DDS"
            if inventory:
                if f"Assets/{uri}.png" not in registration:
                    raise ValueError(f"Better Inventory UI has no registration for {uri}")
                ref = inventory[0], f"{inventory[1]}/Assets/{uri}.DDS"
                xaml.update(registry=f"{inventory[1]}/metadata.lsf", overrideSha256=inventory[2])
            ui["rarity"][rarity][layer] = name
            assets[name] = ref, xaml, {}

    assets_src = packages.read(ref for ref, _, _ in assets.values())
    for key, (ref, binding_source, values) in assets.items():
        file = assets_src[ref]
        with open_texture(file) as texture:
            image = texture.convert("RGBA")
            image.load()
        if image.getbbox() is None:
            raise ValueError(f"Native texture is empty: {ref[1]}")
        cuts = values.get("slice")
        if cuts and (cuts[1] + cuts[3] > image.width or cuts[0] + cuts[2] > image.height):
            raise ValueError(f"Native slice exceeds the texture extent: {ref[1]}")
        filename = write_picture(image, file, args.cache)
        ui["components"][key] = {
            "image": filename, "width": image.width, "height": image.height, **values,
            "source": {"package": ref[0].name, "member": ref[1], "sha256": digest(file),
                       "rectangle": [0, 0, image.width, image.height], "binding": binding_source},
        }

    font_root = f"{CORE}Assets/Fonts/QuadraatOffcPro/"
    font_binding = files[game, FONTS].read_text(encoding="utf-8-sig")
    if 'x:Key="DefaultFont"' not in font_binding or "#Quadraat Offc Pro" not in font_binding:
        raise ValueError("The selected keyboard font is no longer Quadraat Offc Pro")
    fonts = packages.read((game, font_root + filename) for filename in FONT_FILES.values())
    for role, filename in FONT_FILES.items():
        member = font_root + filename
        artifact = fonts[game, member]
        family, style = ImageFont.truetype(str(artifact), 24).getname()
        if family != "Quadraat Offc Pro":
            raise ValueError(f"Unexpected shipped font family {family}")
        sha = digest(artifact)
        dest = f"{sha[:24]}.ttf"
        (args.cache / dest).write_bytes(artifact.read_bytes())
        ui["fonts"][role] = {"file": dest, "family": family, "style": style, "source": {
            "package": game.name, "member": member, "sha256": sha, "binding": FONTS,
        }}
    catalog["ui"] = ui
    output = work / "index.json"
    output.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    output.replace(index)
    print(f"{len(ui['components'])} native keyboard UI textures and {len(ui['fonts'])} font files")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--mods", type=Path, default=MODS)
    parser.add_argument("--divine", type=Path, default=DIVINE)
    parser.add_argument("--lslib", type=Path, default=LIBRARY)
    parser.add_argument("--cache", type=Path, default=HERE / "cache")
    parser.add_argument("--module-order", type=Path, help="Host save metadata or modsettings LSX")
    parser.add_argument("--host-paks", type=Path, help="Verified host package SHA-256 receipt")
    args = parser.parse_args()
    for name in ("data", "mods", "divine", "lslib", "cache"):
        setattr(args, name, getattr(args, name).resolve())
    args.cache.mkdir(parents=True, exist_ok=True)
    with catalog_update(args.cache):
        work = args.cache / f"ui-{uuid4().hex}"
        work.mkdir()
        try:
            assemble(args, work)
        finally:
            for file in work.iterdir():
                file.unlink()
            work.rmdir()


if __name__ == "__main__":
    main()
