"""Issue #917: fallback copies of Worker releases on the Arena server, offline."""
import hashlib
import io
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import worker_release_mirror as m  # noqa: E402

SETUP = "AI.Chess.Arena.Worker_0.1.8_x64-setup.exe"


@pytest.fixture
def github(monkeypatch):
    """Published files by path; every download is recorded."""
    files, asked = {}, []

    def open_asset(path):
        asked.append(path)
        if path not in files:
            raise OSError(f"404 {path}")
        return io.BytesIO(files[path])

    monkeypatch.setattr(m, "open_asset", open_asset)
    monkeypatch.setattr(m.shutil, "disk_usage", lambda _root: type("Usage", (), {"free": 10 ** 12}))
    files["worker-windows-stable/latest.json"] = json.dumps({"platforms": {"windows-x86_64": {
        "url": f"{m.DOWNLOAD}worker-windows-v0.1.8/{SETUP}"}}}).encode()
    files[f"worker-windows-v0.1.8/{SETUP}"] = b"setup"
    files["worker-windows-v0.1.8/SHA256SUMS"] = f"{hashlib.sha256(b'setup').hexdigest()}  {SETUP}\n".encode()
    return files, asked


def publish(files, *tags):
    rows = []
    for tag in tags:
        data = tag.encode()
        files[f"{tag}/{tag}.apk"] = data
        rows.append({"release_tag": tag, "asset_name": f"{tag}.apk", "asset_size": len(data),
                     "signed_apk_sha256": hashlib.sha256(data).hexdigest()})
    files[f"worker-index/{m.CANDIDATES}"] = json.dumps({"candidates": rows}).encode()
    return rows


def run(root):
    return m.main(["--root", str(root)])


def names(root):
    return {path.name for path in root.iterdir()}


def test_copies_new_releases_once_and_keeps_three_plus_the_newest_per_channel(tmp_path, github):
    files, asked = github
    for tag in ("worker-v0.1.3-test.5", "worker-v0.1.8", "worker-v0.1.9", "worker-v0.1.10", "other"):
        (tmp_path / tag).mkdir()
    publish(files, "worker-v0.1.7", "worker-v0.1.9-test.1", "worker-v0.1.9-test.2", "worker-v0.1.12", "worker-v0.1.13")
    assert run(tmp_path) == 0
    # Newest three by number (0.1.10 > 0.1.9), and the newest pre-release.
    # Releases GitHub still has beyond that are not copied.
    kept = {"worker-v0.1.9-test.2", "worker-v0.1.10", "worker-v0.1.12", "worker-v0.1.13",
            "worker-windows-v0.1.8", "other", m.CANDIDATES, m.WINDOWS_MANIFEST}
    assert names(tmp_path) == kept
    copy = tmp_path / "worker-v0.1.13" / "worker-v0.1.13.apk"
    assert copy.read_bytes() == b"worker-v0.1.13" and copy.stat().st_mode & 0o777 == 0o644
    assert (tmp_path / m.CANDIDATES).read_bytes() == files[f"worker-index/{m.CANDIDATES}"]
    assert (tmp_path / m.WINDOWS_MANIFEST).read_bytes() == files["worker-windows-stable/latest.json"]
    asked.clear()
    assert run(tmp_path) == 0
    assert names(tmp_path) == kept
    assert not [path for path in asked if path.endswith((".apk", ".exe"))]


def test_renamed_android_tags_are_ordered_with_the_old_ones(tmp_path, github):
    for tag in ("worker-v0.1.17", "worker-v0.1.18"):
        (tmp_path / tag).mkdir()
    publish(github[0], "worker-v0.1.19", "worker-android-v0.1.20")
    assert run(tmp_path) == 0
    assert names(tmp_path) == {"worker-v0.1.18", "worker-v0.1.19", "worker-android-v0.1.20",
                               "worker-windows-v0.1.8", m.CANDIDATES, m.WINDOWS_MANIFEST}


@pytest.mark.parametrize("change", [
    {"signed_apk_sha256": "0" * 64}, {"asset_size": 3}, {"asset_size": 99}, {"asset_size": None, "signed_apk_sha256": "x"},
    {"asset_name": "../evil.apk"}, {"release_tag": "../worker-v0.1.13"}, {"release_tag": "worker-windows-v0.1.9"}])
def test_bad_android_data_copies_and_removes_nothing_but_windows_goes_on(tmp_path, github, change):
    files, _ = github
    old = [f"worker-v0.1.{n}" for n in range(5, 10)]
    for tag in old:
        (tmp_path / tag).mkdir()
    rows = publish(files, "worker-v0.1.13")
    rows[0].update(change)
    files[f"worker-index/{m.CANDIDATES}"] = json.dumps({"candidates": rows}).encode()
    assert run(tmp_path) == 1
    assert names(tmp_path) == {*old, "worker-windows-v0.1.8", m.WINDOWS_MANIFEST}


def test_offline_github_changes_nothing(tmp_path, github):
    github[0].clear()
    (tmp_path / "worker-v0.1.9").mkdir()
    assert run(tmp_path) == 1
    assert names(tmp_path) == {"worker-v0.1.9"}


def test_windows_manifest_never_points_at_a_missing_copy(tmp_path, github):
    publish(github[0], "worker-v0.1.13")
    github[0][f"worker-windows-v0.1.8/{SETUP}"] = b"changed"
    assert run(tmp_path) == 1
    assert names(tmp_path) == {"worker-v0.1.13", m.CANDIDATES}


def test_full_disk_stops_the_copy(tmp_path, github, monkeypatch):
    publish(github[0], "worker-v0.1.13")
    monkeypatch.setattr(m.shutil, "disk_usage", lambda _root: type("Usage", (), {"free": m.MIN_FREE}))
    assert run(tmp_path) == 1
    assert names(tmp_path) == set()


def test_script_and_app_use_the_same_server_and_service_has_few_rights():
    rust = (ROOT / "remote_worker_gui/src-tauri/src/android_update_download.rs").read_text(encoding="utf-8")
    assert 'MIRROR_PREFIX: &str = "https://apk.148-113-182-137.sslip.io/releases/"' in rust
    unit = (ROOT / "deploy/systemd/worker-release-mirror.service").read_text(encoding="utf-8")
    assert "User=worker-mirror" in unit and "ProtectSystem=strict" in unit
    assert re.findall(r"ReadWritePaths=(.*)", unit) == ["/var/www/arena-releases"]
    assert not re.search(r"(?i)token|secret|EnvironmentFile", unit)
