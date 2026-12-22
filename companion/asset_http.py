"""Serve static Companion assets after the handler has authorized the route."""

from collections import OrderedDict
from dataclasses import dataclass
import gzip
from hashlib import sha256
from http import HTTPStatus
import mimetypes
import os
from pathlib import Path
import re
import shutil
from stat import S_ISREG
from threading import Lock


MAX_TEXT_BYTES = 2 * 1024 * 1024
_ENCODING = re.compile(r"(gzip|identity|\*)\s*(?:;\s*q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?))?",
                       re.ASCII | re.IGNORECASE)
_ENTITY_TAG = re.compile(r'(?:^|,)[ \t]*(?:W/)?("[\x21\x23-\x7e\x80-\xff]*")[ \t]*(?=,|$)')


@dataclass(frozen=True)
class _Representations:
    data: bytes
    tag: str
    zipped: bytes | None = None
    zipped_tag: str | None = None

    @property
    def size(self):
        return len(self.data) + (len(self.zipped) if self.zipped is not None else 0)


class _RepresentationCache:
    def __init__(self, max_bytes=8 * 1024 * 1024, max_entries=32):
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.size = 0
        self.entries = OrderedDict()
        self.lock = Lock()

    def load(self, key, create):
        with self.lock:
            versions = self.entries.get(key)
            if versions is not None:
                self.entries.move_to_end(key)
                return versions
            versions = create()
            if versions.size <= self.max_bytes:
                while self.entries and (self.size + versions.size > self.max_bytes
                                        or len(self.entries) >= self.max_entries):
                    _, expired = self.entries.popitem(last=False)
                    self.size -= expired.size
                self.entries[key] = versions
                self.size += versions.size
            return versions


_CACHE = _RepresentationCache()


def file_revision(path, stat=None):
    """Return the identity of a file revision, including atomic replacements."""
    path = Path(path).absolute()
    info = path.stat() if stat is None else stat
    return str(path), info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def _compressible(content_type):
    media = content_type.partition(";")[0]
    return media.startswith("text/") or media in {"application/json", "application/javascript"} or media.endswith("+json")


def _etag(scope, content, coding="", *, weak=False):
    digest = sha256(f"{scope}\0{coding}\0".encode("utf-8"))
    digest.update(content)
    return ("W/" if weak else "") + f'"{digest.hexdigest()}"'


def gzip_bytes(data):
    return gzip.compress(data, compresslevel=5, mtime=0)


def _versions(scope, content_type, data):
    tag = _etag(scope, data)
    if _compressible(content_type) and len(data) <= MAX_TEXT_BYTES:
        zipped = gzip_bytes(data)
        return _Representations(data, tag, zipped, _etag(scope, zipped, "gzip"))
    return _Representations(data, tag)


def _request_header(handler, name):
    return ",".join(handler.headers.get_all(name, []))


def encoding_weights(field):
    qualities = {}
    for coding in field.split(","):
        match = _ENCODING.fullmatch(coding.strip())
        if match:
            name, value = match.groups()
            name = name.lower()
            quality = float(value) if value is not None else 1.0
            qualities[name] = min(quality, qualities.get(name, 1.0))
    wildcard = qualities.get("*", 0.0)
    identity = qualities.get("identity", 0.0 if qualities.get("*") == 0.0 else 1.0)
    return identity, qualities.get("gzip", wildcard)


def negotiate_text(data, weights, *, compress=gzip_bytes):
    """Select a coding for text. Return None if none is acceptable."""
    identity, encoded = weights
    if encoded > 0 and encoded >= identity and (identity == 0 or len(data) >= 512):
        zipped = compress(data)
        if identity == 0 or len(zipped) < len(data):
            return zipped, "gzip"
    return (data, None) if identity > 0 else None


def gzip_response(data, accept_encoding):
    """Encode volatile text without storing it."""
    return negotiate_text(data, encoding_weights(accept_encoding))


def _not_modified(handler, tag):
    field = _request_header(handler, "If-None-Match").strip()
    opaque = tag.removeprefix("W/")
    return field == "*" or any(match[1] == opaque for match in _ENTITY_TAG.finditer(field))


