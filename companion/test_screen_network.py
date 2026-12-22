from contextlib import contextmanager
import subprocess
from threading import Event
import unittest
from unittest.mock import Mock, patch

import screen_network


SCOPE = "1a" * 32
SELECTION = {"bind": "192.168.1.20", "network": "192.168.1.0/24", "index": 18, "adapter": "Wi-Fi"}


class NetworkMonitorTests(unittest.TestCase):
    def setUp(self):
        self.subscribed = False
        self.invoked = Event()
        self.stop = Mock(side_effect=self.invoked.set)
        watcher = patch("screen_network._watch_windows", self.watch)
        verify = patch("screen_network._matches_scope", return_value=True)
        self.addCleanup(watcher.stop)
        self.addCleanup(verify.stop)
        watcher.start()
        self.verify = verify.start()

    @contextmanager
    def watch(self, index, changed, failed):
        self.assertEqual(index, SELECTION["index"])
        self.change, self.failed = changed, failed
        self.subscribed = True
        try:
            yield
        finally:
            self.subscribed = False

    @contextmanager
    def monitor(self):
        with (patch("screen_network.os.name", "nt"),
              screen_network.monitor_network(SELECTION, SCOPE, self.stop)):
            yield

    def test_unscoped_manual_launch_uses_no_watcher(self):
        with screen_network.monitor_network({}, "", self.stop):
            self.assertFalse(self.subscribed)
        self.verify.assert_not_called()

    def test_refuses_to_start_on_stale_approved_scope(self):
        self.verify.return_value = False
        with self.assertRaisesRegex(ValueError, "approved Windows network has changed"):
            with self.monitor():
                self.fail("monitor started on a stale scope")
        self.assertFalse(self.subscribed)
        self.stop.assert_not_called()

    def test_scope_drift_runs_stop_callback_once(self):
        self.verify.side_effect = [True, False]
        with self.monitor():
            self.assertTrue(self.subscribed)
            self.change.set()
            self.assertTrue(self.invoked.wait(2))
            self.change.set()
        self.stop.assert_called_once_with()
        self.assertFalse(self.subscribed)

    def test_notifications_with_unchanged_scope_coalesce_without_stop(self):
        checked = Event()

        def verify(*_args):
            if self.verify.call_count == 2:
                checked.set()
            return True

        self.verify.side_effect = verify
        with self.monitor():
            for _ in range(30):
                self.change.set()
            self.assertTrue(checked.wait(2))
        self.stop.assert_not_called()
        self.assertEqual(self.verify.call_count, 2)

    def test_lost_activity_subscription_stops_without_using_stale_scope(self):
        with self.monitor():
            self.failed.set()
            self.change.set()
            self.assertTrue(self.invoked.wait(2))
        self.verify.assert_called_once_with(SELECTION, SCOPE)
        self.stop.assert_called_once_with()


class NetworkScopeCommandTests(unittest.TestCase):
    def test_only_matching_readonly_stdout_proves_scope(self):
        with (patch("screen_network.subprocess.run") as command,
              patch("screen_network.subprocess.CREATE_NO_WINDOW", 0x08000000, create=True)):
            command.return_value = subprocess.CompletedProcess([], 0, (SCOPE + "\r\n").encode("ascii"))
            self.assertTrue(screen_network._matches_scope(SELECTION, SCOPE))
            args = command.call_args.args[0]
            self.assertEqual(args[args.index("-Mode") + 1], "VerifyScope")
            self.assertEqual(args[args.index("-ExpectedScope") + 1], SCOPE)
            self.assertEqual(command.call_args.kwargs["timeout"], screen_network.VERIFY_TIMEOUT)
            command.return_value = subprocess.CompletedProcess([], 1, SCOPE.encode("ascii"))
            self.assertFalse(screen_network._matches_scope(SELECTION, SCOPE))
            command.side_effect = subprocess.TimeoutExpired([], screen_network.VERIFY_TIMEOUT)
            self.assertFalse(screen_network._matches_scope(SELECTION, SCOPE))


if __name__ == "__main__":
    unittest.main()
