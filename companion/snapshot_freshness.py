"""Read freshness receipts and manage the native exporter's power preference."""

from contextlib import contextmanager
import errno
import json
import math
import os
import re
import stat
import tempfile
import time


BASE_FIELD = "campAtlasFreshnessBase"
CAPABILITY_FILE = "camp-atlas-freshness-v1.json"
POWER_SAVER_FILE = "camp-atlas-power-saver-v1.enabled"
POWER_SAVER_OFF_FILE = "camp-atlas-power-saver-v1.disabled"
POWER_SAVER_LOCK = ".camp-atlas-power-saver-v1.lock"
LEASE_MARKER = re.compile(r"camp-atlas-ready-([0-9]{10})\.lease")
MAX_LEASE_MARKERS = 8
RECEIPT_MAX_BYTES = 16 * 1024
RECEIPT_MAX_ROWS = 128
MAX_SERIAL = 2**53 - 1
MAX_BASE_WRITES = 2048
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def file_identity(stat):
    return getattr(stat, "st_dev", None), getattr(stat, "st_ino", None), stat.st_mtime_ns, stat.st_size


def read_file(path, stat, max_bytes):
    """Read one complete generation from an exporter that can write in place."""
    if not 0 < stat.st_size <= max_bytes:
        raise ValueError("Snapshot exceeds the read limit")
    with path.open("rb") as stream:
        raw = stream.read(stat.st_size + 1)
        end = os.fstat(stream.fileno())
    if len(raw) != stat.st_size or file_identity(stat) != file_identity(end):
        raise ValueError("Snapshot changed during the read")
    return raw


def valid_serial(value):
    return type(value) is int and 0 < value <= MAX_SERIAL


def finite_epoch(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def atomic_write(path, value):
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=".camp-atlas-freshness-",
                                         dir=path.parent, delete=False) as stream:
            pending = stream.name
            stream.write(value)
        os.replace(pending, path)
        pending = None
    except OSError:
        # A read-only export directory still works with complete snapshots.
        pass
    finally:
        if pending is not None:
            try:
                os.unlink(pending)
            except OSError:
                pass


def _lease_recent(path, now):
    try:
        with path.open("rb") as stream:
            raw = stream.read(11)
    except OSError:
        return False
    return len(raw) == 10 and raw.isdigit() and 4 <= int(raw) - now <= 5


def _plain_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _marker_exists(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not _plain_file(info) or info.st_size:
        raise OSError(f"Expected an empty local marker at {path.name}.")
    return True


def _is_marker(path):
    try:
        return _marker_exists(path)
    except OSError:
        return False


def _plain_directory(path):
    try:
        return path.resolve(strict=True) == path.absolute()
    except (OSError, RuntimeError):
        return False


@contextmanager
def _lock_power_saver(directory):
    # Keep the lock on a separate file so moving either marker leaves it held.
    path = directory / POWER_SAVER_LOCK
    _marker_exists(path)
    with path.open("a+b") as stream:
        opened = os.fstat(stream.fileno())
        current = path.lstat()
        if (not _plain_file(current) or current.st_size
                or file_identity(current) != file_identity(opened)):
            raise OSError("The power preference lock is redirected or changed.")
        if os.name == "nt":
            from msvcrt import LK_NBLCK, locking

            def acquire():
                locking(stream.fileno(), LK_NBLCK, 1)
        else:
            from fcntl import LOCK_EX, LOCK_NB, flock

            def acquire():
                flock(stream.fileno(), LOCK_EX | LOCK_NB)
        deadline = time.monotonic() + 1
        while True:
            try:
                acquire()
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK} or time.monotonic() >= deadline:
                    raise
                time.sleep(.025)
        yield


def _prune_markers(directory):
    second = int(time.time())
    removed = remaining = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name.lower()
                if not name.startswith("camp-atlas-ready-") or not name.endswith(".lease"):
                    continue
                found = LEASE_MARKER.fullmatch(entry.name)
                # Overlapping publishers may need any lease still in the engine's window.
                if found and not second < int(found[1]) <= second + 6 and removed < 32:
                    path = directory / entry.name
                    if _is_marker(path):
                        try:
                            path.unlink()
                        except OSError:
                            pass
                        else:
                            removed += 1
                            continue
                remaining += 1
    except OSError:
        return False
    return remaining <= MAX_LEASE_MARKERS


def _renew_marker(directory, second, sweep):
    marker = directory / f"camp-atlas-ready-{second + 5:010d}.lease"
    prior = directory / f"camp-atlas-ready-{second + 4:010d}.lease"
    if _is_marker(marker) or _is_marker(prior):
        return not sweep or (_plain_directory(directory) and _prune_markers(directory))
    if not _plain_directory(directory) or not LEASE_MARKER.fullmatch(marker.name):
        return False
    try:
        with marker.open("xb"):
            pass
    except FileExistsError:
        # Another host may have published this generation since the lookup.
        if not _is_marker(marker):
            return False
    except OSError:
        return False
    return _prune_markers(directory)


