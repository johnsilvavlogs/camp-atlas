"""Build the Camp Atlas maps for the installed Act Two Expansion campaign."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_atlas import DIVINE, HERE, attributes, remove_terrain_layers, resource
from build_native_atlas import DEFAULT_LIBRARY, native_image, texture_bank


MODULE = "ActTwoExpansion_41ec643a-e2ad-e69d-52c2-920a6f4a98ad"
MOD_PAK = Path(os.environ.get("LOCALAPPDATA", ".")) / (
    f"Larian Studios/Baldur's Gate 3/Mods/{MODULE}.pak"
)
LEVELS = f"Mods/{MODULE}/Levels"
WILDS = "CHI_Main_A"
CAMP_MAP = f"{LEVELS}/{WILDS}/WorldMap/107a8f97-a9c7-45b0-ae09-c6cc38bbdec7.lsf"
CAMP_TEXTURE_ID = "03e003ec-09f5-47ed-83d8-1365b17a6bd2"
CAMP_BANK = f"Public/{MODULE}/Content/Generated/[PAK]_Minimaps/{CAMP_TEXTURE_ID}.lsf"


def mod_layer(cache, work, image, identifier, title, bounds, source):
    x0, x1, z0, z1 = bounds
    sx, sy = image.width / (x1 - x0), image.height / (z1 - z0)
    output = work / f"{identifier}.webp"
    image.save(output, lossless=True, method=4, exact=True)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()[:12]
    target = cache / f"{identifier}-{digest}.webp"
    output.replace(target)
    return {
        "id": identifier, "name": title, "kind": "game-art", "image": target.name,
        "floorId": identifier.removeprefix("native-"),
        "width": image.width, "height": image.height, "floor": 0, "building": "",
        "bounds": {"minX": x0, "maxX": x1, "minZ": z0, "maxZ": z1},
        "worldToPixel": [sx, 0, -sx * x0, 0, -sy, sy * z1], "source": source,
    }


def build_camp(divine, package, library, cache, work):
    fields = attributes(resource(divine, package, CAMP_MAP, work).find("./region/node"))
    bank = texture_bank(resource(divine, package, CAMP_BANK, work))
    if fields["TextureFilePath"] != CAMP_TEXTURE_ID:
        raise ValueError("The Chionthar Wilds camp references an unexpected texture")
    asset = bank[CAMP_TEXTURE_ID]
    if asset["Name"] != "MINIMAP_CHI_Main_A_FloorTrigger_030":
        raise ValueError("The texture bank resource does not describe the Chionthar Wilds camp")
    index_member = f"Generated/Public/{MODULE}/VirtualTextures/{asset['TileSetFileName']}.gts"
    image, receipt, _, mip = native_image(
        divine, package, library, work, asset["GTexFileName"], fields, index_member=index_member
    )
    x, z = float(fields["WorldX"]), float(fields["WorldZ"])
    rx, rz = float(fields["WorldWidth"]) / 2, float(fields["WorldHeight"]) / 2
    layer = mod_layer(cache, work, image, "native-chionthar-wilds-camp", "Chionthar Wilds Camp",
                      (x - rx, x + rx, z - rz, z + rz), {
        "metadataPackage": package.name, "texturePackage": package.name,
        "map": CAMP_MAP, "bank": CAMP_BANK, "asset": asset["ID"], "name": asset["Name"],
        "textureIndex": index_member, "gtex": asset["GTexFileName"], "mip": mip,
        "tiles": receipt["tileCount"], "pages": receipt["pageCount"],
    })
    print(f"Chionthar Wilds Camp: {image.width}×{image.height}, mip {mip}, "
          f"{receipt['tileCount']} native color tiles", flush=True)
    return {"name": "Chionthar Wilds", "layers": [layer]}


def build(divine, package, library, cache):
    cache.mkdir(parents=True, exist_ok=True)
    manifest = cache / "index.json"
    catalog = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {
        "version": 1, "regions": {},
    }
    if catalog["version"] != 1:
        raise ValueError("Existing atlas manifest requires a different schema")
    remove_terrain_layers(catalog)
    work = cache / f"expansion-{uuid4().hex}"
    work.mkdir()
    try:
        catalog["regions"][WILDS] = build_camp(divine, package, library, cache, work)
        output = work / "index.json"
        output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        output.replace(manifest)
    finally:
        for file in work.iterdir():
            file.unlink()
        work.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mod-package", type=Path, default=MOD_PAK, help="Installed Act Two Expansion PAK")
    parser.add_argument("--divine", type=Path, default=DIVINE, help="Path to Divine.exe from LSLib")
    parser.add_argument("--lslib", type=Path, default=DEFAULT_LIBRARY, help="LSLib library directory")
    parser.add_argument("--pwsh", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.mod_package.is_file():
        parser.error("Set --mod-package to the installed Act Two Expansion PAK")
    if not args.divine.is_file() or not (args.lslib / "LSLib.dll").is_file():
        parser.error("Set --divine and --lslib to the local LSLib binaries")
    build(args.divine.resolve(), args.mod_package.resolve(), args.lslib.resolve(), HERE / "cache")
    print("Original map art is unavailable for Rivington Outskirts.")


if __name__ == "__main__":
    main()
