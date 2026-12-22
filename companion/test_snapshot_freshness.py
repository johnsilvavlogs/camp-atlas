from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import server
import snapshot_freshness
from snapshot_freshness import BASE_FIELD, CAPABILITY_FILE, POWER_SAVER_FILE, POWER_SAVER_OFF_FILE, RECEIPT_MAX_BYTES


class SnapshotFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = self.root / "details.json"
        self.receipt_path = self.root / "details.freshness.json"
        self.source = server.SnapshotFile(self.path, repeated_fields=("inventory",), freshness="member")
        self.epoch = int(time.time()) - 1
        self.frame = {"schemaVersion": 1, "sessionId": "first", "sequence": 17, "party": [
            {"id": "left", "sampleSequence": 16, "sampleEpoch": self.epoch,
             "inventory": [{"weight": -0.0, "count": 1}]},
            {"id": "right", "sampleSequence": 17, "sampleEpoch": self.epoch + 0.5},
        ]}
        self.receipt = {"base": 20, "serial": 22, "sessionId": "first", "sequence": 21,
                        "party": [[21, self.epoch + 0.75], [17]]}

    def base(self, frame=None, *, path=None, serial=20, offset=0):
        target = path or self.path
        self.publish(target, dict(frame or self.frame, **{BASE_FIELD: serial}), offset)
        self.receipt["baseBytes"] = target.stat().st_size

    def publish(self, path, value, offset):
        raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.addCleanup(path.unlink, missing_ok=True)
        path.write_bytes(raw)
        os.utime(path, (self.epoch + offset,) * 2)

    def marker(self, offset, value=None):
        path = self.root / f"camp-atlas-ready-{self.epoch + offset:010d}.lease"
        self.addCleanup(path.unlink, missing_ok=True)
        if value is not None:
            path.write_bytes(value)
        return path

    def renew(self, lease, offset=0, *, protocol=2):
        with (patch.object(snapshot_freshness.time, "time", return_value=self.epoch + offset),
              patch.object(snapshot_freshness.time, "monotonic", return_value=100 + offset)):
            lease.renew(self.epoch + offset, protocol)

    def position_fixture(self):
        state = self.root / "state.json"
        frame = {"schemaVersion": 1, "sessionId": "first", "sequence": 17, "party": [{"id": "left"}]}
        self.base(frame, path=state)
        receipt = {key: value for key, value in self.receipt.items() if key != "party"}
        sidecar = state.with_suffix(".freshness.json")
        reseed = state.with_suffix(".reseed")
        self.publish(sidecar, receipt, 0.5)
        self.addCleanup(reseed.unlink, missing_ok=True)
        return state, frame, sidecar, receipt, reseed

    def test_power_saver_enrolls_the_native_feed_and_retains_opt_out_across_launches(self):
        state = self.root / "state.json"
        marker = self.root / POWER_SAVER_FILE
        disabled = self.root / POWER_SAVER_OFF_FILE
        custom = server.Feed(state, self.path)
        custom.enroll_power_saver()
        self.assertIsNone(custom.power_saver())
        self.assertEqual([], list(self.root.iterdir()))
        with self.assertRaises(ValueError):
            custom.set_power_saver(True)
        self.assertFalse(snapshot_freshness.FreshnessLease(state).power_saver())
        with patch.object(server, "LIVE", state):
            desktop = server.Feed(state, self.path)
            peer = server.Feed(state, self.path)
        desktop.enroll_power_saver()
        self.assertTrue(desktop.power_saver())
        self.assertTrue(peer.power_saver())
        self.assertEqual(marker.read_bytes(), b"")
        self.assertFalse(state.exists() or (self.root / CAPABILITY_FILE).exists())
        healthy_reader = self.marker(5)
        self.renew(peer._freshness_lease)
        desktop.set_power_saver(False)
        peer.enroll_power_saver()
        self.assertFalse(peer.power_saver())
        self.assertFalse(marker.exists())
        self.assertEqual(disabled.read_bytes(), b"")
        self.assertTrue(healthy_reader.exists(), "changing preference revoked a reader")
        desktop.set_power_saver(True)
        self.assertTrue(peer.power_saver())
        self.assertFalse(disabled.exists())

    def test_desktop_launch_enrolls_existing_game_profile_before_first_export(self):
        profile = self.root / "Larian Studios" / "Baldur's Gate 3"
        state = profile / "Script Extender" / "BG3Companion" / "state.json"
        profile.mkdir(parents=True)
        args = ["server.py", "--saved-file", str(self.root / "custom-save.json")]
        with (patch.object(server, "LIVE", state),
              patch.dict(os.environ, {"CAMP_ATLAS_PROFILES": ""}),
              patch("sys.argv", args),
              patch.object(server, "choose_desktop_listener", return_value=(None, server.PORT)),
              patch.object(server, "open_or_report", return_value=True)):
            self.assertEqual(0, server.main())
        self.assertEqual(b"", state.with_name(POWER_SAVER_FILE).read_bytes())
        self.assertFalse(state.exists())

    def test_concurrent_launches_preserve_opt_out_and_previous_opt_in(self):
        state = self.root / "state.json"
        marker = state.with_name(POWER_SAVER_FILE)
        disabled = state.with_name(POWER_SAVER_OFF_FILE)
        readers = [snapshot_freshness.FreshnessLease(state) for _ in range(6)]
        marker.touch()
        previous = snapshot_freshness.file_identity(marker.stat())
        for reader in readers:
            reader.enroll_power_saver()
        self.assertEqual(previous, snapshot_freshness.file_identity(marker.stat()))
        self.assertEqual([marker], list(self.root.iterdir()))
        marker.unlink()
        with ThreadPoolExecutor(6) as pool:
            enrollment = [pool.submit(reader.enroll_power_saver) for reader in readers]
            opt_out = pool.submit(readers[0].set_power_saver, False)
            for task in [*enrollment, opt_out]:
                task.result()
        self.assertEqual(b"", disabled.read_bytes())
        self.assertFalse(marker.exists())
        # An older host can only write the opt-in marker. The persisted setting wins on launch.
        marker.touch()
        readers[0].enroll_power_saver()
        self.assertEqual(b"", disabled.read_bytes())
        self.assertFalse(marker.exists())

    def test_failed_power_saver_writes_leave_preference_and_lease_files_intact(self):
        state = self.root / "state.json"
        lease = snapshot_freshness.FreshnessLease(state)
        marker = state.with_name(POWER_SAVER_FILE)
        disabled = state.with_name(POWER_SAVER_OFF_FILE)
        heartbeat = self.marker(5, b"")
        original_open = Path.open

        def deny_on_marker(path, mode="r", *args, **kwargs):
            if path == marker and mode == "xb":
                raise PermissionError("simulated read-only preference")
            return original_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", deny_on_marker):
            lease.enroll_power_saver()
            with self.assertRaises(PermissionError):
                lease.set_power_saver(True)
        self.assertFalse(lease.power_saver())
        self.assertFalse(marker.exists() or disabled.exists())
        self.assertEqual(b"", heartbeat.read_bytes())

        lease.set_power_saver(True)
        with patch.object(Path, "replace", side_effect=PermissionError("simulated denied rename")):
            with self.assertRaises(PermissionError):
                lease.set_power_saver(False)
        self.assertTrue(lease.power_saver())
        self.assertFalse(disabled.exists())

    def test_power_saver_does_not_create_a_game_profile_or_overwrite_foreign_entries(self):
        absent = self.root / "absent" / "Script Extender" / "BG3Companion" / "state.json"
        snapshot_freshness.FreshnessLease(absent).enroll_power_saver()
        self.assertFalse((self.root / "absent").exists())

        state = self.root / "state.json"
        lease = snapshot_freshness.FreshnessLease(state)
        marker = state.with_name(POWER_SAVER_FILE)
        disabled = state.with_name(POWER_SAVER_OFF_FILE)
        donor = self.root / "unrelated"
        donor.write_bytes(b"")
        os.link(donor, disabled)
        lease.enroll_power_saver()
        with self.assertRaises(OSError):
            lease.set_power_saver(True)
        self.assertFalse(marker.exists())
        self.assertTrue(disabled.samefile(donor))
        disabled.unlink()
        marker.write_bytes(b"unrelated")
        lease.enroll_power_saver()
        with self.assertRaises(OSError):
            lease.set_power_saver(False)
        self.assertEqual(b"unrelated", marker.read_bytes())

    def test_position_receipt_updates_sheet_clocks_without_changing_gear_or_promoting_peers(self):
        path = self.root / "state.json"
        sidecar = path.with_suffix(".freshness.json")
        party = [{"id": "a", "sheetEpoch": self.epoch, "sheetSequence": 11,
                  "equipment": [{"slot": "Hands", "name": "Gloves"}]}, {"id": "b"}]
        self.base(dict(self.frame, sheetProtocol=1, refreshSequence=1, party=party), path=path)
        source = server.SnapshotFile(path, freshness="frame")
        self.assertTrue(source.read())
        original, pending = source.snapshot["party"]
        receipt = {k: v for k, v in self.receipt.items() if k != "party"}
        receipt["sheets"] = [[19, self.epoch + 1], [0, 0]]
        self.publish(sidecar, receipt, 1)
        self.assertTrue(source.read())
        renewed, other = source.snapshot["party"]
        self.assertIs(original["equipment"], renewed["equipment"])
        self.assertEqual((renewed["sheetSequence"], renewed["sheetEpoch"]), (19, self.epoch + 1))
        self.assertIs(other, pending)
        for clocks in (None, [], [[21, True], [0, 0]], [[22, self.epoch], [0, 0]],
                       [[11, self.epoch], [0, 0]], [[0, 0], [0, self.epoch]]):
            self.publish(sidecar, dict(receipt, serial=23, sheets=clocks), 2)
            self.assertFalse(source.read())
            self.assertIs(renewed, source.snapshot["party"][0])

    def test_cold_receipt_keeps_complete_content_exact_member_clocks_and_mtime(self):
        self.base()
        self.publish(self.receipt_path, self.receipt, 1)
        self.assertTrue(self.source.read())
        snapshot = self.source.snapshot
        self.assertNotIn(BASE_FIELD, snapshot)
        self.assertEqual(21, snapshot["sequence"])
        self.assertEqual(21, snapshot["party"][0]["sampleSequence"])
        self.assertEqual(17, snapshot["party"][1]["sampleSequence"])
        self.assertEqual(self.epoch + 0.75, snapshot["party"][0]["sampleEpoch"])
        self.assertNotIn("sampleEpoch", snapshot["party"][1])
        inventory = snapshot["party"][0]["inventory"]
        self.assertIs(int, type(inventory[0]["count"]))
        self.assertEqual(-1, math.copysign(1, inventory[0]["weight"]))
        self.assertEqual(self.epoch + 1, self.source.stamp)
        self.assertTrue(self.source.read())
        self.assertIs(snapshot, self.source.snapshot)

        # Updating only clocks rereads the receipt and shares unchanged payloads.
        current = dict(self.receipt, serial=25, sequence=22)
        self.publish(self.receipt_path, current, 2)
        with patch.object(server, "read_file", side_effect=AssertionError("large base reread")):
            self.assertTrue(self.source.read())
        self.assertIs(inventory, self.source.snapshot["party"][0]["inventory"])
        self.assertEqual(self.epoch + 2, self.source.stamp)

    def test_bad_receipts_hold_the_last_good_frame_until_recovery(self):
        self.base()
        self.publish(self.receipt_path, self.receipt, 1)
        self.assertTrue(self.source.read())
        snapshot = self.source.snapshot
        bad_clocks = [[21, True], [17]]
        bad_roster = self.receipt["party"][:1]
        for value in (
            b'{"base":20,',
            b" " * (RECEIPT_MAX_BYTES + 1),
            dict(self.receipt, serial=21),
            dict(self.receipt, serial=24, sequence=20),
            dict(self.receipt, serial=24, sessionId="another"),
            dict(self.receipt, serial=24, base=19),
            dict(self.receipt, serial=24, baseBytes=self.receipt["baseBytes"] + 1),
            dict(self.receipt, serial=24, party=bad_roster),
            dict(self.receipt, serial=24, party=bad_clocks),
        ):
            with self.subTest(value=repr(value)[:50]):
                self.publish(self.receipt_path, value, 2)
                self.assertFalse(self.source.read())
                self.assertIs(snapshot, self.source.snapshot)
                self.assertEqual(self.epoch + 1, self.source.stamp)
        self.receipt_path.unlink()
        self.assertFalse(self.source.read())
        self.publish(self.receipt_path, dict(self.receipt, serial=26, sequence=24), 3)
        self.assertTrue(self.source.read())
        self.assertEqual(24, self.source.snapshot["sequence"])
        self.assertEqual(self.epoch + 3, self.source.stamp)

    def test_new_base_commits_without_prior_receipt_and_legacy_remains_readable(self):
        self.base()
        self.publish(self.receipt_path, self.receipt, 1)
        self.assertTrue(self.source.read())
        self.path.unlink()
        self.assertFalse(self.source.read())
        self.assertEqual(21, self.source.snapshot["sequence"])
        self.publish(self.path, b'{"sequence":', 2)
        self.assertFalse(self.source.read())
        next_frame = dict(self.frame, sessionId="second", sequence=1, party=[{"id": "other"}])
        self.base(next_frame, serial=30, offset=3)
        self.assertTrue(self.source.read())
        self.assertEqual(next_frame, self.source.snapshot)
        self.assertEqual(self.epoch + 3, self.source.stamp)
        self.publish(self.path, dict(next_frame, sequence=2), 4)
        self.assertTrue(self.source.read())
        self.assertEqual(2, self.source.snapshot["sequence"])
        self.assertIsNone(self.source.receipt.base)

    def test_feed_freshness_and_lease_use_only_the_current_default_native_path(self):
        state_path = self.root / "state.json"
        receipt_path = self.root / "state.freshness.json"
        lease_path = self.root / CAPABILITY_FILE
        position = {"schemaVersion": 1, "sessionId": "first", "sequence": 17, "party": [{"id": "left"}]}
        self.base(position, path=state_path)
        self.publish(receipt_path, dict(self.receipt, sequence=21, party=None), 0.5)
        self.addCleanup(state_path.with_suffix(".reseed").unlink, missing_ok=True)
        with patch.object(server, "LIVE", state_path), patch.object(server.time, "time", return_value=self.epoch + 1):
            native = server.Feed(state_path, self.root / "save.json")
            self.assertEqual("lastSeen", native.state()["source"])
            self.assertFalse(lease_path.exists())
            receipt = {key: value for key, value in self.receipt.items() if key != "party"}
            self.publish(receipt_path, receipt, 0.75)
            self.addCleanup(lease_path.unlink, missing_ok=True)
            result = native.state()
            self.assertEqual("live", result["source"])
            self.assertEqual(21, result["snapshot"]["sequence"])
            self.assertEqual(server.utc_string(self.epoch + 0.75), result["updatedAt"])
            self.assertEqual(str(self.epoch + 6), lease_path.read_text(encoding="ascii"))
            self.assertEqual("live", native.state()["source"])
        with patch.object(server.time, "time", return_value=self.epoch + 11):
            custom = server.Feed(state_path, self.root / "save.json")
            self.assertEqual("lastSeen", custom.state()["source"])
            self.assertEqual(str(self.epoch + 6), lease_path.read_text(encoding="ascii"))

    def test_native_movement_retries_partial_base_once_and_keeps_original_times_on_failure(self):
        state, frame, _, _, reseed = self.position_fixture()
        self.addCleanup((self.root / CAPABILITY_FILE).unlink, missing_ok=True)
        with patch.object(server, "LIVE", state), patch.object(server.time, "time", return_value=self.epoch + 1):
            feed = server.Feed(state, self.root / "saved.json")
            self.assertEqual("live", feed.state()["source"])
            self.publish(state, b"", 0.6)
            changed = dict(frame, sequence=24, party=[dict(frame["party"][0], x=10)], **{BASE_FIELD: 24})
            with patch.object(server.time, "sleep", side_effect=lambda _: self.publish(state, changed, 0.7)) as pause:
                live = feed.state()
            self.assertEqual("live", live["source"])
            self.assertEqual(10, live["snapshot"]["party"][0]["x"])
            self.assertEqual(server.utc_string(self.epoch + 0.7), live["updatedAt"])
            self.assertFalse(reseed.exists())
            pause.assert_called_once()
            self.publish(state, b'{"schemaVersion":', 0.8)
            with patch.object(server.time, "sleep") as pause:
                retained = feed.state()
            self.assertEqual("lastSeen", retained["source"])
            self.assertEqual(live["updatedAt"], retained["updatedAt"])
            self.assertIs(live["snapshot"], retained["snapshot"])
            pause.assert_called_once()

    def test_native_position_retries_torn_receipt_and_keeps_live_timestamps(self):
        state, frame, sidecar, receipt, reseed = self.position_fixture()
        self.addCleanup((self.root / CAPABILITY_FILE).unlink, missing_ok=True)
        with (patch.object(server, "LIVE", state),
              patch.object(server.time, "time", return_value=self.epoch + 1)):
            native = server.Feed(state, self.root / "save.json")
            with (patch.object(native.live, "_read", wraps=native.live._read) as reads,
                  patch.object(server.time, "sleep") as pause):
                self.assertEqual("live", native.state()["source"])
                self.assertEqual(1, reads.call_count)
                pause.assert_not_called()

            self.publish(sidecar, b"", 0.75)
            current = dict(receipt, serial=23, sequence=22)
            with (patch.object(native.live, "_read", wraps=native.live._read) as reads,
                  patch.object(server.time, "sleep",
                               side_effect=lambda _: self.publish(sidecar, current, 0.8)) as pause):
                actual = native.state()
            self.assertEqual("live", actual["source"])
            self.assertEqual(22, actual["snapshot"]["sequence"])
            self.assertEqual(server.utc_string(self.epoch + 0.8), actual["updatedAt"])
            self.assertEqual(2, reads.call_count)
            pause.assert_called_once()
            self.assertFalse(reseed.exists())

            self.publish(sidecar, b'{"base":', 0.85)
            complete = dict(frame, sequence=25, **{BASE_FIELD: 25})
            with patch.object(server.time, "sleep", side_effect=lambda _: self.publish(state, complete, 0.9)):
                actual = native.state()
            self.assertEqual("live", actual["source"])
            self.assertEqual(25, actual["snapshot"]["sequence"])
            self.assertEqual(server.utc_string(self.epoch + 0.9), actual["updatedAt"])
            self.assertFalse(reseed.exists())

    def test_persistent_torn_receipt_reseeds_once_without_promoting_frame(self):
        state, _, sidecar, _, reseed = self.position_fixture()
        native = server.SnapshotFile(state, freshness="frame", reseed=True)
        with patch.object(server.time, "time", return_value=self.epoch + 1):
            self.assertTrue(native.read())
            frame, stamp = native.snapshot, native.stamp
            self.publish(sidecar, b"", 0.75)
            with (patch.object(native, "_read", wraps=native._read) as reads,
                  patch.object(server.time, "sleep") as pause):
                self.assertFalse(native.read())
            self.assertEqual(2, reads.call_count)
            pause.assert_called_once()
            self.assertIs(frame, native.snapshot)
            self.assertEqual(stamp, native.stamp)
            self.assertEqual(b"first:20", reseed.read_bytes())

    def test_missing_and_semantically_invalid_receipts_fail_closed_on_first_pass(self):
        state, _, sidecar, receipt, _ = self.position_fixture()
        native = server.SnapshotFile(state, freshness="frame", reseed=True)
        with patch.object(server.time, "time", return_value=self.epoch + 1):
            self.assertTrue(native.read())
            frame, stamp = native.snapshot, native.stamp
            for bad in (dict(receipt, sessionId="rolledBack", serial=25), dict(receipt, serial=21),
                        dict(receipt, serial=25, sequence=20), b"x" * (RECEIPT_MAX_BYTES + 1), None):
                with self.subTest(bad=type(bad).__name__):
                    if bad is None:
                        sidecar.unlink()
                    else:
                        self.publish(sidecar, bad, 0.75)
                    with (patch.object(native, "_read", wraps=native._read) as reads,
                          patch.object(native.receipt, "request_reseed") as reseed,
                          patch.object(server.time, "sleep") as pause):
                        self.assertFalse(native.read())
                    self.assertEqual(1, reads.call_count)
                    reseed.assert_called_once()
                    pause.assert_not_called()
                    self.assertIs(frame, native.snapshot)
                    self.assertEqual(stamp, native.stamp)

    def test_recent_member_receipt_retries_without_extending_sample_clocks(self):
        self.base()
        native = server.SnapshotFile(self.path, freshness="member", reseed=True)
        self.publish(self.receipt_path, self.receipt, 0.5)
        reseed = self.path.with_suffix(".reseed")
        self.addCleanup(reseed.unlink, missing_ok=True)
        with patch.object(server.time, "time", return_value=self.epoch + 1):
            self.assertTrue(native.read())
        self.publish(self.receipt_path, b"", 0.75)
        current = dict(self.receipt, serial=23, sequence=22)
        with (patch.object(server.time, "time", side_effect=[self.epoch + 1, self.epoch + 1.010]),
              patch.object(server.time, "sleep",
                           side_effect=lambda _: self.publish(self.receipt_path, current, 0.8))):
            self.assertTrue(native.read())
        self.assertEqual(22, native.snapshot["sequence"])
        self.assertEqual(self.epoch + 0.8, native.stamp)
        self.assertEqual(self.epoch + 0.75, native.snapshot["party"][0]["sampleEpoch"])
        self.assertEqual(21, native.snapshot["party"][0]["sampleSequence"])
        self.assertEqual(17, native.snapshot["party"][1]["sampleSequence"])
        self.assertNotIn("sampleEpoch", native.snapshot["party"][1])
        self.assertFalse(reseed.exists())

    def test_cold_stale_custom_and_aged_during_pause_reads_skip_retry(self):
        state, _, sidecar, _, _ = self.position_fixture()
        warm = server.SnapshotFile(state, freshness="frame", reseed=True)
        custom = server.SnapshotFile(state, freshness="frame")
        cold = server.SnapshotFile(state, freshness="frame", reseed=True)
        with patch.object(server.time, "time", return_value=self.epoch + 1):
            self.assertTrue(warm.read())
            self.assertTrue(custom.read())
        self.publish(sidecar, b"", 0.75)
        for reader, now in ((cold, 1), (warm, 6), (custom, 1)):
            with (patch.object(server.time, "time", return_value=self.epoch + now),
                  patch.object(reader, "_read", wraps=reader._read) as reads,
                  patch.object(server.time, "sleep") as pause):
                self.assertFalse(reader.read())
            self.assertEqual(1, reads.call_count)
            pause.assert_not_called()
        with (patch.object(server.time, "time", side_effect=[self.epoch + 1, self.epoch + 6]),
              patch.object(warm, "_read", wraps=warm._read) as reads,
              patch.object(server.time, "sleep") as pause):
            self.assertFalse(warm.read())
        self.assertEqual(1, reads.call_count)
        pause.assert_called_once()

    def test_independent_readers_share_a_recent_lease(self):
        state_path = self.root / "state.json"
        lease_path = self.root / CAPABILITY_FILE
        self.addCleanup(lease_path.unlink, missing_ok=True)
        readers = [snapshot_freshness.FreshnessLease(state_path) for _ in range(2)]
        schedule = ((0, 0), (0.8, 1), (2, 0), (2.8, 1), (4, 0), (4.8, 1), (6, 0), (6.8, 1))
        with patch.object(snapshot_freshness, "atomic_write", wraps=snapshot_freshness.atomic_write) as writes:
            for elapsed, index in schedule:
                with patch.object(snapshot_freshness.time, "monotonic", return_value=elapsed):
                    readers[index].renew(self.epoch + elapsed)
                self.assertEqual(str(self.epoch + int(elapsed) + 5).encode("ascii"), lease_path.read_bytes())
            self.assertEqual(4, writes.call_count)

            # A reader from the preceding release may renew the same 10-byte file.
            old_reader_lease = str(self.epoch + 12).encode("ascii")
            lease_path.write_bytes(old_reader_lease)
            with patch.object(snapshot_freshness.time, "monotonic", return_value=8):
                readers[0].renew(self.epoch + 8)
            self.assertEqual(old_reader_lease, lease_path.read_bytes())
            self.assertEqual(4, writes.call_count)

    def test_invalid_near_expiry_and_future_leases_are_replaced(self):
        state_path = self.root / "state.json"
        lease_path = self.root / CAPABILITY_FILE
        self.addCleanup(lease_path.unlink, missing_ok=True)
        expected = str(self.epoch + 5).encode("ascii")
        for lease in (b"", expected[:-1], expected + b"\n", expected[:9] + b"x", expected + b"01",
                      str(self.epoch + 3).encode("ascii"), str(self.epoch + 6).encode("ascii"),
                      str(self.epoch + 3600).encode("ascii")):
            with self.subTest(lease=lease):
                lease_path.write_bytes(lease)
                reader = snapshot_freshness.FreshnessLease(state_path)
                with patch.object(snapshot_freshness.time, "monotonic", return_value=0):
                    reader.renew(self.epoch)
                self.assertEqual(expected, lease_path.read_bytes())

    def test_marker_protocol_comes_from_currently_matched_live_frame(self):
        state = self.root / "state.json"
        fallback = self.root / CAPABILITY_FILE
        marker = self.marker(6)
        self.addCleanup(fallback.unlink, missing_ok=True)
        frame = {"schemaVersion": 1, "sessionId": "first", "sequence": 17,
                 "campAtlasLeaseProtocol": 2, "party": [{"id": "left"}]}
        self.base(frame, path=state)
        receipt = {key: value for key, value in self.receipt.items() if key != "party"}
        self.publish(state.with_suffix(".freshness.json"), receipt, 0.75)
        with (patch.object(server, "LIVE", state),
              patch.object(server.time, "time", return_value=self.epoch + 1),
              patch.object(server.time, "monotonic", return_value=100)):
            mismatched = server.Feed(state, self.root / "save.json")
            with patch.object(mismatched, "matches_live", return_value=False):
                self.assertEqual("waiting", mismatched.state()["source"])
            self.assertFalse(marker.exists())
            native = server.Feed(state, self.root / "save.json")
            fresh = native.state()
            self.assertEqual(21, fresh["snapshot"]["sequence"])
            self.assertEqual(b"", marker.read_bytes())
            self.assertFalse(fallback.exists())

            del frame["campAtlasLeaseProtocol"]
            self.publish(state, dict(frame, sequence=22), 1)
            self.assertEqual("live", native.state()["source"])
            self.assertEqual(str(self.epoch + 6).encode("ascii"), fallback.read_bytes())

    def test_marker_renewal_shares_a_generation_and_expires_without_a_viewer(self):
        state = self.root / "state.json"
        old = self.marker(5)
        new = self.marker(7)
        readers = [snapshot_freshness.FreshnessLease(state) for _ in range(6)]
        with (patch.object(snapshot_freshness.time, "time", return_value=self.epoch),
              patch.object(snapshot_freshness.time, "monotonic", return_value=100),
              ThreadPoolExecutor(6) as pool):
            list(pool.map(lambda reader: reader.renew(self.epoch, 2), readers))
        self.assertEqual([old], list(self.root.iterdir()))
        self.assertEqual(b"", old.read_bytes())
        self.renew(readers[1], 2)
        self.assertEqual({old, new}, set(self.root.iterdir()))
        with patch.object(snapshot_freshness.time, "time", return_value=self.epoch + 20):
            self.assertEqual({old, new}, set(self.root.iterdir()))
            self.assertTrue(all(int(snapshot_freshness.LEASE_MARKER.fullmatch(p.name)[1])
                                < time.time() for p in self.root.iterdir()))
        resumed = self.marker(25)
        self.renew(snapshot_freshness.FreshnessLease(state), 20)
        self.assertEqual([resumed], list(self.root.iterdir()))

    def test_new_v2_reader_prunes_inactive_markers_and_retains_valid_overlap(self):
        stale = self.marker(-3600, b"")
        future = self.marker(3600, b"")
        current = self.marker(4, b"")
        valid_overlap = self.marker(1, b"")
        foreign = self.marker(-2, b"foreign")
        self.renew(snapshot_freshness.FreshnessLease(self.root / "state.json"))
        self.assertEqual({current, valid_overlap, foreign}, set(self.root.iterdir()))
        self.assertFalse(stale.exists() or future.exists())
        self.assertEqual(b"foreign", foreign.read_bytes())

    def test_marker_race_reuses_concurrent_publication_without_v1_write(self):
        marker = self.marker(5)
        original_open = Path.open

        def open_after_other_writer(path, mode="r", *args, **kwargs):
            if path == marker and mode == "xb":
                with original_open(path, "xb"):
                    pass
            return original_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", open_after_other_writer):
            self.renew(snapshot_freshness.FreshnessLease(self.root / "state.json"))
        self.assertEqual([marker], list(self.root.iterdir()))
        self.assertEqual(b"", marker.read_bytes())

    def test_foreign_marker_entries_fall_back_without_modifying_links(self):
        state = self.root / "state.json"
        fallback = self.root / CAPABILITY_FILE
        donor = self.root / "unrelated"
        self.addCleanup(fallback.unlink, missing_ok=True)
        self.addCleanup(donor.unlink, missing_ok=True)
        donor.write_bytes(b"")
        blocked = self.marker(5)
        past = self.marker(-5)
        os.link(donor, blocked)
        os.link(donor, past)
        first = donor.stat()
        lease = snapshot_freshness.FreshnessLease(state)
        self.renew(lease)
        self.assertEqual(str(self.epoch + 5).encode("ascii"), fallback.read_bytes())
        self.assertTrue(os.path.samefile(donor, blocked))
        self.assertEqual(3, donor.stat().st_nlink)
        self.assertEqual(b"", donor.read_bytes())

        published = self.marker(7)
        self.renew(lease, 2)
        self.assertEqual(b"", published.read_bytes())
        self.assertTrue(os.path.samefile(donor, past))
        self.assertEqual(first.st_mtime_ns, donor.stat().st_mtime_ns)
        self.assertEqual(str(self.epoch + 5).encode("ascii"), fallback.read_bytes())

    def test_directory_alias_prevents_marker_and_legacy_writes(self):
        donor, alias = self.root / "donor", self.root / "alias"
        donor.mkdir()
        self.addCleanup(donor.rmdir)
        if os.name == "nt":
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/j", str(alias), str(donor)],
                                    capture_output=True)
            if result.returncode:
                self.skipTest("Windows directory junctions unavailable")
            self.addCleanup(alias.rmdir)
        else:
            alias.symlink_to(donor, target_is_directory=True)
            self.addCleanup(alias.unlink)
        lease = snapshot_freshness.FreshnessLease(alias / "state.json")
        lease.enroll_power_saver()
        with self.assertRaises(OSError):
            lease.set_power_saver(True)
        self.renew(lease)
        self.renew(lease, protocol=1)
        self.assertEqual([], list(donor.iterdir()))

    def test_marker_failure_falls_back_and_future_v2_retry_recovers(self):
        lease = snapshot_freshness.FreshnessLease(self.root / "state.json")
        fallback = self.root / CAPABILITY_FILE
        self.addCleanup(fallback.unlink, missing_ok=True)
        marker = self.marker(5)
        original_open = Path.open

        def fail_marker_creation(path, mode="r", *args, **kwargs):
            if path == marker and mode == "xb":
                raise PermissionError("simulated marker publication failure")
            return original_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", fail_marker_creation):
            self.renew(lease)
        self.assertFalse(marker.exists())
        self.assertEqual(str(self.epoch + 5).encode("ascii"), fallback.read_bytes())
        recovered = self.marker(7)
        self.renew(lease, 2)
        self.assertEqual(b"", recovered.read_bytes())
        self.assertEqual(str(self.epoch + 5).encode("ascii"), fallback.read_bytes())

    def test_overfull_marker_namespace_renews_v1_without_touching_foreign_files(self):
        lease = snapshot_freshness.FreshnessLease(self.root / "state.json")
        fallback = self.root / CAPABILITY_FILE
        self.addCleanup(fallback.unlink, missing_ok=True)
        junk = [self.marker(-i, b"unrelated") for i in range(1, 9)]
        good = self.marker(5)
        other = self.marker(6, b"")
        self.renew(lease)
        self.assertEqual(b"", good.read_bytes())
        self.assertEqual(str(self.epoch + 5).encode("ascii"), fallback.read_bytes())
        # Even a recent marker cannot be used while native discovery would reject the count.
        self.renew(lease, 2)
        under_cap = self.marker(9)
        bad = junk[:3]
        for path in bad:
            path.unlink()
        self.renew(lease, 4)
        self.assertEqual(b"", other.read_bytes())
        self.assertEqual(b"", under_cap.read_bytes())
        self.assertEqual(str(self.epoch + 7).encode("ascii"), fallback.read_bytes())
        self.assertTrue(all(path.read_bytes() == b"unrelated" for path in junk[3:]))

    def test_concurrent_cold_readers_reseed_from_receipt_after_missing_base(self):
        self.base()
        self.publish(self.receipt_path, self.receipt, 1)
        path = self.path.with_suffix(".reseed")
        self.addCleanup(path.unlink, missing_ok=True)
        self.path.unlink()
        readers = [server.SnapshotFile(self.path, freshness="member", reseed=True) for _ in range(4)]
        with patch.object(server.time, "time", return_value=self.epoch + 2), ThreadPoolExecutor(4) as pool:
            self.assertEqual([False] * 4, list(pool.map(server.SnapshotFile.read, readers)))
        self.assertEqual(b"first:20", path.read_bytes())
        request_time = path.stat().st_mtime_ns
        for reader in readers:
            reader.receipt.next_reseed = 0
        with patch.object(server.time, "time", return_value=self.epoch + 3):
            for reader in readers:
                self.assertFalse(reader.read())
        self.assertEqual(request_time, path.stat().st_mtime_ns)

        self.base(dict(self.frame, sequence=22), serial=23, offset=4)
        for reader in readers:
            self.assertTrue(reader.read())
            self.assertEqual(22, reader.snapshot["sequence"])
        self.assertEqual(request_time, path.stat().st_mtime_ns)

    def test_warm_reader_detects_receipt_deletion_and_custom_reader_never_requests(self):
        self.base()
        self.publish(self.receipt_path, self.receipt, 1)
        native = server.SnapshotFile(self.path, freshness="member", reseed=True)
        self.assertTrue(native.read())
        self.assertTrue(self.source.read())
        path = self.path.with_suffix(".reseed")
        self.addCleanup(path.unlink, missing_ok=True)
        self.receipt_path.unlink()
        self.assertFalse(self.source.read())
        self.assertFalse(path.exists())
        with patch.object(server.time, "time", return_value=self.epoch + 2):
            self.assertFalse(native.read())
        self.assertEqual(b"first:20", path.read_bytes())
        self.assertEqual(self.epoch + 1, native.stamp)


if __name__ == "__main__":
    unittest.main()
