#!/usr/bin/env python3
"""Issue #856: build the public index of the newest Android Worker releases.

The index covers both channels. It only points at files: the app must still
check its own pinned package, signing key and allowed hosts, the version, the
size and SHA-256 before it installs anything.

Next to it goes android-candidates.json: the complete validated records that the
Arena serves to the app (android_release_feed.py, #917).

Read-only against GitHub: entries come from the validated release registry.
Windows has its own index, the updater manifest worker-windows-stable/latest.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import android_release_feed as feed  # noqa: E402
from windows_updater_manifest import REPO_DOWNLOAD  # noqa: E402
from tools import android_release_registry as registry  # noqa: E402

SCHEMA = 1
MAX_BYTES = 256 * 1024
MAX_NOTES = 8 * 1024
CHANNELS = ("latest", "prerelease")
ANDROID_CHANNELS = {"Latest": "latest", "Pre-release": "prerelease"}


class ReleaseIndexError(ValueError):
    """The index cannot be built from the current release data."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ReleaseIndexError(message)


def published_asset(release: dict, name: str) -> dict:
    require(release.get("draft") is False, f"{release.get('tag_name')}: draft release")
    found = [asset for asset in release["assets"] if asset["name"] == name]
    require(len(found) == 1 and found[0].get("state") == "uploaded", f"missing release asset {name}")
    asset = found[0]
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or "") is not None,
            f"{name}: no SHA-256 digest")
    require(type(asset["size"]) is int and asset["size"] > 0, f"{name}: invalid size")
    return asset


def entry(release: dict, asset: dict, *, version: str, abi: str, url: str, signing: dict,
          notes: str, **extra) -> dict:
    notes = notes.strip()
    require(len(notes) <= MAX_NOTES, f"{version}: notes too long")
    return {
        "version": version, **extra,
        "files": [{"abi": abi, "url": url, "size": asset["size"],
                   "sha256": asset["digest"].removeprefix("sha256:")}],
        "signing": signing, "notes": notes, "published_at": release["published_at"],
    }


def android_channels(candidates: list[dict], releases: dict[str, dict]) -> dict:
    result = dict.fromkeys(CHANNELS)
    for row in sorted(candidates, key=lambda candidate: candidate["version_code"]):
        release = releases[row["release_tag"]]
        asset = published_asset(release, row["asset_name"])
        require(asset["id"] == row["asset_id"] and asset["size"] == row["asset_size"]
                and asset["digest"] == f"sha256:{row['signed_apk_sha256']}",
                f"{row['release_tag']}: APK differs from the release registry")
        result[ANDROID_CHANNELS[row["channel"]]] = entry(
            release, asset, version=row["version_name"], version_code=row["version_code"],
            package=row["package_id"], abi=row["abi"],
            url=f"{REPO_DOWNLOAD}/{row['release_tag']}/{row['asset_name']}",
            signing={"type": "android-cert-sha256", "value": row["certificate_sha256"]},
            notes=release["body"] or "")
    return result


def timestamp(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_candidates(candidates: list[dict], generated_at: dt.datetime) -> str:
    text = render({"schema_version": 1, "generated_at": timestamp(generated_at), "candidates": candidates})
    # Publish only what the Arena server will accept.
    require(feed.parse_candidates(text.encode("utf-8")) == candidates, "candidate file differs")
    return text


def build_index(candidates, releases, generated_at: dt.datetime) -> dict:
    by_tag = {release["tag_name"]: release for release in releases}
    index = {
        "schema": SCHEMA,
        "generated_at": timestamp(generated_at),
        "apps": {
            "worker-android": android_channels(candidates, by_tag),
        },
    }
    require(len(render(index).encode("utf-8")) <= MAX_BYTES, "index too large")
    return index


def render(index: dict) -> str:
    return json.dumps(index, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--candidates-out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        api = registry.GitHub(registry.REPOSITORY).api
        releases = api("releases?per_page=100", pages=True)
        candidates = feed.verified_candidates(api, os.environ.get("ANDROID_RELEASE_RULESET_ID", ""),
                                              os.environ.get("ANDROID_RELEASE_CREATION_RULESET_ID", ""))
        now = dt.datetime.now(dt.timezone.utc)
        index = build_index(candidates, releases, now)
        candidate_file = build_candidates(candidates, now)
        args.out.write_text(render(index), encoding="utf-8")
        args.candidates_out.write_text(candidate_file, encoding="utf-8")
    except (ReleaseIndexError, registry.RegistryError, OSError, ValueError, LookupError, TypeError) as exc:
        print(f"RELEASE_INDEX_REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    for app, channels in index["apps"].items():
        print(app, {name: value and value["version"] for name, value in channels.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
