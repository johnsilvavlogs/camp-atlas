"""Export native BG3 minimap artwork and calibrated map metadata from local PAKs."""

import argparse
import hashlib
import json
from math import ceil
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from PIL import Image

if __package__ in (None, ""):
    here = Path(__file__).resolve().parent
    sys.path[:0] = [str(here), str(here.parents[1])]
from build_atlas import (DIVINE, HERE, LEVELS, MAPS, STEAM_DATA, atlas_floors, attributes, extract,
                         remove_terrain_layers, resource)
from companion import game_tools

BANK = "Public/GustavDev/Content/Generated/[PAK]_Minimaps/_merged.lsf"
VIRTUAL_ROOT = "Generated/Public/VirtualTextures"
DEFAULT_LIBRARY = HERE.parents[1] / "tools/Packed"
DETAIL_TILE_SIZE = 512
DETAIL_GUTTER = 1
EXPORT_PRIORITY = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)

# Wyrm's Crossing below the bridge has 20 extra authored rows in its GTS record.
GTS_SIZE_OVERRIDES = {
    "c633b0f1fba182d1e4579fafab2bc9b1": ((4996, 2028), (4996, 2048)),
}


def texture_bank(tree):
    resources = {}
    for node in tree.findall('.//node[@id="Resource"]'):
        fields = attributes(node)
        if "GTexFileName" in fields:
            resources[fields["ID"]] = fields
    return resources


def gtex_command(package, library, index, texture, mip, destination, texture_directory, *, strip_height=0):
    return game_tools.command(library, "gtex", package, index, texture, mip, destination, texture_directory, strip_height)


def validate_size(receipt, size, texture):
    if (receipt["width"], receipt["height"]) != size:
        raise ValueError(f"Unexpected GTS dimensions for {texture}: "
                         f"{receipt['width']}×{receipt['height']}, expected {size}")


def native_image(divine, package, library, work, texture, fields, *, index_member=None):
    if not re.fullmatch("[0-9a-f]{32}", texture):
        raise ValueError(f"Unexpected native texture name {texture!r}")
    index_member = index_member or f"{VIRTUAL_ROOT}/Albedo_Normal_Physical_{texture[0]}.gts"
    texture_directory, index_name = index_member.rsplit("/", 1)
    index = work / index_name
    if not index.is_file():
        extract(divine, package, index_member, index)
    declared_size = (int(fields["Width"]), int(fields["Height"]))
    original_size = declared_size
    if texture in GTS_SIZE_OVERRIDES:
        expected, native_size = GTS_SIZE_OVERRIDES[texture]
        if declared_size != expected:
            raise ValueError("Known world-map bitmap dimensions changed")
        original_size = native_size
    # Keep a compact overview. Finer original mips are published separately as detail tiles.
    mip = 0
    while max(original_size) / (2 ** mip) > 5000:
        mip += 1

    dds = work / f"{texture}.dds"
    result = subprocess.run(
        gtex_command(package, library, index, texture, mip, dds, texture_directory),
        capture_output=True, encoding="utf-8", errors="replace", check=False,
        creationflags=EXPORT_PRIORITY,
    )
    if result.returncode:
        raise ValueError(f"Native tile export failed for {texture}\n{result.stdout}{result.stderr}")
    receipt = json.loads(result.stdout)
    validate_size(receipt, original_size, texture)

    scale = 2 ** mip
    width, height = original_size[0] / scale, original_size[1] / scale
    left, top = receipt["offsetX"], receipt["offsetY"]
    rect = (left, top, left + width, top + height)
    if any(value != int(value) for value in rect):
        raise ValueError("Native mip boundary cuts through a pixel")
    with Image.open(dds) as source:
        if rect[2] > source.width or rect[3] > source.height:
            raise ValueError("Native map crop exceeds the stitched texture")
        image = source.convert("RGBA").crop(tuple(map(int, rect)))
    if image.getbbox() is None:
        raise ValueError("Native map is fully transparent")
    dds.unlink()
    return image, receipt, index.name, mip


