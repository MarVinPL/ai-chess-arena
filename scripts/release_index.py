#!/usr/bin/env python3
"""Issue #856: build one public index of the newest Worker releases.

The index covers every Worker app and both channels. It only points at files:
an app must still check its own pinned package, signing key and allowed hosts,
the version, the size and SHA-256 before it installs anything.

Read-only against GitHub. Android entries come from the validated release
registry, Windows entries from the published updater manifest (latest.json).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import windows_updater_manifest as windows  # noqa: E402
from tools import android_release_registry as registry  # noqa: E402

SCHEMA = 1
MAX_BYTES = 256 * 1024
MAX_NOTES = 8 * 1024
CHANNELS = ("latest", "prerelease")
ANDROID_CHANNELS = {"Latest": "latest", "Pre-release": "prerelease"}
WINDOWS_MANIFEST_TAG = "worker-windows-stable"
WINDOWS_PLATFORM = "windows-x86_64"
# Published on the VPS, not in GitHub releases; entries arrive with that channel.
TEST_APP = "worker-android-qwen4-test"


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
            url=f"{windows.REPO_DOWNLOAD}/{row['release_tag']}/{row['asset_name']}",
            signing={"type": "android-cert-sha256", "value": row["certificate_sha256"]},
            notes=release["body"] or "")
    return result


def windows_channels(manifest: dict | None, releases: dict[str, dict]) -> dict:
    result = dict.fromkeys(CHANNELS)
    if manifest is None:
        return result
    version = manifest["version"]
    require(windows.VERSION_RE.fullmatch(version) is not None, "Windows version must be stable X.Y.Z")
    platform = manifest["platforms"][WINDOWS_PLATFORM]
    url = windows.download_url(version)
    require(platform["url"] == url, "Windows manifest points at an unexpected file")
    require(bool(platform["signature"]), "Windows manifest has no signature")
    tag = f"worker-windows-v{version}"
    require(tag in releases, f"missing release {tag}")
    result["latest"] = entry(
        releases[tag], published_asset(releases[tag], windows.asset_name(version)),
        version=version, abi="x86_64", url=url,
        signing={"type": "tauri-minisign", "value": platform["signature"]},
        notes=manifest.get("notes", ""))
    return result


def build_index(candidates, releases, manifest, generated_at: dt.datetime) -> dict:
    by_tag = {release["tag_name"]: release for release in releases}
    index = {
        "schema": SCHEMA,
        "generated_at": generated_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "apps": {
            "worker-android": android_channels(candidates, by_tag),
            "worker-windows": windows_channels(manifest, by_tag),
            TEST_APP: dict.fromkeys(CHANNELS),
        },
    }
    require(len(render(index).encode("utf-8")) <= MAX_BYTES, "index too large")
    return index


def render(index: dict) -> str:
    return json.dumps(index, indent=2, ensure_ascii=False) + "\n"


def read_windows_manifest(releases: list[dict], download) -> dict | None:
    stable = [release for release in releases if release["tag_name"] == WINDOWS_MANIFEST_TAG]
    if not stable:
        return None
    asset = published_asset(stable[0], "latest.json")
    require(asset["size"] <= MAX_BYTES, "Windows manifest too large")
    return registry.strict_json(download(asset["id"]))


def download_asset(asset_id: int) -> str:
    result = subprocess.run(
        ["gh", "api", "-H", "Accept: application/octet-stream",
         f"repos/{registry.REPOSITORY}/releases/assets/{asset_id}"],
        capture_output=True, text=True, check=False)
    require(result.returncode == 0, "cannot download the Windows manifest")
    return result.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        api = registry.GitHub(registry.REPOSITORY).api
        releases = api("releases?per_page=100", pages=True)
        index = build_index(registry.release_candidates(api), releases,
                            read_windows_manifest(releases, download_asset),
                            dt.datetime.now(dt.timezone.utc))
        args.out.write_text(render(index), encoding="utf-8")
    except (ReleaseIndexError, registry.RegistryError, OSError, ValueError, LookupError, TypeError) as exc:
        print(f"RELEASE_INDEX_REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    for app, channels in index["apps"].items():
        print(app, {name: value and value["version"] for name, value in channels.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
