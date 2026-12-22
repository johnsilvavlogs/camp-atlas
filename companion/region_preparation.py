"""Schedule native map preparation from the listener's verified live positions."""

from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
import time

if __package__:
    from . import asset_http
    from .atlas.build_atlas import MAPS
    from .path_support import native_path
    from .snapshot_freshness import valid_serial
else:
    import asset_http
    from atlas.build_atlas import MAPS
    from path_support import native_path
    from snapshot_freshness import valid_serial


RETRY_FILE = ".region-preparation.json"
RETRY_DELAYS = (15, 60, 0)
CLAIM_SECONDS = 15 * 60
BUSY = 75
SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
OVERVIEW = re.compile(r"native-[a-z0-9-]+-[0-9a-f]{12}\.webp")


def file_revision(path):
    try:
        return asset_http.file_revision(path)
    except OSError:
        return None


@lru_cache(maxsize=8)
def read_revision(path, revision):
    value = json.loads(asset_http.read_file_revision(path, revision))
    return value if isinstance(value, dict) else {}


def read_catalog(path, revision):
    if revision is None or revision[-1] > asset_http.MAX_TEXT_BYTES:
        return {}
    try:
        return read_revision(path, revision)
    except (OSError, ValueError, RecursionError):
        return {}


def retry_record(records, region):
    entry = records.get(region)
    if isinstance(entry, dict):
        attempts, after = entry.get("attempts"), entry.get("retryAt")
        if (type(attempts) is int and 1 <= attempts <= len(RETRY_DELAYS) and
                type(after) in (int, float) and 0 <= after < float("inf")):
            return attempts, after
    return 0, 0


def live_regions(status):
    frame = status.get("snapshot") or {}
    session = frame.get("sessionId")
    if (status.get("source") != "live" or not isinstance(session, str) or
            not SESSION.fullmatch(session) or not valid_serial(frame.get("sequence"))):
        return ()
    party = frame["party"]
    focus = frame.get("focusId") or (party[0]["id"] if len(party) == 1 else None)
    ordered = sorted(party, key=lambda member: member["id"] != focus)
    regions = {}
    for member in ordered:
        if not all(type(value) is int or (type(value) is float and math.isfinite(value))
                   for value in (member.get("x"), member.get("z"))):
            continue
        region = member.get("region", frame.get("region") if member["id"] == focus else None)
        if isinstance(region, str) and region in MAPS:
            regions[region] = None
    return tuple(regions)


def native_overviews(cache, region, entry):
    """A catalog entry alone does not prove usable original artwork is present."""
    if not isinstance(entry, dict) or not isinstance(entry.get("layers"), list):
        return False
    present = set()
    for layer in entry["layers"]:
        if not isinstance(layer, dict) or layer.get("kind") != "game-art":
            continue
        image, floor = layer.get("image"), layer.get("floorId")
        affine = layer.get("worldToPixel")
        if (not isinstance(image, str) or not OVERVIEW.fullmatch(image) or not isinstance(floor, str) or
                not isinstance(affine, list) or len(affine) != 6 or
                not all(type(value) is int or (type(value) is float and math.isfinite(value)) for value in affine)):
            return False
        try:
            info = (cache / image).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
                return False
        except OSError:
            return False
        present.add(floor)
    return all(floor in present for floor, _, _ in MAPS[region][1])


@lru_cache(maxsize=16)
def region_ready(index, revision, region, _recent):
    catalog = read_catalog(index, revision)
    entries = catalog.get("regions")
    return (catalog.get("version") == 1 and isinstance(entries, dict) and
            native_overviews(index.parent, region, entries.get(region)))


class RegionPreparation:
    def __init__(self, root, atlas, assets, data, lslib):
        self.root, self.atlas, self.assets = root, atlas, assets
        self.data, self.lslib = data, lslib
        self._lock = threading.Lock()
        self._region = None
        self._defer = {}
        self._failed = set()

    def status(self, result, *, native):
        index = self.atlas / "index.json"
        revision = file_revision(index)
        update = {"mapRevision": "-".join(map(str, revision[1:])) if revision else ""}
        candidates = live_regions(result) if native else ()
        if not candidates or file_revision(self.assets / "index.json") is None:
            return update
        now = time.time()
        missing = [region for region in candidates if not region_ready(index, revision, region, int(now // 5))]
        if not missing:
            return update
        receipt = self.atlas / RETRY_FILE
        records = read_catalog(receipt, file_revision(receipt))
        another_claim = any(isinstance(record, dict) and record.get("running") is True and
                            retry_record(records, region)[1] > now for region, record in records.items())
        preparing, unavailable = [], []
        monotonic = time.monotonic()
        with self._lock:
            for region in missing:
                attempts, after = retry_record(records, region)
                if (region in self._failed or (attempts == len(RETRY_DELAYS) and now >= after)):
                    unavailable.append(region)
                    continue
                preparing.append(region)
                if (not another_claim and self._region is None and now >= after and
                        monotonic >= self._defer.get(region, 0)):
                    self._region = region
                    try:
                        threading.Thread(target=self._prepare, args=(region,), name="camp-atlas-map-preparation",
                                         daemon=True).start()
                    except RuntimeError:
                        self._failed.add(region)
                        self._region = None
        if preparing:
            update["preparingRegions"] = preparing
        if unavailable:
            update["unavailableRegions"] = unavailable
        return update

    def _prepare(self, region):
        command = [sys.executable, "-B", "-Xutf8", str(self.root / "prepare_art.py"),
                   "--data", str(self.data), "--lslib", str(self.lslib),
                   "--assets-cache", str(self.assets), "--atlas-cache", str(self.atlas),
                   "--missing-region", region]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        reported = False
        try:
            process = subprocess.run(command, cwd=self.root, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
                                     timeout=CLAIM_SECONDS)
            reported = process.returncode in (0, BUSY)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            receipt = self.atlas / RETRY_FILE
            attempts, _ = retry_record(read_catalog(receipt, file_revision(receipt)), region)
            with self._lock:
                if not reported and not attempts:
                    self._failed.add(region)
                self._defer[region] = time.monotonic() + 10
                self._region = None


@lru_cache(maxsize=1)
def installed_preparation(root, private, atlas, assets, data, lslib):
    if (private is not None and data and lslib and native_path(atlas) == native_path(private / "atlas") and
            native_path(assets).is_relative_to(native_path(private / "assets"))):
        return RegionPreparation(root, atlas, assets, Path(data), Path(lslib))
    return None


def installed_status(root, private, atlas, assets, result, *, native):
    manager = installed_preparation(root, private, atlas, assets,
                                    os.environ.get("CAMP_ATLAS_GAME_DATA"), os.environ.get("CAMP_ATLAS_LSLIB"))
    return manager.status(result, native=native) if manager else {}
