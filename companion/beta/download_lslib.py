"""Prepare the Camp Atlas LSLib files from the pinned Norbyte release."""

import argparse
from hashlib import sha256
import http.client
import json
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zlib


PUBLISHER_URL = 'https://github.com/Norbyte/lslib/releases/download/v1.20.4/ExportTool-v1.20.4.zip'
ARCHIVE_SIZE = 5_792_327
ARCHIVE_SHA256 = '5e02368fb8acafda9b45acba37a3f3bf507fc3d65a083a159abbeab06337190e'
PUBLISHER_HOSTS = {'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'}
RANGES = ((472372, 1678477), (1837903, 1914675), (5501922, 5643198))

# Raw DEFLATE offsets, compressed lengths and output lengths in the SHA-verified ZIP.
# The first range uses byte-identical copies in Packed/ when their SHA-256 equals
# the Packed/Tools/ manifest. That keeps three requests small without weakening the pins.
MEMBERS = (
    ('K4os.Compression.LZ4.dll', 472372, 26878, 70656),
    ('K4os.Compression.LZ4.Streams.dll', 499319, 35019, 84992),
    ('K4os.Hash.xxHash.dll', 534395, 5714, 13312),
    ('LSLib.dll', 540155, 283212, 768000),
    ('LSLibNative.dll', 823419, 73683, 208896),
    ('Newtonsoft.Json.dll', 897158, 261416, 712464),
    ('OpenTK.Mathematics.dll', 1158633, 100956, 348160),
    ('SharpGLTF.Core.dll', 1259644, 148372, 384000),
    ('SharpGLTF.Runtime.dll', 1408074, 33551, 78336),
    ('SharpGLTF.Toolkit.dll', 1441683, 147804, 386048),
    ('System.IO.Hashing.dll', 1589545, 29019, 55080),
    ('System.IO.Pipelines.dll', 1618624, 36723, 79512),
    ('CommandLineArgumentsParser.dll', 1655463, 23014, 57856),
    ('Divine.dll', 1837903, 11851, 28160),
    ('Divine.dll.config', 1849814, 131, 177),
    ('Divine.exe', 1849998, 64403, 151552),
    ('Divine.runtimeconfig.json', 1914469, 206, 340),
    ('ZstdSharp.dll', 5501922, 141276, 394752),
)


class ArchiveUnavailable(ValueError):
    """The caller may retry using its whole publisher-archive path."""


def trusted_publisher_url(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == 'https' and parsed.hostname in PUBLISHER_HOSTS
                and parsed.username is None and parsed.password is None
                and parsed.port in (None, 443))
    except ValueError:
        return False


class PublisherRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        if not trusted_publisher_url(new_url):
            raise ArchiveUnavailable('The publisher redirected to an unexpected host.')
        return super().redirect_request(request, file, code, message, headers, new_url)


def read_exact(stream, count):
    data = stream.read(count + 1)
    if len(data) != count:
        raise ArchiveUnavailable('The publisher returned an incorrect number of bytes.')
    return data


def whole_archive(data):
    if len(data) != ARCHIVE_SIZE or sha256(data).hexdigest() != ARCHIVE_SHA256:
        raise ArchiveUnavailable('The complete LSLib ZIP did not match its pinned SHA-256.')
    return [(0, data)]


def download(open_url):
    blocks = []
    url = PUBLISHER_URL
    for index, (start, end) in enumerate(RANGES, 1):
        request = Request(url, headers={
            'Range': f'bytes={start}-{end - 1}', 'Accept-Encoding': 'identity',
            'User-Agent': 'Camp Atlas Setup',
        })
        with open_url(request, timeout=30) as response:
            url = response.geturl()
            if not trusted_publisher_url(url) or response.headers.get('Content-Encoding', 'identity') != 'identity':
                raise ArchiveUnavailable('Unexpected release asset response.')
            if response.status == 200:
                # A proxy may ignore Range. Verify and use the one complete response.
                full = read_exact(response, ARCHIVE_SIZE)
                return whole_archive(full), 'publisher-zip', ARCHIVE_SIZE + sum(len(data) for _, data in blocks), index
            if (response.status != 206
                    or response.headers.get('Content-Range') != f'bytes {start}-{end - 1}/{ARCHIVE_SIZE}'):
                raise ArchiveUnavailable('The publisher returned an invalid byte range.')
            blocks.append((start, read_exact(response, end - start)))
    return blocks, 'publisher-ranges', sum(len(data) for _, data in blocks), len(blocks)


def verified_members(blocks, hashes):
    if set(hashes) != {name for name, *_ in MEMBERS}:
        raise ArchiveUnavailable('The LSLib member manifest and publisher ranges disagree.')
    files = {}
    for name, offset, compressed_length, expected_length in MEMBERS:
        for start, data in blocks:
            relative = offset - start
            if 0 <= relative and relative + compressed_length <= len(data):
                compressed = data[relative:relative + compressed_length]
                break
        else:
            raise ArchiveUnavailable(f'The publisher response is missing {name}.')
        decoder = zlib.decompressobj(-zlib.MAX_WBITS)
        try:
            content = decoder.decompress(compressed, expected_length + 1)
        except zlib.error as error:
            raise ArchiveUnavailable(f'{name} failed publisher decompression.') from error
        if (len(content) != expected_length or not decoder.eof or decoder.unused_data
                or sha256(content).hexdigest() != hashes[name]):
            raise ArchiveUnavailable(f'{name} did not match the pinned publisher file.')
        files[name] = content
    return files


def extended(path):
    if sys.platform != 'win32' or str(path).startswith('\\\\?\\'):
        return path
    absolute = str(path.absolute())
    return Path('\\\\?\\UNC\\' + absolute[2:] if absolute.startswith('\\\\') else '\\\\?\\' + absolute)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', type=Path, help='private unpublished staging directory')
    parser.add_argument('--archive', type=Path, help='use a local copy of the complete pinned publisher ZIP')
    args = parser.parse_args(argv)
    sources = extended(Path(__file__).absolute().parent)
    hashes = json.loads((sources / 'lslib-1.20.4-sha256.json').read_text(encoding='utf-8-sig'))
    try:
        if args.archive:
            with extended(args.archive).open('rb') as archive:
                blocks = whole_archive(read_exact(archive, ARCHIVE_SIZE))
            method, transferred, requests = 'local-publisher-zip', 0, 0
        else:
            blocks, method, transferred, requests = download(build_opener(PublisherRedirect()).open)
        files = verified_members(blocks, hashes)
    except ArchiveUnavailable as error:
        print(f'Unable to stage the selected LSLib files. {error}', file=sys.stderr)
        return 2
    except HTTPError as error:
        print(f'Unable to retrieve the selected LSLib bytes. HTTP {error.code}.', file=sys.stderr)
        return 2
    except (OSError, http.client.HTTPException) as error:
        print(f'Unable to retrieve the selected LSLib bytes. {type(error).__name__}.', file=sys.stderr)
        return 2

    root = extended(args.stage)
    target = root / 'Packed/Tools'
    target.mkdir(parents=True)
    for name, content in files.items():
        (target / name).write_bytes(content)
    (root / 'LSLib-LICENSE.txt').write_bytes((sources / 'LSLib-LICENSE.txt').read_bytes())
    print(json.dumps({'method': method, 'transferredBytes': transferred, 'requests': requests}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
