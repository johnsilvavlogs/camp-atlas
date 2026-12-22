"""Exercise the verifier using inert, in-memory fixtures."""

import hashlib
import io
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import verify_release as verify


def digest(data):
    return hashlib.sha256(data).hexdigest()


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(verify, "ROOT", self.root))
        self.path = self.root / "fixture.bin"

    def fixture(self, item=b"expected"):
        manifest = f"{digest(b'expected')}  note.txt\n".encode()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Camp Atlas/SHA256SUMS.txt", manifest)
            z.writestr("Camp Atlas/note.txt", item)
        data = archive.getvalue()
        raw = b"header" + data + b"trailer"
        self.path.write_bytes(raw)
        return {
            "installer": {"bytes": len(raw), "sha256": digest(raw)},
            "payload": {"offset": 6, "bytes": len(data), "sha256": digest(data),
                        "files": 1, "manifestSha256": digest(manifest)},
        }

    def test_checks_the_container_without_extracting_files(self):
        release = self.fixture()
        verify.check_installer(self.path, release)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_rejects_a_change_outside_the_zip(self):
        release = self.fixture()
        self.path.write_bytes(b"H" + self.path.read_bytes()[1:])
        with self.assertRaisesRegex(ValueError, "Original installer"):
            verify.check_installer(self.path, release)

    def test_checks_each_member_even_if_container_digests_match(self):
        release = self.fixture(item=b"different")
        with self.assertRaisesRegex(ValueError, "note.txt"):
            verify.check_installer(self.path, release)

    def test_source_line_endings_are_normalized_but_edits_are_detected(self):
        path = self.root / "code.py"
        path.write_bytes(b"pass\r\n")
        release = {"sourceSha256": {"code.py": digest(b"pass\n")}, "version": "fixture"}
        verify.check_sources(release)
        path.write_bytes(b"pass # edited\r\n")
        with self.assertRaisesRegex(ValueError, "code.py"):
            verify.check_sources(release)


if __name__ == "__main__":
    unittest.main()