def _send_empty(handler, status):
    handler.send_response(status)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Vary", "Accept-Encoding")
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def _send_headers(handler, content_type, size, tag, cache_control, *, encoding=None):
    unchanged = _not_modified(handler, tag)
    handler.send_response(HTTPStatus.NOT_MODIFIED if unchanged else HTTPStatus.OK)
    handler.send_header("Cache-Control", cache_control)
    handler.send_header("Vary", "Accept-Encoding")
    handler.send_header("ETag", tag)
    if not unchanged:
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(size))
        if encoding:
            handler.send_header("Content-Encoding", encoding)
    handler.end_headers()
    return not unchanged


def _send_versions(handler, versions, content_type, body, cache_control):
    identity, encoded = encoding_weights(_request_header(handler, "Accept-Encoding"))
    if (versions.zipped is not None and encoded > 0 and encoded >= identity
            and (identity == 0 or len(versions.zipped) < len(versions.data))):
        data, tag, encoding = versions.zipped, versions.zipped_tag, "gzip"
    elif identity > 0:
        data, tag, encoding = versions.data, versions.tag, None
    else:
        _send_empty(handler, HTTPStatus.NOT_ACCEPTABLE)
        return
    current = _send_headers(handler, content_type, len(data), tag, cache_control, encoding=encoding)
    if current and body:
        handler.wfile.write(data)


def serve_generated(handler, scope, revision, render, content_type, body, *, cache_control="no-cache"):
    """Serve rendered bytes once per endpoint and source revision."""
    key = ("generated", scope, revision, content_type)
    versions = _CACHE.load(key, lambda: _versions(scope, content_type, render()))
    _send_versions(handler, versions, content_type, body, cache_control)


class _FileChanged(OSError):
    pass


def _open_revision(path, revision):
    stream = path.open("rb")
    try:
        info = os.fstat(stream.fileno())
        opened = file_revision(path, info)
        # On Windows, paths and open handles may report different creation times just after a rename.
        if not S_ISREG(info.st_mode) or opened[:3] != revision[:3] or opened[-2:] != revision[-2:]:
            raise _FileChanged(path)
    except OSError:
        stream.close()
        raise
    return stream, opened


def read_file_revision(path, revision):
    stream, opened = _open_revision(path, revision)
    with stream:
        size = opened[-1]
        data = stream.read(size + 1)
        if len(data) != size or file_revision(path, os.fstat(stream.fileno())) != opened:
            raise _FileChanged(path)
    return data


def serve_file(handler, folder, name, body, *, cache_control="no-cache", scope=None):
    """Serve a regular file directly inside a caller-authorized directory."""
    if not name or name in {".", ".."} or any(char in name for char in "/\\:\0"):
        handler.send_error(HTTPStatus.NOT_FOUND)
        return
    try:
        root = Path(folder).resolve()
        path = (root / name).resolve(strict=True)
        if path.parent != root:
            handler.send_error(HTTPStatus.NOT_FOUND)
            return
        info = path.lstat()
    except (OSError, RuntimeError, ValueError):
        handler.send_error(HTTPStatus.NOT_FOUND)
        return
    if not S_ISREG(info.st_mode):
        handler.send_error(HTTPStatus.NOT_FOUND)
        return

    if scope is None:
        scope = handler.path.partition("?")[0]
    if name.endswith(".js"):
        content_type = "text/javascript"
    elif name.endswith(".webmanifest"):
        content_type = "application/manifest+json"
    else:
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    revision = file_revision(path, info)
    if _compressible(content_type) and info.st_size <= MAX_TEXT_BYTES:
        try:
            key = ("file", scope, revision, content_type)
            versions = _CACHE.load(key, lambda: _versions(scope, content_type, read_file_revision(path, revision)))
        except _FileChanged:
            _send_empty(handler, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        except OSError:
            handler.send_error(HTTPStatus.NOT_FOUND)
            return
        _send_versions(handler, versions, content_type, body, cache_control)
        return

    if encoding_weights(_request_header(handler, "Accept-Encoding"))[0] == 0:
        _send_empty(handler, HTTPStatus.NOT_ACCEPTABLE)
        return
    try:
        stream, _ = _open_revision(path, revision)
    except _FileChanged:
        _send_empty(handler, HTTPStatus.SERVICE_UNAVAILABLE)
        return
    except OSError:
        handler.send_error(HTTPStatus.NOT_FOUND)
        return
    with stream:
        tag = _etag(scope, repr(revision).encode("utf-8"), weak=True)
        current = _send_headers(handler, content_type, info.st_size, tag, cache_control)
        if current and body:
            shutil.copyfileobj(stream, handler.wfile)
