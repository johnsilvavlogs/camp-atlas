"""Invoke the Camp Atlas bridge with the same private .NET runtime as Divine."""

import os
from pathlib import Path
import shutil

from companion.path_support import display_path


_DLL = Path(__file__).resolve().with_name("native") / "CampAtlas.GameTools.dll"
_RUNTIMECONFIG = _DLL.with_suffix(".runtimeconfig.json")


def dependency_files():
    return (_DLL, _RUNTIMECONFIG)


def dotnet_host(dotnet=None):
    executable = "dotnet.exe" if os.name == "nt" else "dotnet"
    if dotnet is not None:
        host = display_path(dotnet)
        return host / executable if host.is_dir() else host
    for name in ("DOTNET_ROOT_X64", "DOTNET_ROOT"):
        if root := os.environ.get(name):
            return display_path(root) / executable
    if os.name == "nt":
        if program_files := os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles"):
            host = Path(program_files) / "dotnet" / executable
            if host.is_file():
                return host
    return shutil.which(executable) or executable


def command(library, operation, *args, dotnet=None):
    if library is None:
        location = "-"
    else:
        location = display_path(library)
        if location.name.casefold() == "lslib.dll":
            location = location.parent
    return [str(dotnet_host(dotnet)), str(display_path(_DLL)), str(location), operation, *map(str, args)]
