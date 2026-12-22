"""Issue #856: old Worker releases can go, the retained ones stay mandatory."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
import worker_release_retention as m  # noqa: E402
from test_android_release_registry import (  # noqa: E402
    WORKFLOW, initialized, prepare_claimed_release, registry)

WORKFLOW_FILE = ROOT / ".github" / "workflows" / "worker-release-retention.yml"


@pytest.fixture
def published(tmp_path):
    """Five Latest releases, newest 0.1.8, and one older Pre-release."""
    api = initialized()
    plan = [("0.1.4", "Pre-release")] + [(f"0.1.{n}", "Latest") for n in range(4, 9)]
    for index, (version, channel) in enumerate(plan):
        operation = registry.release_identity("511", WORKFLOW, WORKFLOW, version, channel, "1")
        code = prepare_claimed_release(api, operation, tmp_path, release_id=81 + index)
        registry.reconcile_publication(api, operation, code)
    for release in api.releases:
        release |= {"assets": [{"size": 5}], "published_at": "2026-12-21T00:00:00Z"}
    return api


def drop(api, *tags):
    api.releases = [release for release in api.releases if release["tag_name"] not in tags]


def versions(api):
    return [(row["channel"], row["version_name"]) for row in registry.release_candidates(api)]


def names(api):
    _, records, _, receipts = registry.read_registry(api)
    return [release["tag_name"] for release in m.removable(records, receipts, api.releases)]


def test_registry_accepts_missing_old_releases(published):
    assert len(versions(published)) == 6
    drop(published, "worker-v0.1.4", "worker-v0.1.5")
    assert versions(published) == [("Pre-release", "0.1.4"), ("Latest", "0.1.6"),
                                   ("Latest", "0.1.7"), ("Latest", "0.1.8")]


def test_deleted_newest_release_falls_back_to_the_previous_one(published):
    drop(published, "worker-v0.1.8")
    assert versions(published)[-1] == ("Latest", "0.1.7")
    # Two existing releases are kept, not two registered ones.
    assert names(published) == ["worker-v0.1.4", "worker-v0.1.5"]


def test_emptied_channel_leaves_the_other_one(published):
    drop(published, "worker-v0.1.4-test.1")
    assert {channel for channel, _ in versions(published)} == {"Latest"}


def test_all_releases_deleted_is_a_verified_empty_list(published):
    published.releases.clear()
    assert versions(published) == []


def test_changed_release_still_fails_closed(published):
    published.published_assets[86][0]["id"] += 500
    with pytest.raises(registry.RegistryError):
        registry.release_candidates(published)


def test_only_old_worker_releases_are_listed(published):
    others = ["worker-v0.1.3-test.5", "worker-index", "worker-windows-stable", "issue-190-lora-v1",
              *(f"worker-windows-v0.1.{n}" for n in (10, 8, 9, 7))]
    published.releases += [{"tag_name": tag, "draft": False} for tag in others]
    published.releases.append({"tag_name": "worker-windows-v0.1.1", "draft": True})
    assert names(published) == ["worker-v0.1.3-test.5", "worker-v0.1.4", "worker-v0.1.5",
                                "worker-v0.1.6", "worker-windows-v0.1.7", "worker-windows-v0.1.8"]


@pytest.fixture
def run(published, monkeypatch):
    deleted = []

    def delete(release_id):
        deleted.append(release_id)
        published.releases = [release for release in published.releases if release["id"] != release_id]

    monkeypatch.setattr(registry.GitHub, "api", lambda _self, route, **kw: published(route, **kw))
    monkeypatch.setattr(m, "delete_release", delete)
    return lambda *args: (m.main(list(args)), deleted)


def test_default_only_lists(run, capsys):
    assert run() == (0, [])
    assert "nothing deleted" in capsys.readouterr().out


@pytest.mark.parametrize("tags", ["worker-v0.1.4", "worker-v0.1.4,worker-v0.1.5,worker-v0.1.6,worker-v0.1.8"])
def test_other_list_than_the_plan_deletes_nothing(run, tags):
    assert run("--confirm", tags) == (1, [])


def test_exact_list_is_deleted_and_registry_stays_valid(run, published):
    assert run("--confirm", "worker-v0.1.4, worker-v0.1.5, worker-v0.1.6") == (0, [82, 83, 84])
    assert versions(published)[-1] == ("Latest", "0.1.8")
    assert run() == (0, [82, 83, 84])


def test_workflow_is_manual_main_only_and_lists_by_default():
    text = WORKFLOW_FILE.read_text(encoding="utf-8")
    trigger = text.split("permissions:")[0]
    assert "workflow_dispatch:" in trigger and "schedule" not in trigger and "pull_request" not in trigger
    assert "github.ref == 'refs/heads/main'" in text and "secrets." not in text
    assert "default: ''" in trigger
    assert "group: worker-android-trusted-release" in text


def test_windows_test_tags_have_their_own_pattern():
    assert m.WINDOWS_TEST_TAG.fullmatch("worker-windows-v0.1.17-test.16")
    assert not m.WINDOWS_TAG.fullmatch("worker-windows-v0.1.17-test.16")
    assert not m.WINDOWS_TEST_TAG.fullmatch("worker-windows-v0.1.17")
