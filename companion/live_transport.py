"""Bounded, in-memory JSON revision history for authenticated Atlas projections."""

from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
import json
import math
import secrets
from threading import Lock
from typing import Any

if __package__:
    from . import asset_http
else:
    import asset_http


_MISSING = object()
_RESERVED = frozenset(("__proto__", "prototype", "constructor"))
_MAX_DEPTH = 48
_PATCH_ENCODER = json.JSONEncoder(ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def _same_scalar(before, after):
    kind = type(after)
    if type(before) is not kind or before != after:
        return False
    return (kind is not float or after != 0.0
            or math.copysign(1.0, before) == math.copysign(1.0, after))


@dataclass(frozen=True, slots=True)
class LiveReply:
    revision: str | None
    delta: bool
    payload: Any


@dataclass(frozen=True, slots=True)
class WireReply:
    revision: str | None
    delta: bool
    data: bytes | None  # None means the client already holds this revision.
    coding: str | None = None


class _WireCache:
    """Reuse bytes across requests, with one encoder at a time for each key."""

    def __init__(self, max_entries=48, max_bytes=1024 * 1024):
        self._entries = OrderedDict()
        self._pending = {}
        self._bytes = 0
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._lock = Lock()

    def load(self, key, build):
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
                return self._entries[key]
            pending = self._pending.get(key)
            if pending is None:
                future = self._pending[key] = Future()
        if pending is not None:
            return pending.result()
        try:
            data = build()
        except BaseException as error:
            with self._lock:
                future.set_exception(error)
                del self._pending[key]
            raise
        size = len(data) if data is not None else 0
        with self._lock:
            if size <= self._max_bytes:
                while self._entries and (len(self._entries) >= self._max_entries
                                         or self._bytes + size > self._max_bytes):
                    _, expired = self._entries.popitem(last=False)
                    if expired is not None:
                        self._bytes -= len(expired)
                self._entries[key] = data
                self._bytes += size
            future.set_result(data)
            del self._pending[key]
        return data


@dataclass(frozen=True, slots=True)
class _Revision:
    token: str
    value: Any
    minimum_bytes: int
    memory: int
    sizes: dict | None


class _Limit(Exception):
    pass


class _Capture:
    def __init__(self, nodes, memory):
        self.nodes_left = nodes
        self.memory_left = memory
        self.minimum_bytes = 0

    def charge(self, minimum, memory):
        self.minimum_bytes += minimum
        self.memory_left -= memory
        if self.memory_left < 0:
            raise _Limit

    def visit(self, old, new, depth=0):
        self.nodes_left -= 1
        if self.nodes_left < 0 or depth > _MAX_DEPTH:
            raise _Limit
        kind = type(new)
        same_kind = type(old) is kind
        if kind is dict:
            # An unchanged container stays shared between retained revisions.
            self.charge(2 + max(0, len(new) - 1), 96 + 80 * len(new))
            prior = old if same_kind else {}
            result = None if same_kind and len(old) == len(new) else {}
            for key, child in new.items():
                if type(key) is not str:
                    raise _Limit
                self.charge(3 + len(key), 64 + 4 * len(key))
                previous = prior.get(key, _MISSING)
                captured = self.visit(previous, child, depth + 1)
                if result is None and captured is not previous:
                    result = prior.copy()
                    for removed in prior.keys() - new.keys():
                        del result[removed]
                if result is not None:
                    result[key] = captured
            return prior if result is None else result
        if kind is list:
            self.charge(2 + max(0, len(new) - 1), 64 + 8 * len(new))
            prior = old if same_kind else []
            result = None if same_kind and len(old) == len(new) else []
            for index, child in enumerate(new):
                previous = prior[index] if index < len(prior) else _MISSING
                captured = self.visit(previous, child, depth + 1)
                if result is None and captured is not previous:
                    result = prior[:index]
                if result is not None:
                    result.append(captured)
            return prior if result is None else result
        if kind is str:
            self.charge(2 + len(new), 64 + 4 * len(new))
        elif kind is bool or new is None:
            self.charge(4, 32)
        elif kind is int:
            # Stay inside the interoperable integer range for the JS decoder.
            if abs(new) > 9007199254740991:
                raise _Limit
            self.charge(1, 32)
        elif kind is float and math.isfinite(new):
            self.charge(1, 32)
        else:
            raise _Limit
        return old if _same_scalar(old, new) else new


class _TrustedCapture(_Capture):
    """Measure read-only projection trees without cloning the caller's containers."""

    _MAX_BRANCHES = 128

    def __init__(self, nodes, memory, previous_sizes):
        super().__init__(nodes, memory)
        self.previous_sizes = previous_sizes
        self.sizes = {}

    def keep_size(self, identifier, size):
        if len(self.sizes) >= self._MAX_BRANCHES:
            self.sizes.pop(next(iter(self.sizes)))
        self.sizes[identifier] = size

    def visit(self, old, new, depth=0, *, share_dicts=True):
        kind = type(new)
        if kind is not dict and kind is not list:
            return super().visit(old, new, depth)
        if depth > _MAX_DEPTH:
            raise _Limit
        # The previous retained object itself must match. An ID alone
        # cannot identify a subtree from a newly decoded projection.
        identifier = id(new)
        if old is new and (measured := self.previous_sizes.get(identifier)) is not None:
            nodes, minimum, memory = measured
            self.nodes_left -= nodes
            if self.nodes_left < 0:
                raise _Limit
            self.charge(minimum, memory)
            self.keep_size(identifier, measured)
            return old

        nodes, minimum, memory = self.nodes_left, self.minimum_bytes, self.memory_left
        self.nodes_left -= 1
        if self.nodes_left < 0:
            raise _Limit
        same_kind = type(old) is kind
        identical = same_kind and len(old) == len(new)
        shared = None
        if kind is dict:
            self.charge(2 + max(0, len(new) - 1), 96 + 80 * len(new))
            for key, child in new.items():
                if type(key) is not str:
                    raise _Limit
                self.charge(3 + len(key), 64 + 4 * len(key))
                prior = old.get(key, _MISSING) if same_kind else _MISSING
                captured = self.visit(prior, child, depth + 1, share_dicts=share_dicts)
                identical = identical and captured is prior
                if share_dicts and captured is not child and type(child) in (dict, list):
                    if shared is None:
                        shared = {}
                    shared[key] = captured
        else:
            self.charge(2 + max(0, len(new) - 1), 64 + 8 * len(new))
            old_length = len(old) if same_kind else 0
            # A changed list already comes from a read-only projection. Retain
            # that object so subsequent polls can use its measured size.
            for index, child in enumerate(new):
                prior = old[index] if index < old_length else _MISSING
                captured = self.visit(prior, child, depth + 1, share_dicts=False)
                identical = identical and captured is prior
        if identical:
            result = old
        elif shared is None:
            result = new
        else:
            result = {**new, **shared}
        seen = nodes - self.nodes_left
        if depth <= 4 and seen >= 32:
            self.keep_size(id(result), (seen, self.minimum_bytes - minimum, memory - self.memory_left))
        return result


class _Diff:
    def __init__(self, maximum_bytes):
        self.maximum_bytes = maximum_bytes
        self.operations = []
        self.encoded_bytes = 0

    def emit(self, operation):
        if len(self.operations) >= 128:
            raise _Limit
        # Compute the worst wire size before the route's optional compression.
        # Reject a large replacement early rather than serialize it twice.
        value = operation[-1]
        if operation[0] != "set" or type(value) in (int, float, bool, type(None)) or (isinstance(value, str) and len(value) < 256):
            # Movement and timestamps use the C encoder's short, single-value path.
            self.encoded_bytes += len(_PATCH_ENCODER.encode(operation))
            if self.encoded_bytes > self.maximum_bytes:
                raise _Limit
        else:
            for chunk in _PATCH_ENCODER.iterencode(operation):
                self.encoded_bytes += len(chunk)
                if self.encoded_bytes > self.maximum_bytes:
                    raise _Limit
        self.encoded_bytes += 1
        self.operations.append(operation)

    def visit(self, before, after, path=()):
        if before is after:
            return
        if type(before) is dict and type(after) is dict:
            for key in before.keys() - after.keys():
                if key in _RESERVED:
                    raise _Limit
                self.emit(("remove", (*path, key)))
            for key, value in after.items():
                prior = before.get(key, _MISSING)
                if prior is value or (type(value) not in (dict, list) and _same_scalar(prior, value)):
                    continue
                if key in _RESERVED:
                    raise _Limit
                self.visit(prior, value, (*path, key))
            return
        if type(before) is list and type(after) is list:
            for index, value in enumerate(after):
                prior = before[index] if index < len(before) else _MISSING
                self.visit(prior, value, (*path, index))
            if len(after) < len(before):
                self.emit(("truncate", path, len(after)))
            return
        if type(after) in (dict, list) or not _same_scalar(before, after):
            self.emit(("set", path, after))


class LiveHistory:
    """Keep a few exact revisions per logical viewer projection.

    The caller supplies the authorized hashable scope, including presentation
    route, actor/campaign and game session. A token never permits a scope lookup.
    """

    def __init__(self, *, max_scopes=48, per_scope=5, max_memory=24 * 1024 * 1024, max_nodes=80000,
                 max_patch_bytes=48 * 1024):
        if min(max_scopes, per_scope, max_memory, max_nodes, max_patch_bytes) <= 0:
            raise ValueError("Live history limits must be positive")
        self._scopes = OrderedDict()
        self._max_scopes, self._per_scope = max_scopes, per_scope
        self._max_memory, self._max_nodes, self._max_patch_bytes = max_memory, max_nodes, max_patch_bytes
        self._memory = 0
        self._namespace = secrets.token_urlsafe(15)
        self._sequence = 0
        self._lock = Lock()
        self._wire = _WireCache()

    def reply(self, scope, base, value, *, immutable=False):
        """Capture a response. Opt in only if the entire projection stays read-only."""
        known, current = self._revisions(scope, base, value, immutable)
        if current is None:
            return LiveReply(None, False, value)
        if known and (patch := self._patch(known, current)) is not None:
            return LiveReply(current.token, True, patch)
        return LiveReply(current.token, False, value)

    def wire_reply(self, scope, base, value, *, encode, accept_encoding, allow_empty=False):
        """Serve the authorized read-only projection independently of client and coding."""
        weights = asset_http.encoding_weights(accept_encoding)
        if not any(weights):
            return None
        known, current = self._revisions(scope, base, value, True)
        if current is None:
            data, coding = asset_http.negotiate_text(encode(value), weights)
            return WireReply(None, False, data, coding)
        if allow_empty and known is current:
            return WireReply(current.token, False, None)

        def encode_patch():
            patch = self._patch(known, current)
            return encode(patch) if patch is not None else None

        # Only server-issued revisions from the authorized scope can address these bytes.
        base_token = known.token if known else None
        raw = self._wire.load((base_token, current.token, None), encode_patch) if known else None
        delta = raw is not None
        if not delta:
            base_token = None
            raw = self._wire.load((None, current.token, None), lambda: encode(current.value))
        data, coding = asset_http.negotiate_text(raw, weights, compress=lambda data: self._wire.load(
            (base_token, current.token, "gzip"), lambda: asset_http.gzip_bytes(data)))
        return WireReply(current.token, delta, data, coding)

    def _revisions(self, scope, base, value, immutable):
        if scope is None:
            return None, None
        try:
            hash(scope)
        except TypeError:
            return None, None
        with self._lock:
            return self._capture_revisions(scope, base, value, immutable)

    def _capture_revisions(self, scope, base, value, immutable):
        history = self._scopes.get(scope)
        previous = next(reversed(history.values())) if history else None
        if previous and (previous.sizes is not None) != immutable:
            self._discard(scope)
            history, previous = None, None
        known = history.get(base) if history and isinstance(base, str) and len(base) <= 96 else None
        if immutable and previous and previous.value is value:
            current = previous
        else:
            current = self._capture(scope, value, previous, immutable)
        if current is not None:
            self._scopes.move_to_end(scope)
        return known, current

    def _patch(self, known, current):
        header = {"base": known.token, "revision": current.token, "ops": []}
        header_bytes = len(_PATCH_ENCODER.encode(header))
        available = min(current.minimum_bytes - header_bytes - 1, self._max_patch_bytes - header_bytes)
        if available < 0:
            return None
        diff = _Diff(available)
        try:
            diff.visit(known.value, current.value)
        except _Limit:
            return None
        header["ops"] = diff.operations
        return header

    def _capture(self, scope, value, previous, immutable):
        if immutable:
            capture = _TrustedCapture(self._max_nodes, self._max_memory, previous.sizes if previous else {})
        else:
            capture = _Capture(self._max_nodes, self._max_memory)
        try:
            captured = capture.visit(previous.value if previous else _MISSING, value)
        except _Limit:
            # This value becomes the authority for the scope. Invalidate an
            # old baseline across unsnapshotable data instead of advancing it.
            self._discard(scope)
            return None

        if previous and previous.value is captured:
            return previous
        sizes = capture.sizes if immutable else None
        memory = self._max_memory - capture.memory_left
        if sizes:
            memory += 224 + 160 * len(sizes)
        if memory > self._max_memory:
            self._discard(scope)
            return None
        self._sequence += 1
        current = _Revision(f"{self._namespace}.{self._sequence:x}", captured, capture.minimum_bytes, memory, sizes)
        self._insert(scope, current)
        return current

    def _insert(self, scope, revision):
        history = self._scopes.setdefault(scope, OrderedDict())
        history[revision.token] = revision
        self._memory += revision.memory
        while len(history) > self._per_scope:
            self._memory -= history.popitem(last=False)[1].memory
        self._scopes.move_to_end(scope)
        while len(self._scopes) > self._max_scopes or self._memory > self._max_memory:
            oldest_scope = next(iter(self._scopes))
            oldest = self._scopes[oldest_scope]
            self._memory -= oldest.popitem(last=False)[1].memory
            if not oldest:
                self._scopes.pop(oldest_scope)

    def _discard(self, scope):
        self._memory -= sum(row.memory for row in self._scopes.pop(scope, {}).values())
