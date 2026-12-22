"""Build the Windows x64 Camp Atlas setup EXE from the release ZIP allowlist."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
from shutil import rmtree
import subprocess
import sys
from uuid import uuid4


SOURCE = Path(__file__).resolve().parent


@contextmanager
def build_directory(parent):
    # Inherit the output directory's Windows ACL for child build processes.
    directory = parent / f"camp-atlas-build-{uuid4().hex}"
    directory.mkdir()
    try:
        yield directory
    finally:
        rmtree(directory)


def compile_setup(payload, output, version):
    match = re.fullmatch(r"([0-9]{1,5}(\.[0-9]{1,5}){2})(?:-(?:alpha|beta|rc)\.([0-9]{1,5}))?", version)
    if match is None:
        raise ValueError("Use a release version such as 0.1.0 or 0.1.0-beta.2.")
    numeric = match[1] + "." + (match[3] or "0")
    if any(int(part) >= 65535 for part in numeric.split(".")):
        raise ValueError("Windows file version components must be smaller than 65535.")
    if output.suffix.lower() != ".exe":
        raise ValueError("Choose an .exe output file.")
    windows = Path(os.environ["SystemRoot"])
    framework = windows / "Microsoft.NET" / "Framework64" / "v4.0.30319"
    compiler = framework / "csc.exe"
    if not compiler.is_file():
        raise FileNotFoundError("The Windows x64 .NET Framework compiler (csc.exe) is required to build Setup.")
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with build_directory(output.parent) as scratch:
        icon = scratch / "CampAtlas.ico"
        logo = SOURCE.parent / "web" / "camp-atlas.png"
        powershell = windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", """
            $ErrorActionPreference = 'Stop'
            Add-Type -AssemblyName System.Drawing
            $image = [Drawing.Image]::FromFile($env:CAMP_ATLAS_BUILD_LOGO)
            $bitmap = [Drawing.Bitmap]::new($image, 48, 48)
            $icon = [Drawing.Icon]::FromHandle($bitmap.GetHicon())
            $file = [IO.File]::Create($env:CAMP_ATLAS_BUILD_ICON)
            try { $icon.Save($file) } finally { $file.Dispose(); $bitmap.Dispose(); $image.Dispose() }
        """], env={**os.environ, "CAMP_ATLAS_BUILD_LOGO": str(logo), "CAMP_ATLAS_BUILD_ICON": str(icon)}, check=True)
        digest = sha256(payload.read_bytes()).hexdigest()
        launcher_info = scratch / "DesktopVersion.cs"
        launcher_info.write_text(f'''using System.Reflection;
[assembly: AssemblyTitle("Camp Atlas")]
[assembly: AssemblyProduct("Camp Atlas")]
[assembly: AssemblyDescription("Open the Camp Atlas map for Baldur's Gate 3")]
[assembly: AssemblyVersion("{numeric}")]
[assembly: AssemblyFileVersion("{numeric}")]
[assembly: AssemblyInformationalVersion("{version}")]
''', encoding="utf-8")
        release = scratch / "Release.cs"
        release.write_text(f'''using System.Reflection;
[assembly: AssemblyTitle("Camp Atlas Setup")]
[assembly: AssemblyProduct("Camp Atlas")]
[assembly: AssemblyDescription("Set up the Camp Atlas companion for Baldur's Gate 3")]
[assembly: AssemblyVersion("{numeric}")]
[assembly: AssemblyFileVersion("{numeric}")]
[assembly: AssemblyInformationalVersion("{version}")]
internal static class Release {{
    public const string Version = "{version}";
    public const string PayloadSha256 = "{digest}";
}}
''', encoding="utf-8")
        references = ("System.IO.Compression.dll", "System.Windows.Forms.dll", "System.Drawing.dll",
                      "System.Web.Extensions.dll", "System.Management.dll")
        compiler_args = [str(compiler), "/nologo", "/warnaserror+", "/target:winexe", "/platform:x64", "/optimize+",
                         f"/win32icon:{icon}", *(f"/reference:{framework / name}" for name in references)]
        desktop_sources = [str(SOURCE / name) for name in ("DesktopLauncher.cs", "DesktopWindow.cs", "MapLaunch.cs")]
        launcher = scratch / "desktop" / "Camp Atlas.exe"
        launcher.parent.mkdir()
        subprocess.run([*compiler_args, f"/out:{launcher}", f"/win32manifest:{SOURCE / 'desktop.manifest'}",
                        "/main:DesktopLauncher", *desktop_sources, str(launcher_info)], check=True)
        binary = scratch / output.name
        subprocess.run([*compiler_args, f"/out:{binary}", f"/win32manifest:{SOURCE / 'setup.manifest'}", "/main:Setup",
                        f"/resource:{payload},CampAtlas.Payload", f"/resource:{icon},CampAtlas.Icon",
                        f"/resource:{launcher},CampAtlas.DesktopLauncher", *desktop_sources,
                        str(SOURCE / "Setup.cs"), str(SOURCE / "SetupWindow.cs"), str(release)], check=True)
        subprocess.run([str(binary), "/verify"], check=True)
        os.replace(binary, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", default="0.1.0-beta.17")
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with build_directory(output.parent) as directory:
        payload = directory / "CampAtlas.zip"
        subprocess.run([sys.executable, str(SOURCE.parent / "beta" / "build_bundle.py"),
                        "--output", str(payload)], check=True)
        compile_setup(payload, output, args.version)
    print(f"{output}\n{output.stat().st_size:,} bytes\nSHA-256 {sha256(output.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
