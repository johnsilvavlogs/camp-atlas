"""Rebuild the Beta 17 payload from source. Requires Windows and local build tools."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from verify_release import MANIFEST, ROOT, check, check_sources, check_payload


def verified_tools(directory, stage):
    pins = json.loads((ROOT / "companion/beta/lslib-1.20.4-sha256.json").read_text(encoding="utf-8"))
    tools = stage / "tools"
    tools.mkdir()
    for name, expected in pins.items():
        contents = (directory / name).read_bytes()
        check(contents, expected, name)
        (tools / name).write_bytes(contents)
    print(f"Matched {len(pins)} LSLib files.", flush=True)
    return tools


def prepare(release, directory, stage):
    tools = verified_tools(directory, stage)
    # Work exclusively from the recorded source list. Untracked files in a
    # developer's checkout must never be included in the exporter or app.
    for name in release["sourceSha256"]:
        dest = stage / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    app = stage / "companion"
    bridge = app / "native"
    config = bridge / "CampAtlas.GameTools.runtimeconfig.json"
    pak = app / "game/BG3CompanionExporter.pak"
    out = stage / "out"
    env = {**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"}
    # This project uses the installed SDK and one local DLL. No NuGet packages.
    nuget = stage / "NuGet.Config"
    nuget.write_text("<configuration><packageSources><clear /></packageSources></configuration>", encoding="utf-8")
    subprocess.run(["dotnet", "build", bridge / "CampAtlas.GameTools.csproj", "-c", "Release",
                    "-o", out, f"-p:LSLibDirectory={tools}", f"-p:RestoreConfigFile={nuget}",
                    "-p:UseSharedCompilation=false"], check=True, cwd=stage, env=env)
    if (out / config.name).read_bytes().replace(b"\r\n", b"\n") != config.read_bytes().replace(b"\r\n", b"\n"):
        raise ValueError("SDK runtime configuration differs from the release")
    shutil.copyfile(out / "CampAtlas.GameTools.dll", bridge / "CampAtlas.GameTools.dll")
    subprocess.run(["dotnet", "--roll-forward", "LatestMajor", tools / "Divine.dll",
                    "-g", "bg3", "-a", "create-package", "-s", pak.parent / "source", "-d", pak],
                   check=True, cwd=tools, env=env)
    for name, expected in release["generatedSha256"].items():
        check((stage / name).read_bytes(), expected, name)
    print("Matched the game data helper and the exporter.", flush=True)
    payload = stage / "CampAtlas.zip"
    subprocess.run([sys.executable, "-I", "-B", app / "beta/build_bundle.py", "--output", payload],
                   cwd=stage, check=True)
    check_payload(payload.read_bytes(), release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lslib", type=Path, required=True, help="LSLib 1.20.4 Packed/Tools directory")
    parser.add_argument("--prepare-tests", action="store_true",
                        help="leave the verified DLL and PAK in their ignored test paths")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Use a Windows x64 build machine")
    try:
        release = json.loads(MANIFEST.read_text(encoding="utf-8"))
        check_sources(release)
        with tempfile.TemporaryDirectory(prefix="camp-atlas-") as work:
            stage = Path(work)
            prepare(release, args.lslib.resolve(strict=True), stage)
            if args.prepare_tests:
                for name, expected in release["generatedSha256"].items():
                    dest = ROOT / name
                    if dest.exists():
                        check(dest.read_bytes(), expected, name)
                    else:
                        with dest.open("xb") as target:
                            target.write((stage / name).read_bytes())
                print("The two build products are ready for local tests.")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Rebuild failed: {error}\n")


if __name__ == "__main__":
    main()
