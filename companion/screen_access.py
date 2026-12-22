"""Persistent authorization for the Camp Atlas local-network listener."""

import base64
from dataclasses import dataclass
import hmac
from http import HTTPStatus
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile
from threading import Lock
import time


MAX_DEVICES = 64
MAX_REQUESTS = 32
MAX_REQUESTS_PER_PEER = 6
# This only bounds abandoned requests. Active browsers renew their place in the queue.
# An invitation or remembered screen has no server-side expiry.
REQUEST_TTL = 15 * 60
ACTIVE_WINDOW = 60
ATTEMPT_WINDOW = 60
MAX_BAD_ATTEMPTS = 96
MAX_BAD_ATTEMPTS_PER_PEER = 6

_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[0-9a-f]{24}")
_LABEL = re.compile(r"[A-Za-z0-9 ·-]{1,60}")
_STATE_SIZE = 32 * 1024


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _valid_peer(peer):
    if not isinstance(peer, str) or len(peer) > 15:
        return False
    try:
        return str(IPv4Address(peer)) == peer
    except ValueError:
        return False


def _label(user_agent):
    agent = user_agent[:512].lower() if isinstance(user_agent, str) else ""
    device = next((name for marker, name in (
        ("ipad", "iPad"), ("iphone", "iPhone"), ("android", "Android"), ("windows", "Windows"),
        ("macintosh", "Mac"), ("cros", "Chromebook"), ("linux", "Linux"),
    ) if marker in agent), "")
    if device == "Mac" and "mobile/" in agent:
        device = "iPad"
    browser = next((name for markers, name in (
        (("edg/", "edga/", "edgios/"), "Edge"), (("opr/", "opios/"), "Opera"),
        (("chrome/", "crios/"), "Chrome"), (("firefox/", "fxios/"), "Firefox"),
        (("safari/",), "Safari"),
    ) if any(marker in agent for marker in markers)), "")
    return " · ".join(filter(None, (device, browser))) or "Unknown device"


@dataclass
class _Request:
    id: str
    peer: str
    label: str
    expires: float
    approved: bool = False

    def row(self):
        return {"id": self.id, "peer": self.peer, "label": self.label}


