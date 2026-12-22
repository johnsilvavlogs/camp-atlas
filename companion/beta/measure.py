"""Measure local PresentMon captures or Camp Atlas exporter output."""

import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass
import json
import math
import ntpath
import os
from pathlib import Path
import stat
from statistics import mean, median, quantiles
import sys
import time


GAME_EXECUTABLES = {"bg3.exe", "bg3_dx11.exe"}
REQUIRED_COLUMNS = {
    "application", "processid", "swapchainaddress", "runtime", "syncinterval",
    "allowstearing", "presentmode", "dropped", "timeinseconds", "msbetweenpresents",
}
EXPORTER_FILES = (
    "state.json", "details.json", "relations.json", "repertoire.json", "inventory-ui.json",
)
COMPACT_STREAMS = ("state", "details", "repertoire")
WRITE_FILE_GROUPS = {
    "exporter_full": EXPORTER_FILES,
    "exporter_receipts": tuple(f"{name}.freshness.json" for name in COMPACT_STREAMS),
    "host_lease": ("camp-atlas-freshness-v1.json",),
    "host_reseed": tuple(f"{name}.reseed" for name in COMPACT_STREAMS),
}
SAMPLE_INTERVAL = 0.05
MIN_INTERVALS = 120
MIN_PRIMARY_SHARE = 0.95


class MeasurementError(Exception):
    pass


class WindowsGameCounters:
    """Hold one query-only Windows process handle for the entire sample."""

    def __init__(self, pid: int):
        if os.name != "nt":
            raise MeasurementError("The optional BG3 process counters require Windows.")
        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "reads", "writes", "other_operations", "read_bytes", "write_bytes", "other_bytes",
            )]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.ctypes, self.types, self.io_type = ctypes, wintypes, IoCounters
        self.kernel = kernel
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel.GetProcessIoCounters.argtypes = [wintypes.HANDLE, ctypes.POINTER(IoCounters)]
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        self.handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not self.handle:
            raise MeasurementError("Could not open the requested BG3 process counters.")
        filename = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(filename))
        if (not kernel.QueryFullProcessImageNameW(self.handle, 0, filename, ctypes.byref(length))
                or ntpath.basename(filename.value).casefold() not in GAME_EXECUTABLES):
            self.close()
            raise MeasurementError("The requested process could not be verified as BG3.")

    def close(self):
        self.kernel.CloseHandle(self.handle)

    def read(self) -> tuple[int, int, int]:
        ref = self.ctypes.byref
        exit_code = self.types.DWORD()
        if not self.kernel.GetExitCodeProcess(self.handle, ref(exit_code)) or exit_code.value != 259:
            raise MeasurementError("The BG3 process was not active throughout the observation.")
        io = self.io_type()
        created, exited, kernel_time, user_time = (self.types.FILETIME() for _ in range(4))
        if (not self.kernel.GetProcessIoCounters(self.handle, ref(io))
                or not self.kernel.GetProcessTimes(self.handle, ref(created), ref(exited), ref(kernel_time), ref(user_time))):
            raise MeasurementError("The BG3 process counters could not be read.")
        cpu_ticks = sum((stamp.dwHighDateTime << 32) | stamp.dwLowDateTime for stamp in (kernel_time, user_time))
        return io.write_bytes, io.writes, cpu_ticks


@dataclass
class Capture:
    stream: tuple[str, int, int]
    presentation: tuple[str, ...]
    first_timestamp: float
    span: float
    intervals: list[float]
    display_drops: int
    ignored_secondary_presents: int


