#!/usr/bin/env python3
"""Issue #856: remove old Worker releases, keeping the newest ones per app.

Without --confirm it only lists what would be removed. Deleting needs the exact
list of tags, so nothing beyond the reviewed list can be removed. Git tags stay:
the Android release registry uses them as history. Other releases are ignored.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import android_release_registry as registry  # noqa: E402

WINDOWS_TAG = re.compile(r"worker-windows-v([0-9]+)\.([0-9]+)\.([0-9]+)")
WINDOWS_TEST_TAG = re.compile(r"worker-windows-v([0-9]+)\.([0-9]+)\.([0-9]+)-test\.([0-9]+)")


def removable(records, receipts, releases: list[dict]) -> list[dict]:
    """Published releases outside the retention window, oldest first."""
    present = {release["tag_name"] for release in releases if not release["draft"]}
    codes = {records[code]["release_tag"]: code for code in receipts
             if records[code]["release_tag"] in present}
    retained = registry.retained_codes(records, codes.values())
    android, windows, windows_test = [], [], []
    for release in releases:
        tag = release["tag_name"]
        if release["draft"]:
            continue
        version = WINDOWS_TAG.fullmatch(tag)
        if version:
            windows.append((tuple(map(int, version.groups())), release))
        elif test := WINDOWS_TEST_TAG.fullmatch(tag):
            windows_test.append((tuple(map(int, test.groups())), release))
        elif tag in registry.HISTORICAL_CODES:
            android.append((registry.HISTORICAL_CODES[tag], release))
        elif tag in codes and codes[tag] not in retained:
            android.append((codes[tag], release))
    by_age = {"key": lambda item: item[0]}
    old_windows = sorted(windows, **by_age)[:-registry.RETAINED_RELEASES]
    # Test (Nord) builds have their own window, so they never push out official ones.
    old_tests = sorted(windows_test, **by_age)[:-registry.RETAINED_RELEASES]
    return [release for _, release in sorted(android, **by_age) + old_windows + old_tests]


def delete_release(release_id: int) -> None:
    result = subprocess.run(
        ["gh", "api", "--method", "DELETE", f"repos/{registry.REPOSITORY}/releases/{release_id}"],
        capture_output=True, text=True, check=False)
    registry.require(result.returncode == 0, f"cannot delete release {release_id}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm", default="", help="exact comma-separated tags to delete")
    args = parser.parse_args(argv)
    confirmed = {tag.strip() for tag in args.confirm.split(",") if tag.strip()}
    try:
        api = registry.GitHub(registry.REPOSITORY).api
        # Refuse to touch anything while the registry is already inconsistent.
        registry.release_candidates(api)
        _baseline, records, _claims, receipts = registry.read_registry(api)
        plan = removable(records, receipts, api("releases?per_page=100", pages=True))
        for release in plan:
            size = sum(asset["size"] for asset in release["assets"])
            print(f"{release['tag_name']}\t{release['published_at']}\t{size / 1e6:.1f} MB")
        if not confirmed:
            print(f"DRY_RUN: {len(plan)} release(s) listed, nothing deleted")
            return 0
        registry.require(confirmed == {release["tag_name"] for release in plan},
                         "confirmed tags differ from the current list")
        for release in plan:
            delete_release(release["id"])
            print(f"DELETED {release['tag_name']}")
        registry.release_candidates(api)
    except (registry.RegistryError, OSError, ValueError, LookupError, TypeError) as exc:
        print(f"RELEASE_RETENTION_REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("RELEASE_RETENTION_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
