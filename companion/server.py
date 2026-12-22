"""Serve a read-only Baldur's Gate 3 companion on this computer."""

import argparse
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import errno
from functools import lru_cache
from hashlib import sha256
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import socket
from socketserver import TCPServer
import subprocess
import sys
from tempfile import NamedTemporaryFile
import threading
import time
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
import webbrowser

if __package__:
    from . import asset_http, region_preparation, screen_control
    from .atlas.build_atlas import remove_terrain_layers
    from .path_support import map_storage_key, native_path
    from .live_transport import LiveHistory, _same_scalar
    from .inventory_metadata import nonnegative, with_inventory_metadata
    from .snapshot_freshness import (
        BASE_FIELD, RECEIPT_MAX_ROWS, FreshnessLease, FreshnessReceipt, _plain_directory, _plain_file,
        file_identity, read_file, valid_serial,
    )
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import asset_http
    import region_preparation
    import screen_control
    from atlas.build_atlas import remove_terrain_layers
    from path_support import map_storage_key, native_path
    from live_transport import LiveHistory, _same_scalar
    from inventory_metadata import nonnegative, with_inventory_metadata
    from snapshot_freshness import (
        BASE_FIELD, RECEIPT_MAX_ROWS, FreshnessLease, FreshnessReceipt, _plain_directory, _plain_file,
        file_identity, read_file, valid_serial,
    )


ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
USER_DATA = Path(os.environ["CAMP_ATLAS_DATA_DIR"]).resolve() if os.environ.get("CAMP_ATLAS_DATA_DIR") else None
ATLAS = Path(os.environ.get("CAMP_ATLAS_ATLAS") or (USER_DATA / "atlas" if USER_DATA else ROOT / "atlas" / "cache"))
ASSETS = Path(os.environ.get("CAMP_ATLAS_ASSETS") or (USER_DATA / "assets" if USER_DATA else ROOT / "assets" / "cache"))
SAVED = Path(os.environ.get("CAMP_ATLAS_SNAPSHOT") or
             ((USER_DATA / "saved" if USER_DATA else ROOT / "saved" / "cache") / "snapshot.json"))
if USER_DATA:
    ATLAS, ASSETS, SAVED = map(native_path, (ATLAS, ASSETS, SAVED))
LIVE = (Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        / "Larian Studios" / "Baldur's Gate 3" / "Script Extender" / "BG3Companion" / "state.json")
PORT = 48743
TABLET_PORTS = {48744, 48745}
IDENTITY_TIMEOUT = 0.75
ENDPOINT_LOCK_TIMEOUT = 6
FRESH_SECONDS = 5
RECEIPT_RETRY_PAUSE_SECONDS = 0.00025
RELATIONS_FRESH_SECONDS = 8
SHEET_FRESH_SECONDS = 8
RELATIONS_AFTER_FRAME_SECONDS = 3
MAX_SNAPSHOT = 2 * 1024 * 1024
MAX_PLAYER_SIDECAR = 16 * 1024
PLAYER_SAMPLE_SECONDS = 6
MAX_WAYPOINT_SIDECAR = 64 * 1024
WAYPOINT_SAMPLE_SECONDS = 12
SAMPLE_CLOCK_JITTER = 2
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
NATIVE_DETAIL = re.compile(r"native-detail-[0-9a-f]{64}\.webp")
FOG_BOUNDS = ("minX", "minZ", "maxX", "maxZ")
CANONICAL_ACTOR_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
MAP_KEY = re.compile(r"[A-Za-z0-9_-]{1,160}")
WEB_FILES = {"index.html", "app.css", "native-ui.css", "app.js", "map.js", "sheet.js", "app.webmanifest",
             "camp-atlas.png", "filigree.svg", "vellum.png", "roster.js", "party.css", "party-edges.js", "repertoire.js",
             "repertoire.css", "live-data.js", "screen-follow.js"}
DETAIL_FRESH_SECONDS = 25
INVENTORY_METADATA_FRESH_SECONDS = 45
INVENTORY_FACTS = ("inventoryTab", "itemUseType", "isEquipment", "isWeapon", "isGold",
                   "isCampSupply", "isContainer", "pickupOrder", "weight", "value")
AUTHORED_INVENTORY_FIELDS = ("inventoryTab", "itemUseType", "supplyValue", "objectCategory", "unitValueGold")
MAX_ITEM_EFFECTS = 24
HEAVY_FIELDS = {"inventory", "spells", "statuses", "savedStatusIds", "portraitFile", "repertoire",
                "sheetSequence", "sheetEpoch"}
STATIC_POSITION_FIELDS = ("equipment", "classes", "abilities", "portraitIconKeys")
ASSET_INDEX_KEYS = {"version", "icons", "portraits", "items", "templates", "classIcons", "abilityIcons",
                    "statusIcons", "spellIcons", "statIcons", "statuses", "spellNames", "statusNames", "descriptions"}
DESCRIPTION_GROUPS = ("statuses", "spells", "abilities", "classes", "subclasses", "passives")
REPERTOIRE_GROUPS = ("known", "prepared", "prepare", "exchange", "actions", "bonus", "reactions", "other")
OPAQUE_LABEL = re.compile(r"(?:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|h[a-f0-9g]{32,36})(?:;[0-9]+)?", re.I)
SPELL_ID_PREFIX = re.compile(r"^(?:Mod_)?(?:Target|Projectile|Shout|Zone|Rush|Throw|Jump|Teleportation|Wall)_")



