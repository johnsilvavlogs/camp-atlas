"""Keep Windows disk operations independent of the classic 260-character path limit."""

import os
from hashlib import sha256
from pathlib import Path


def display_path(path):
    value = os.fspath(path)
    if os.name == "nt":
        if value[:8].casefold() == "\\\\?\\unc\\":
            value = "\\\\" + value[8:]
        elif value.startswith("\\\\?\\"):
            value = value[4:]
            if len(value) < 3 or value[1:3] != ":\\":
                raise ValueError("Expected a local drive or UNC file path.")
        elif value.startswith("\\\\.\\"):
            raise ValueError("Expected a file path rather than a device path.")
    return Path(os.path.abspath(value))


def native_path(path):
    absolute = display_path(path)
    if os.name != "nt":
        return absolute
    value = str(absolute)
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def map_storage_key(data, assets, atlas, live, saved, profiles):
    """Identify the actual map sources for both setup and the loopback listener."""
    if data is None:
        return None
    roots = (data, assets, atlas, live, saved, profiles)
    names = (os.path.normcase(str(display_path(native_path(path).resolve()))) if path is not None else ""
             for path in roots)
    return sha256("\0".join(names).encode("utf-8")).hexdigest()
