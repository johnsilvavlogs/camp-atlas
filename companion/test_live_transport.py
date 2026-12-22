import copy
from concurrent.futures import ThreadPoolExecutor
import gzip
from http.client import HTTPConnection, IncompleteRead
from http.server import ThreadingHTTPServer
import json
import math
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

try:
    from . import asset_http
    from .live_transport import LiveHistory, _TrustedCapture, _WireCache
    from .server import CompanionHandler
except ImportError:
    import asset_http
    from live_transport import LiveHistory, _TrustedCapture, _WireCache
    from server import CompanionHandler


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def decode(previous, reply):
    if not reply.delta:
        return reply.payload
    result = copy.deepcopy(previous)
    for kind, path, *values in json.loads(encode(reply.payload))["ops"]:
        parent = result
        for key in (path if kind == "truncate" else path[:-1]):
            parent = parent[key]
        if kind == "truncate":
            del parent[values[0]:]
        elif kind == "remove":
            del parent[path[-1]]
        elif not path:
            result = values[0]
        elif isinstance(parent, list) and path[-1] == len(parent):
            parent.append(values[0])
        else:
            parent[path[-1]] = values[0]
    return result


def fixture():
    return {
        "sequence": 1,
        "position": {"x": 10.5, "z": -41.125},
        "party": [{"id": str(i), "equipment": [
            {"id": f"item{i}-{j}", "name": f"Potion {j} with regular damage", "count": j + 1}
            for j in range(30)
        ]} for i in range(8)],
        "flag": False, "wasNull": None, "whole": 5, "signed": 0.0,
    }


class LiveWireTests(unittest.TestCase):
    def test_reuses_full_patch_and_gzip_bytes_from_the_scoped_revisions(self):
        live = LiveHistory(per_scope=2)
        original = fixture()
        renderer = Mock(side_effect=encode)
        scope = ("one", "character", "Arlen", "run")

        def reply(base, value, encoding="gzip", *, route=scope, empty=False):
            return live.wire_reply(route, base, value, encode=renderer, accept_encoding=encoding, allow_empty=empty)

        with (
            patch.object(asset_http, "gzip_bytes", wraps=asset_http.gzip_bytes) as compressor,
            patch.object(live, "_patch", wraps=live._patch) as patcher,
            ThreadPoolExecutor(4) as pool,
        ):
            full = list(pool.map(lambda _: reply(None, original), range(4)))
            first = full[0]
            self.assertTrue(all(row.data is first.data for row in full))
            self.assertEqual(first.coding, "gzip")
            self.assertEqual(json.loads(gzip.decompress(first.data)), original)
            self.assertEqual(reply("invented", original, "br").data, encode(original))
            self.assertEqual((renderer.call_count, compressor.call_count), (1, 1))

            change = {**original, "sequence": 2, "new": "Repetição " * 100}
            updated = list(pool.map(lambda _: reply(first.revision, change), range(4)))
            current = updated[0]
            self.assertTrue(all(row.data is current.data for row in updated))
            self.assertTrue(current.delta)
            self.assertEqual(current.coding, "gzip")
            patch_body = json.loads(gzip.decompress(current.data))
            self.assertEqual(patch_body["ops"], [["set", ["sequence"], 2], ["set", ["new"], change["new"]]])
            self.assertEqual((renderer.call_count, compressor.call_count, patcher.call_count), (2, 2, 1))
            self.assertIsNone(reply(current.revision, change, empty=True).data)
            self.assertIsNone(reply(current.revision, change, "br, identity;q=0", empty=True))
            self.assertEqual((renderer.call_count, compressor.call_count, patcher.call_count), (2, 2, 1))

            legacy = reply(current.revision, change, "gzip, identity;q=0")
            self.assertTrue(legacy.delta)
            self.assertEqual(json.loads(gzip.decompress(legacy.data))["ops"], [])
            self.assertIs(reply(current.revision, change, "gzip, identity;q=0").data, legacy.data)
            wrong = reply(current.revision, change, route=("two", "character", "Arlen", "run"), empty=True)
            self.assertFalse(wrong.delta)
            self.assertNotEqual(wrong.revision, current.revision)
            self.assertEqual(json.loads(gzip.decompress(wrong.data)), change)

            newer = {**change, "sequence": 3}
            reply(current.revision, newer)
            expired = reply(first.revision, newer, "identity", empty=True)
            self.assertFalse(expired.delta)
            self.assertEqual(json.loads(expired.data), newer)

    def test_wire_cache_bounds_and_does_not_block_another_revision(self):
        cache = _WireCache(max_entries=2, max_bytes=8)
        release = Event()
        started = Event()

        def build():
            started.set()
            if not release.wait(3):
                raise TimeoutError("The other key did not finish independently")
            return b"abc"

        first_build = Mock(side_effect=build)
        duplicate_build = Mock(return_value=b"different")
        with ThreadPoolExecutor(3) as pool:
            first = pool.submit(cache.load, "a", first_build)
            try:
                self.assertTrue(started.wait(2))
                duplicate = pool.submit(cache.load, "a", duplicate_build)
                parallel = pool.submit(cache.load, "b", lambda: b"def")
                self.assertEqual(parallel.result(timeout=2), b"def")
            finally:
                release.set()
            self.assertIs(first.result(timeout=2), duplicate.result(timeout=2))
        first_build.assert_called_once()
        duplicate_build.assert_not_called()
        self.assertEqual(cache.load("unbounded", lambda: b"123456789"), b"123456789")
        self.assertNotIn("unbounded", cache._entries)
        self.assertEqual(cache.load("c", lambda: b"567890"), b"567890")
        self.assertEqual(list(cache._entries), ["c"])
        failures = Mock(side_effect=[ValueError("Encoding failed"), None])
        with self.assertRaises(ValueError):
            cache.load("failed", failures)
        self.assertIsNone(cache.load("failed", failures))
        self.assertIsNone(cache.load("failed", failures))
        self.assertEqual(failures.call_count, 2)


