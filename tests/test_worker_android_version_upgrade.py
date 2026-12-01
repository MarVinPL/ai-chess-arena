"""Worker source versions agree and staged updates require a higher Android versionCode."""
import json
import re
import tomllib
from pathlib import Path

from tools.android_release_registry import VERSION

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"


def test_worker_app_version_is_consistent_in_source_and_locks():
    tauri = json.loads((ROOT / "src-tauri/tauri.conf.json").read_text())
    package = json.loads((ROOT / "package.json").read_text())
    lock = json.loads((ROOT / "package-lock.json").read_text())
    manifest = tomllib.loads((ROOT / "src-tauri/Cargo.toml").read_text())
    cargo_lock = tomllib.loads((ROOT / "src-tauri/Cargo.lock").read_text())
    version = tauri["version"]
    assert re.fullmatch(VERSION, version)
    assert package["version"] == version
    assert lock["version"] == lock["packages"][""]["version"] == version
    assert manifest["package"]["version"] == version
    packages = [row for row in cargo_lock["package"] if row["name"] == "ai-chess-arena-worker"]
    assert len(packages) == 1 and packages[0]["version"] == version


def test_staged_update_requires_higher_android_version_code():
    gate = (ROOT / "src-tauri/src/android_update_identity.rs").read_text()
    assert "candidate.long_version_code <= installed.long_version_code" in gate
    # Real Android versionCode is verified with aapt after CI builds the APK.
