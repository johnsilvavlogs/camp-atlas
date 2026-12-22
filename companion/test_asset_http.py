"""Exercise static HTTP negotiation over a loopback socket."""

import gzip
import json
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import random
import shutil
from tempfile import gettempdir
from threading import Thread
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import asset_http
import server as companion
from asset_http import gzip_response, serve_file, serve_generated


class AssetHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.serve(True)

    def do_HEAD(self):
        self.serve(False)

    def serve(self, body):
        route = self.path.partition("?")[0]
        if route in {"/catalog.json", "/other/catalog.json"}:
            serve_generated(self, route, self.server.revision, self.server.render,
                            "application/json; charset=utf-8", body)
        else:
            serve_file(self, self.server.folder, route[1:], body,
                       cache_control="private, max-age=86400, immutable" if route.endswith(".webp") else "no-cache")


class AssetHttpTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(gettempdir()) / f"companion-asset-http-{uuid4().hex}"
        self.folder.mkdir()
        self.addCleanup(shutil.rmtree, self.folder)
        cache = patch.object(asset_http, "_CACHE", asset_http._RepresentationCache())
        cache.start()
        self.addCleanup(cache.stop)
        self.server = HTTPServer(("127.0.0.1", 0), AssetHandler)
        self.addCleanup(self.server.server_close)
        self.server.folder = self.folder
        self.server.revision = 1
        self.server.render = Mock(return_value=b'{"items":["' + b"abc" * 1000 + b'"]}')
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET", **headers):
        connection = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            connection.putrequest(method, path, skip_accept_encoding=True)
            for name, value in headers.items():
                connection.putheader(name.replace("_", "-"), value)
            connection.endheaders()
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def test_generated_encodes_once_per_revision_and_endpoint(self):
        raw = self.server.render.return_value
        status, identity, data = self.request("/catalog.json")
        self.assertEqual((status, data), (200, raw))
        self.assertIsNone(identity["Content-Encoding"])
        self.assertEqual(identity["Vary"], "Accept-Encoding")
        self.assertFalse(identity["ETag"].startswith("W/"))

        status, compressed, data = self.request("/catalog.json", Accept_Encoding="gzip")
        self.assertEqual((status, gzip.decompress(data), compressed["Content-Encoding"]), (200, raw, "gzip"))
        self.assertLess(len(data), len(raw))
        self.assertNotEqual(identity["ETag"], compressed["ETag"])
        self.assertEqual(self.server.render.call_count, 1)

        status, head, empty = self.request("/catalog.json", "HEAD", Accept_Encoding="gzip")
        self.assertEqual((status, head["ETag"], empty), (200, compressed["ETag"], b""))
        self.assertEqual(head["Content-Length"], str(len(data)))
        self.assertEqual(head["Content-Encoding"], "gzip")
        status, headers, data = self.request(
            "/catalog.json", Accept_Encoding="gzip", If_None_Match=f'"bad,tag", W/{compressed["ETag"]}',
        )
        self.assertEqual((status, data), (304, b""))
        self.assertEqual(headers["Vary"], "Accept-Encoding")
        self.assertEqual(headers["ETag"], compressed["ETag"])
        self.assertIsNone(headers["Content-Length"])
        self.assertEqual(self.server.render.call_count, 1)
        self.assertEqual(self.request("/catalog.json", "HEAD", If_None_Match="*")[0], 304)
        self.assertEqual(self.request("/catalog.json", If_None_Match=compressed["ETag"])[0], 200)
        self.assertEqual(self.request("/other/catalog.json", If_None_Match=identity["ETag"])[0], 200)

        self.server.revision += 1
        self.server.render.return_value = b'{"items":["revised"]}'
        status, headers, data = self.request("/catalog.json", If_None_Match=identity["ETag"])
        self.assertEqual((status, data), (200, self.server.render.return_value))
        self.assertNotEqual(headers["ETag"], identity["ETag"])
        self.assertEqual(self.server.render.call_count, 3)

    def test_map_serves_only_authored_layers_from_an_old_cache(self):
        native = {"id": "native-cellar", "kind": "game-art", "terrainId": "cellar", "image": "original.webp"}
        old = {"id": "cellar", "kind": "terrain", "image": "reconstruction.webp", "minY": -8, "maxY": 0}
        catalog = {"version": 1, "regions": {"city": {"layers": [old, native]}, "outskirts": {"layers": [old]}}}
        index = self.folder / "index.json"
        index.write_text(json.dumps(catalog), encoding="utf-8")
        for row in (old, native):
            (self.folder / row["image"]).write_bytes(row["id"].encode())
        self.server.RequestHandlerClass = companion.CompanionHandler
        with patch.object(companion, "ATLAS", self.folder):
            status, headers, raw = self.request("/atlas/index.json")
            self.assertEqual(status, 200)
            regions = json.loads(raw)["regions"]
            self.assertEqual(set(regions), {"city"})
            layer, = regions["city"]["layers"]
            self.assertEqual((layer["id"], layer["floorId"], layer["minY"], layer["maxY"]),
                             ("native-cellar", "cellar", -8, 0))
            self.assertEqual(self.request("/atlas/index.json", If_None_Match=headers["ETag"])[0], 304)
            self.assertEqual(self.request("/atlas/original.webp")[2], b"native-cellar")
            self.assertEqual(self.request("/atlas/reconstruction.webp")[0], 404)
            self.assertEqual(json.loads(index.read_bytes()), catalog)

    def test_encoding_quality_wildcards_and_legacy_clients(self):
        raw = self.server.render.return_value
        for offering in ("", "br", "gzip;q=0", "GZIP;Q=0.000, *;q=1", "identity, gzip;q=0.5"):
            with self.subTest(offering=offering):
                status, headers, data = self.request("/catalog.json", Accept_Encoding=offering)
                self.assertEqual((status, headers["Content-Encoding"], data), (200, None, raw))
        for offering in ("*", "gzip, identity;q=0", "*;q=1, identity;q=0"):
            with self.subTest(offering=offering):
                status, headers, data = self.request("/catalog.json", Accept_Encoding=offering)
                self.assertEqual((status, headers["Content-Encoding"], gzip.decompress(data)), (200, "gzip", raw))
        for offering in ("*;q=0", "gzip;q=0, identity;q=0", "br, identity;q=0"):
            with self.subTest(offering=offering):
                status, headers, data = self.request("/catalog.json", Accept_Encoding=offering)
                self.assertEqual((status, headers["Vary"], data), (406, "Accept-Encoding", b""))

    def test_uncached_writes_skip_tiny_or_unbeneficial_gzip(self):
        raw = self.server.render.return_value
        tiny = b'{"ok":true}'
        random_bytes = random.Random(0).randbytes(1024)
        compressed, coding = gzip_response(raw, "gzip")
        self.assertEqual((gzip.decompress(compressed), coding), (raw, "gzip"))
        self.assertEqual(gzip_response(raw, "gzip;q=0"), (raw, None))
        self.assertEqual(gzip_response(tiny, "gzip"), (tiny, None))
        self.assertEqual(gzip_response(random_bytes, "gzip"), (random_bytes, None))
        compressed, coding = gzip_response(tiny, "gzip, identity;q=0")
        self.assertEqual((gzip.decompress(compressed), coding), (tiny, "gzip"))
        self.assertIsNone(gzip_response(tiny, "br, identity;q=0"))
        self.assertEqual(len(asset_http._CACHE.entries), 0)

    def test_text_file_cache_detects_same_size_same_mtime_replacement(self):
        file = self.folder / "main.js"
        raw = b"var x = 'a';\n" * 200
        file.write_bytes(raw)
        with patch("asset_http.read_file_revision", wraps=asset_http.read_file_revision) as read:
            status, headers, data = self.request("/main.js")
            self.assertEqual((status, headers["Content-Type"], data), (200, "text/javascript", raw))
            old = headers["ETag"]
            self.assertEqual(self.request("/main.js", If_None_Match=f"W/{old}")[0], 304)
            status, headers, data = self.request("/main.js?revision=1", Accept_Encoding="gzip")
            self.assertEqual((status, gzip.decompress(data)), (200, raw))
            self.assertEqual(read.call_count, 1)

            info = file.stat()
            temporary = self.folder / "incoming"
            updated = raw.replace(b"'a'", b"'b'")
            temporary.write_bytes(updated)
            os.utime(temporary, ns=(info.st_atime_ns, info.st_mtime_ns))
            temporary.replace(file)
            self.assertEqual((file.stat().st_mtime_ns, file.stat().st_size), (info.st_mtime_ns, info.st_size))
            status, headers, data = self.request("/main.js", If_None_Match=old)
            self.assertEqual((status, data), (200, updated))
            self.assertNotEqual(old, headers["ETag"])
            self.assertEqual(read.call_count, 2)

    def test_binary_uses_weak_stat_validator_and_keeps_bytes(self):
        raw = b"RIFF" + bytes(range(256)) * 100
        file = self.folder / "marker.webp"
        file.write_bytes(raw)
        with patch("asset_http.read_file_revision") as read:
            status, headers, data = self.request("/marker.webp", Accept_Encoding="gzip")
            self.assertEqual((status, headers["Content-Encoding"], data), (200, None, raw))
            self.assertEqual(headers["Cache-Control"], "private, max-age=86400, immutable")
            self.assertTrue(headers["ETag"].startswith("W/"))
            status, head, data = self.request("/marker.webp", "HEAD", If_None_Match=headers["ETag"][2:])
            self.assertEqual((status, head["ETag"], data), (304, headers["ETag"], b""))
            self.assertEqual(self.request("/marker.webp", Accept_Encoding="gzip, identity;q=0")[0], 406)
            read.assert_not_called()

    def test_oversize_text_streams_and_missing_files_stay_not_found(self):
        (self.folder / "index.json").write_bytes(b" " * 21)
        (self.folder / "directory.css").mkdir()
        with patch("asset_http.MAX_TEXT_BYTES", 20), patch("asset_http.read_file_revision") as read:
            status, headers, data = self.request("/index.json", Accept_Encoding="gzip")
            self.assertEqual((status, headers["Content-Encoding"], data), (200, None, b" " * 21))
            read.assert_not_called()
        for path in ("/missing.css", "/../private.txt", "/directory.css", "/name.css:stream"):
            self.assertEqual(self.request(path, If_None_Match="*")[0], 404)

    def test_cache_evicts_and_skips_oversized_values(self):
        cache = asset_http._RepresentationCache(max_bytes=12, max_entries=2)
        first = Mock(return_value=asset_http._Representations(b"1234", '"first"'))
        second = Mock(return_value=asset_http._Representations(b"5678", '"second"'))
        third = Mock(return_value=asset_http._Representations(b"90", '"third"'))
        large = Mock(return_value=asset_http._Representations(b"1234567890123", '"large"'))
        cache.load("a", first)
        cache.load("b", second)
        cache.load("a", first)
        cache.load("c", third)
        self.assertEqual((list(cache.entries), cache.size), (["a", "c"], 6))
        first.assert_called_once()
        cache.load("large", large)
        self.assertEqual((list(cache.entries), cache.size), (["a", "c"], 6))
        limit = Mock(return_value=asset_http._Representations(b"123456789", '"limit"', b"01", '"gzip"'))
        cache.load("limit", limit)
        self.assertEqual((list(cache.entries), cache.size), (["limit"], 11))


if __name__ == "__main__":
    unittest.main()