class InterruptibleHandler(CompanionHandler):
    def send_json(self, value, body):
        if self.headers.get("X-Test-Interrupt-Body") != "1":
            return super().send_json(value, body)
        output = self.wfile

        def write(data):
            if data.startswith(b"HTTP/"):
                return output.write(data)
            output.write(data[:8])
            self.close_connection = True
            raise ConnectionResetError("Simulated screen disconnect")

        self.wfile = SimpleNamespace(write=write)
        try:
            return super().send_json(value, body)
        finally:
            self.wfile = output


class LiveWireHttpTests(unittest.TestCase):
    def setUp(self):
        self.frame = {**fixture(), "sessionId": "run"}
        feed = SimpleNamespace(map_state=lambda: {"source": "live", "snapshot": self.frame})
        listener = ThreadingHTTPServer(("127.0.0.1", 0), InterruptibleHandler)
        listener.feeds = {"one": feed, "two": feed}
        listener.campaign_names = {"one": "One", "two": "Two"}
        listener.default_campaign = "one"
        self.addCleanup(listener.server_close)
        worker = Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(listener.shutdown)
        self.connection = HTTPConnection(*listener.server_address, timeout=3)
        self.addCleanup(self.connection.close)

    def request(self, path="/api/status", *, headers=(), method="GET"):
        self.connection.putrequest(method, path, skip_accept_encoding=True)
        for name, value in headers:
            self.connection.putheader(name, value)
        self.connection.endheaders()
        response = self.connection.getresponse()
        return response.status, response.headers, response.read()

    def test_empty_reply_requires_usable_exact_base_and_stays_safe_on_keepalive(self):
        opt_in = [("X-Atlas-Delta", "1"), ("X-Atlas-Empty", "1")]
        status, full, body = self.request(headers=opt_in)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["snapshot"]["sequence"], 1)
        base = ("X-Atlas-Base", full["X-Atlas-Revision"])
        status, empty, body = self.request(headers=[*opt_in, base])
        self.assertEqual((status, body, empty["X-Atlas-Revision"]), (204, b"", base[1]))
        self.assertEqual(empty["Cache-Control"], "no-store")
        self.assertIn("X-Atlas-Empty", empty["Vary"])
        for header in ("Content-Length", "Content-Type", "Content-Encoding", "X-Atlas-Delta"):
            self.assertIsNone(empty[header])

        status, legacy, body = self.request(headers=[opt_in[0], base])
        self.assertEqual((status, legacy["X-Atlas-Delta"], json.loads(body)["ops"]), (200, "1", []))
        for headers in ([("X-Atlas-Empty", "1"), base], [*opt_in, base, base], [*opt_in, base, opt_in[1]],
                        [*opt_in, ("X-Atlas-Base", "missing")]):
            with self.subTest(headers=headers):
                self.assertEqual(self.request(headers=headers)[0], 200)
        self.assertEqual(self.request(headers=[*opt_in, base], method="HEAD")[0], 200)
        rejected = self.request(headers=[*opt_in, base, ("Accept-Encoding", "br, identity;q=0")])
        self.assertEqual(rejected[0], 406)

        status, isolated, body = self.request("/api/status?campaign=two", headers=[*opt_in, base])
        self.assertEqual((status, json.loads(body)["campaign"]), (200, "two"))
        self.assertNotEqual(isolated["X-Atlas-Revision"], base[1])
        self.assertIsNone(isolated["X-Atlas-Delta"])
        self.frame = {**self.frame, "sessionId": "next"}
        status, next_run, body = self.request(headers=[*opt_in, base])
        self.assertEqual((status, json.loads(body)["snapshot"]["sessionId"]), (200, "next"))
        self.assertNotEqual(next_run["X-Atlas-Revision"], base[1])

    def test_interrupted_body_never_changes_the_cached_representation(self):
        headers = [("X-Atlas-Delta", "1"), ("Accept-Encoding", "gzip")]
        with patch.object(asset_http, "gzip_bytes", wraps=asset_http.gzip_bytes) as compressor:
            with self.assertRaises(IncompleteRead):
                self.request(headers=[*headers, ("X-Test-Interrupt-Body", "1")])
            self.connection.close()
            code, reply, body = self.request(headers=headers)
            self.assertEqual((code, reply["Content-Encoding"]), (200, "gzip"))
            self.assertEqual(json.loads(gzip.decompress(body))["snapshot"], self.frame)
            compressor.assert_called_once()