def read_capture(path: Path, seconds: float) -> Capture:
    streams = defaultdict(list)
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = csv.reader(file, strict=True)
            header = [value.strip().casefold() for value in next(rows, [])]
            if len(set(header)) != len(header) or not REQUIRED_COLUMNS.issubset(header):
                raise MeasurementError("Use an unmodified PresentMon console CSV with --v1_metrics and default timestamps.")
            for values in rows:
                if not values:
                    continue
                if len(values) != len(header):
                    raise MeasurementError("The CSV contains an incomplete or malformed row.")
                row = dict(zip(header, values))
                executable = ntpath.basename(row["application"].strip()).casefold()
                if executable in GAME_EXECUTABLES:
                    pid = int(row["processid"])
                    swapchain = int(row["swapchainaddress"], 16)
                    if pid <= 0 or swapchain < 0:
                        raise ValueError
                    streams[(executable, pid, swapchain)].append(row)
    except OSError:
        raise MeasurementError("The capture file could not be read.") from None
    except (ValueError, csv.Error):
        raise MeasurementError("The CSV contains invalid values or formatting.") from None

    if not streams:
        raise MeasurementError("The capture contains no BG3 presents.")
    if len({(executable, pid) for executable, pid, _ in streams}) != 1:
        raise MeasurementError("The capture contains more than one BG3 process.")
    stream = max(streams, key=lambda key: len(streams[key]))
    rows = streams[stream]
    total = sum(map(len, streams.values()))
    if len(rows) / total < MIN_PRIMARY_SHARE:
        raise MeasurementError("No BG3 swap chain accounts for at least 95% of BG3 presents.")
    if len(rows) <= MIN_INTERVALS:
        raise MeasurementError("At least 120 BG3 present intervals are needed.")

    timestamps = []
    intervals = []
    drops = 0
    presentation_modes = set()
    for row in rows:
        try:
            timestamp = float(row["timeinseconds"])
            interval = float(row["msbetweenpresents"])
        except ValueError:
            raise MeasurementError("The BG3 stream contains missing or invalid timing values.") from None
        if not math.isfinite(timestamp) or timestamp < 0 or not math.isfinite(interval) or interval < 0:
            raise MeasurementError("The BG3 stream contains missing or invalid timing values.")
        if row["dropped"] not in {"0", "1"}:
            raise MeasurementError("The BG3 stream is missing a valid display drop indicator.")

        if timestamps:
            delta_ms = (timestamp - timestamps[-1]) * 1000
            if delta_ms <= 0 or interval <= 0 or not math.isclose(interval, delta_ms, abs_tol=0.02):
                raise MeasurementError("BG3 present intervals and timestamps disagree. Check for missing rows or incorrect units.")
            intervals.append(interval)
            drops += row["dropped"] == "1"
        timestamps.append(timestamp)

        if row["dropped"] == "0":
            runtime = row["runtime"].strip().casefold()
            sync = row["syncinterval"].strip()
            tearing = row["allowstearing"].strip()
            mode = row["presentmode"].strip().casefold()
            valid_sync = sync == "-1" or (sync.isascii() and sync.isdecimal())
            if not runtime or not valid_sync or tearing not in {"0", "1"}:
                raise MeasurementError("The BG3 stream is missing presentation settings.")
            if mode in {"", "other", "unknown", "na", "n/a"}:
                raise MeasurementError("The BG3 stream is missing a recognized presentation mode.")
            presentation_modes.add((runtime, sync, tearing, mode))

    span = timestamps[-1] - timestamps[0]
    if abs(span - seconds) > duration_tolerance(seconds):
        raise MeasurementError("BG3 presents do not cover the requested capture duration.")
    if len(presentation_modes) != 1:
        raise MeasurementError("The BG3 stream has no stable displayed presentation mode.")
    return Capture(stream, presentation_modes.pop(), timestamps[0], span, intervals, drops, total - len(rows))


def duration_tolerance(seconds: float) -> float:
    return max(1, seconds * 0.05)


def summarize(capture: Capture) -> dict:
    intervals = capture.intervals
    average = mean(intervals)
    percentiles = quantiles(intervals, n=100, method="inclusive")
    return {
        "observed_seconds": capture.span,
        "present_intervals": len(intervals),
        "ignored_secondary_presents": capture.ignored_secondary_presents,
        "display_drops": capture.display_drops,
        "display_drop_percent": 100 * capture.display_drops / len(intervals),
        "presents_per_second": 1000 / average,
        "mean_ms": average,
        "p50_ms": median(intervals),
        "p95_ms": percentiles[94],
        "p99_ms": percentiles[98],
    }


def compare(baseline: Capture, candidate: Capture, seconds: float) -> dict:
    if baseline == candidate:
        raise MeasurementError("Use two independent captures.")
    if baseline.stream[0] != candidate.stream[0] or baseline.presentation != candidate.presentation:
        raise MeasurementError("The captures use different BG3 renderers or presentation settings.")
    if abs(baseline.span - candidate.span) > duration_tolerance(seconds):
        raise MeasurementError("The captures cover different amounts of gameplay.")
    first = summarize(baseline)
    second = summarize(candidate)
    difference = {name: second[name] - first[name] for name in ("mean_ms", "p50_ms", "p95_ms", "p99_ms")}
    return {
        "baseline": first,
        "candidate": second,
        "candidate_minus_baseline_ms": difference,
        "candidate_change_percent": {name: 100 * delta / first[name] for name, delta in difference.items()},
        "candidate_minus_baseline_display_drop_percentage_points": second["display_drop_percent"] - first["display_drop_percent"],
    }


def measure_footprint(directory: Path) -> dict:
    present = 0
    size = 0
    for name in EXPORTER_FILES:
        try:
            info = (directory / name).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise MeasurementError("Exporter file metadata could not be read.") from None
        if not stat.S_ISREG(info.st_mode):
            raise MeasurementError("An expected exporter output is not a regular file.")
        present += 1
        size += info.st_size
    return {"expected_files": len(EXPORTER_FILES), "present_files": present, "logical_bytes": size}


def sample_files(paths: tuple[Path, ...]) -> tuple[dict, int]:
    signatures = {}
    errors = 0
    for path in paths:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            errors += 1
            continue
        if not stat.S_ISREG(info.st_mode):
            errors += 1
        elif info.st_size:
            signatures[path] = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
    return signatures, errors


