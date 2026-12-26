#!/usr/bin/env python3
"""Issue #917: keep fallback copies of the newest Worker releases on the Arena server.

Runs from a systemd timer (deploy/systemd/worker-release-mirror.*). It reads the
published indexes with ordinary downloads (no GitHub API, no token), copies the
newest releases they name, checks size and SHA-256 and then removes older copies.
The apps check the package, signature, size and SHA-256 again before installing.
Standard library only, so one file can be installed outside the repository.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

DOWNLOAD = "https://github.com/MarVinPL/ai-chess-arena/releases/download/"
ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
CANDIDATES = "android-candidates.json"
WINDOWS_MANIFEST = "windows-latest.json"
ANDROID_TAG = re.compile(r"worker-(?:android-)?v(\d+)\.(\d+)\.(\d+)(?:-test\.(\d+))?")
WINDOWS_TAG = re.compile(r"worker-windows-v(\d+)\.(\d+)\.(\d+)")
FILE_NAME = re.compile(r"[0-9A-Za-z_][0-9A-Za-z._-]{0,127}")
KEEP = 3  # GitHub keeps 2
MAX_INDEX = 256 * 1024
MAX_FILE = 200 * 1024 * 1024
MIN_FREE = 2 * 1024 ** 3


class MirrorError(ValueError):
    """Published data that must not be copied."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise MirrorError(message)


class AssetRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in ASSET_HOSTS:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_asset(path: str):
    request = urllib.request.Request(DOWNLOAD + path, headers={"User-Agent": "ai-chess-arena-release-mirror"})
    return urllib.request.build_opener(AssetRedirect()).open(request, timeout=30)


def small(path: str) -> bytes:
    with open_asset(path) as response:
        data = response.read(MAX_INDEX + 1)
    require(len(data) <= MAX_INDEX, f"{path}: too large")
    return data


def version_key(match: re.Match) -> tuple:
    """0.1.9-test.2 < 0.1.9 < 0.1.10."""
    test = match[4] if match.re is ANDROID_TAG else None
    return (*map(int, match.group(1, 2, 3)), test is None, int(test or 0))


def copy_file(root: Path, tag: str, name: str, size: int | None, sha256: str) -> None:
    require(FILE_NAME.fullmatch(name) is not None, f"{tag}: invalid file name")
    require(re.fullmatch(r"[0-9a-f]{64}", sha256) is not None, f"{tag}: invalid SHA-256")
    require(size is None or (type(size) is int and 0 < size <= MAX_FILE), f"{tag}: invalid size")
    target = root / tag / name
    if target.is_file() and size in (None, target.stat().st_size):
        return  # verified when it was written; files are never edited in place
    require(shutil.disk_usage(root).free >= MIN_FREE + MAX_FILE, "not enough free disk space")
    partial = root / ".partial"
    digest, received = hashlib.sha256(), 0
    try:
        with open_asset(f"{tag}/{name}") as response, partial.open("wb") as out:
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                require(received <= (size or MAX_FILE), f"{tag}: file too large")
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        require(size in (None, received) and digest.hexdigest() == sha256, f"{tag}: copy differs from the release")
        target.parent.mkdir(mode=0o755, exist_ok=True)
        partial.chmod(0o644)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    print(f"COPIED {tag}/{name}")


def prune(root: Path, pattern: re.Pattern, current: set[str]) -> None:
    """Keep the newest copies and the current release of every channel."""
    found = [(version_key(match), path) for path in root.iterdir()
             if path.is_dir() and not path.is_symlink() and (match := pattern.fullmatch(path.name))]
    for _, path in sorted(found)[:-KEEP]:
        if path.name not in current:
            shutil.rmtree(path)
            print(f"REMOVED {path.name}")


def write_index(root: Path, name: str, raw: bytes) -> None:
    """The Arena reads these copies when GitHub is down, so they go after the files."""
    partial = root / f".{name}.partial"
    partial.write_bytes(raw)
    partial.chmod(0o644)
    partial.replace(root / name)


def mirror_android(root: Path) -> None:
    raw = small(f"worker-index/{CANDIDATES}")
    rows = json.loads(raw)["candidates"]
    tags = [ANDROID_TAG.fullmatch(row["release_tag"]) for row in rows]
    require(all(tags), "unexpected Android tag")
    ordered = [match[0] for match in sorted(tags, key=version_key)]
    current = {tag for channel in (True, False)
               for tag in [tag for tag in ordered if ("-test." in tag) is channel][-1:]}
    wanted = current | set(ordered[-KEEP:])
    for row in rows:
        if row["release_tag"] not in wanted:
            continue
        copy_file(root, row["release_tag"], row["asset_name"], row["asset_size"], row["signed_apk_sha256"])
    write_index(root, CANDIDATES, raw)
    prune(root, ANDROID_TAG, current)


def mirror_windows(root: Path) -> None:
    raw = small("worker-windows-stable/latest.json")
    url = json.loads(raw)["platforms"]["windows-x86_64"]["url"]
    require(url.startswith(DOWNLOAD) and url.count("/") == DOWNLOAD.count("/") + 1, "unexpected Windows address")
    tag, name = url.removeprefix(DOWNLOAD).split("/")
    require(WINDOWS_TAG.fullmatch(tag) is not None, "unexpected Windows tag")
    sums = dict(reversed(line.split(maxsplit=1)) for line in small(f"{tag}/SHA256SUMS").decode("ascii").splitlines())
    sums = {file.lstrip("*"): sha256 for file, sha256 in sums.items()}
    require(name in sums, f"{tag}: no SHA-256 for {name}")
    copy_file(root, tag, name, None, sums[name])
    write_index(root, WINDOWS_MANIFEST, raw)
    prune(root, WINDOWS_TAG, {tag})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/var/www/arena-releases"))
    args = parser.parse_args(argv)
    failed = False
    for mirror in (mirror_android, mirror_windows):  # one app never blocks the other
        try:
            mirror(args.root)
        except (OSError, ValueError, LookupError, TypeError, AttributeError) as exc:
            print(f"MIRROR_FAILED {mirror.__name__}: {type(exc).__name__}: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
