"""Check the Beta 17 source, the original installer or a locally rebuilt payload.

The default and --installer paths use only Python's standard library. Nothing
from the installer is executed or extracted to disk.
"""

import argparse
import hashlib
import io
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "release/beta-17.json"


def check(data, expected, label):
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise ValueError(f"{label}: SHA-256 mismatch (found {actual}, expected {expected})")


def check_sources(release):
    for name, digest in release["sourceSha256"].items():
        path = ROOT / name
        data = path.read_bytes()
        if path.suffix != ".png":
            data = data.replace(b"\r\n", b"\n")
        check(data, digest, name)
    print(f"Matched {len(release['sourceSha256'])} source inputs for {release['version']}.")


def check_payload(data, release):
    payload = release["payload"]
    check(data, payload["sha256"], "Application ZIP")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = archive.read("Camp Atlas/SHA256SUMS.txt")
        check(manifest, payload["manifestSha256"], "Package manifest")
        entries = manifest.decode().splitlines()
        if len(entries) != payload["files"] or len(archive.infolist()) != len(entries) + 1:
            raise ValueError("Unexpected file count in application ZIP")
        for entry in entries:
            digest, name = entry.split("  ", 1)
            check(archive.read("Camp Atlas/" + name), digest, name)
    print(f"Matched the embedded ZIP and all {len(entries)} packaged files.")


def check_installer(path, release):
    original = release["installer"]
    if path.stat().st_size != original["bytes"]:
        raise ValueError("Installer length differs from the uploaded Beta 17 file")
    data = path.read_bytes()
    check(data, original["sha256"], "Original installer")
    print("Matched the original installer bytes.")
    start = release["payload"]["offset"]
    check_payload(data[start:start + release["payload"]["bytes"]], release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installer", type=Path, help="check the original Beta 17 installer without launching it")
    parser.add_argument("--payload", type=Path, help="check a locally rebuilt application ZIP")
    args = parser.parse_args()
    try:
        release = json.loads(MANIFEST.read_text(encoding="utf-8"))
        check_sources(release)
        if args.installer:
            check_installer(args.installer, release)
        if args.payload:
            check_payload(args.payload.read_bytes(), release)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Verification failed: {error}\n")


if __name__ == "__main__":
    main()