def measure_writes(directory: Path, seconds: float, counters=None) -> dict:
    if not directory.is_dir():
        raise MeasurementError("The exporter directory could not be found.")
    groups = {directory / name: group for group, names in WRITE_FILE_GROUPS.items() for name in names}
    paths = tuple(groups)
    previous, errors = sample_files(paths)
    confirmed = previous.copy()
    counts = dict.fromkeys(WRITE_FILE_GROUPS, 0)
    sizes = counts.copy()
    start_io = counters.read() if counters else None
    observer_cpu_start = time.process_time()
    start = last = time.monotonic()
    deadline = start + seconds
    samples = 1
    max_gap = 0.0

    while last < deadline:
        time.sleep(max(0, min(last + SAMPLE_INTERVAL, deadline) - time.monotonic()))
        current, sample_errors = sample_files(paths)
        now = time.monotonic()
        max_gap = max(max_gap, now - last)
        last = now
        errors += sample_errors
        samples += 1
        for path, signature in current.items():
            if signature == previous.get(path) and signature != confirmed.get(path):
                group = groups[path]
                confirmed[path] = signature
                counts[group] += 1
                sizes[group] += signature[-1]
        previous = current

    elapsed = last - start
    end_io = counters.read() if counters else None
    result = {
        "observed_seconds": elapsed,
        "sample_interval_ms": SAMPLE_INTERVAL * 1000,
        "max_sample_gap_ms": max_gap * 1000,
        "samples": samples,
        "metadata_errors": errors,
        "unconfirmed_file_changes": sum(signature != confirmed.get(path) for path, signature in previous.items()),
        "observer_cpu_seconds": time.process_time() - observer_cpu_start,
    }
    sizes["exporter_total"] = sizes["exporter_full"] + sizes["exporter_receipts"]
    counts["exporter_total"] = counts["exporter_full"] + counts["exporter_receipts"]
    for group, size in sizes.items():
        result[group] = {"observed_publications": counts[group], "observed_bytes": size, "observed_bytes_per_second": size / elapsed}

    if start_io is not None and end_io is not None:
        write_bytes, write_operations, cpu_ticks = (after - before for before, after in zip(start_io, end_io))
        result["bg3_process"] = {
            "write_bytes": write_bytes, "write_bytes_per_second": write_bytes / elapsed,
            "write_operations": write_operations, "cpu_seconds": cpu_ticks / 10_000_000,
        }
    return result


def exporter_directory(directory: Path | None) -> Path:
    if directory is not None:
        return directory
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise MeasurementError("Set --export-dir to the exporter directory.")
    return Path(local_app_data) / "Larian Studios" / "Baldur's Gate 3" / "Script Extender" / "BG3Companion"


def process_id(value: str) -> int:
    try:
        pid = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("enter a valid Windows process ID") from None
    if not 0 < pid <= 0xffffffff:
        raise argparse.ArgumentTypeError("enter a valid Windows process ID")
    return pid


def capture_seconds(value: str) -> int:
    try:
        seconds = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("enter a whole number of seconds") from None
    if not 10 <= seconds <= 180:
        raise argparse.ArgumentTypeError("choose a duration between 10 and 180 seconds")
    return seconds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    frames = commands.add_parser("frames", help="compare two PresentMon --v1_metrics CSV captures")
    frames.add_argument("--baseline", type=Path, required=True)
    frames.add_argument("--candidate", type=Path, required=True)
    frames.add_argument("--seconds", type=capture_seconds, default=30, help="requested duration of each capture (default 30)")
    footprint = commands.add_parser("footprint", help="count the logical bytes in existing exporter output files")
    footprint.add_argument("--export-dir", type=Path, help="exporter directory (default is the local Script Extender folder)")
    writes = commands.add_parser("writes", help="observe file publications and optionally Windows BG3 process I/O")
    writes.add_argument("--export-dir", type=Path, help="exporter directory (default is the local Script Extender folder)")
    writes.add_argument("--seconds", type=capture_seconds, default=30, help="observation duration (default 30)")
    writes.add_argument("--pid", type=process_id, help="add Windows I/O and CPU counters for this already running BG3 process")
    writes.add_argument("--output", type=Path, help="write a new JSON file outside the exporter directory instead of printing it")
    args = parser.parse_args(argv)

    try:
        if args.command == "frames":
            captures = []
            for label, path in (("Baseline", args.baseline), ("Candidate", args.candidate)):
                try:
                    captures.append(read_capture(path, args.seconds))
                except MeasurementError as error:
                    raise MeasurementError(f"{label}. {error}") from None
            result = compare(*captures, args.seconds)
        elif args.command == "footprint":
            result = measure_footprint(exporter_directory(args.export_dir))
        else:
            directory = exporter_directory(args.export_dir)
            if args.output is not None and (args.output.exists() or not args.output.parent.is_dir()
                                            or args.output.resolve().is_relative_to(directory.resolve())):
                raise MeasurementError("Choose a new report file in an existing directory outside the exporter directory.")
            counters = WindowsGameCounters(args.pid) if args.pid is not None else None
            try:
                result = measure_writes(directory, args.seconds, counters)
            finally:
                if counters:
                    counters.close()
            if args.output is not None:
                try:
                    with args.output.open("x", encoding="utf-8") as file:
                        json.dump(result, file, indent=2)
                        file.write("\n")
                except OSError:
                    raise MeasurementError("The new report file could not be written.") from None
                return 0
    except MeasurementError as error:
        print(error, file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
