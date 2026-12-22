import contextlib
import csv
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import measure


HEADER = (
    "Application", "ProcessID", "SwapChainAddress", "Runtime", "SyncInterval", "PresentFlags",
    "Dropped", "TimeInSeconds", "msInPresentAPI", "msBetweenPresents", "AllowsTearing",
    "PresentMode", "msUntilRenderComplete", "msUntilDisplayed", "msBetweenDisplayChange",
)


def game_rows(intervals, *, executable="BG3_DX11.exe", pid="8632", address="0xabcdef", start=4.0):
    runtime = "Other" if executable == "bg3.exe" else "DXGI"
    sync = "-1" if runtime == "Other" else "0"
    timestamp = start
    for interval in (0, *intervals):
        timestamp += interval / 1000
        yield [executable, pid, address, runtime, sync, "0", "0", f"{timestamp:.9f}", "0", str(interval),
               "1", "Hardware: Independent Flip", "0", "0", "0"]


class MeasurementsTest(unittest.TestCase):
    def setUp(self):
        # Use inherited directory permissions in restricted Windows shells.
        self.directory = Path(tempfile.gettempdir()) / f"camp-atlas-measure-{uuid4().hex}"
        self.directory.mkdir()
        self.addCleanup(self.remove_fixtures)

    def remove_fixtures(self):
        for path in self.directory.iterdir():
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink()
        self.directory.rmdir()

    def capture_file(self, rows, *, name="capture.csv", header=HEADER):
        path = self.directory / name
        with path.open("w", newline="", encoding="utf-8-sig") as output:
            writer = csv.writer(output)
            writer.writerow(header)
            writer.writerows(rows)
        return path

    def test_present_intervals_and_display_drops_include_only_the_primary_game_stream(self):
        rows = list(game_rows([50] * 175 + [100] * 20 + [150] * 5))
        rows[1][6] = "1"
        rows[1][11] = "Other"
        rows.extend(game_rows([50] * 2, address="0x7"))
        rows.extend(game_rows([50] * 200, executable="browser.exe"))
        result = measure.summarize(measure.read_capture(self.capture_file(rows), 11))

        self.assertAlmostEqual(result["observed_seconds"], 11.5)
        self.assertEqual(result["present_intervals"], 200)
        self.assertEqual(result["ignored_secondary_presents"], 3)
        self.assertEqual(result["display_drops"], 1)
        self.assertEqual(result["display_drop_percent"], 0.5)
        self.assertEqual(result["mean_ms"], 57.5)
        self.assertAlmostEqual(result["presents_per_second"], 1000 / 57.5)
        self.assertEqual((result["p50_ms"], result["p95_ms"], result["p99_ms"]), (50, 100, 150))

    def test_cli_reports_numeric_changes_without_input_identifiers(self):
        baseline = self.capture_file(game_rows([50] * 200), name="private-off.csv")
        candidate = self.capture_file(game_rows([40] * 250, pid="8899", address="0xfedcba"), name="private-on.csv")
        result = subprocess.run([
            sys.executable, "-B", measure.__file__, "frames", "--baseline", str(baseline),
            "--candidate", str(candidate), "--seconds", "10",
        ], capture_output=True, text=True, check=True)

        self.assertEqual(result.stderr, "")
        report = json.loads(result.stdout)
        self.assertEqual(report["candidate_minus_baseline_ms"]["p95_ms"], -10)
        self.assertEqual(report["candidate_change_percent"]["p95_ms"], -20)
        for value in ("private", "8632", "8899", "abcdef", "fedcba", "BG3_DX11"):
            self.assertNotIn(value, result.stdout)

    def test_vulkan_kernel_fallback_includes_zero_chain_and_negative_sync_interval(self):
        path = self.capture_file(game_rows([50] * 200, executable="bg3.exe", address="0x0"))
        self.assertEqual(measure.read_capture(path, 10).intervals, [50] * 200)

    def test_incomparable_game_process_swap_chain_and_mode(self):
        rows = list(game_rows([50] * 200))
        for other, message in (
            (list(game_rows([50] * 2, pid="123")), "more than one BG3 process"),
            (list(game_rows([50] * 20, address="0x777")), "95% of BG3 presents"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(measure.MeasurementError, message):
                measure.read_capture(self.capture_file(rows + other), 10)

        baseline = measure.read_capture(self.capture_file(rows), 10)
        for index, value, message in (
            (11, "Composed: Flip", "no stable displayed presentation mode"),
            (7, "3.5", "timestamps disagree"),
        ):
            altered = [row[:] for row in rows]
            altered[100][index] = value
            with self.subTest(message=message), self.assertRaisesRegex(measure.MeasurementError, message):
                measure.read_capture(self.capture_file(altered), 10)

        composed = [row[:11] + ["Composed: Flip"] + row[12:] for row in rows]
        candidate = measure.read_capture(self.capture_file(composed), 10)
        with self.assertRaisesRegex(measure.MeasurementError, "different BG3 renderers or presentation settings"):
            measure.compare(baseline, candidate, 10)
        with self.assertRaisesRegex(measure.MeasurementError, "independent captures"):
            measure.compare(baseline, baseline, 10)

        shorter = measure.read_capture(self.capture_file(game_rows([50] * 182)), 10)
        longer = measure.read_capture(self.capture_file(game_rows([50] * 218)), 10)
        with self.assertRaisesRegex(measure.MeasurementError, "different amounts of gameplay"):
            measure.compare(shorter, longer, 10)

    def test_incomplete_and_mislabeled_timing_captures_are_rejected(self):
        rows = list(game_rows([50] * 200))
        for candidate, message in (
            (rows[:100] + [rows[100][:-1]] + rows[101:], "incomplete or malformed row"),
            (rows[:130], "requested capture duration"),
            (rows[:15], "At least 120"),
            (rows[:50] + rows[51:], "missing rows or incorrect units"),
            ([row[:9] + [str(float(row[9]) / 1000)] + row[10:] for row in rows], "incorrect units"),
            ([row[:6] + ["NA"] + row[7:] for row in rows], "display drop indicator"),
            ([row[:9] + ["NaN"] + row[10:] for row in rows], "invalid timing values"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(measure.MeasurementError, message):
                measure.read_capture(self.capture_file(candidate), 10)

        unknown_header = (*HEADER[:7], "TimeInMs", *HEADER[8:])
        with self.assertRaisesRegex(measure.MeasurementError, "default timestamps"):
            measure.read_capture(self.capture_file(rows, header=unknown_header), 10)

    def test_footprint_sums_only_expected_files_and_reports_missing_count(self):
        (self.directory / "state.json").write_bytes(b"12345")
        (self.directory / "inventory-ui.json").write_bytes(b"9" * 10)
        (self.directory / "ignored.json").write_bytes(b"0" * 25)
        self.assertEqual(measure.measure_footprint(self.directory), {
            "expected_files": 5, "present_files": 2, "logical_bytes": 15,
        })
        (self.directory / "details.json").mkdir()
        with self.assertRaisesRegex(measure.MeasurementError, "not a regular file"):
            measure.measure_footprint(self.directory)

    def test_sampled_writes_count_stable_publications_and_host_writes_separately(self):
        state = self.directory / "state.json"
        receipt = self.directory / "state.freshness.json"
        lease = self.directory / "camp-atlas-freshness-v1.json"
        reseed = self.directory / "details.reseed"
        pending = self.directory / "atomic.tmp"
        state.write_bytes(b"{\"old\": false}")
        clock = 0.0

        def advance(delay):
            nonlocal clock
            clock = round(clock + delay, 8)
            if clock == 0.05:
                state.write_bytes(b"")
            if clock == 0.10:
                state.write_bytes(b"{\"interrupted\":")
            if clock == 0.15:
                state.write_bytes(b"{}")
                receipt.write_bytes(b"{\"compact\":1}")
            if clock == 0.20:
                pending.write_bytes(b"0123456789")
                pending.replace(lease)
                reseed.write_bytes(b"fixture")
            if clock == 0.25:
                pending.write_bytes(b"0123456789")
                pending.replace(lease)
                prior = state.stat()
                state.write_bytes(b"[]")
                os.utime(state, ns=(prior.st_atime_ns, prior.st_mtime_ns + 1_000_000_000))
            if clock == 0.35:
                receipt.write_bytes(b"{\"edge\":2}")

        with patch.object(measure.time, "monotonic", lambda: clock), patch.object(measure.time, "sleep", advance):
            outcome = measure.measure_writes(self.directory, 0.35)

        self.assertEqual(outcome["observed_seconds"], 0.35)
        self.assertAlmostEqual(outcome["max_sample_gap_ms"], 50)
        self.assertEqual(outcome["unconfirmed_file_changes"], 1)
        self.assertEqual(outcome["metadata_errors"], 0)
        self.assertEqual(outcome["exporter_full"]["observed_bytes"], 4)
        self.assertEqual(outcome["exporter_receipts"]["observed_bytes"], 13)
        self.assertEqual(outcome["exporter_total"]["observed_bytes"], 17)
        self.assertEqual(outcome["exporter_total"]["observed_publications"], 3)
        self.assertAlmostEqual(outcome["exporter_total"]["observed_bytes_per_second"], 17 / 0.35)
        self.assertEqual(outcome["host_reseed"]["observed_bytes"], 7)
        self.assertEqual(outcome["host_lease"]["observed_bytes"], 10)

    def test_timed_sample_of_unchanged_files_counts_no_publications(self):
        (self.directory / "state.json").write_bytes(b"fixture")
        outcome = measure.measure_writes(self.directory, 0.12)
        self.assertGreaterEqual(outcome["observed_seconds"], 0.12)
        self.assertGreaterEqual(outcome["samples"], 2)
        self.assertEqual(outcome["unconfirmed_file_changes"], 0)
        self.assertEqual(outcome["exporter_total"]["observed_bytes"], 0)
        self.assertNotIn("bg3_process", outcome)

    @unittest.skipUnless(os.name == "nt", "Windows process counters")
    def test_windows_counters_read_current_process_with_fixture_identity(self):
        with self.assertRaisesRegex(measure.MeasurementError, "verified as BG3"):
            measure.WindowsGameCounters(os.getpid())
        with patch.object(measure, "GAME_EXECUTABLES", {Path(sys.executable).name.casefold()}):
            counters = measure.WindowsGameCounters(os.getpid())
        try:
            prior_bytes, prior_operations, prior_cpu = counters.read()
            (self.directory / "fixture.bin").write_bytes(b"f" * 4096)
            now_bytes, now_operations, now_cpu = counters.read()
        finally:
            counters.close()
        self.assertGreaterEqual(now_bytes - prior_bytes, 4096)
        self.assertGreater(now_operations, prior_operations)
        self.assertGreaterEqual(now_cpu, prior_cpu)

    def test_writes_cli_keeps_report_outside_export_directory_and_protects_existing_files(self):
        exporter = self.directory / "exporter"
        exporter.mkdir()
        report = self.directory / "report.json"
        args = ["writes", "--export-dir", str(exporter), "--output"]
        stderr = StringIO()
        with (patch.object(measure, "measure_writes", return_value={"samples": 3}) as sample,
              contextlib.redirect_stderr(stderr)):
            self.assertEqual(measure.main([*args, str(report)]), 0)
            sample.assert_called_once_with(exporter, 30, None)
            self.assertEqual(measure.main([*args, str(report)]), 1)
            self.assertEqual(measure.main([*args, str(exporter / "state.json")]), 1)
        self.assertNotIn(str(self.directory), stderr.getvalue())
        self.assertEqual(json.loads(report.read_text(encoding="utf-8")), {"samples": 3})
        self.assertFalse((exporter / "state.json").exists())


if __name__ == "__main__":
    unittest.main()
