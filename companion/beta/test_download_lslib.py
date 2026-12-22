from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError
from uuid import uuid4
import zlib

import download_lslib as lslib


ASSET = 'https://release-assets.githubusercontent.com/pinned-fixture'


class Response(BytesIO):
    def __init__(self, data, status, content_range=None):
        super().__init__(data)
        self.status = status
        self.headers = {'Content-Range': content_range} if content_range is not None else {}

    def geturl(self):
        return ASSET


class PublisherTransportTest(unittest.TestCase):
    def setUp(self):
        self.contents = b'known publisher file' * 100
        encoder = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        self.deflate = encoder.compress(self.contents) + encoder.flush()
        self.archive = b'zip header' + self.deflate + b'central directory'
        start = len(b'zip header')
        self.span = (start, start + len(self.deflate))
        self.hashes = {'fixture.dll': sha256(self.contents).hexdigest()}
        constants = patch.multiple(lslib, ARCHIVE_SIZE=len(self.archive),
                                   ARCHIVE_SHA256=sha256(self.archive).hexdigest(),
                                   RANGES=(self.span,), MEMBERS=(('fixture.dll', start,
                                   len(self.deflate), len(self.contents)),))
        constants.start()
        self.addCleanup(constants.stop)

    def test_downloads_only_requested_and_verified_data(self):
        second = (self.span[1], len(self.archive))
        calls = []

        def open_url(request, timeout):
            start, end = (self.span, second)[len(calls)]
            calls.append(request.full_url)
            assert request.get_header('Range') == f'bytes={start}-{end - 1}'
            return Response(self.archive[start:end], 206, f'bytes {start}-{end - 1}/{len(self.archive)}')

        with patch.object(lslib, 'RANGES', (self.span, second)):
            blocks, method, transferred, calls_count = lslib.download(open_url)
        self.assertEqual(calls, [lslib.PUBLISHER_URL, ASSET])
        self.assertEqual((method, transferred, calls_count), ('publisher-ranges', second[1] - self.span[0], 2))
        self.assertEqual(lslib.verified_members(blocks, self.hashes), {'fixture.dll': self.contents})

    def test_accepts_complete_publisher_zip_when_range_is_ignored(self):
        blocks, method, transferred, calls_count = lslib.download(lambda *_args, **_kw: Response(self.archive, 200))
        self.assertEqual((method, transferred, calls_count), ('publisher-zip', len(self.archive), 1))
        self.assertEqual(lslib.verified_members(blocks, self.hashes), {'fixture.dll': self.contents})

    def test_rejects_same_length_but_modified_complete_zip(self):
        changed = b'X' + self.archive[1:]
        with self.assertRaisesRegex(lslib.ArchiveUnavailable, 'SHA-256'):
            lslib.download(lambda *_args, **_kw: Response(changed, 200))

    def test_rejects_wrong_range_and_truncated_responses(self):
        start, end = self.span
        with self.assertRaisesRegex(lslib.ArchiveUnavailable, 'invalid byte range'):
            lslib.download(lambda *_args, **_kw: Response(self.deflate, 206, f'bytes {start}-{end}/{len(self.archive)}'))
        with self.assertRaisesRegex(lslib.ArchiveUnavailable, 'number of bytes'):
            lslib.download(lambda *_args, **_kw: Response(self.deflate[:-1], 206,
                                                          f'bytes {start}-{end - 1}/{len(self.archive)}'))

    def test_bounds_decompression_and_requires_each_member_hash(self):
        blocks = [(self.span[0], self.deflate)]
        with self.assertRaisesRegex(lslib.ArchiveUnavailable, 'pinned publisher file'):
            lslib.verified_members(blocks, {'fixture.dll': '0' * 64})
        wrong_member = ('fixture.dll', self.span[0], len(self.deflate), len(self.contents) - 1)
        with patch.object(lslib, 'MEMBERS', (wrong_member,)):
            with self.assertRaisesRegex(lslib.ArchiveUnavailable, 'pinned publisher file'):
                lslib.verified_members(blocks, self.hashes)

    def test_falls_back_cleanly_without_creating_unverified_files(self):
        stage = Path(tempfile.gettempdir()) / f'未公開 preparation-{uuid4().hex}'
        with patch.object(lslib, 'download', side_effect=URLError('offline')):
            self.assertEqual(lslib.main([str(stage)]), 2)
            self.assertFalse(stage.exists())

    def test_rejects_insecure_or_unexpected_publisher_redirects(self):
        request = lslib.Request(lslib.PUBLISHER_URL)
        for url in ('http://github.com/file', 'https://release-assets.githubusercontent.com.example.com/file',
                    'https://github.com:invalid/file', 'https://user@github.com/file'):
            with self.subTest(url=url), self.assertRaisesRegex(lslib.ArchiveUnavailable, 'unexpected host'):
                lslib.PublisherRedirect().redirect_request(request, None, 302, '', {}, url)


if __name__ == '__main__':
    unittest.main()