def utc_string(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def parse_date(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return moment.timestamp() if moment.tzinfo else None
    except (ValueError, OSError, OverflowError):
        return None


def valid_snapshot(frame):
    if not isinstance(frame, dict) or frame.get("schemaVersion") != 1:
        return False
    party = frame.get("party")
    if not isinstance(frame.get("sessionId"), str) or not isinstance(party, list) or not party:
        return False
    camp = frame.get("camp", [])
    if not isinstance(camp, list):
        return False
    members = party + camp
    return (all(isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"] for p in members)
            and len({p["id"] for p in members}) == len(members))


def valid_relations(frame):
    if (not isinstance(frame, dict) or frame.get("schemaVersion") != 1
            or not isinstance(frame.get("sessionId"), str) or not frame["sessionId"]):
        return False
    links = frame.get("relations")
    if links == {}:
        return True
    return isinstance(links, list) and all(
        isinstance(edge, dict) and all(isinstance(edge.get(key), str) and edge[key] for key in ("id", "ownerId"))
        for edge in links
    ) and len({edge["id"] for edge in links}) == len(links)


def sampled_sequence(sample, current):
    return type(sample) is int and type(current) is int and 0 < sample <= current


def current_scan(frame, sample):
    """A live position cannot renew a scan completed before the most recent wake."""
    if frame.get("sheetProtocol") != 1:
        return True
    return (not frame.get("powerSaving") and sampled_sequence(frame.get("refreshSequence"), sample)
            and sampled_sequence(sample, frame.get("sequence")))


def basic_equipment(result, frame):
    member = result["member"]
    sequence = member.pop("sheetSequence", None)
    epoch = member.pop("sheetEpoch", None)
    now = time.time()
    known = map_number(epoch) and 0 < epoch <= now + 2
    current = (known and result["source"] == "live" and current_scan(frame, sequence)
               and 0 <= now - epoch < SHEET_FRESH_SECONDS)
    if current:
        # An actor with no equipped items has a known empty sheet.
        member.setdefault("equipment", [])
    sampled = known or "equipment" in member
    result["equipmentSource"] = "live" if current else "sampled" if sampled else "pending"
    result["equipmentAt"] = utc_string(epoch) if known else None


def finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Non-finite JSON number")
    return value


_json_options = {"parse_float": finite_float, "parse_constant": finite_float}
_decode_json = json.JSONDecoder(**_json_options).raw_decode
_json_space = re.compile(r"[ \r\n\t]*")


def json_space(text, start):
    return _json_space.match(text, start).end()


def decode_object(text, start, decode_field):
    """Decode an object while letting a caller reuse selected values by their exact JSON text."""
    pos = json_space(text, start + 1)
    fields = {}
    if text[pos:pos + 1] == "}":
        return fields, pos + 1
    while text[pos:pos + 1] == '"':
        key, pos = _decode_json(text, pos)
        pos = json_space(text, pos)
        if text[pos:pos + 1] != ":":
            break
        value, pos = decode_field(key, json_space(text, pos + 1))
        fields[key] = value
        pos = json_space(text, pos)
        separator = text[pos:pos + 1]
        if separator == "}":
            return fields, pos + 1
        if separator != ",":
            break
        pos = json_space(text, pos + 1)
    raise ValueError("Invalid JSON object")


def decode_snapshot(raw, repeated_fields, previous, *, whole_members=False):
    """Reuse byte-identical party records or selected fields across complete rewrites."""
    text = raw.decode(json.detect_encoding(raw), errors="surrogatepass")
    retained = {}

    def decode_repeated(slot, start, separators):
        if cached := previous.get(slot):
            token, value = cached
            end = start + len(token)
            if text.startswith(token, start):
                boundary = json_space(text, end)
                if text[boundary:boundary + 1] in separators:
                    retained[slot] = cached
                    return value, end
        value, end = _decode_json(text, start)
        retained[slot] = text[start:end], value
        return value, end

    def decode_party_field(key, start):
        if key != "party" or text[start:start + 1] != "[":
            return _decode_json(text, start)
        pos = json_space(text, start + 1)
        members = []
        if text[pos:pos + 1] == "]":
            return members, pos + 1

        def decode_member_field(field, index):
            if field not in repeated_fields:
                return _decode_json(text, index)
            return decode_repeated((len(members), field), index, (",", "}"))

        while True:
            if whole_members:
                member, pos = decode_repeated(len(members), pos, (",", "]"))
            elif text[pos:pos + 1] == "{":
                member, pos = decode_object(text, pos, decode_member_field)
            else:
                member, pos = _decode_json(text, pos)
            members.append(member)
            pos = json_space(text, pos)
            separator = text[pos:pos + 1]
            if separator == "]":
                return members, pos + 1
            if separator != ",":
                raise ValueError("Invalid JSON array")
            pos = json_space(text, pos + 1)

    start = json_space(text, 0)
    if text[start:start + 1] != "{":
        raise ValueError("Invalid sidecar root")
    frame, end = decode_object(text, start, decode_party_field)
    if json_space(text, end) != len(text):
        raise ValueError("Extra JSON data")
    return frame, retained


def same_json(before, after):
    """Compare JSON values without conflating numeric types, signed zero, or field order."""
    if before is after:
        return True
    kind = type(after)
    if type(before) is not kind:
        return False
    if kind is dict:
        return len(before) == len(after) and all(
            left == right and same_json(a, b) for (left, a), (right, b) in zip(before.items(), after.items()))
    if kind is list:
        return len(before) == len(after) and all(same_json(a, b) for a, b in zip(before, after))
    return _same_scalar(before, after)


def retain_member_fields(before, after, fields):
    if (not before or before["sessionId"] != after["sessionId"]
            or before.get("gameSessionId") != after.get("gameSessionId")):
        return
    previous = {member["id"]: member for member in before["party"]}
    for index, member in enumerate(after["party"]):
        old = previous.get(member["id"])
        if old is None or old is member:
            continue
        try:
            if old == member and same_json(old, member):
                after["party"][index] = old
                continue
            current = member
            for key in fields:
                if key in member and key in old and member[key] is not old[key] and same_json(old[key], member[key]):
                    if current is member:
                        current = dict(member)
                    current[key] = old[key]
            after["party"][index] = current
        except RecursionError:
            # Sharing is optional for an unusually deep but complete JSON value.
            continue


class SnapshotFile:
    def __init__(self, path, max_bytes=MAX_SNAPSHOT, *, validate=valid_snapshot, repeated_fields=(), stable_members=(),
                 freshness=None, reseed=False):
        self.path = path
        self.max_bytes = max_bytes
        self.validate = validate
        self.repeated_fields = frozenset(repeated_fields)
        self.stable_members = stable_members
        self.sections = {}
        self.key = None
        self.snapshot = None
        self.stamp = 0
        self.receipt = FreshnessReceipt(path, member_clocks=freshness == "member") if freshness else None
        self.reseed = reseed

    def read(self):
        # BG3SE can rewrite this file in place. Retain the last complete frame
        # and its original timestamp if a read overlaps a write or hits a lock.
        prior_stamp = self.stamp if self.receipt and self.snapshot is not None else None
        readable = self._read_once()
        if self.reseed and self.receipt:
            now = time.time()
            if readable is None and prior_stamp is not None and 0 <= now - prior_stamp < FRESH_SECONDS:
                # BG3 rewrites both full snapshots and receipts in place.
                # Give that writer one turn before asking it for an expensive full base.
                time.sleep(RECEIPT_RETRY_PAUSE_SECONDS)
                now = time.time()
                if 0 <= now - prior_stamp < FRESH_SECONDS:
                    readable = self._read_once()
            marked = self.receipt.base is not None
            if (not readable or (marked and not self.receipt.member_clocks and now - self.stamp >= FRESH_SECONDS)
                    or (marked and self.receipt.serial == self.receipt.base and now - self.stamp >= DETAIL_FRESH_SECONDS)):
                self.receipt.request_reseed(_json_options, now)
        return bool(readable)

    def _read_once(self):
        try:
            return self._read()
        except (OSError, ValueError, RecursionError):
            return False

    def _read(self):
        stat = self.path.stat()
        key = file_identity(stat)
        if key != self.key:
            if stat.st_size > self.max_bytes:
                return False
            try:
                if not self._read_base(stat, key):
                    return False
            except (ValueError, PermissionError):
                # An empty, truncated, locked or changing base gets the same
                # single warm retry as a torn receipt. Never renew its timestamp.
                return None if self.reseed else False
        if not self.receipt or self.receipt.base is None:
            return True
        readable = self.receipt.read(_json_options, report_incomplete=self.reseed)
        self.snapshot, self.stamp = self.receipt.frame, self.receipt.stamp
        return readable

    def _read_base(self, stat, key):
        raw = read_file(self.path, stat, self.max_bytes)
        if self.repeated_fields or self.stable_members:
            frame, sections = decode_snapshot(raw, self.repeated_fields, self.sections,
                                              whole_members=bool(self.stable_members))
        else:
            frame, sections = json.loads(raw, **_json_options), {}
        if not self.validate(frame):
            return False
        if self.receipt:
            if BASE_FIELD in frame:
                base = frame.pop(BASE_FIELD)
                if (not valid_serial(base) or not valid_serial(frame.get("sequence"))
                        or len(frame["party"]) > RECEIPT_MAX_ROWS):
                    return False
                prior = self.receipt
                if (prior.base is not None and frame["sessionId"] == prior.frame["sessionId"]
                        and (base <= prior.serial or frame["sequence"] < prior.frame["sequence"])):
                    return False
            else:
                base = None
            self.receipt.reset(frame, stat, base)
        if self.stable_members:
            retain_member_fields(self.snapshot, frame, self.stable_members)
            for index, member in enumerate(frame["party"]):
                token, parsed = sections[index]
                if member is not parsed:
                    sections[index] = token, member
        self.snapshot, self.sections = frame, sections
        self.stamp, self.key = stat.st_mtime, key
        return True


class LiveStatusSidecar:
    """Read a bounded, session-scoped sample alongside the native exporter."""

    def __init__(self, path, field, *, max_bytes, max_age, interval):
        self.path = path
        self.field = field
        self.max_bytes = max_bytes
        self.max_age = max_age
        self.interval = interval
        self.next_check = 0
        self.key = None
        self.sample = None

    def read(self, session, now):
        tick = time.monotonic()
        if tick >= self.next_check:
            self.next_check = tick + 1
            try:
                info = self.path.lstat()
                self.next_check = tick + self.interval
                if not _plain_file(info) or not _plain_directory(self.path.parent):
                    raise ValueError("Live status sidecar is redirected")
                key = file_identity(info)
                if key != self.key:
                    raw = read_file(self.path, info, self.max_bytes)
                    sample = json.loads(raw, **_json_options)
                    self.key = key
                    self.sample = sample if isinstance(sample, dict) else None
            except (OSError, ValueError, RecursionError):
                # A missing, replaced or torn sidecar cannot renew the preceding sample.
                self.key = self.sample = None

        sample = self.sample
        if (sample is not None and type(sample.get("schemaVersion")) is int and sample["schemaVersion"] == 1
                and session and sample.get("sessionId") == session):
            epoch = sample.get("sampleEpoch")
            if map_number(epoch) and now - self.max_age <= epoch <= now + SAMPLE_CLOCK_JITTER:
                return sample.get(self.field)
        return None


def player_guid(value):
    if isinstance(value, str):
        guid = value.lower()
        if CANONICAL_ACTOR_ID.fullmatch(guid):
            return guid
    return None


def actor_roster(party):
    roster = set()
    duplicates = set()
    for member in party:
        if guid := player_guid(member["id"]):
            if guid in roster:
                duplicates.add(guid)
            roster.add(guid)
    return roster - duplicates


def project_players(rows, roster):
    if len(rows) < 2:
        return None

    groups = []
    claimed = set()
    conflicts = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        avatar, members = player_guid(row.get("id")), row.get("members")
        if avatar not in roster or not isinstance(members, list) or not 0 < len(members) <= len(roster):
            continue
        assigned = {player_guid(member) for member in members}
        if avatar not in assigned or len(assigned) != len(members) or not assigned <= roster:
            continue
        active = player_guid(row.get("activeId"))
        conflicts.update(claimed & assigned)
        claimed.update(assigned)
        groups.append({"id": avatar, "activeId": active if active in assigned else avatar, "members": sorted(assigned)})

    sound = [group for group in groups if conflicts.isdisjoint(group["members"])]
    return sorted(sound, key=lambda group: group["id"]) if len(sound) >= 2 else None


def project_waypoints(rows, roster):
    waypoints = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key, label, region, grants = (row.get(field) for field in ("id", "label", "region", "visibleTo"))
        x, y, z = (row.get(axis) for axis in ("x", "y", "z"))
        if (not isinstance(key, str) or not MAP_KEY.fullmatch(key)
                or not isinstance(region, str) or not MAP_KEY.fullmatch(region)
                or not isinstance(label, str) or not 0 < len(label.strip()) <= 240 or not label.isprintable()
                or not all(map_number(n) and abs(n) <= sys.float_info.max for n in (x, y, z))
                or not isinstance(grants, list)):
            continue
        viewers = sorted(roster.intersection(player_guid(actor) for actor in grants))
        if viewers:
            waypoint = {"id": key, "label": label.strip(), "region": region, "x": x, "y": y, "z": z, "visibleTo": viewers}
            # A duplicate ID with different public facts cannot identify a unique pin.
            waypoints[key] = waypoint if same_json(waypoints.get(key, waypoint), waypoint) else None
    return [waypoints[key] for key in sorted(waypoints) if waypoints[key] is not None]


def same_exit_checkpoint(frame, stamp, saved, saved_stamp):
    # Honour saves can finish seconds before the final exporter tick. A time
    # match alone cannot prove the party stayed on that particular save.
    if (saved_stamp is None or not 0 <= stamp - saved_stamp < FRESH_SECONDS
            or saved.get("savedTimeSource") != "embedded" or saved.get("region") != frame.get("region")):
        return False
    roster = {row["id"]: row for row in saved["party"]}
    if not roster or len(roster) != len(saved["party"]) or len(roster) != len(frame["party"]):
        return False
    for member in frame["party"]:
        prior = roster.pop(member["id"], None)
        if not prior or not member.get("region") or prior.get("region") != member["region"]:
            return False
        for field in ("x", "y", "z", "hp"):
            if not map_number(member.get(field)) or prior.get(field) != member[field]:
                return False
    return True


class Feed:
    def __init__(self, live_path, saved_path, *, campaign=None):
        native = live_path == LIVE
        self.live = SnapshotFile(live_path, stable_members=STATIC_POSITION_FIELDS, freshness="frame", reseed=native)
        self.saved = SnapshotFile(saved_path, 12 * 1024 * 1024)
        self.details = SnapshotFile(live_path.with_name("details.json"), 12 * 1024 * 1024,
                                    repeated_fields=("inventory", "equipment", "statuses", "spells"), freshness="member",
                                    reseed=native)
        self.inventory_ui = SnapshotFile(live_path.with_name("inventory-ui.json"), repeated_fields=("items",))
        self.relations = SnapshotFile(live_path.with_name("relations.json"), 128 * 1024, validate=valid_relations)
        self.repertoire = SnapshotFile(live_path.with_name("repertoire.json"), repeated_fields=("repertoire",),
                                       freshness="member", reseed=native)
        self._freshness_lease = FreshnessLease(live_path) if native else None
        self._player_sidecar = self._waypoint_sidecar = None
        if native:
            # Beta 16's position frames do not have inline player assignments.
            self._player_sidecar = LiveStatusSidecar(live_path.with_name("players.json"), "players",
                                                     max_bytes=MAX_PLAYER_SIDECAR, max_age=PLAYER_SAMPLE_SECONDS, interval=0.25)
            self._waypoint_sidecar = LiveStatusSidecar(live_path.with_name("waypoints.json"), "waypoints",
                                                       max_bytes=MAX_WAYPOINT_SIDECAR, max_age=WAYPOINT_SAMPLE_SECONDS, interval=1)
        self.campaign = campaign
        self.last_live = None
        self.lock = threading.Lock()
        self._saved_camp = None
        self._map_projections = {}
        self._map_relations = ({}, 0)
        self._map_live_rows = {}
        self._portrait_roster = None
        self._portrait_retry_at = 0
        self._portrait_icons = None
        self._member_lock = threading.Lock()
        self._member_projections = OrderedDict()

    def project_member(self, key, inputs, build):
        # Inputs and results come from accepted snapshots or completed projections. Treat them as read-only.
        with self._member_lock:
            cached = self._member_projections.get(key)
            if cached is None or not all(known is current for known, current in zip(cached[0], inputs, strict=True)):
                cached = inputs, build()
                self._member_projections[key] = cached
            self._member_projections.move_to_end(key)
            if len(self._member_projections) > 48:
                self._member_projections.popitem(last=False)
            return cached[1]

    def matches_save(self, frame):
        if not self.campaign:
            return True
        return frame.get("sessionId") == "save:" + self.campaign["sessionId"]

    def matches_live(self, frame):
        if not self.campaign:
            return True
        if "gameSessionId" in frame:
            session = frame["gameSessionId"]
            return isinstance(session, str) and session.casefold() == self.campaign["sessionId"].casefold()
        active = {member["id"] for member in frame["party"]}
        return (bool(active.intersection(self.campaign.get("legacyAvatars", self.campaign["avatars"])))
                and not active.intersection(self.campaign.get("_otherLegacyAvatars", ())))

    def state(self):
        state, _ = self.state_and_checkpoint()
        return state

    def saved_camp(self, saved, frame):
        # The latest save and active roster bound this projection across movement updates.
        active = {member["id"] for member in frame["party"]}
        cached = self._saved_camp if self.saved.key else None
        if cached and saved is cached[0] and active == cached[1]:
            return cached[2]
        camp = {"members": [member for member in saved["camp"] if member["id"] not in active],
                "savedAt": saved["savedAt"], "sessionId": saved["sessionId"], "saveLabel": saved.get("saveLabel")}
        if self.saved.key:
            self._saved_camp = saved, active, camp
        return camp

    def power_saver(self):
        if self._freshness_lease:
            return self._freshness_lease.power_saver()
        return None

    def enroll_power_saver(self):
        if self._freshness_lease:
            self._freshness_lease.enroll_power_saver()

    def set_power_saver(self, enabled):
        if not self._freshness_lease:
            raise ValueError("Power Saver requires the local exporter.")
        with self.lock:
            self._freshness_lease.set_power_saver(enabled)

    def state_and_checkpoint(self):
        with self.lock:
            saved_readable = self.saved.read()
            saved = self.saved.snapshot
            if saved and not self.matches_save(saved):
                saved = None
            saved_stamp = parse_date((saved or {}).get("savedAt"))

            readable = self.live.read()
            live = self.live.snapshot
            matched = live is not None and self.matches_live(live)
            now = time.time()
            if matched and self.live.stamp <= now:
                self.last_live = (self.live.stamp, live)

            if readable and matched and 0 <= now - self.live.stamp < FRESH_SECONDS:
                source, stamp, frame = "live", self.live.stamp, live
                if self._freshness_lease:
                    self._freshness_lease.renew(now, frame.get("campAtlasLeaseProtocol"))
            elif saved_stamp is not None and (not self.last_live or saved_stamp >= self.last_live[0]):
                source, stamp, frame = "save", saved_stamp, saved
            elif self.last_live:
                source = "lastSeen"
                stamp, frame = self.last_live
            else:
                return {"source": "waiting", "updatedAt": None, "snapshot": None}, None

            result = {"source": source, "updatedAt": utc_string(stamp), "snapshot": frame}
            if source != "save" and saved and saved.get("camp") and saved_stamp is not None:
                # Membership and positions of reserves come from the save. Keep their date.
                result["savedCamp"] = self.saved_camp(saved, frame)
            checkpoint = None
            use_checkpoint = source in {"live", "save"} or (
                readable and matched and frame is live and saved and same_exit_checkpoint(frame, stamp, saved, saved_stamp))
            if self.campaign and saved_readable and saved and use_checkpoint:
                region, sequence = saved.get("region"), saved.get("sequence")
                campaign_id, label = saved.get("campaignId"), saved.get("saveLabel")
                # The top-level region tracks the game focus. Other active members can be elsewhere.
                region_visible = region == frame.get("region") or (
                    source == "live" and any(member.get("region") == region for member in frame["party"]))
                if (saved_stamp is not None and saved_stamp <= now and type(sequence) is int and sequence >= 0
                        and isinstance(region, str) and region and region_visible
                        and isinstance(campaign_id, str) and campaign_id
                        and isinstance(label, str) and label):
                    checkpoint = {
                        "saveSessionId": saved["sessionId"], "campaignId": campaign_id,
                        "region": region, "sequence": sequence,
                        "savedAt": saved["savedAt"], "saveLabel": label,
                    }
                    result["savedCheckpoint"] = {"sequence": sequence, "savedAt": saved["savedAt"]}
            return result, checkpoint


    def map_state(self):
        state = self.state()
        frame = state.get("snapshot")
        if not frame:
            return state
        edges = ()
        with self.lock:
            if state["source"] != "save":
                seen_at = parse_date(state["updatedAt"]) if state["source"] == "lastSeen" else None
                edges = self.relations_for_frame(frame, seen_at)
            frame_file = self.saved if state["source"] == "save" else self.live
            cache = self._map_projections if frame_file.key else None
            players, waypoints = None, None
            if state["source"] == "live":
                players, waypoints = self.live_map_rows(frame)
            icons = self.legacy_portraits(frame, edges) if state["source"] == "live" else None
            return map_payload(state, edges, players=players, waypoints=waypoints, icons=icons, cache=cache)

    def legacy_portraits(self, frame, edges):
        """Older exporters send a fresh summon's icon in its detailed sheet only."""
        if not edges or self._player_sidecar is None or "players" in frame:
            return None
        missing = tuple(m["id"] for m in frame["party"] if not m.get("portraitIcon"))
        followers = tuple(edge["id"] for edge in edges if edge.get("ownerId") and edge.get("id") in missing)
        if not followers:
            return None
        key = (frame["sessionId"], followers)
        now = time.monotonic()
        if self._portrait_roster == key and now < self._portrait_retry_at:
            return self._portrait_icons
        # Read once on a roster change. A just-created character can precede
        # its first detail scan. Never decode all bags on each position poll.
        if self._portrait_roster != key:
            self._portrait_roster = key
            self._portrait_icons = None
            self._portrait_until = now + 35
        self._portrait_retry_at = now + 4 if now < self._portrait_until else float("inf")
        if not self.details.read():
            return self._portrait_icons
        sample = self.details.snapshot or {}
        if sample.get("sessionId") != key[0] or not sampled_sequence(sample.get("sequence"), frame.get("sequence")):
            return self._portrait_icons
        icons = {m["id"]: icon for m in sample["party"]
                 if m["id"] in followers and (icon := m.get("portraitIcon")) and isinstance(icon, str)
                 and icon != "CustomIconSet" and len(icon) <= 200 and icon.isprintable()}
        if len(icons) == len(followers):
            self._portrait_retry_at = float("inf")
        if icons and icons != self._portrait_icons:
            self._portrait_icons = icons
        return self._portrait_icons

    def live_map_rows(self, frame):
        party = frame["party"]
        session = frame["sessionId"]
        rows = frame.get("players")
        now = time.time() if self._waypoint_sidecar is not None else None
        if "players" not in frame and self._player_sidecar is not None and len(party) >= 2:
            rows = self._player_sidecar.read(session, now)
        waypoints = self._waypoint_sidecar.read(session, now) if self._waypoint_sidecar is not None else None
        return (self.project_live_rows("players", rows, party, project_players),
                self.project_live_rows("waypoints", waypoints, party, project_waypoints))

    def project_live_rows(self, key, rows, party, convert):
        if not isinstance(rows, list) or (key == "players" and len(rows) < 2):
            self._map_live_rows.pop(key, None)
            return None
        previous = self._map_live_rows.get(key)
        if previous is not None and rows is previous[0] and party is previous[1]:
            return previous[2]
        projected = convert(rows, actor_roster(party))
        if previous is not None and projected == previous[2] and same_json(projected, previous[2]):
            projected = previous[2]
        self._map_live_rows[key] = rows, party, projected
        return projected

    def relations_for_frame(self, frame, seen_at):
        # A torn rewrite leaves the preceding complete sample and its original timestamp intact.
        self.relations.read()
        now = time.time()
        latest = self.relations.snapshot or {}, self.relations.stamp
        accepted = self._map_relations
        session, sequence = frame["sessionId"], frame.get("sequence")
        floor = accepted[0]["sequence"] if accepted[0].get("sessionId") == session else 1
        lower = (now if seen_at is None else seen_at) - RELATIONS_FRESH_SECONDS
        # The exporter can sample for up to three seconds after capturing the position frame.
        upper = now if seen_at is None else min(now, seen_at + RELATIONS_AFTER_FRAME_SECONDS)

        # An inapplicable new sidecar cannot erase an accepted sample or restore an earlier one.
        candidates = (latest,) if latest[0] is accepted[0] else (latest, accepted)
        for sample, written_at in candidates:
            sampled, sample_at = sample.get("sequence"), sample.get("sampleEpoch")
            if (sample.get("sessionId") == session and sampled_sequence(sampled, sequence) and sampled >= floor
                    and map_number(sample_at) and lower <= sample_at <= upper and lower <= written_at <= upper):
                self._map_relations = sample, written_at
                return sample["relations"]
        return ()


    def character(self, member_id):
        result, _ = self.character_with_session(member_id)
        return result

    def character_with_session(self, member_id):
        state = self.state()
        frame = state.get("snapshot")
        if not frame:
            return None, None
        camp = state.get("savedCamp", {})
        member = next((m for m in frame["party"] if m["id"] == member_id), None)
        source, updated = state["source"], state["updatedAt"]
        session = frame["sessionId"]
        if member is None:
            member = next((m for m in camp.get("members", frame.get("camp", [])) if m["id"] == member_id), None)
            source, updated = "save", camp.get("savedAt", frame.get("savedAt"))
            session = camp.get("sessionId", session)
        if member is None:
            return None, None

        # These dicts contain only copied JSON values, never pointers into the game.
        result = {"source": source, "updatedAt": updated, "id": member_id,
                  "equipmentSource": source, "equipmentAt": updated, "member": dict(member)}
        result["member"].pop("repertoire", None)
        if source == "save":
            if "inventory" in member:
                result.update(inventorySource="save", inventoryAt=updated)
            return enrich_inventory(result, cache=self.project_member if self.saved.key else None, session_id=session), session

        independent = frame.get("sheetProtocol") == 1
        if independent:
            basic_equipment(result, frame)
        # A last-seen frame still has a session and member identity. Keep its
        # validated spell groups, while a saved or camp sheet returns above.
        catalogs = self.attach_repertoire(result, frame)
        with self.lock:
            details_readable = self.details.read()
            extra_frame = self.details.snapshot or {}
            captured = None
            extra = None
            if extra_frame.get("sessionId") == frame["sessionId"]:
                extra = next((m for m in extra_frame["party"] if m["id"] == member_id), None)
                if extra:
                    epoch = extra.get("sampleEpoch")
                    captured = (epoch if type(epoch) in (int, float) and 0 < epoch <= time.time() + 2
                                else parse_date(extra.get("sampledAt")) or self.details.stamp)
            saved = self.saved.snapshot
            if saved and not self.matches_save(saved):
                saved = None
        out = result["member"]
        saved_member = None
        if saved:
            saved_member = next((m for m in saved["party"] + saved.get("camp", []) if m["id"] == member_id), None)

        if extra:
            fresh = (source == "live" and 0 <= time.time() - captured < DETAIL_FRESH_SECONDS
                     and current_scan(frame, extra.get("sampleSequence"))
                     and (not independent or (map_number(epoch) and epoch == captured
                          and sampled_sequence(extra.get("sampleSequence"), extra_frame.get("sequence")))))
            origin = "live" if fresh else "sampled"
            when = utc_string(captured)
            if fresh or source == "lastSeen" or independent:
                for key in ("classes", "portraitIcon", "templateId", "statuses", "spells", "spellsTruncated", "statusesTruncated"):
                    if key in extra and (fresh or key not in out or not independent):
                        out[key] = extra[key]
            enriched = extra.get("equipment")
            if isinstance(enriched, list):
                # The fast position frame also reports current gear. Avoid displaying a
                # recently removed/replaced item while a fuller scan is catching up.
                current = {i.get("slot"): i.get("name") for i in member.get("equipment", []) if isinstance(i, dict)}
                observed = {i.get("slot"): i.get("name") for i in enriched if isinstance(i, dict)}
                supported = set(observed) - ({"Instrument"} if "Instrument" not in current else set())
                matches = supported == set(current) and all(observed.get(k) == v for k, v in current.items())
                waiting = independent and result["equipmentSource"] != "live"
                if ((fresh or source == "lastSeen") and matches
                        or waiting and (fresh or matches or result["equipmentSource"] == "pending")):
                    out["equipment"] = enriched
                    result.update(equipmentSource=origin, equipmentAt=when)
            if isinstance(extra.get("inventory"), list) or (extra.get("inventoryAvailable") and not extra.get("inventory")):
                out["inventory"] = extra["inventory"] if isinstance(extra.get("inventory"), list) else []
                out["inventoryAvailable"] = True
                if extra.get("inventoryTruncated"):
                    out["inventoryTruncated"] = True
                    out["inventoryCoverage"] = extra.get("inventoryCoverage", "Partial inventory")
                result.update(inventorySource=origin, inventoryAt=when)
            result.update(detailsSource=origin, detailsAt=when)
        if "inventory" not in out and saved_member and "inventory" in saved_member:
            out["inventory"] = saved_member["inventory"]
            if saved_member.get("inventoryTruncated"):
                out["inventoryTruncated"] = True
            result.update(inventorySource="save", inventoryAt=saved["savedAt"])
        if independent and source == "live" and (
                result["equipmentSource"] != "live"
                or frame.get("detailsProtocol") and result.get("detailsSource") != "live"
                or frame.get("repertoireProtocol") and result.get("repertoireSource") != "live"):
            result["refreshing"] = True
        measured = None
        if (out.get("inventory") and result.get("inventorySource") == "live" and details_readable
                and extra_frame.get("inventoryMetadataVersion") is None
                and sampled_sequence(extra_frame.get("sequence"), frame.get("sequence"))
                and sampled_sequence(extra.get("sampleSequence"), extra_frame["sequence"])):
            measured = self.inventory_measurements(frame, member_id)
        return enrich_inventory(result, measured, cache=self.project_member if self.live.key else None,
                                session_id=session, catalogs=catalogs), session


    def inventory_measurements(self, frame, member_id):
        with self.lock:
            if not self.inventory_ui.read():
                return {}
            snapshot = self.inventory_ui.snapshot or {}
            stamp = self.inventory_ui.stamp
        now = time.time()
        if (snapshot.get("sessionId") != frame["sessionId"]
                or not sampled_sequence(snapshot.get("sequence"), frame.get("sequence"))
                or not 0 <= now - stamp < INVENTORY_METADATA_FRESH_SECONDS):
            return {}
        member = next((m for m in snapshot["party"] if m["id"] == member_id), None)
        if not member or not sampled_sequence(member.get("sampleSequence"), snapshot["sequence"]):
            return {}
        epoch, items = member.get("sampleEpoch"), member.get("items")
        if (not map_number(epoch) or not 0 <= now - epoch < INVENTORY_METADATA_FRESH_SECONDS
                or not isinstance(items, list)):
            return {}
        if self.inventory_ui.key:
            return self.project_member((frame["sessionId"], member_id, "measurements"), (items,),
                                       lambda: inventory_measurements(items))
        return inventory_measurements(items)


    def attach_repertoire(self, result, frame):
        with self.lock:
            if not self.repertoire.read():
                return
            sample = self.repertoire.snapshot or {}
        if (sample.get("sessionId") != frame.get("sessionId")
                or not sampled_sequence(sample.get("sequence"), frame.get("sequence"))):
            return
        row = next((m for m in sample["party"] if m["id"] == result["id"]), None)
        if not row or not sampled_sequence(row.get("sampleSequence"), sample["sequence"]):
            return
        now = time.time()
        epoch = row.get("sampleEpoch")
        if not map_number(epoch) or not 0 < epoch <= now:
            return
        value = row.get("repertoire")
        catalogs = None
        if self.repertoire.key:
            catalogs = asset_views()
            labels = catalogs[2]
            repertoire = self.project_member((frame["sessionId"], result["id"], "repertoire"), (value, labels),
                                             lambda: public_repertoire(value, labels=labels))
        else:
            repertoire = public_repertoire(value)
        if repertoire is not None:
            result["member"]["repertoire"] = repertoire
            result["repertoireAt"] = utc_string(epoch)
            fresh = (result["source"] == "live" and now - epoch < DETAIL_FRESH_SECONDS
                     and current_scan(frame, row.get("sampleSequence")))
            result["repertoireSource"] = "live" if fresh else "sampled"
        return catalogs


def party_ownership(members, proposed):
    roster = {m["id"] for m in members}
    links = {}
    for member in proposed:
        child, owner = member.get("id"), member.get("ownerId")
        if isinstance(owner, str) and isinstance(child, str) and child in roster and owner in roster and child != owner:
            links[child] = owner
    resolved = {}
    for child, owner in links.items():
        visited = {child}
        current = owner
        while current in links and current not in visited:
            visited.add(current)
            current = links[current]
        if current not in visited:
            resolved[child] = owner
    return resolved


def map_members(rows, owners=None, previous=((), ()), icons=None):
    old_rows, old_view = previous
    reduced = []
    for index, member in enumerate(rows):
        owner = owners.get(member["id"]) if owners else None
        icon = member.get("portraitIcon") or (icons and icons.get(member["id"]))
        if (index < len(old_rows) and member is old_rows[index] and owner == old_view[index].get("ownerId")
                and icon == old_view[index].get("portraitIcon")):
            reduced.append(old_view[index])
            continue
        item = {key: value for key, value in member.items() if key not in HEAVY_FIELDS and key != "ownerId"}
        if owner is not None:
            item["ownerId"] = owner
        if icon:
            item["portraitIcon"] = icon
        reduced.append(item)
    return reduced


def map_payload(state, live_edges=(), *, players=None, waypoints=None, icons=None, cache=None):
    """Keep frequent position polls small. Full bags and spell lists are fetched per character."""
    frame = state.get("snapshot")
    if not frame:
        return state
    source = state["source"]
    result = dict(state)
    cached_frame = cache.get("snapshot") if cache is not None else None
    if (cached_frame and frame is cached_frame[0] and source == cached_frame[1]
            and live_edges is cached_frame[2] and players is cached_frame[4] and waypoints is cached_frame[5]
            and icons is cached_frame[6]):
        projection = cached_frame[3]
    else:
        proposed = frame["party"] if source == "save" else live_edges
        owners = party_ownership(frame["party"], proposed) if proposed else None
        previous = (cached_frame[0]["party"], cached_frame[3]["party"]) if cached_frame else ((), ())
        projection = {**frame, "party": map_members(frame["party"], owners, previous, icons)}
        projection.pop("players", None)
        projection.pop("waypoints", None)
        if source == "live":
            if players is not None:
                projection["players"] = players
            if waypoints is not None:
                projection["waypoints"] = waypoints
        if "camp" in frame:
            projection["camp"] = map_members(frame["camp"])
        if cache is not None:
            cache["snapshot"] = frame, source, live_edges, projection, players, waypoints, icons
    result["snapshot"] = projection
    if "savedCamp" in state:
        camp = state["savedCamp"]
        cached_camp = cache.get("savedCamp") if cache is not None else None
        if cached_camp and camp is cached_camp[0]:
            projection = cached_camp[1]
        else:
            projection = {**camp, "members": map_members(camp["members"])}
            if cache is not None:
                cache["savedCamp"] = camp, projection
        result["savedCamp"] = projection
    return result


def overlay_file(path):
    if path.resolve() != path:
        raise ValueError("Saved overlay path resolves elsewhere")
    with path.open("rb") as stream:
        data = stream.read(MAX_SNAPSHOT + 1)
    if not 0 < len(data) <= MAX_SNAPSHOT:
        raise ValueError("Invalid saved overlay size")
    return data


_overlay_lock = threading.Lock()
_overlay_files = OrderedDict()


def overlay_resource(path, validate):
    # The importer atomically publishes complete files. Recheck identity, including the inode,
    # before admitting a new decoded index or a verified content-addressed PNG to the cache.
    if path.resolve() != path:
        raise ValueError("Saved overlay path resolves elsewhere")
    try:
        key = file_identity(path.stat())
    except OSError:
        return validate(path, overlay_file(path))
    with _overlay_lock:
        cached = _overlay_files.get(path)
        if cached is None or cached[0] != key:
            value = validate(path, overlay_file(path))
            if file_identity(path.stat()) != key:
                raise ValueError("Saved overlay changed while reading")
            cached = key, value
            _overlay_files[path] = cached
        _overlay_files.move_to_end(path)
        if len(_overlay_files) > 8:
            _overlay_files.popitem(last=False)
        return cached[1]


def overlay_index(_path, data):
    return json.loads(data, **_json_options)


def overlay_image(path, data):
    if not data.startswith(PNG_SIGNATURE) or path.name != f"exploration-{sha256(data).hexdigest()[:24]}.png":
        raise ValueError("Saved overlay does not match its image name")
    return data


def map_number(value):
    return type(value) in (int, float) and -float("inf") < value < float("inf")


def marker_journal(entries):
    """Only expose journal text attached to this checkpoint's visible marker."""
    if not isinstance(entries, list):
        return []
    public, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        keys = tuple(entry.get(field) for field in ("questId", "objectiveId"))
        if not all(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", key) for key in keys):
            continue
        title, objective = entry.get("title"), entry.get("objective")
        if (keys in seen or not isinstance(title, str) or not 0 < len(title.strip()) <= 240 or not title.isprintable()
                or not isinstance(objective, str) or not 0 < len(objective.strip()) <= 4096
                or not printable_lines(objective)):
            continue
        seen.add(keys)
        public.append({"questId": keys[0], "objectiveId": keys[1], "title": title.strip(), "objective": objective.strip()})
    return public


def saved_map(feed, slug):
    """Bind a verified checkpoint mask and its public metadata to the selected frame."""
    state, checkpoint = feed.state_and_checkpoint()
    if checkpoint is None:
        return None
    try:
        root = ATLAS.resolve() / "saved-overlays"
        catalog = overlay_resource(root / "index.json", overlay_index)
        if (not isinstance(catalog, dict) or type(catalog.get("version")) is not int
                or catalog["version"] != 1):
            return None
        rows = catalog.get("overlays")
        if not isinstance(rows, list):
            return None
        matches = [row for row in rows if isinstance(row, dict) and type(row.get("sequence")) is int
                   and all(row.get(key) == value for key, value in checkpoint.items())]
        if len(matches) != 1:
            return None
        row = matches[0]
        layer = row.get("layerId")
        fog = row.get("fog")
        if (not isinstance(layer, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", layer)
                or not isinstance(fog, dict)):
            return None
        bounds = {key: fog.get(key) for key in FOG_BOUNDS}
        if (not all(map_number(n) for n in bounds.values())
                or not (bounds["minX"] < bounds["maxX"] and bounds["minZ"] < bounds["maxZ"])):
            return None
        name = fog.get("image")
        if not isinstance(name, str) or not re.fullmatch(r"exploration-[0-9a-f]{24}\.png", name):
            return None
        image = overlay_resource(root / name, overlay_image)

        pins = row.get("markers")
        if not isinstance(pins, list):
            return None
        frame = state["snapshot"]
        active = {member["id"] for member in frame["party"]}
        markers, seen = [], set()
        for pin in pins:
            if not isinstance(pin, dict):
                continue
            key, kind, text = (pin.get(field) for field in ("id", "type", "label"))
            x, y, z = (pin.get(axis) for axis in ("x", "y", "z"))
            if (not isinstance(key, str) or not MAP_KEY.fullmatch(key)
                    or key in seen or kind not in ("location", "waypoint", "quest")
                    or not isinstance(text, str) or not 0 < len(text) <= 240 or not text.isprintable()
                    or not all(map_number(n) for n in (x, y, z))
                    or not (bounds["minX"] <= x <= bounds["maxX"] and bounds["minZ"] <= z <= bounds["maxZ"])):
                continue
            seen.add(key)
            marker = {"id": key, "type": kind, "label": text, "x": x, "y": y, "z": z}
            if (pin.get("visibility") == "actors" or kind == "waypoint") and "visibleTo" not in pin:
                continue
            if "visibleTo" in pin:
                grants = pin["visibleTo"]
                if (not isinstance(grants, list)
                        or not all(isinstance(actor, str) and CANONICAL_ACTOR_ID.fullmatch(actor) for actor in grants)):
                    continue
                marker["visibleTo"] = sorted(active.intersection(grants))
            if kind == "quest" and (journal := marker_journal(pin.get("journal"))):
                marker["journal"] = journal
            markers.append(marker)
        return {
            "campaign": slug, "sessionId": frame["sessionId"],
            "region": row["region"], "layerId": layer,
            "savedAt": row["savedAt"], "sequence": row["sequence"], "saveLabel": row["saveLabel"],
            "fog": {"url": "/api/saved-map-image?" + urlencode({"campaign": slug}), **bounds},
            "markers": markers,
        }, image
    except (OSError, ValueError, RuntimeError):
        return None


def campaign_feeds(live_path, saved_path, registry=None):
    if registry is None:
        return {"default": Feed(live_path, saved_path)}, "default"
    entries = json.loads(native_path(registry).read_text(encoding="utf-8"))
    feeds = {}
    default = None
    known_sessions = set()
    known_files = set()
    avatar_counts = {}
    for slug, campaign in entries.items():
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ValueError("Invalid campaign key in local registry")
        file = campaign["file"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]+\.json", file):
            raise ValueError("The campaign snapshot must be a JSON filename")
        avatars = campaign.get("avatars")
        legacy_avatars = campaign.get("legacyAvatars", avatars)
        if (not isinstance(campaign.get("name"), str) or not campaign["name"].strip()
                or not isinstance(campaign.get("sessionId"), str) or not campaign["sessionId"]
                or not isinstance(avatars, list) or not avatars
                or not all(isinstance(key, str) and key for key in avatars)
                or not isinstance(legacy_avatars, list) or not all(key in avatars for key in legacy_avatars)):
            raise ValueError(f"Missing name, game identity or avatar in campaign {slug}")
        session = campaign["sessionId"].casefold()
        if file.casefold() in known_files or session in known_sessions:
            raise ValueError(f"Campaign {slug} shares a session or snapshot with another profile")
        known_files.add(file.casefold())
        known_sessions.add(session)
        for actor in set(avatars):
            avatar_counts[actor] = avatar_counts.get(actor, 0) + 1
    legacy_by_slug = {slug: {actor for actor in campaign.get("legacyAvatars", campaign["avatars"])
                            if avatar_counts[actor] == 1}
                      for slug, campaign in entries.items()}
    all_legacy_avatars = set().union(*legacy_by_slug.values())
    for slug, campaign in entries.items():
        legacy_avatars = legacy_by_slug[slug]
        campaign = dict(campaign, legacyAvatars=legacy_avatars,
                        _otherLegacyAvatars=all_legacy_avatars - legacy_avatars)
        path = saved_path.parent / campaign["file"]
        feeds[slug] = Feed(live_path, path, campaign=campaign)
        if path == saved_path:
            default = slug
    if default is None:
        raise ValueError("The campaign registry must include the default saved file")
    if selected := os.environ.get("CAMP_ATLAS_ACTIVE_CAMPAIGN"):
        # Beta artwork and item definitions belong to the prepared mod order. Keep
        # the full registry's ambiguity checks, then expose only its matching feed.
        if selected not in feeds:
            raise ValueError("The prepared campaign is absent from this registry. Run setup again.")
        return {selected: feeds[selected]}, selected
    return feeds, default


def text_fields(row, keys):
    if not isinstance(row, dict):
        return {}
    return {key: row[key] for key in keys if isinstance(row.get(key), str) and row[key]}


def printable_lines(text):
    return text.isprintable() or text.replace("\n", " ").replace("\r", " ").replace("\t", " ").isprintable()


def public_item_effects(value):
    if not isinstance(value, list):
        return []
    effects, seen = [], set()
    for item in value[:MAX_ITEM_EFFECTS * 2]:
        fields = text_fields(item, ("title", "description", "kind", "scope", "formula"))
        title = fields.get("title", "").strip()
        if not title or len(title) > 240 or not title.isprintable():
            continue
        row = {"title": title}
        description = fields.get("description", "").strip()
        if 0 < len(description) <= 4096 and printable_lines(description):
            row["description"] = description
        kind = fields.get("kind", "").strip()
        if 0 < len(kind) <= 80 and kind.isprintable():
            row["kind"] = kind
        for field, limit in (("scope", 320), ("formula", 640)):
            text = fields.get(field, "").strip()
            if 0 < len(text) <= limit and printable_lines(text):
                row[field] = text
        key = title, row.get("description"), row.get("kind"), row.get("scope"), row.get("formula")
        if key not in seen:
            effects.append(row)
            seen.add(key)
            if len(effects) == MAX_ITEM_EFFECTS:
                break
    return effects


def inventory_facts(item):
    facts = text_fields(item, ("inventoryTab", "itemUseType"))
    for key in ("isEquipment", "isWeapon", "isGold", "isCampSupply", "isContainer"):
        if type(item.get(key)) is bool:
            facts[key] = item[key]
    for key in ("pickupOrder", "weight", "value"):
        if nonnegative(item.get(key)) is not None:
            facts[key] = item[key]
    return facts


def inventory_identity(item):
    identifier, count, parent = (item.get(key) for key in ("id", "count", "containerId"))
    if (isinstance(identifier, str) and identifier and type(count) is int and count > 0
            and (parent is None or (isinstance(parent, str) and parent))):
        return identifier, count, parent


def inventory_measurements(items):
    result, seen = {}, set()
    for item in items:
        if not isinstance(item, dict):
            continue
        identifier = item.get("id")
        if not isinstance(identifier, str) or not identifier:
            continue
        if identifier in seen:
            result.pop(identifier, None)
            continue
        seen.add(identifier)
        if key := inventory_identity(item):
            result[identifier] = (key, item.get("statsId"), inventory_facts(item))
    return result


def authored_inventory_item(item, catalog):
    stats_id, template_id = item.get("statsId"), item.get("templateId")
    authored = {}
    effects = []
    if isinstance(stats_id, str):
        stat = catalog.get("items", {}).get(stats_id)
        if isinstance(stat, dict) and stat.get("statsId", stats_id) == stats_id:
            authored.update(stat)
            effects = public_item_effects(stat.get("effects"))
    if isinstance(template_id, str):
        template = catalog.get("templates", {}).get(template_id)
        if isinstance(template, dict) and (not stats_id or template.get("statsId") == stats_id):
            authored.update(template)
            effects = public_item_effects(template.get("effects")) or effects
    fields = text_fields(authored, ("rarity", "statsType", "inventoryTab", "itemUseType", "objectCategory"))
    for key in ("weightKg", "unitValueGold", "supplyValue"):
        if nonnegative(authored.get(key)) is not None:
            fields[key] = authored[key]
    if effects:
        fields["effects"] = effects
    return fields


_no_measurements = {}


def project_inventory(rows, measured, public_catalog, catalog, *, equipped):
    items = []
    # A stack and another instance of the same stat/template use the same authored data.
    authored_cache = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        facts = inventory_facts(item)
        if measured and (key := inventory_identity(item)):
            sidecar = measured.get(key[0])
            if sidecar and sidecar[0] == key and (not sidecar[1] or not item.get("statsId")
                                                  or sidecar[1] == item["statsId"]):
                facts = {**sidecar[2], **facts}
        entry = {key: value for key, value in item.items() if key not in INVENTORY_FACTS}
        if not isinstance(entry.get("rarity"), str):
            entry.pop("rarity", None)
        recorded_effects = public_item_effects(entry.pop("effects", None))
        identity = item.get("statsId"), item.get("templateId")
        usable = all(key is None or isinstance(key, str) for key in identity)
        cached = authored_cache.get(identity) if usable else None
        if cached is None:
            authored = authored_inventory_item(item, catalog)
            shared = authored_inventory_item(item, public_catalog).get("effects") if not equipped else None
            cached = authored, shared
            if usable:
                authored_cache[identity] = cached
        authored, shared = cached
        inherited = authored.get("effects", [])
        effects = public_item_effects(recorded_effects + inherited) if recorded_effects and inherited else recorded_effects or inherited
        if effects and (equipped or effects != shared):
            entry["effects"] = effects
        entry.update(facts)
        items.append(with_inventory_metadata(entry, authored))
    return items


def enrich_inventory(result, measured=None, *, cache=None, session_id=None, catalogs=None):
    member = result["member"]
    if not any(isinstance(member.get(key), list) and member[key] for key in ("inventory", "equipment")):
        return result
    public_catalog, catalog, _ = catalogs or asset_views()
    for group in ("inventory", "equipment"):
        rows = member.get(group)
        if not isinstance(rows, list):
            continue
        equipped = group == "equipment"
        facts = measured if measured and not equipped else _no_measurements
        if cache:
            member[group] = cache((session_id, result["id"], group), (rows, facts, public_catalog, catalog),
                                  lambda: project_inventory(rows, facts, public_catalog, catalog, equipped=equipped))
        else:
            member[group] = project_inventory(rows, facts, public_catalog, catalog, equipped=equipped)
    return result


def repertoire_spell(row, find_label, *, variant=False):
    keys = ("id", "name", "icon", "kind", "useCosts", "origin")
    if not variant:
        keys += ("category", "source", "sourceClass", "classId", "selection", "progressionSource")
    out = text_fields(row, keys)
    if "id" not in out or "name" not in out:
        return None
    label = out["name"].strip()
    if OPAQUE_LABEL.fullmatch(label):
        localized = find_label(out["id"], label.lower().partition(";")[0])
        if localized is None:
            key = SPELL_ID_PREFIX.sub("", out["id"])
            words = " ".join(re.findall(r"[A-Za-z0-9]+", key)) if not OPAQUE_LABEL.fullmatch(key) else ""
            fallback = "Unnamed spell" if out.get("kind") == "spell" else "Unnamed ability"
            localized = words[:1].upper() + words[1:] or fallback
        out["name"] = localized
    key = row.get("key")
    if isinstance(key, str) and re.fullmatch(r"[a-f0-9]{8}", key):
        out["key"] = key
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", out.get("source", "")):
        out.pop("source", None)
    if type(row.get("level")) is int and row["level"] >= 0:
        out["level"] = row["level"]
    if isinstance(row.get("actionTypes"), list):
        out["actionTypes"] = [value for value in row["actionTypes"] if isinstance(value, str)]
    if not variant and isinstance(row.get("variants"), list):
        out["variants"] = [value for item in row["variants"] if (value := repertoire_spell(item, find_label, variant=True))]
    return out


def public_repertoire(value, *, labels=None):
    if not isinstance(value, dict) or value.get("coverage") not in ("complete", "partial", "unavailable"):
        return None
    groups = value.get("groups")
    if not isinstance(groups, dict):
        return None
    def find_label(stat_id, handle):
        nonlocal labels
        if labels is None:
            _, _, labels = asset_views()
        return labels.get((stat_id, handle))

    out = {"coverage": value["coverage"], "groups": {}}
    if type(value.get("rawCount")) is int and value["rawCount"] >= 0:
        out["rawCount"] = value["rawCount"]
    for name in REPERTOIRE_GROUPS:
        items = groups.get(name)
        out["groups"][name] = [row for item in items if (row := repertoire_spell(item, find_label))] if isinstance(items, list) else []
    if isinstance(value.get("classes"), list):
        classes = []
        for item in value["classes"]:
            row = text_fields(item, ("id", "name", "subclassId", "subclass", "mode"))
            if "name" not in row:
                continue
            for name in ("level", "exchangeLimit", "exchangeAtClassLevel", "prepareLimit"):
                if type(item.get(name)) is int and item[name] >= 0:
                    row[name] = item[name]
            classes.append(row)
        out["classes"] = classes
    if isinstance(value.get("notes"), list):
        out["notes"] = [note for note in value["notes"] if isinstance(note, str)]
    return out


def public_descriptions(value):
    if not isinstance(value, dict):
        return {}
    return {group: {key: row for key, item in value[group].items()
                    if (row := text_fields(item, ("name", "description", "iconKey")))}
            for group in DESCRIPTION_GROUPS if isinstance(value.get(group), dict)}


def repertoire_name_index(value):
    spells = value.get("spells") if isinstance(value, dict) else None
    if not isinstance(spells, dict):
        return {}
    names = {}
    for stat_id, row in spells.items():
        fields = text_fields(row, ("name", "nameHandle"))
        name, handle = fields.get("name", "").strip(), fields.get("nameHandle", "").strip()
        if name and not OPAQUE_LABEL.fullmatch(name) and OPAQUE_LABEL.fullmatch(handle):
            names[(stat_id, handle.lower().partition(";")[0])] = name
    return names


_asset_index_lock = threading.RLock()
_asset_index_key = None
_asset_index = {"version": 1, "icons": {}, "portraits": {}}
_repertoire_name_index = {}
_inventory_catalog = {}

# A new native key is discovered in a completed game snapshot. A single background
# scan can fill it while the game and the fast map continue updating.
_icon_lock = threading.Lock()
_icon_worker = None
_next_icon_check = 0
_recent_icon_keys = {}


def icon_keys(rows):
    return {row["icon"] for row in rows if isinstance(row, dict) and isinstance(row.get("icon"), str) and row["icon"]}


def detail_icon_keys(groups):
    return icon_keys(row for group in groups if group for row in group)


def repertoire_icon_keys(groups):
    return icon_keys(entry for rows in groups.values() for row in rows for entry in (row, *row.get("variants", ())))


def refresh_missing_icons(feed, character):
    global _icon_worker, _next_icon_check
    live_details = character.get("detailsSource") == "live"
    live_repertoire = character.get("repertoireSource") == "live"
    if not (live_details or live_repertoire) or feed.live.path != LIVE or not (ASSETS / "index.json").is_file():
        return
    with _icon_lock:
        now = time.monotonic()
        if now < _next_icon_check or (_icon_worker is not None and _icon_worker.poll() is None):
            return
        member = character["member"]
        member_id = member.get("id")
        cacheable = feed.live.key and member_id
        reported = set()
        if live_details:
            details = tuple(member.get(field) for field in ("equipment", "inventory", "statuses", "spells"))
            icons = (feed.project_member((None, member_id, "detail-icons"), details, lambda: detail_icon_keys(details))
                     if cacheable else detail_icon_keys(details))
            reported.update(icons)
        if live_repertoire:
            groups = member.get("repertoire", {}).get("groups", {})
            icons = (feed.project_member((None, member_id, "repertoire-icons"), (groups,),
                                         lambda: repertoire_icon_keys(groups)) if cacheable else repertoire_icon_keys(groups))
            reported.update(icons)
        if not reported:
            return
        missing = reported.difference(presentation_assets().get("icons", {}))
        for key, stamp in list(_recent_icon_keys.items()):
            if stamp <= now:
                del _recent_icon_keys[key]
        if not missing.difference(_recent_icon_keys):
            return
        _next_icon_check = now + 15
        try:
            _icon_worker = subprocess.Popen([sys.executable, "-B", "-Xutf8", str(ROOT / "assets" / "refresh_live_assets.py")],
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                                                          getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)))
            # The extractor separately remembers exact unresolved keys for each installed source set.
            _recent_icon_keys.update(dict.fromkeys(missing, now + 90))
        except OSError:
            pass


def ui_bindings(ui):
    """Only presentation fields from local UI receipts belong on the display."""
    result = {"components": {}, "fonts": {}}
    for group, file_key, extensions in (("components", "image", "png|webp|jpg"), ("fonts", "file", "ttf|otf|woff2?")):
        bindings = ui.get(group, {})
        if not isinstance(bindings, dict):
            continue
        for role, binding in bindings.items():
            if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{0,64}", role) or not isinstance(binding, dict):
                continue
            file = binding.get(file_key)
            if not isinstance(file, str) or not re.fullmatch(r"[a-f0-9]{24,64}\.(?:" + extensions + ")", file):
                continue
            public = {file_key: file}
            for size in ("width", "height"):
                if type(binding.get(size)) is int and 0 < binding[size] <= 16384:
                    public[size] = binding[size]
            slice_ = binding.get("slice")
            if isinstance(slice_, list) and 1 <= len(slice_) <= 4 and all(type(v) in (int, float) and 0 <= v <= 16384 for v in slice_):
                public["slice"] = slice_
            result[group][role] = public
    return result


def ui_styles(ui):
    """Expose the installed game's textures and fonts as same-origin CSS resources."""
    declarations, faces = [], []
    for group, bindings in ui.items():
        for role, binding in bindings.items():
            css_name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", role).lower()
            variable = "--bg3-" + css_name
            if group == "fonts":
                family = "BG3-" + css_name
                faces.append(f"@font-face{{font-family:'{family}';src:url('/assets/{binding['file']}');font-display:swap}}")
                declarations.append(f"--bg3-font-{css_name}:'{family}'")
            else:
                declarations.append(f"{variable}:url('/assets/{binding['image']}')")
                for size in ("width", "height"):
                    if size in binding:
                        declarations.append(f"{variable}-{size}:{binding[size]}px")
                if "slice" in binding:
                    declarations.append(variable + "-slice:" + " ".join(map(str, binding["slice"])))
    return "\n".join(faces + [":root{" + ";".join(declarations) + "}"])


def presentation_assets():
    global _asset_index, _asset_index_key, _repertoire_name_index, _inventory_catalog
    path = ASSETS / "index.json"
    with _asset_index_lock:
        try:
            key = path, file_identity(path.stat())
            if key != _asset_index_key:
                raw = path.read_bytes()
                if key[1] != file_identity(path.stat()):
                    return _asset_index
                data = json.loads(raw, **_json_options)
                if isinstance(data, dict) and data.get("version") == 1:
                    asset_index = {k: v for k, v in data.items() if k in ASSET_INDEX_KEYS}
                    display_fields = {"iconKey", "name", "description", "statsId", "rarity", "weightKg", "statsType",
                                      "baseDamageDice", "baseDamageType", "baseArmorClass", "baseShieldArmorBonus",
                                      "weaponEnchantment"}
                    inventory_fields = {"statsId", "rarity", "weightKg", "statsType", *AUTHORED_INVENTORY_FIELDS}
                    inventory_catalog = {}
                    for group in ("items", "templates"):
                        rows = data.get(group, {})
                        if not isinstance(rows, dict):
                            rows = {}
                        public_rows, native_rows = {}, {}
                        for stat_id, row in rows.items():
                            if not isinstance(row, dict):
                                continue
                            public = {k: v for k, v in row.items() if k in display_fields}
                            native = {k: v for k, v in row.items() if k in inventory_fields}
                            effects = public_item_effects(row.get("effects"))
                            if effects:
                                public["effects"] = effects
                                native["effects"] = effects
                            if row.get("effectOnly") is not True:
                                public_rows[stat_id] = public
                            native_rows[stat_id] = native
                        asset_index[group], inventory_catalog[group] = public_rows, native_rows
                    if "descriptions" in data:
                        asset_index["descriptions"] = public_descriptions(data["descriptions"])
                    names = repertoire_name_index(data.get("descriptions"))
                    if isinstance(data.get("ui"), dict):
                        asset_index["ui"] = ui_bindings(data["ui"])
                    _asset_index, _inventory_catalog, _repertoire_name_index, _asset_index_key = (
                        asset_index, inventory_catalog, names, key)
        except (ValueError, OSError, RecursionError):
            pass
        return _asset_index


def asset_views():
    with _asset_index_lock:
        return presentation_assets(), _inventory_catalog, _repertoire_name_index


def presentation_snapshot():
    with _asset_index_lock:
        return presentation_assets(), _asset_index_key


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def portrait_icon_query(query):
    try:
        values = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=64, errors="strict")
    except (UnicodeError, ValueError):
        return None
    if values.keys() - {"icon"}:
        return None
    keys = values.get("icon", ())
    if any(not (0 < len(key) <= 200 and key.isprintable()) for key in keys):
        return None
    return tuple(sorted(set(keys)))


_history_init = threading.Lock()


def listener_history(listener):
    history = getattr(listener, "live_history", None)
    if history is None:
        with _history_init:
            if getattr(listener, "live_history", None) is None:
                listener.live_history = LiveHistory()
            history = listener.live_history
    return history


@lru_cache(maxsize=2)
def _native_atlas_revision(path, revision):
    raw = asset_http.read_file_revision(path, revision)
    catalog = json.loads(raw, **_json_options)
    if not isinstance(catalog, dict) or catalog.get("version") != 1 or not isinstance(catalog.get("regions"), dict):
        raise ValueError("Invalid map catalog")
    if remove_terrain_layers(catalog):
        raw = json_bytes(catalog)
    overviews = frozenset(layer["image"] for region in catalog["regions"].values() for layer in region["layers"]
                          if isinstance(layer.get("image"), str))
    return raw, overviews


def native_atlas_snapshot():
    root = ATLAS.resolve()
    try:
        path = (root / "index.json").resolve(strict=True)
        if path.parent != root:
            raise ValueError("Map catalog is outside its cache")
        revision = asset_http.file_revision(path)
        raw, overviews = _native_atlas_revision(path, revision)
        return raw, overviews, revision
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return b'{"version":1,"regions":{}}', frozenset(), None


class CompanionHandler(BaseHTTPRequestHandler):
    server_version = "CampAtlas/1"
    protocol_version = "HTTP/1.1"
    timeout = 12
    # Short JSON updates should not wait for delayed TCP acknowledgements.
    disable_nagle_algorithm = True

    def log_request(self, code="-", size="-"):
        if isinstance(code, int) and code >= 400:
            super().log_request(code, size)

    def handle_one_request(self):
        # A browser may leave preconnected and HTTP/1.1 keep-alive sockets idle.
        # Distinguish that normal close from a timeout during an actual request.
        self.raw_requestline = None
        super().handle_one_request()

    def log_error(self, format, *args):
        if self.raw_requestline is None and len(args) == 1 and isinstance(args[0], TimeoutError):
            return
        super().log_error(format, *args)

    def do_GET(self):
        # The viewer has no GET/HEAD request body. Do not reuse a socket with unread bytes.
        if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length", "0") != "0":
            self.close_connection = True
        self.serve(True)

    def do_HEAD(self):
        if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length", "0") != "0":
            self.close_connection = True
        self.serve(False)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'none'")
        super().end_headers()

    def accepts_host(self):
        port = self.server.server_port
        return (len(self.headers.get_all("Host", [])) == 1 and
                self.headers.get("Host", "").lower() in {f"localhost:{port}", f"127.0.0.1:{port}"})

    def do_POST(self):
        controller = getattr(self.server, "screen_controls", None)
        self.close_connection = True
        if self.path != screen_control.CONTROL_PATH or controller is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            screen_control.serve_control(self, controller)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def serve(self, body):
        self.live_scope = None
        if not self.accepts_host():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        try:
            request = urlsplit(self.path)
            route = unquote(request.path, errors="strict")
        except (ValueError, UnicodeError):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        try:
            controller = getattr(self.server, "screen_controls", None)
            if controller and route == screen_control.CONTROL_PATH and not request.query:
                screen_control.serve_control(self, controller, body=body)
            elif controller and route == screen_control.QR_PATH:
                screen_control.serve_qr(self, controller, request.query, body)
            elif controller and route in {"/screens", "/screens.js", "/pair.css"}:
                filename = {"/screens":"screens.html", "/screens.js":"screens.js", "/pair.css":"tablet.css"}[route]
                self.send_file(ROOT, filename, body)
            elif route in {"/api/status", "/api/character", "/api/saved-map", "/api/saved-map-image"}:
                params = parse_qs(request.query, keep_blank_values=True)
                choices = params.get("campaign", [self.server.default_campaign])
                if len(choices) != 1 or choices[0] not in self.server.feeds:
                    self.send_error(HTTPStatus.NOT_FOUND, "Unknown campaign")
                    return
                slug = choices[0]
                feed = self.server.feeds[slug]
                if route in {"/api/saved-map", "/api/saved-map-image"}:
                    match = saved_map(feed, slug) if not (params.keys() - {"campaign"}) else None
                    if route == "/api/saved-map":
                        self.send_json({"campaign": slug, "overlay": match[0] if match else None}, body)
                    elif match is None:
                        self.send_error(HTTPStatus.NOT_FOUND)
                    else:
                        image = match[1]
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(image)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        if body:
                            self.wfile.write(image)
                    return
                if route == "/api/character":
                    ids = params.get("id", [])
                    result = None
                    if len(ids) == 1:
                        if body and self.headers.get("X-Atlas-Delta") == "1":
                            result, session = feed.character_with_session(ids[0])
                            if result is not None and session:
                                self.live_scope = (slug, route, ids[0], session)
                        else:
                            result = feed.character(ids[0])
                    if result is None:
                        self.send_error(HTTPStatus.NOT_FOUND, "Unknown character")
                        return
                    refresh_missing_icons(feed, result)
                else:
                    result = feed.map_state()
                    if body and self.headers.get("X-Atlas-Delta") == "1":
                        session = (result.get("snapshot") or {}).get("sessionId")
                        if session:
                            self.live_scope = (slug, route, session)
                    result = dict(result)
                    if USER_DATA is not None and isinstance(feed, Feed):
                        result.update(region_preparation.installed_status(ROOT, USER_DATA, ATLAS, ASSETS, result,
                                                                          native=body and feed.live.path == LIVE))
                    result["campaigns"] = self.server.campaign_names
                    result["viewerVersion"] = 3
                    try:
                        result["artRevision"] = str((ASSETS / "index.json").stat().st_mtime_ns)
                    except OSError:
                        result["artRevision"] = ""
                self.send_json(dict(result, campaign=slug), body)
            elif route == "/api/identity":
                identity = {"application": "bg3-camp-atlas", "version": 2, "campaigns": self.server.campaign_names}
                if getattr(self.server, "selected_campaign", None):
                    identity["selectedCampaign"] = self.server.selected_campaign
                    identity["defaultCampaign"] = self.server.default_campaign
                if getattr(self.server, "package_id", None):
                    identity["packageId"] = self.server.package_id
                if getattr(self.server, "storage_key", None):
                    identity["storageKey"] = self.server.storage_key
                self.send_json(identity, body)
            elif route in {"/assets/map-index.json", "/assets/index.json", "/assets/ui.css"}:
                catalog, revision = presentation_snapshot()
                kind = "application/json; charset=utf-8"
                scope = (str(ASSETS), route)
                if route == "/assets/map-index.json":
                    keys = portrait_icon_query(request.query)
                    if keys is None:
                        self.send_error(HTTPStatus.BAD_REQUEST, "Invalid portrait request")
                        return
                    scope = (*scope, keys)
                    def render():
                        icons = catalog.get("icons", {})
                        return json_bytes({"version": catalog.get("version", 1), "portraits": catalog.get("portraits", {}),
                                           "icons": {key: icons[key] for key in keys if key in icons}})
                elif route.endswith(".css"):
                    kind = "text/css; charset=utf-8"
                    def render():
                        return ui_styles(catalog.get("ui", {})).encode("utf-8")
                else:
                    def render():
                        return json_bytes(catalog)
                asset_http.serve_generated(self, scope, revision, render, kind, body)
            elif route.startswith("/assets/"):
                name = route.removeprefix("/assets/")
                if not re.fullmatch(r"[a-f0-9]{24,64}\.(?:png|webp|jpg|ttf|otf|woff2?)", name):
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self.send_file(ASSETS, name, body)
            elif route == "/atlas/index.json":
                raw, _, revision = native_atlas_snapshot()
                asset_http.serve_generated(self, (str(ATLAS), route), revision, lambda: raw,
                                           "application/json; charset=utf-8", body)
            elif route.startswith("/atlas/"):
                name = route.removeprefix("/atlas/")
                if (name != Path(name).name or not name or ":" in name or "\\" in name or
                        Path(name).suffix.lower() not in {".png", ".jpg", ".webp"}):
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                if not NATIVE_DETAIL.fullmatch(name) and name not in native_atlas_snapshot()[1]:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self.send_file(ATLAS, name, body)
            elif route == "/" or route.removeprefix("/") in WEB_FILES:
                self.send_file(WEB, route.lstrip("/") or "index.html", body)
            elif route == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def send_json(self, value, body):
        scope = getattr(self, "live_scope", None)
        accept_encoding = ",".join(self.headers.get_all("Accept-Encoding", []))
        reply = None
        if scope is not None and body and self.headers.get_all("X-Atlas-Delta") == ["1"]:
            bases = self.headers.get_all("X-Atlas-Base", [])
            base = bases[0] if len(bases) == 1 else None
            reply = listener_history(self.server).wire_reply(
                scope, base, value, encode=json_bytes, accept_encoding=accept_encoding,
                allow_empty=self.headers.get_all("X-Atlas-Empty") == ["1"],
            )
            versions = (reply.data, reply.coding) if reply else None
        else:
            versions = asset_http.gzip_response(json_bytes(value), accept_encoding)
        if versions is None:
            self.send_error(HTTPStatus.NOT_ACCEPTABLE)
            return
        raw, coding = versions
        self.send_response(HTTPStatus.NO_CONTENT if raw is None else HTTPStatus.OK)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Accept-Encoding, X-Atlas-Delta, X-Atlas-Base, X-Atlas-Empty")
        if reply and reply.revision:
            self.send_header("X-Atlas-Revision", reply.revision)
            if reply.delta:
                self.send_header("X-Atlas-Delta", "1")
        if raw is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if coding:
                self.send_header("Content-Encoding", coding)
            self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if raw is not None and body:
            self.wfile.write(raw)

    def send_file(self, folder, name, body):
        hashed_tile = folder == ATLAS and NATIVE_DETAIL.fullmatch(name)
        policy = "private, max-age=86400, immutable" if folder == ASSETS or hashed_tile else "no-cache"
        asset_http.serve_file(self, folder, name, body, cache_control=policy)


def bind_local_http(listener):
    """These listeners already know their numeric IP. Never wait on reverse DNS."""
    if os.name == "nt":
        listener.allow_reuse_address = False
        listener.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    TCPServer.server_bind(listener)
    listener.server_name, listener.server_port = listener.server_address[:2]


class DesktopListener(ThreadingHTTPServer):
    # Opening multiple windows can request several native tiles and portraits at once.
    request_queue_size = 64
    # Two Windows processes using SO_REUSEADDR can both bind the same live map port.
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    server_bind = bind_local_http


def installed_package_id():
    manifest = ROOT.parent / "SHA256SUMS.txt"
    return sha256((manifest if manifest.is_file() else Path(__file__)).read_bytes()).hexdigest()


def existing_identity(port, timeout=IDENTITY_TIMEOUT):
    deadline = time.monotonic() + timeout
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    timer = None
    try:
        connection.connect()
        connected_socket = connection.sock

        def stop_probe():
            try:
                connected_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        # A socket timeout alone allows a different service to send an endless trickle of bytes.
        timer = threading.Timer(max(0, deadline - time.monotonic()), stop_probe)
        timer.daemon = True
        timer.start()
        connection.request("GET", "/api/identity")
        with connection.getresponse() as response:
            if response.status == HTTPStatus.OK:
                raw = response.read(65537)
                if len(raw) <= 65536:
                    value = json.loads(raw)
                    if isinstance(value, dict):
                        return value
    except (HTTPException, OSError, ValueError, RecursionError):
        pass
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()
    return {}


def matches_desktop(identity, selection, *, managed):
    campaigns = identity.get("campaigns")
    campaign = selection["campaign"]
    if (identity.get("application") != "bg3-camp-atlas" or identity.get("version") != 2
            or identity.get("packageId") != selection["packageId"]
            or identity.get("storageKey") != selection["storageKey"]
            or not isinstance(campaigns, dict) or not isinstance(campaigns.get(campaign), str)):
        return False
    return (selection["explicitCampaign"] or identity.get("defaultCampaign") == campaign
            or (not managed and "defaultCampaign" not in identity))


def map_endpoint_record(config, selection):
    key = "\0".join(selection[name] for name in ("packageId", "storageKey", "campaign"))
    return config / "desktop-endpoints" / (sha256(key.encode("utf-8")).hexdigest() + ".json")


@contextmanager
def lock_map_endpoint(record):
    # Keep the lock on a separate file so replacing the record leaves the lock held.
    record.parent.mkdir(parents=True, exist_ok=True)
    with record.with_suffix(".lock").open("a+b") as handle:
        if os.name == "nt":
            from msvcrt import LK_NBLCK, locking

            def acquire():
                locking(handle.fileno(), LK_NBLCK, 1)
        else:
            from fcntl import LOCK_EX, LOCK_NB, flock

            def acquire():
                flock(handle.fileno(), LOCK_EX | LOCK_NB)
        deadline = time.monotonic() + ENDPOINT_LOCK_TIMEOUT
        while True:
            try:
                handle.seek(0)
                acquire()
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError("Another Camp Atlas launch is preparing this map. Try opening it again.") from exc
                time.sleep(.025)
        yield


def read_map_endpoint(record, selection):
    try:
        with record.open("rb") as stream:
            raw = stream.read(4097)
        value = json.loads(raw) if len(raw) <= 4096 else None
        if isinstance(value, dict) and type(value.get("version")) is int and value["version"] == 1:
            port = value.get("port")
            if type(port) is int and 0 < port <= 65535 and port not in TABLET_PORTS and all(
                    value.get(key) == selection[key] for key in ("packageId", "storageKey", "campaign")):
                return port
    except (OSError, ValueError, RecursionError):
        pass
    return None


def write_map_endpoint(record, port, selection):
    value = {"version": 1, "port": port, **{key: selection[key] for key in ("packageId", "storageKey", "campaign")}}
    temporary = None
    try:
        with NamedTemporaryFile(dir=record.parent, prefix=".desktop-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json_bytes(value))
        os.replace(temporary, record)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def choose_desktop_listener(port, candidate, selection, *, managed, reuse):
    identity = existing_identity(candidate) if candidate is not None else {}
    if candidate is not None and matches_desktop(identity, selection, managed=True):
        return None, candidate
    try:
        listener = DesktopListener(("127.0.0.1", port), CompanionHandler)
        return listener, listener.server_port
    except OSError as exc:
        occupied = exc.errno in {errno.EADDRINUSE, errno.EACCES} or getattr(exc, "winerror", None) in {10048, 10013}
        if not occupied or not reuse:
            raise
        if candidate != port:
            identity = existing_identity(port, timeout=IDENTITY_TIMEOUT if managed else 2)
        if matches_desktop(identity, selection, managed=managed):
            return None, port
        if not managed:
            if identity.get("application") == "bg3-camp-atlas":
                raise OSError("Another Camp Atlas build or campaign is using this port. Use a free port.") from exc
            raise
    for _ in range(4):
        listener = DesktopListener(("127.0.0.1", 0), CompanionHandler)
        if listener.server_port not in TABLET_PORTS:
            return listener, listener.server_port
        listener.server_close()
    raise OSError("Windows could not assign a port for the local map.")


def open_or_report(url, port, selection, ready_file, open_browser):
    if ready_file:
        try:
            with native_path(ready_file).open("x", encoding="utf-8") as output:
                json.dump({"url": url, "port": port, **selection}, output)
        except OSError as error:
            print(f"Could not tell the installer the map is ready: {error}", file=sys.stderr)
            return False
    if open_browser and not webbrowser.open(url):
        print(f"Open the map in your browser at {url}", file=sys.stderr)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--auto-port", action="store_true", help="reuse or choose a free port for the installed map")
    parser.add_argument("--open", action="store_true", help="open the display in your default browser")
    parser.add_argument("--ready-file", type=Path, help="write the verified local map address to a new installer receipt")
    parser.add_argument("--view", choices=("map", "atlas"), help="initial map view")
    parser.add_argument("--state-file", type=Path, default=LIVE, help="live exporter JSON")
    parser.add_argument("--saved-file", type=Path, default=SAVED, help="imported saved-game JSON")
    parser.add_argument("--campaign", help="open a named campaign from the local registry")
    parser.add_argument("--profiles", type=Path, help="local campaign registry JSON")
    parser.add_argument("--refresh-save", action="store_true", help="import the newest save of the selected campaign")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535 or (args.auto_port and (args.port == 0 or args.port in TABLET_PORTS)):
        parser.error("Choose a valid local map port.")
    registry = args.profiles or (Path(os.environ["CAMP_ATLAS_PROFILES"]) if os.environ.get("CAMP_ATLAS_PROFILES") else None)
    if registry is None and args.saved_file.resolve() == SAVED.resolve():
        candidate = SAVED.with_name("campaigns.json")
        if candidate.is_file():
            registry = candidate
    try:
        feeds, default = campaign_feeds(args.state_file, args.saved_file, registry)
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
        parser.error(f"Cannot load campaign registry: {exc}")
    selected = args.campaign or default
    if selected not in feeds:
        parser.error(f"Campaign {selected!r} is unavailable. Check the local saved campaign registry.")
    feed = feeds[selected]
    refresh_command = None
    if args.refresh_save:
        if not feed.campaign or feed.saved.path.resolve() == SAVED.resolve():
            parser.error("Use a named campaign with its own snapshot file to refresh a save")
        refresh_command = [sys.executable, "-B", "-Xutf8", str(ROOT / "saved" / "import_save.py"),
                           "--session-id", feed.campaign["sessionId"], "--output", str(feed.saved.path)]
        # On first use, report an import failure before opening an empty display.
        if feed.state()["snapshot"] is None:
            if subprocess.run(refresh_command).returncode:
                return 1
            refresh_command = None
    suffix = "/?" + urlencode({"campaign": selected}) if args.campaign else "/"
    if args.view:
        suffix += "#" + args.view
    storage_key = map_storage_key(USER_DATA, ASSETS, ATLAS, args.state_file, args.saved_file, registry)
    selection = {"packageId": installed_package_id(), "storageKey": storage_key,
                 "campaign": selected, "explicitCampaign": bool(args.campaign)}
    record = None
    if args.auto_port:
        if storage_key is None:
            parser.error("Automatic map ports require an installed data directory.")
        config = native_path(os.environ.get("CAMP_ATLAS_CONFIG_DIR") or USER_DATA)
        record = map_endpoint_record(config, selection)
    httpd = serving = None
    try:
        with lock_map_endpoint(record) if record is not None else nullcontext():
            candidate = read_map_endpoint(record, selection) if record is not None else None
            httpd, port = choose_desktop_listener(args.port, candidate, selection, managed=args.auto_port,
                                                  reuse=args.auto_port or args.open or args.ready_file is not None)
            feed.enroll_power_saver()
            if httpd is not None:
                httpd.feeds = feeds
                httpd.storage_key = storage_key
                httpd.package_id = selection["packageId"]
                httpd.default_campaign = default
                httpd.selected_campaign = selected
                httpd.shared_inputs = {
                    "CAMP_ATLAS_SCREEN_STATE_FILE": str(args.state_file.resolve()),
                    "CAMP_ATLAS_SNAPSHOT": str(args.saved_file.resolve()),
                    "CAMP_ATLAS_PROFILES": str(registry.resolve()) if registry else "",
                }
                httpd.campaign_names = {slug: f.campaign["name"] if f.campaign else "Current campaign"
                                        for slug, f in feeds.items()}
                httpd.screen_controls = screen_control.DesktopScreens(httpd)
            if record is not None:
                if httpd is not None:
                    # Publish only after the new socket serves requests, while other launches still wait.
                    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
                    worker.start()
                    serving = worker
                    if not matches_desktop(existing_identity(port, timeout=2), selection, managed=True):
                        raise OSError("The new Camp Atlas listener did not confirm it was ready.")
                if httpd is not None or candidate != port:
                    write_map_endpoint(record, port, selection)

        url = f"http://127.0.0.1:{port}" + suffix
        if httpd is not None:
            print(f"Camp Atlas is open at {url}. Close this window or press Ctrl+C to stop.", flush=True)
        if not open_or_report(url, port, selection, args.ready_file, args.open):
            return 1
        if httpd is None:
            return subprocess.run(refresh_command).returncode if refresh_command else 0
        if os.name == "nt" and USER_DATA is not None and args.port != 0:
            httpd.screen_controls.resume()
        if refresh_command:
            # Serve the cached save immediately. The importer atomically publishes the refresh.
            threading.Thread(target=subprocess.run, args=(refresh_command,), daemon=True).start()
        if serving is None:
            httpd.serve_forever()
        else:
            while serving.is_alive():
                serving.join(timeout=.5)
    except OSError as exc:
        print(f"Could not open the local display at http://127.0.0.1:{args.port} ({exc}).", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    finally:
        if serving is not None:
            httpd.shutdown()
        if httpd is not None:
            httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