class FreshnessLease:
    """Renew only in response to active reads of the default live exporter."""

    def __init__(self, state_path):
        self.state_path = state_path
        self.path = state_path.with_name(CAPABILITY_FILE)
        self.next_write = 0
        self.marker_mode = False
        self.marker_ready = False

    def _power_saver_directory(self, *, create=False):
        directory = self.path.parent
        try:
            if directory.resolve() != directory.absolute():
                raise OSError("The export directory is redirected.")
        except RuntimeError as error:
            raise OSError("The export directory is redirected.") from error
        if not directory.exists():
            if not create or not directory.parent.parent.is_dir():
                return False
            # The game's profile exists. Create the exporter subfolder when the
            # game has yet to publish its first snapshot.
            directory.mkdir(parents=True, exist_ok=True)
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or not _plain_directory(directory)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise OSError("The export directory is redirected or invalid.")
        try:
            snapshot = self.state_path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not _plain_file(snapshot):
                raise OSError("The live export file is redirected or invalid.")
        return True

    def _power_saver_markers(self):
        on = self.path.with_name(POWER_SAVER_FILE)
        off = self.path.with_name(POWER_SAVER_OFF_FILE)
        return on, off, _marker_exists(on), _marker_exists(off)

    def power_saver(self):
        if not self._power_saver_directory():
            return False
        _, _, on, _ = self._power_saver_markers()
        return on

    def enroll_power_saver(self):
        """Use the default when a local host starts with no saved choice."""
        try:
            self._change_power_saver(None)
        except OSError:
            # A read-only, uninstalled or redirected exporter must not block launch.
            pass

    def set_power_saver(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Expected a boolean")
        self._change_power_saver(enabled)

    def _change_power_saver(self, enabled):
        if not self._power_saver_directory(create=True):
            raise FileNotFoundError("The local game profile is unavailable.")
        _, _, on, off = self._power_saver_markers()
        if on != off and (enabled is None or enabled == on):
            return
        with _lock_power_saver(self.path.parent):
            on_path, off_path, on, off = self._power_saver_markers()
            if enabled is None:
                # A valid opt-out takes precedence if an older host left both markers.
                enabled = not off
            selected, other = (on_path, off_path) if enabled else (off_path, on_path)
            selected_exists, other_exists = (on, off) if enabled else (off, on)
            if other_exists:
                if selected_exists:
                    other.unlink()
                else:
                    other.replace(selected)
            elif not selected_exists:
                with selected.open("xb"):
                    pass

    def renew(self, now, protocol=None):
        markers = type(protocol) is int and protocol == 2
        changed = markers != self.marker_mode
        tick = time.monotonic()
        if not changed and tick < self.next_write:
            return
        self.marker_mode = markers
        self.next_write = tick + 2
        second = int(now)
        directory = self.path.parent
        if markers:
            self.marker_ready = _renew_marker(directory, second, changed or not self.marker_ready)
            if self.marker_ready:
                return
        try:
            if not _plain_file(self.path.lstat()):
                return
        except FileNotFoundError:
            pass
        except OSError:
            return
        if not _lease_recent(self.path, second) and _plain_directory(directory):
            atomic_write(self.path, str(second + 5).encode("ascii"))


class FreshnessReceipt:
    def __init__(self, path, *, member_clocks):
        self.path = path.with_suffix(".freshness.json")
        self.reseed_path = path.with_suffix(".reseed")
        self.member_clocks = member_clocks
        self.base = None
        self.next_reseed = 0

    def request_reseed(self, json_options, now):
        tick = time.monotonic()
        if tick < self.next_reseed:
            return
        self.next_reseed = tick + 2
        session, base = (self.frame["sessionId"], self.base) if self.base is not None else (None, None)
        try:
            stat = self.path.stat()
            # A recent receipt supplies the generation even when the full file was
            # damaged before this reader started or immediately after a session change.
            if 0 <= now - stat.st_mtime < 30 and (base is None or stat.st_mtime_ns >= self.base_ns):
                witness = json.loads(read_file(self.path, stat, RECEIPT_MAX_BYTES), **json_options)
                if isinstance(witness, dict) and receipt_base(witness):
                    session, base = witness["sessionId"], witness["base"]
        except (OSError, ValueError, RecursionError):
            pass
        if base is None or not SESSION_ID.fullmatch(session):
            return
        request = f"{session}:{base}".encode("ascii")
        try:
            with self.reseed_path.open("rb") as stream:
                if stream.read(len(request) + 1) == request:
                    return
        except OSError:
            pass
        atomic_write(self.reseed_path, request)

    def reset(self, frame, stat, base):
        self.base = base
        self.base_ns = stat.st_mtime_ns
        self.base_bytes = stat.st_size
        self.frame, self.stamp = frame, stat.st_mtime
        self.serial = base
        self.key = None

    def read(self, json_options, *, report_incomplete=False):
        """Return None only when requested and an existing receipt may still be writing."""
        receipt_key = None
        decoded = False
        try:
            stat = self.path.stat()
            receipt_key = file_identity(stat)
            if receipt_key == self.key:
                return True
            if stat.st_mtime_ns < self.base_ns:
                return self.serial == self.base
            receipt = json.loads(read_file(self.path, stat, RECEIPT_MAX_BYTES), **json_options)
            decoded = True
            if not isinstance(receipt, dict):
                return False
            if receipt.get("sessionId") != self.frame["sessionId"] or receipt.get("base") != self.base:
                # The full base commits independently. Its prior generation's receipt
                # can still be present after an update, rollback, or delayed write.
                return self.serial == self.base and stat.st_mtime_ns <= self.base_ns
            if not receipt_base(receipt) or receipt.get("baseBytes") != self.base_bytes:
                return False
            if (receipt["serial"] <= self.serial
                    or not valid_serial(receipt.get("sequence")) or receipt["sequence"] < self.frame["sequence"]
                    or stat.st_mtime < self.stamp):
                return False
            frame = dict(self.frame, sequence=receipt["sequence"])
            if self.member_clocks:
                frame["party"] = self._with_member_clocks(receipt.get("party"), receipt["sequence"])
            elif "party" in receipt:
                return False
            elif frame.get("sheetProtocol") == 1:
                frame["party"] = self._with_sheet_clocks(receipt.get("sheets"), receipt["sequence"])
        except FileNotFoundError:
            return self.serial == self.base
        except (OSError, ValueError, RecursionError) as error:
            # A torn receipt from before a clean base cannot invalidate that base.
            if self.serial == self.base and receipt_key is not None and receipt_key[2] <= self.base_ns:
                return True
            if report_incomplete and not decoded and not isinstance(error, RecursionError):
                last_ns = self.key[2] if self.key is not None else self.base_ns
                if receipt_key is None or (receipt_key[2] >= last_ns and receipt_key[3] <= RECEIPT_MAX_BYTES):
                    return None
            return False
        self.frame, self.stamp = frame, stat.st_mtime
        self.serial, self.key = receipt["serial"], receipt_key
        return True

    def _with_sheet_clocks(self, clocks, sequence):
        """Update only scanned members. A new position never renews a cached sheet."""
        party = self.frame["party"]
        if not isinstance(clocks, list) or len(clocks) != len(party):
            raise ValueError("Sheet receipt roster mismatch")
        rows = []
        for member, values in zip(party, clocks, strict=True):
            if not isinstance(values, list) or len(values) != 2 or any(type(v) is not int for v in values):
                raise ValueError("Invalid sheet clock")
            sample, epoch = values
            previous = member.get("sheetSequence", 0)
            if (not 0 <= sample <= sequence or type(previous) is not int or sample < previous
                    or epoch < 0 or (not sample and epoch)):
                raise ValueError("Invalid sheet sample")
            if sample == previous and epoch == member.get("sheetEpoch", 0):
                rows.append(member)
            else:
                rows.append(dict(member, sheetSequence=sample, sheetEpoch=epoch))
        return rows

    def _with_member_clocks(self, clocks, sequence):
        party = self.frame["party"]
        if not isinstance(clocks, list) or len(clocks) != len(party):
            raise ValueError("Receipt roster mismatch")
        rows = []
        for member, values in zip(party, clocks, strict=True):
            if (not isinstance(values, list) or len(values) not in (1, 2)
                    or not valid_serial(values[0]) or values[0] > sequence
                    or (len(values) == 2 and not finite_epoch(values[1]))):
                raise ValueError("Invalid member clock")
            row = dict(member, sampleSequence=values[0])
            if len(values) == 2:
                row["sampleEpoch"] = values[1]
            else:
                row.pop("sampleEpoch", None)
            rows.append(row)
        return rows


def receipt_base(receipt):
    session, base, serial, size = (receipt.get(key) for key in ("sessionId", "base", "serial", "baseBytes"))
    return (isinstance(session, str) and SESSION_ID.fullmatch(session)
            and valid_serial(base) and valid_serial(serial) and 0 < serial - base <= MAX_BASE_WRITES
            and valid_serial(size))