class ScreenAccess:
    """One listener owns each state path, stored in the current user's profile."""

    def __init__(self, *, path=None, single_screen=False, clock=time.time):
        self.single_screen = single_screen
        self._path = Path(path) if path is not None else None
        self._clock = clock
        self._lock = Lock()
        self._last_seen = {}
        self._requests = {}
        self._bad_attempts = []
        # Sharing itself is opt-in on the game PC. Once started, the local
        # browser address is sufficient unless the owner chose approval.
        self._direct = True
        try:
            self._seed, self._sessions = self._load()
        except FileNotFoundError:
            self._seed, self._sessions = secrets.token_bytes(32), {}
            self._save(self._seed, self._sessions)
        self._invitation = self._make_invitation(self._seed)

    @property
    def invitation(self):
        with self._lock:
            return self._invitation

    @property
    def direct(self):
        with self._lock:
            return self._direct

    def set_direct(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Invalid screen access mode.")
        with self._lock:
            if self._direct == enabled:
                return
            self._save(self._seed, self._sessions, direct=enabled)
            self._direct = enabled
            if enabled:
                # Existing visitors have already pressed Connect. Let their
                # next status check finish without requiring another click.
                self._prune_requests(self._clock())
                for request in self._requests.values():
                    request.approved = True

    @staticmethod
    def _make_invitation(seed):
        return base64.urlsafe_b64encode(hmac.digest(seed, b"invitation", "sha256")).rstrip(b"=").decode("ascii")

    def _digest(self, kind, token):
        return hmac.digest(self._seed, kind + token.encode("ascii"), "sha256").hex()

    def _load(self):
        if self._path is None:
            return secrets.token_bytes(32), {}
        with self._path.open("rb") as source:
            data = source.read(_STATE_SIZE + 1)
        try:
            if len(data) > _STATE_SIZE:
                raise ValueError
            state = json.loads(data)
            if not isinstance(state, dict) or state.get("version") != 1 or not _matches(_DIGEST, state.get("seed")):
                raise ValueError
            self._direct = state.get("direct", True)
            if type(self._direct) is not bool:
                raise ValueError
            sessions = state.get("sessions")
            if not isinstance(sessions, dict) or len(sessions) > MAX_DEVICES:
                raise ValueError
            ids = set()
            for digest, row in sessions.items():
                if (not _matches(_DIGEST, digest) or not isinstance(row, dict) or
                        row.keys() != {"id", "peer", "label"} or not _matches(_ID, row["id"]) or
                        row["id"] in ids or not _valid_peer(row["peer"]) or not _matches(_LABEL, row["label"])):
                    raise ValueError
                ids.add(row["id"])
        except (ValueError, RecursionError):
            raise ValueError("Saved Camp Atlas screen access is unreadable.") from None
        return bytes.fromhex(state["seed"]), sessions

    def _save(self, seed, sessions, *, direct=None):
        if self._path is None:
            return
        # The Windows app-data directory already has the user's inherited ACL.
        mode = 0o777 if os.name == "nt" else 0o700
        self._path.parent.mkdir(mode=mode, parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=self._path.parent, delete=False) as output:
            temporary = Path(output.name)
            try:
                json.dump({"version": 1, "seed": seed.hex(), "sessions": sessions,
                           "direct": self._direct if direct is None else direct}, output, separators=(",", ":"))
                output.flush()
                os.fsync(output.fileno())
                output.close()
                os.replace(temporary, self._path)
            finally:
                output.close()
                temporary.unlink(missing_ok=True)

    def _allows(self, peer):
        return not self.single_screen or not self._sessions or next(iter(self._sessions.values()))["peer"] == peer

    def allows(self, peer):
        with self._lock:
            return self._allows(peer)

    def _session(self, peer, token):
        if not _matches(_TOKEN, token) or not self._allows(peer):
            return None
        digest = self._digest(b"session:", token)
        row = self._sessions.get(digest)
        if row is not None and row["peer"] == peer:
            return digest
        return None

    def _grant(self, peer, label, now):
        if not self._allows(peer):
            return HTTPStatus.FORBIDDEN, None
        if len(self._sessions) >= MAX_DEVICES:
            return HTTPStatus.TOO_MANY_REQUESTS, None
        token = secrets.token_urlsafe(32)
        digest = self._digest(b"session:", token)
        sessions = self._sessions.copy()
        sessions[digest] = {"id": secrets.token_hex(12), "peer": peer, "label": label}
        self._save(self._seed, sessions)
        self._sessions = sessions
        self._last_seen[digest] = now
        return HTTPStatus.SEE_OTHER, token

    def connect(self, peer, invitation, user_agent="", *, current=None):
        if not _valid_peer(peer):
            return HTTPStatus.FORBIDDEN, None
        with self._lock:
            now = self._clock()
            if not _matches(_TOKEN, invitation) or not hmac.compare_digest(self._invitation, invitation):
                recent = [(ip, stamp) for ip, stamp in self._bad_attempts if now - stamp < ATTEMPT_WINDOW]
                self._bad_attempts = recent
                if (len(recent) >= MAX_BAD_ATTEMPTS or
                        sum(ip == peer for ip, _ in recent) >= MAX_BAD_ATTEMPTS_PER_PEER):
                    return HTTPStatus.TOO_MANY_REQUESTS, None
                recent.append((peer, now))
                return HTTPStatus.FORBIDDEN, None
            digest = self._session(peer, current)
            if digest is not None:
                self._last_seen[digest] = now
                return HTTPStatus.SEE_OTHER, current
            return self._grant(peer, _label(user_agent), now)

    def authorized(self, peer, token):
        with self._lock:
            digest = self._session(peer, token)
            if digest is None:
                return False
            self._last_seen[digest] = self._clock()
            return True

    def devices(self):
        with self._lock:
            now = self._clock()
            return [dict(row, active=digest in self._last_seen and now - self._last_seen[digest] < ACTIVE_WINDOW)
                    for digest, row in self._sessions.items()]

    def disconnect(self, id):
        with self._lock:
            digest = next((digest for digest, row in self._sessions.items() if row["id"] == id), None)
            return self._remove_session(digest)

    def forget(self, peer, token):
        with self._lock:
            return self._remove_session(self._session(peer, token))

    def _remove_session(self, digest):
        if digest is None:
            return False
        sessions = self._sessions.copy()
        del sessions[digest]
        self._save(self._seed, sessions)
        self._sessions = sessions
        self._last_seen.pop(digest, None)
        return True

    def reset(self):
        with self._lock:
            seed = secrets.token_bytes(32)
            self._save(seed, {})
            self._seed = seed
            self._invitation = self._make_invitation(seed)
            self._sessions.clear()
            self._last_seen.clear()
            self._requests.clear()
            self._bad_attempts.clear()

    def _prune_requests(self, now):
        self._requests = {digest: row for digest, row in self._requests.items() if row.expires > now}

    def request(self, peer, user_agent="", *, current=None):
        if not _valid_peer(peer):
            return HTTPStatus.FORBIDDEN, None
        with self._lock:
            if not self._allows(peer):
                return HTTPStatus.FORBIDDEN, None
            now = self._clock()
            self._prune_requests(now)
            if _matches(_TOKEN, current):
                previous = self._requests.get(self._digest(b"request:", current))
                if previous is not None and previous.peer == peer:
                    return HTTPStatus.ACCEPTED, current
            if (len(self._requests) >= MAX_REQUESTS or
                    sum(row.peer == peer for row in self._requests.values()) >= MAX_REQUESTS_PER_PEER):
                return HTTPStatus.TOO_MANY_REQUESTS, None
            token = secrets.token_urlsafe(32)
            self._requests[self._digest(b"request:", token)] = _Request(
                secrets.token_hex(12), peer, _label(user_agent), now + REQUEST_TTL,
            )
            return HTTPStatus.ACCEPTED, token

    def pending(self):
        with self._lock:
            self._prune_requests(self._clock())
            return [row.row() for row in self._requests.values() if not row.approved and self._allows(row.peer)]

    def cancel(self, peer, request_cookie):
        if not _matches(_TOKEN, request_cookie):
            return False
        with self._lock:
            digest = self._digest(b"request:", request_cookie)
            row = self._requests.get(digest)
            if row is None or row.peer != peer:
                return False
            del self._requests[digest]
            return True

    def waiting(self, peer, request_cookie):
        if not _matches(_TOKEN, request_cookie):
            return False
        with self._lock:
            row = self._requests.get(self._digest(b"request:", request_cookie))
            return row is not None and row.peer == peer and row.expires > self._clock()

    def decide(self, id, allow):
        with self._lock:
            self._prune_requests(self._clock())
            for digest, row in self._requests.items():
                if row.id == id and not row.approved and self._allows(row.peer):
                    if allow:
                        row.approved = True
                    else:
                        del self._requests[digest]
                    return True
            return False

    def claim(self, peer, request_cookie):
        if not _matches(_TOKEN, request_cookie):
            return HTTPStatus.FORBIDDEN, None
        with self._lock:
            now = self._clock()
            self._prune_requests(now)
            digest = self._digest(b"request:", request_cookie)
            row = self._requests.get(digest)
            if row is None or row.peer != peer or not self._allows(peer):
                return HTTPStatus.FORBIDDEN, None
            if not row.approved:
                row.expires = now + REQUEST_TTL
                return HTTPStatus.ACCEPTED, None
            status, token = self._grant(peer, row.label, now)
            if token is not None:
                del self._requests[digest]
            return status, token
