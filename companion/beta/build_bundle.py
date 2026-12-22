"""Build the small Windows tester ZIP from an explicit list of redistributable project files."""

import argparse
from hashlib import sha256
from pathlib import Path, PurePosixPath
import os
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


APP = Path(__file__).resolve().parents[1]
PREFIX = "Camp Atlas/"
ROOT_FILES = ("Setup Camp Atlas.cmd", "Open Map.cmd", "Share Screen.cmd", "Check Setup.cmd", "READ ME.txt")
FILES = {
    "": ("server.py", "tablet.py", "snapshot_freshness.py", "path_support.py", "asset_http.py", "live_transport.py",
         "inventory_metadata.py", "prepare_art.py", "exporter_identity.py", "game_tools.py", "pair.js", "tablet.css",
         "screen_qr.py", "screen_access.py", "screen_control.py", "screens.js", "screens.html", "connect.html",
         "screen_network.py", "region_preparation.py",
         "Start-Tablet.ps1", "Prepare-TabletCertificate.ps1"),
    "web": ("index.html", "app.js", "app.css", "app.webmanifest", "camp-atlas.png", "filigree.svg", "vellum.png", "map.js", "live-data.js",
            "party-edges.js", "screen-follow.js", "roster.js", "party.css", "native-ui.css", "sheet.js", "repertoire.js", "repertoire.css"),
    "assets": ("build_assets.py", "build_descriptions.py", "build_item_effects.py", "build_ui_assets.py",
               "effect_descriptions.py", "item_details.py", "item_effect_terms.py", "item_gameplay_effects.py",
               "item_spell_effects.py", "refresh_live_assets.py"),
    "saved": ("prepare_campaign.py", "import_save.py", "camp_roster.py", "newage.py"),
    "atlas": ("build_atlas.py", "build_native_atlas.py", "build_expansion_atlas.py", "import_saved_overlay.py"),
    "native": ("CampAtlas.GameTools.dll", "CampAtlas.GameTools.runtimeconfig.json"),
    "game": ("BG3CompanionExporter.pak", "Update-Exporter.ps1"),
    "beta": ("Run-CampAtlas.ps1", "setup.py", "install_game.py", "Prepare-Tools.ps1", "download_lslib.py",
             "DotNet-Runtime.ps1", "extract_dotnet_runtime.py", "dotnet-10.0.15-files.json", "Compact-ToolFiles.ps1",
             "lslib-1.20.4-sha256.json", "python-3.13.17-compressible-files.json", "LSLib-LICENSE.txt",
             "requirements-x64.txt", "measure.py", "PERFORMANCE.md"),
}


def inputs():
    files = {name: APP / "beta" / name for name in ROOT_FILES}
    for folder, names in FILES.items():
        for name in names:
            files[str(PurePosixPath("companion", folder, name))] = APP / folder / name
    return files


def payload(file):
    data = file.read_bytes()
    if file.suffix in (".png", ".pak", ".dll"):
        return data
    data = data.replace(b"\r\n", b"\n")
    if file.suffix in (".cmd", ".ps1", ".txt"):
        data = data.replace(b"\n", b"\r\n")
    return data


def build(destination):
    if destination.suffix.lower() != ".zip":
        raise ValueError("Choose a .zip output file.")
    files = {name: payload(file) for name, file in sorted(inputs().items())}
    manifest = "".join(f"{sha256(data).hexdigest()}  {name}\n" for name, data in files.items()).encode("utf-8")
    files["SHA256SUMS.txt"] = manifest
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, suffix=".zip.tmp", delete=False) as pending:
        temp = Path(pending.name)
    try:
        with ZipFile(temp, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data in sorted(files.items()):
                entry = ZipInfo(PREFIX + name, (2026, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=9)
        with ZipFile(temp) as archive:
            if set(archive.namelist()) != {PREFIX + name for name in files} or any(
                    archive.read(PREFIX + name) != data for name, data in files.items()):
                raise ValueError("Archive verification failed.")
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    print(f"{destination.resolve()}\n{destination.stat().st_size:,} bytes\nSHA-256 {sha256(destination.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    build(parser.parse_args().output)