def read_detail_tile(source, x, y, width, height, offset_x, offset_y):
    """Crop a tile and its neighboring texels, extending the artwork's outer edge."""
    right, bottom = min(x + DETAIL_TILE_SIZE, width), min(y + DETAIL_TILE_SIZE, height)
    core_size = right - x, bottom - y
    core_x, core_y = offset_x + x, offset_y
    core_rect = (core_x, core_y, core_x + core_size[0], core_y + core_size[1])
    left_pad, top_pad = int(x == 0), int(y == 0)
    right_pad, bottom_pad = int(right == width), int(bottom == height)
    crop = (core_x - DETAIL_GUTTER + left_pad, core_y - DETAIL_GUTTER + top_pad,
            core_rect[2] + DETAIL_GUTTER - right_pad, core_rect[3] + DETAIL_GUTTER - bottom_pad)
    if crop[0] < 0 or crop[1] < 0 or crop[2] > source.width or crop[3] > source.height:
        raise ValueError("Native map crop exceeds the stitched detail strip")
    if source.crop(core_rect).getchannel("A").getbbox() is None:
        return None
    tile = source.crop(crop)
    if not (left_pad or top_pad or right_pad or bottom_pad):
        return tile

    out_width, out_height = (length + 2 * DETAIL_GUTTER for length in core_size)
    output = Image.new("RGBA", (out_width, out_height))
    output.paste(tile, (left_pad, top_pad))
    if left_pad:
        output.paste(tile.crop((0, 0, 1, tile.height)), (0, top_pad))
    if right_pad:
        output.paste(tile.crop((tile.width - 1, 0, tile.width, tile.height)), (out_width - 1, top_pad))
    if top_pad:
        output.paste(output.crop((0, 1, out_width, 2)), (0, 0))
    if bottom_pad:
        output.paste(output.crop((0, out_height - 2, out_width, out_height - 1)), (0, out_height - 1))
    return output


