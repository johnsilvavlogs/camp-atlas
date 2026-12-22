"""Exercise Camp Atlas invitations and approvals with synthetic browsers."""

from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
import json
from pathlib import Path
from tempfile import gettempdir
import unittest
from unittest.mock import patch
from uuid import uuid4

from screen_access import (ACTIVE_WINDOW, ATTEMPT_WINDOW, MAX_BAD_ATTEMPTS_PER_PEER,
                           MAX_REQUESTS_PER_PEER, REQUEST_TTL, ScreenAccess)


FIRST = "192.168.1.101"
SECOND = "192.168.1.102"
SAFARI = "Mozilla/5.0 (iPad; CPU OS) AppleWebKit/537.36 Mobile/1 Safari/537.36"
EDGE = "Mozilla/5.0 (Windows NT) AppleWebKit/537.36 Chrome/1 Safari/1 Edg/1"
BAD = (HTTPStatus.FORBIDDEN, None)
FULL = (HTTPStatus.TOO_MANY_REQUESTS, None)
WAITING = (HTTPStatus.ACCEPTED, None)


class ScreenAccessTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.clock = lambda: self.now

    def persistent_path(self):
        folder = Path(gettempdir()) / f"camp-atlas-access-test-{uuid4().hex}"
        folder.mkdir()
        self.addCleanup(folder.rmdir)
        path = folder / "access.json"
        self.addCleanup(path.unlink, missing_ok=True)
        return path

    def connect(self, access, peer=FIRST, agent="", current=None):
        status, token = access.connect(peer, access.invitation, agent, current=current)
        self.assertEqual(status, HTTPStatus.SEE_OTHER)
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        return token

    def request(self, access, peer=FIRST, agent="", current=None):
        status, token = access.request(peer, agent, current=current)
        self.assertEqual(status, HTTPStatus.ACCEPTED)
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        return token

    def test_invitation_is_reusable_and_sessions_remembered_without_writing_on_access(self):
        path = self.persistent_path()
        access = ScreenAccess(path=path, clock=self.clock)
        invite = access.invitation
        self.assertRegex(invite, r"^[A-Za-z0-9_-]{43}$")
        first = self.connect(access, FIRST, SAFARI)
        another = self.connect(access, FIRST, EDGE + "<private-user-agent>")
        third = self.connect(access, SECOND)
        self.assertEqual(len({first, another, third}), 3)
        self.assertEqual(self.connect(access, SECOND, current=third), third)
        self.assertEqual(len(access.devices()), 3)
        self.assertEqual([row["label"] for row in access.devices()], ["iPad · Safari", "Windows · Edge", "Unknown device"])
        data = path.read_text(encoding="utf-8")
        state = json.loads(data)
        self.assertEqual(len(state["sessions"]), 3)
        for digest, row in state["sessions"].items():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertEqual(set(row), {"id", "peer", "label"})
        for private in (invite, first, another, third, "private-user-agent"):
            self.assertNotIn(private, data)
        self.now += 365 * 24 * 60 * 60
        restored = ScreenAccess(path=path, clock=self.clock)
        self.assertEqual(restored.invitation, invite)
        self.assertFalse(any(row["active"] for row in restored.devices()))
        with patch.object(restored, "_save", side_effect=AssertionError("authorization attempted a write")):
            self.assertTrue(restored.authorized(FIRST, first))
            self.assertTrue(restored.authorized(FIRST, another))
            self.assertTrue(restored.authorized(SECOND, third))
            self.assertFalse(restored.authorized(SECOND, first))
            self.assertFalse(restored.authorized(FIRST, third))
            self.assertTrue(all(row["active"] for row in restored.devices()))
            self.now += ACTIVE_WINDOW
            self.assertFalse(any(row["active"] for row in restored.devices()))
            self.assertTrue(restored.authorized(FIRST, first))

    def test_direct_by_default_and_durable_owner_choice_including_legacy_state(self):
        path = self.persistent_path()
        access = ScreenAccess(path=path, clock=self.clock)
        self.assertTrue(access.direct)
        self.assertTrue(ScreenAccess(clock=self.clock).direct)
        cookie = self.connect(access)
        data = json.loads(path.read_bytes())
        data.pop("direct")
        path.write_text(json.dumps(data))
        upgraded = ScreenAccess(path=path, clock=self.clock)
        self.assertTrue(upgraded.direct)
        self.assertEqual(upgraded.invitation, access.invitation)
        self.assertTrue(upgraded.authorized(FIRST, cookie))
        upgraded.set_direct(False)
        restored = ScreenAccess(path=path, clock=self.clock)
        self.assertFalse(restored.direct)
        restored.reset()
        self.assertFalse(ScreenAccess(path=path).direct)
        restored.set_direct(True)
        self.assertTrue(ScreenAccess(path=path).direct)
        path.write_text(json.dumps(dict(data, direct="false")))
        with self.assertRaises(ValueError):
            ScreenAccess(path=path)

    def test_individual_and_global_revocation_are_durable(self):
        path = self.persistent_path()
        access = ScreenAccess(path=path, clock=self.clock)
        first, second = self.connect(access), self.connect(access, SECOND)
        invite = access.invitation
        first_id = access.devices()[0]["id"]
        self.assertTrue(access.disconnect(first_id))
        self.assertFalse(access.disconnect(first_id))
        restored = ScreenAccess(path=path, clock=self.clock)
        self.assertFalse(restored.authorized(FIRST, first))
        self.assertTrue(restored.authorized(SECOND, second))
        self.assertEqual(restored.invitation, invite)
        waiting = self.request(restored)
        restored.reset()
        self.assertEqual(restored.pending(), [])
        self.assertEqual(restored.claim(FIRST, waiting), BAD)
        after_reset = ScreenAccess(path=path, clock=self.clock)
        self.assertEqual(after_reset.devices(), [])
        self.assertEqual(after_reset.invitation, restored.invitation)
        self.assertNotEqual(after_reset.invitation, invite)
        self.assertFalse(after_reset.authorized(SECOND, second))
        self.assertEqual(after_reset.connect(FIRST, invite), BAD)
        self.connect(after_reset)

    def test_pending_request_can_be_approved_and_claimed_only_by_its_browser(self):
        path = self.persistent_path()
        access = ScreenAccess(path=path, clock=self.clock)
        pending = self.request(access, agent=SAFARI)
        self.assertEqual(self.request(access, current=pending), pending)
        other = self.request(access, agent=EDGE)
        self.assertNotEqual(pending, other)
        self.assertEqual(access.claim(FIRST, pending), WAITING)
        self.assertEqual(access.claim(SECOND, pending), BAD)
        approved, denied = access.pending()
        self.assertEqual(set(approved), {"id", "label", "peer"})
        self.assertEqual(approved["label"], "iPad · Safari")
        self.assertTrue(access.decide(approved["id"], True))
        self.assertTrue(access.decide(denied["id"], False))
        self.assertFalse(access.decide(denied["id"], True))
        self.assertEqual(access.pending(), [])
        self.assertEqual(access.claim(FIRST, other), BAD)
        self.assertEqual(access.claim(SECOND, pending), BAD)
        status, token = access.claim(FIRST, pending)
        self.assertEqual(status, HTTPStatus.SEE_OTHER)
        self.assertTrue(access.authorized(FIRST, token))
        self.assertEqual(access.claim(FIRST, pending), BAD)
        self.assertNotIn(pending, path.read_text(encoding="utf-8"))
        self.assertTrue(ScreenAccess(path=path, clock=self.clock).authorized(FIRST, token))

    def test_request_limits_leave_space_for_other_peers_and_expire(self):
        access = ScreenAccess(clock=self.clock)
        requests = [self.request(access) for _ in range(MAX_REQUESTS_PER_PEER)]
        self.assertEqual(access.request(FIRST), FULL)
        self.assertEqual(self.request(access, current=requests[0]), requests[0])
        self.request(access, SECOND)
        self.assertTrue(access.decide(access.pending()[0]["id"], True))
        self.now += REQUEST_TTL
        self.assertEqual(access.pending(), [])
        self.assertEqual(access.claim(FIRST, requests[0]), BAD)
        self.request(access)

    def test_a_visible_approval_request_stays_open_without_an_invitation_timer(self):
        access = ScreenAccess(clock=self.clock)
        invitation = access.invitation
        request = self.request(access)
        for _ in range(6):
            self.now += REQUEST_TTL // 2
            self.assertEqual(access.claim(FIRST, request), WAITING)
        self.assertTrue(access.decide(access.pending()[0]["id"], True))
        self.assertEqual(access.claim(FIRST, request)[0], HTTPStatus.SEE_OTHER)
        self.assertEqual(access.invitation, invitation)

    def test_bad_invitation_throttle_preserves_valid_connections(self):
        access = ScreenAccess(clock=self.clock)
        for _ in range(MAX_BAD_ATTEMPTS_PER_PEER):
            self.assertEqual(access.connect(FIRST, "invalid"), BAD)
        self.assertEqual(access.connect(FIRST, "A" * 43), FULL)
        self.assertEqual(access.connect(SECOND, "not/ascii/é"), BAD)
        self.assertEqual(access.connect("<forged peer>", access.invitation), BAD)
        self.connect(access)
        self.now += ATTEMPT_WINDOW
        self.assertEqual(access.connect(FIRST, "invalid"), BAD)

    def test_concurrent_connects_respect_capacity_without_evicting_other_browsers(self):
        path = self.persistent_path()
        with patch("screen_access.MAX_DEVICES", 3):
            access = ScreenAccess(path=path, clock=self.clock)
            first = self.connect(access)
            invite = access.invitation
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: access.connect(SECOND, invite), range(8)))
            tokens = [token for status, token in results if status == HTTPStatus.SEE_OTHER]
            self.assertEqual(len(set(tokens)), 2)
            self.assertEqual(results.count(FULL), 6)
            self.assertEqual(self.connect(access, current=first), first)
            restored = ScreenAccess(path=path, clock=self.clock)
            self.assertTrue(restored.authorized(FIRST, first))
            self.assertTrue(all(restored.authorized(SECOND, token) for token in tokens))

    def test_single_screen_restricts_peers_and_allows_reassignment_after_disconnect(self):
        path = self.persistent_path()
        access = ScreenAccess(path=path, single_screen=True, clock=self.clock)
        self.request(access, SECOND)
        first = self.connect(access)
        self.assertEqual(access.pending(), [])
        self.assertEqual(access.request(SECOND), BAD)
        restored = ScreenAccess(path=path, single_screen=True, clock=self.clock)
        self.assertTrue(restored.authorized(FIRST, first))
        self.assertEqual(restored.connect(SECOND, restored.invitation), BAD)
        self.assertTrue(restored.disconnect(restored.devices()[0]["id"]))
        self.connect(restored, SECOND)
        self.assertFalse(restored.authorized(FIRST, first))

    def test_failed_write_preserves_authority_and_allows_retry(self):
        path = self.persistent_path()
        access = ScreenAccess(path=path, clock=self.clock)
        invite = access.invitation
        first = self.connect(access)
        original = path.read_bytes()
        waiting = self.request(access, SECOND)
        self.assertTrue(access.decide(access.pending()[0]["id"], True))
        with patch("screen_access.os.replace", side_effect=OSError("fixture denied replacement")):
            with self.assertRaises(OSError):
                access.set_direct(False)
            self.assertTrue(access.direct)
            with self.assertRaises(OSError):
                self.connect(access, SECOND)
            with self.assertRaises(OSError):
                access.disconnect(access.devices()[0]["id"])
            with self.assertRaises(OSError):
                access.reset()
            with self.assertRaises(OSError):
                access.claim(SECOND, waiting)
        self.assertEqual(access.invitation, invite)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertTrue(access.authorized(FIRST, first))
        self.assertEqual(len(access.devices()), 1)
        status, token = access.claim(SECOND, waiting)
        self.assertEqual(status, HTTPStatus.SEE_OTHER)
        self.assertTrue(access.authorized(SECOND, token))

    def test_unreadable_saved_state_fails_closed_without_overwriting(self):
        path = self.persistent_path()
        for original in (b"not json", b"{}", b" " * (32 * 1024 + 1),
                         b'{"version":1,"seed":"' + b"a" * 64 + b'","sessions":{"bad":{}}}'):
            with self.subTest(size=len(original)):
                path.write_bytes(original)
                with self.assertRaisesRegex(ValueError, "unreadable"):
                    ScreenAccess(path=path)
                self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