class LiveTransportTests(unittest.TestCase):
    def test_exact_changes_and_old_revision(self):
        live = LiveHistory()
        scope = ("calibrated", "tablet-17", "state", "live-session")
        original = fixture()
        first = live.reply(scope, None, original)
        self.assertFalse(first.delta)
        self.assertIs(first.payload, original)
        edited = copy.deepcopy(original)
        edited["sequence"] += 1
        edited["position"]["x"] = -9.25
        edited["party"][0]["equipment"].reverse()
        del edited["party"][1]["equipment"][-3:]
        edited["party"][2]["equipment"].append({"id": "new-item", "count": 1})
        edited["party"][3]["equipment"][5]["count"] = 2
        edited["flag"] = 0
        edited["whole"] = 5.0
        edited["signed"] = -0.0
        del edited["wasNull"]
        edited["newNull"] = None
        second = live.reply(scope, first.revision, edited)
        self.assertTrue(second.delta)
        decoded = decode(original, second)
        self.assertEqual(decoded, edited)
        self.assertNotIn("wasNull", decoded)
        self.assertIn("newNull", decoded)
        self.assertIs(type(decoded["flag"]), int)
        self.assertIs(type(decoded["whole"]), float)
        self.assertEqual(math.copysign(1.0, decoded["signed"]), -1.0)
        self.assertLess(len(encode(second.payload)), len(encode(edited)))
        edited["sequence"] += 1
        third = live.reply(scope, first.revision, edited)
        self.assertTrue(third.delta)
        self.assertEqual(decode(original, third), edited)

    def test_immutable_history_and_shared_stationary_subtree(self):
        live = LiveHistory()
        current = fixture()
        original = copy.deepcopy(current)
        first = live.reply("scope", None, current)
        current["sequence"] += 1
        current["party"][0]["equipment"][0]["count"] = 102
        second = live.reply("scope", first.revision, current)
        entries = list(live._scopes["scope"].values())
        self.assertIs(entries[0].value["party"][1], entries[1].value["party"][1])
        self.assertIsNot(entries[0].value["party"][0], entries[1].value["party"][0])
        self.assertEqual(decode(original, second), current)
        same = live.reply("scope", second.revision, copy.deepcopy(current))
        self.assertTrue(same.delta)
        self.assertEqual(same.revision, second.revision)
        self.assertEqual(same.payload["ops"], [])

    def test_scope_reset_restart_and_invalid_history(self):
        live = LiveHistory(max_scopes=2, per_scope=1)
        current = fixture()
        first = live.reply(("tablet", "session1"), None, current)
        for scope in (("desktop", "session1"), ("tablet", "session2")):
            wrong = live.reply(scope, first.revision, current)
            self.assertFalse(wrong.delta)
            self.assertNotEqual(wrong.revision, first.revision)
        self.assertNotIn(("tablet", "session1"), live._scopes)
        stale = live.reply(("tablet", "session1"), first.revision, current)
        self.assertFalse(stale.delta)
        restarted = LiveHistory().reply(("tablet", "session1"), stale.revision, current)
        self.assertFalse(restarted.delta)
        self.assertNotEqual(stale.revision, restarted.revision)
        self.assertIsNone(live.reply(None, None, current).revision)
        self.assertIsNone(live.reply(("scope",), None, {"unsafe": 2**58}).revision)

    def test_limits_and_dangerous_paths_fall_back_full(self):
        live = LiveHistory(max_memory=800_000, max_patch_bytes=256)
        current = fixture()
        first = live.reply("scope", None, current)
        current["__proto__"] = {"unsafe": True}
        reserved = live.reply("scope", first.revision, current)
        self.assertFalse(reserved.delta)
        current["party"] = ["重" * 2000]
        self.assertFalse(live.reply("scope", reserved.revision, current).delta)
        for index in range(80):
            live.reply(index, None, fixture())
        self.assertLessEqual(live._memory, 800_000)
        self.assertEqual(sum(revision.memory for scope in live._scopes.values()
                             for revision in scope.values()), live._memory)
        small = LiveHistory(max_nodes=2)
        self.assertIsNone(small.reply("scope", None, fixture()).revision)
        self.assertFalse(live.reply("scope", "unknown", current).delta)
        short = live.reply("small", None, {"x": 1})
        self.assertFalse(live.reply("small", short.revision, {"x": 2}).delta)

    def test_trusted_shared_branches_skip_work_without_changing_exact_results(self):
        live = LiveHistory()
        scope = ("tablet", "character", "Arlen", "session")
        original = fixture()
        first = live.reply(scope, None, original, immutable=True)
        shared = {**original, "sequence": 2}
        calls = 0
        visit = _TrustedCapture.visit

        def counted(capture, *args, **kwargs):
            nonlocal calls
            calls += 1
            return visit(capture, *args, **kwargs)

        with patch.object(_TrustedCapture, "visit", counted):
            reply = live.reply(scope, first.revision, shared, immutable=True)
            self.assertTrue(reply.delta)
            self.assertEqual(decode(original, reply), shared)
            self.assertLess(calls, 12)
            calls = 0
            again = live.reply(scope, reply.revision, shared, immutable=True)
            self.assertTrue(again.delta)
            self.assertEqual(again.payload["ops"], [])
            self.assertEqual(calls, 0)
        revisions = list(live._scopes[scope].values())
        self.assertIs(revisions[0].value, original)
        self.assertIs(revisions[-1].value["party"], original["party"])

    def test_trusted_changed_inventory_is_reused_on_the_next_heartbeat(self):
        live = LiveHistory()
        scope = ("tablet", "character", "Arlen", "session")
        original = {"updatedAt": "sample 1", "member": {"inventory": fixture()["party"][0]["equipment"]}}
        first = live.reply(scope, None, original, immutable=True)
        rebuilt = copy.deepcopy(original)
        rebuilt["member"]["inventory"][5]["count"] += 1
        changed = live.reply(scope, first.revision, rebuilt, immutable=True)
        self.assertTrue(changed.delta)
        self.assertEqual(decode(original, changed), rebuilt)
        self.assertIs(live._scopes[scope][changed.revision].value["member"]["inventory"],
                      rebuilt["member"]["inventory"])

        calls = 0
        visit = _TrustedCapture.visit

        def counted(capture, *args, **kwargs):
            nonlocal calls
            calls += 1
            return visit(capture, *args, **kwargs)

        heartbeat = {**rebuilt, "updatedAt": "sample 2"}
        with patch.object(_TrustedCapture, "visit", counted):
            current = live.reply(scope, changed.revision, heartbeat, immutable=True)
        self.assertTrue(current.delta)
        self.assertEqual(decode(rebuilt, current), heartbeat)
        self.assertLess(calls, 12)

    def test_trusted_memo_cannot_be_used_after_scope_or_object_replacement(self):
        live = LiveHistory(max_scopes=1)
        original = fixture()
        first = live.reply("tablet", None, original, immutable=True)
        moved = copy.deepcopy(original)
        moved["party"][0]["equipment"][3]["count"] = 38
        # Model an ID hit with a different reachable object. Checking the old
        # and new identity must trump a memo lookup on the numeric ID.
        revision = live._scopes["tablet"][first.revision]
        revision.sizes[id(moved["party"])] = revision.sizes[id(original["party"])]
        result = live.reply("tablet", first.revision, moved, immutable=True)
        self.assertEqual(decode(original, result), moved)
        self.assertFalse(live.reply("desktop", result.revision, moved, immutable=True).delta)
        self.assertFalse(live.reply("tablet", result.revision, moved, immutable=True).delta)

        # Switching to defensive capture severs trusted history and still
        # protects the stored baseline from later mutations to the caller.
        distrust = live.reply("tablet", result.revision, moved)
        self.assertFalse(distrust.delta)
        before = copy.deepcopy(moved)
        moved["party"][0]["equipment"][3]["count"] = 48
        actual = live.reply("tablet", distrust.revision, moved)
        self.assertEqual(decode(before, actual), moved)

    def test_fresh_game_json_replay_only_writes_actual_changes(self):
        live = LiveHistory()
        scope = ("tablet", "map", "session")
        payload = fixture()
        payload["constructor"] = "read-only reserved property"
        initial = json.loads(encode(payload))
        revision = live.reply(scope, None, initial, immutable=True).revision
        previous = initial
        for index in range(1, 7):
            fresh = json.loads(encode(payload))
            fresh["sequence"] += index
            fresh["position"]["x"] += index
            self.assertIsNot(fresh["party"][0]["equipment"][0]["name"],
                             previous["party"][0]["equipment"][0]["name"])
            reply = live.reply(scope, revision, fresh, immutable=True)
            self.assertTrue(reply.delta, index)
            self.assertEqual(len(reply.payload["ops"]), 2)
            self.assertEqual(decode(previous, reply), fresh)
            self.assertIs(live._scopes[scope][reply.revision].value["party"], initial["party"])
            previous, revision = fresh, reply.revision
        newest = json.loads(encode(previous))
        newest["signed"], newest["flag"], newest["whole"] = -0.0, 0, 5.0
        reply = live.reply(scope, revision, newest, immutable=True)
        self.assertTrue(reply.delta)
        decoded = decode(previous, reply)
        self.assertEqual(math.copysign(1.0, decoded["signed"]), -1.0)
        self.assertIs(type(decoded["flag"]), int)
        self.assertIs(type(decoded["whole"]), float)


if __name__ == "__main__":
    unittest.main()
