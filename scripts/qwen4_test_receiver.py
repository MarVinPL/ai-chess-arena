#!/usr/bin/env python3
"""Issue #856: receive one Qwen4 test APK on the VPS and publish the test index.

Runs only as the forced command of the upload SSH key, so the key can do nothing
else. Input: one line of JSON metadata, then exactly `size` bytes of the APK.
The APK is published first and index.json is replaced last, so readers never see
an index that points at a missing file. Only a higher version code is accepted.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

APP = "worker-android-qwen4-test"
PACKAGE = "pl.marvin.aichessarena.worker.nord"
CERTIFICATE = "2bb4991bf7a7ed699c849224c52ec84fad39baa61b0e69157e3e44adfa658e37"
FIRST_CODE = 2_000_001
MAX_LINE = 16 * 1024
MAX_NOTES = 4 * 1024
MAX_APK = 200 * 1024 * 1024
FREE_RESERVE = 2 * 1024 ** 3
KEEP = 3
APK_NAME = re.compile(r"worker-qwen4-test-([0-9]+)\.apk")


class Refused(ValueError):
    """The upload is not published; the previous index stays."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise Refused(message)


def parse(line: bytes) -> dict:
    require(line.endswith(b"\n") and len(line) <= MAX_LINE, "invalid metadata line")
    row = json.loads(line)
    require(type(row) is dict and row.keys() == {"version", "version_code", "size", "sha256", "notes"},
            "invalid metadata fields")
    require(type(row["version"]) is str and re.fullmatch(r"[0-9]+(\.[0-9]+){2}-test\.[0-9]+", row["version"]) is not None,
            "invalid version")
    require(type(row["version_code"]) is int and FIRST_CODE <= row["version_code"] < 2 ** 31, "invalid version code")
    require(type(row["size"]) is int and 0 < row["size"] <= MAX_APK, "invalid size")
    require(type(row["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is not None, "invalid SHA-256")
    require(type(row["notes"]) is str and len(row["notes"]) <= MAX_NOTES, "invalid notes")
    return row


def current_code(root: Path) -> int:
    index = root / "index.json"
    if not index.exists():
        return 0
    return json.loads(index.read_text(encoding="utf-8"))["apps"][APP]["prerelease"]["version_code"]


def store(stream, target: Path, row: dict) -> None:
    """Write the APK next to its final name and publish it only when it is exact."""
    digest, left = hashlib.sha256(), row["size"]
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".upload-", delete=False) as out:
        temporary = Path(out.name)
        try:
            while left:
                block = stream.read(min(left, 1024 * 1024))
                require(bool(block), "upload ended early")
                digest.update(block)
                out.write(block)
                left -= len(block)
            require(not stream.read(1), "unexpected data after the APK")
            require(digest.hexdigest() == row["sha256"], "SHA-256 mismatch")
            out.flush()
            os.fsync(out.fileno())
            os.chmod(temporary, 0o644)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def write_index(root: Path, row: dict, url: str, now: dt.datetime) -> None:
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    release = {
        "version": row["version"], "version_code": row["version_code"], "package": PACKAGE,
        "files": [{"abi": "arm64-v8a", "url": url, "size": row["size"], "sha256": row["sha256"]}],
        "signing": {"type": "android-cert-sha256", "value": CERTIFICATE},
        "notes": row["notes"].strip(), "published_at": stamp,
    }
    index = {"schema": 1, "generated_at": stamp, "apps": {APP: {"latest": None, "prerelease": release}}}
    temporary = root / ".index.json.new"
    temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, root / "index.json")


def prune(root: Path) -> None:
    builds = sorted((int(match[1]), path) for path in root.iterdir() if (match := APK_NAME.fullmatch(path.name)))
    for _, path in builds[:-KEEP]:
        path.unlink()


def receive(stream, root: Path, base_url: str, now: dt.datetime) -> dict:
    row = parse(stream.readline(MAX_LINE + 1))
    with open(root / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(row["version_code"] > current_code(root), "version code is not newer")
        require(shutil.disk_usage(root).free >= row["size"] + FREE_RESERVE, "not enough disk space")
        name = f"worker-qwen4-test-{row['version_code']}.apk"
        store(stream, root / name, row)
        write_index(root, row, f"{base_url}/{name}", now)
        prune(root)
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args(argv)
    try:
        require(args.base_url.startswith("https://") and not args.base_url.endswith("/"), "invalid base URL")
        row = receive(sys.stdin.buffer, args.root, args.base_url, dt.datetime.now(dt.timezone.utc))
    except (Refused, OSError, ValueError, LookupError, TypeError) as exc:
        # The address is private and this text ends up in a public CI log.
        print(f"TEST_APK_REFUSED: {exc if isinstance(exc, Refused) else type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"TEST_APK_PUBLISHED: {row['version']} ({row['version_code']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
