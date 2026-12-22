"""Issue #856: one index of the newest Worker releases, built offline from fixtures."""
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_index as m  # noqa: E402

NOW = dt.datetime(2026, 12, 21, 21, 0, tzinfo=dt.timezone.utc)
WORKFLOW = ROOT / ".github" / "workflows" / "worker-release-index.yml"


def release(tag, name, *, asset_id=1, digest="a" * 64, size=10, **extra):
    return {"tag_name": tag, "draft": False, "body": "opis", "published_at": "2026-12-21T16:03:48Z",
            "assets": [{"id": asset_id, "name": name, "size": size, "state": "uploaded",
                        "digest": f"sha256:{digest}"}], **extra}


def android(code, version, channel="Latest", digest="a" * 64):
    suffix = "" if channel == "Latest" else "-test.1"
    tag = f"worker-v{version}{suffix}"
    name = f"{tag}.apk"
    row = {"version_code": code, "version_name": version, "channel": channel, "release_tag": tag,
           "asset_name": name, "asset_id": code, "asset_size": 10, "signed_apk_sha256": digest,
           "package_id": m.registry.PACKAGE, "abi": "arm64-v8a",
           "certificate_sha256": m.registry.CERTIFICATE}
    return row, release(tag, name, asset_id=code, digest=digest)


def windows(version="0.1.8"):
    manifest = m.windows.build_manifest(version, "c2ln", "notatki", NOW)
    return manifest, release(f"worker-windows-v{version}", m.windows.asset_name(version))


def test_index_has_every_app_and_both_channels():
    rows, releases = zip(android(1012, "0.1.11", "Pre-release"), android(1011, "0.1.10"),
                         android(1010, "0.1.9"))
    manifest, setup = windows()
    index = m.build_index(rows, [*releases, setup], manifest, NOW)
    assert index["schema"] == 1 and index["generated_at"] == "2026-12-21T21:00:00Z"
    assert set(index["apps"]) == {"worker-android", "worker-windows", "worker-android-qwen4-test"}
    assert all(set(channels) == {"latest", "prerelease"} for channels in index["apps"].values())
    worker = index["apps"]["worker-android"]
    assert (worker["latest"]["version"], worker["latest"]["version_code"]) == ("0.1.10", 1011)
    assert worker["prerelease"]["version"] == "0.1.11"
    assert worker["latest"]["package"] == "pl.marvin.aichessarena.worker"
    assert worker["latest"]["files"][0]["url"] == \
        "https://github.com/MarVinPL/ai-chess-arena/releases/download/worker-v0.1.10/worker-v0.1.10.apk"
    desktop = index["apps"]["worker-windows"]["latest"]
    assert desktop["signing"] == {"type": "tauri-minisign", "value": "c2ln"}
    assert desktop["files"][0]["sha256"] == "a" * 64
    assert json.loads(m.render(index)) == index


def test_missing_releases_are_empty_channels():
    index = m.build_index([], [], None, NOW)
    assert all(channels == {"latest": None, "prerelease": None} for channels in index["apps"].values())


@pytest.mark.parametrize("field, value", [("id", 7), ("size", 11), ("digest", "sha256:" + "b" * 64),
                                          ("digest", None), ("state", "starter")])
def test_apk_that_differs_from_the_registry_is_refused(field, value):
    row, published = android(1011, "0.1.10")
    published["assets"][0][field] = value
    with pytest.raises(m.ReleaseIndexError):
        m.build_index([row], [published], None, NOW)


def test_windows_manifest_must_point_at_the_published_installer():
    manifest, setup = windows()
    with pytest.raises(m.ReleaseIndexError, match="draft"):
        m.build_index([], [setup | {"draft": True}], manifest, NOW)
    manifest["platforms"]["windows-x86_64"]["url"] = "https://example.test/setup.exe"
    with pytest.raises(m.ReleaseIndexError, match="unexpected file"):
        m.build_index([], [setup], manifest, NOW)


def test_deleted_windows_release_is_an_empty_channel():
    manifest, _setup = windows()
    index = m.build_index([], [], manifest, NOW)
    assert index["apps"]["worker-windows"] == {"latest": None, "prerelease": None}


def test_windows_manifest_is_read_from_the_stable_release():
    assert m.read_windows_manifest([], lambda _id: pytest.fail("no download expected")) is None
    stable = release("worker-windows-stable", "latest.json", asset_id=5)
    assert m.read_windows_manifest([stable], lambda asset_id: json.dumps({"id": asset_id})) == {"id": 5}


def test_refusal_leaves_no_file(tmp_path, monkeypatch):
    def fail(*_args, **_kwargs):
        raise m.registry.RegistryError("offline")
    monkeypatch.setattr(m.registry.GitHub, "api", fail)
    out = tmp_path / "index.json"
    assert m.main(["--out", str(out)]) == 1
    assert not out.exists()


def committed_test_release():
    return json.loads(m.TEST_RELEASE.read_text(encoding="utf-8"))


def test_test_apk_is_listed_without_its_address():
    index = m.build_index([], [], None, NOW, committed_test_release())
    app = index["apps"]["worker-android-qwen4-test"]
    assert app["latest"] is None
    assert app["prerelease"]["package"] == "pl.marvin.aichessarena.worker.nord"
    assert app["prerelease"]["files"][0]["url"] is None and app["prerelease"]["files"][0]["private"] is True


@pytest.mark.parametrize("change", [
    {"package": m.registry.PACKAGE},
    {"signing": {"type": "android-cert-sha256", "value": m.registry.CERTIFICATE}},
    {"version_code": 0},
    {"files": []},
    {"files": [committed_test_release()["files"][0] | {"url": "https://example.test/a.apk"}]},
])
def test_invalid_test_release_is_refused(change):
    with pytest.raises(m.ReleaseIndexError):
        m.build_index([], [], None, NOW, committed_test_release() | change)


def test_index_tag_is_not_android_release_history():
    assert not m.registry.is_android_worker_tag("worker-index")


def test_workflow_runs_only_from_main_and_has_no_secrets():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "pull_request" not in text and "secrets." not in text
    assert "github.ref == 'refs/heads/main'" in text
    assert "--prerelease --latest=false" in text
    for name in ("worker-android-trusted-release.yml", "worker-windows-update-signing.yml"):
        title = (WORKFLOW.parent / name).read_text(encoding="utf-8").splitlines()[0]
        assert f"- {title.removeprefix('name: ')}\n" in text