def image_digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as image_file:
        for chunk in iter(lambda: image_file.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def save_tile(tile, work, method):
    if tile is None:
        return None
    encoded = work / "detail-tile.webp"
    tile.save(encoded, lossless=True, method=method, exact=True)
    name = f"native-detail-{image_digest(encoded)}.webp"
    encoded.replace(work / name)
    return name


def overview_level(source, work, mip, size):
    """Cut the published overview's decoded pixels into an equal-resolution tile level."""
    with Image.open(source) as decoded:
        if decoded.size != size:
            raise ValueError(f"Atlas overview has unexpected dimensions: {source.name}")
        image = decoded if decoded.mode == "RGBA" else decoded.convert("RGBA")
        width, height = size
        try:
            tiles = [
                save_tile(read_detail_tile(image, x, y, width, height, 0, y), work, method=4)
                for y in range(0, height, DETAIL_TILE_SIZE)
                for x in range(0, width, DETAIL_TILE_SIZE)
            ]
        finally:
            if image is not decoded:
                image.close()
    return {"mip": mip, "width": width, "height": height,
            "cols": ceil(width / DETAIL_TILE_SIZE), "rows": ceil(height / DETAIL_TILE_SIZE), "tiles": tiles}


def native_detail_level(package, library, work, index, texture, size, mip):
    """Export one original game mip with a single DDS strip in flight."""
    scale = 1 << mip
    width, height = (dimension // scale for dimension in size)
    if (width * scale, height * scale) != size:
        raise ValueError(f"Native mip {mip} boundary cuts through a pixel for {texture}")
    cols, rows = ceil(width / DETAIL_TILE_SIZE), ceil(height / DETAIL_TILE_SIZE)
    dds = work / "detail-strip.dds"
    error_path = work / "detail-extract.log"
    command = gtex_command(package, library, index, texture, mip, dds, VIRTUAL_ROOT, strip_height=DETAIL_TILE_SIZE)
    tiles = []
    print(f"  Exporting original mip {mip}: {width}×{height} in {cols}×{rows} detail tiles", flush=True)
    with error_path.open("wb") as errors, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
        encoding="utf-8", creationflags=EXPORT_PRIORITY,
    ) as exporter:
        try:
            for y in range(0, height, DETAIL_TILE_SIZE):
                line = exporter.stdout.readline()
                if not line:
                    raise ValueError(error_path.read_text(encoding="utf-8", errors="replace"))
                receipt = json.loads(line)
                validate_size(receipt, size, texture)
                if receipt["start"] != y:
                    raise ValueError(f"Out-of-order detail strip for {texture} at mip {mip}")
                with Image.open(dds) as source:
                    if source.mode != "RGBA":
                        raise ValueError("Native DDS strip lost its alpha channel")
                    offset_x, offset_y = int(receipt["offsetX"]), int(receipt["offsetY"])
                    for x in range(0, width, DETAIL_TILE_SIZE):
                        tile = read_detail_tile(source, x, y, width, height, offset_x, offset_y)
                        tiles.append(save_tile(tile, work, method=1))
                exporter.stdin.write("next\n")
                exporter.stdin.flush()
            exporter.stdin.close()
            trailer = exporter.stdout.read()
            if exporter.wait() or trailer.strip():
                raise ValueError(error_path.read_text(encoding="utf-8", errors="replace") + trailer)
        except (OSError, ValueError) as error:
            raise ValueError(f"Native detail export failed for {texture}, mip {mip}: {error}") from error
        finally:
            if exporter.poll() is None:
                exporter.kill()

    if not any(tiles):
        raise ValueError(f"Native detail mip {mip} is fully transparent for {texture}")
    dds.unlink()
    print(f"  Exported {sum(tile is not None for tile in tiles)} nontransparent detail tiles", flush=True)
    return {"mip": mip, "width": width, "height": height, "cols": cols, "rows": rows, "tiles": tiles}


def publish_catalog(cache, work, catalog, previous_manifest):
    manifest = cache / "index.json"
    output = work / "index.json"
    output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for asset in work.glob("native-*.webp"):
        published = cache / asset.name
        if published.exists():
            if image_digest(published) != image_digest(asset):
                raise ValueError(f"Existing atlas asset differs from its address: {published.name}")
        else:
            asset.rename(published)
    if (manifest.read_bytes() if manifest.is_file() else None) != previous_manifest:
        raise ValueError("Atlas catalog changed during export. Run again to include its latest changes.")
    output.replace(manifest)


def write_cached_overviews(cache, levels):
    """Add overview crops to existing detail grids without opening game packages."""
    previous_manifest = (cache / "index.json").read_bytes()
    catalog = json.loads(previous_manifest)
    if catalog["version"] != 1:
        raise ValueError("Existing atlas manifest requires a different schema")
    migrated = remove_terrain_layers(catalog)

    work = cache / f"native-overview-{uuid4().hex}"
    work.mkdir()
    updates = 0
    try:
        for region, definition in catalog["regions"].items():
            if levels and region not in levels:
                continue
            for layer in definition["layers"]:
                detail = layer.get("detailTiles")
                if (layer.get("kind") != "game-art" or not detail or detail["tileSize"] != DETAIL_TILE_SIZE
                        or detail["gutter"] != DETAIL_GUTTER):
                    continue
                size = layer["width"], layer["height"]
                mips = detail["levels"]
                if any((level["width"], level["height"]) == size for level in mips):
                    continue
                name = layer["image"]
                if not isinstance(name, str) or not re.fullmatch(r"native-[a-z0-9-]+\.webp", name):
                    raise ValueError(f"Unexpected atlas image basename for {layer['id']}")
                base = overview_level(cache / name, work, layer["source"]["mip"], size)
                mips.append(base)
                updates += 1
                print(f"{region} / {layer['name']}: {sum(tile is not None for tile in base['tiles'])} overview tiles", flush=True)
        if updates or migrated:
            publish_catalog(cache, work, catalog, previous_manifest)
    finally:
        for file in work.iterdir():
            file.unlink()
        work.rmdir()
    return updates


def write_native(divine, data, library, cache, levels):
    game = data / "Gustav.pak"
    virtual = data / "VirtualTextures.pak"
    cache.mkdir(parents=True, exist_ok=True)
    manifest = cache / "index.json"
    previous_manifest = manifest.read_bytes() if manifest.is_file() else None
    if previous_manifest is not None:
        catalog = json.loads(previous_manifest)
        if catalog["version"] != 1:
            raise ValueError("Existing atlas manifest requires a different schema")
        remove_terrain_layers(catalog)
    else:
        catalog = {"version": 1, "regions": {}}

    work = cache / f"native-{uuid4().hex}"
    work.mkdir()
    try:
        textures = texture_bank(resource(divine, game, BANK, work))
        floors = atlas_floors(divine, game, levels, work)
        for level in levels:
            name, maps = MAPS[level]
            region = catalog["regions"].setdefault(level, {"name": name, "layers": []})
            region["layers"] = [layer for layer in region["layers"] if layer.get("kind") != "game-art"]
            for map_id, label, map_key in maps:
                metadata_member = f"{LEVELS}/{level}/WorldMap/{map_key}.lsf"
                fields = attributes(resource(divine, game, metadata_member, work).find("./region/node"))
                if fields["TriggerId"] != map_key:
                    raise ValueError(f"Unexpected world map trigger for {map_id}")
                asset = textures[fields["TextureFilePath"]]
                gtex = asset["GTexFileName"]
                image, receipt, index, mip = native_image(divine, virtual, library, work, gtex, fields)
                image_output = work / f"native-{map_id}.webp"
                image.save(image_output, lossless=True, method=4, exact=True)
                digest = image_digest(image_output)[:12]
                target_name = f"native-{map_id}-{digest}.webp"
                image_output.replace(work / target_name)

                world_width, world_height = float(fields["WorldWidth"]), float(fields["WorldHeight"])
                center_x, center_z = float(fields["WorldX"]), float(fields["WorldZ"])
                dx, dz = world_width / 2, world_height / 2
                min_x, max_x = center_x - dx, center_x + dx
                min_z, max_z = center_z - dz, center_z + dz
                sx, sy = image.width / world_width, image.height / world_height
                layer = {
                    "id": f"native-{map_id}", "name": label, "image": target_name,
                    "kind": "game-art", "floorId": map_id,
                    "width": image.width, "height": image.height,
                    "floor": int(fields["Floor"]), "building": fields["BuildingUUID"],
                    "worldToPixel": [sx, 0, -sx * min_x, 0, -sy, sy * max_z],
                    "bounds": {"minX": min_x, "maxX": max_x, "minZ": min_z, "maxZ": max_z},
                    "source": {
                        "metadataPackage": game.name, "map": metadata_member, "bank": BANK,
                        "asset": asset["ID"], "name": asset["Name"], "texturePackage": virtual.name,
                        "textureIndex": index, "gtex": gtex, "mip": mip,
                        "tiles": receipt["tileCount"], "pages": receipt["pageCount"],
                    },
                }
                if gtex in GTS_SIZE_OVERRIDES:
                    layer["source"]["declaredBitmapSize"] = [int(fields["Width"]), int(fields["Height"])]
                    layer["source"]["nativeBitmapSize"] = [receipt["width"], receipt["height"]]
                if map_key in floors:
                    min_y, max_y, footprint = floors[map_key]
                    layer.update(minY=min_y, maxY=max_y, footprint=footprint)
                region["layers"].append(layer)
                print(f"{level} / {label}: {image.width}×{image.height}, "
                      f"mip {mip}, {receipt['tileCount']} original color tiles", flush=True)
                image.close()
                if mip:
                    size = receipt["width"], receipt["height"]
                    layer["detailTiles"] = {
                        "tileSize": DETAIL_TILE_SIZE, "gutter": DETAIL_GUTTER,
                        "levels": [native_detail_level(virtual, library, work, work / index, gtex, size, detail_mip)
                                   for detail_mip in range(mip)],
                    }
                    layer["detailTiles"]["levels"].append(
                        overview_level(work / target_name, work, mip, (layer["width"], layer["height"]))
                    )
                # These pages can be reused by this map's mips. Release them before the next map.
                for page in work.glob("*.gtp"):
                    page.unlink()

        publish_catalog(cache, work, catalog, previous_manifest)
    finally:
        for file in work.iterdir():
            file.unlink()
        work.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=STEAM_DATA, help="BG3 installation Data directory")
    parser.add_argument("--divine", type=Path, default=DIVINE, help="Path to Divine.exe from LSLib")
    parser.add_argument("--lslib", type=Path, default=DEFAULT_LIBRARY, help="LSLib library directory")
    parser.add_argument("--pwsh", help=argparse.SUPPRESS)
    parser.add_argument("--region", choices=MAPS, action="append", help="Native regions to add")
    parser.add_argument("--tile-overviews", action="store_true", help="Tile existing overview images without extracting game files")
    args = parser.parse_args()
    if args.tile_overviews:
        print(f"Published overview tiles for {write_cached_overviews(HERE / 'cache', args.region)} layers")
        return
    if not all((args.data / name).is_file() for name in ("Gustav.pak", "VirtualTextures.pak")):
        parser.error("Set --data to the directory containing Gustav.pak and VirtualTextures.pak")
    if not args.divine.is_file() or not (args.lslib / "LSLib.dll").is_file():
        parser.error("Set --divine and --lslib to the local LSLib binaries")
    write_native(args.divine.resolve(), args.data.resolve(), args.lslib.resolve(),
                 HERE / "cache", args.region or ["SCL_Main_A"])


if __name__ == "__main__":
    main()
