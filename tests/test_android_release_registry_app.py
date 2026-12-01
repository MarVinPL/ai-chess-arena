from unittest.mock import Mock

import pytest

from tools import android_release_registry as registry
from tools import android_release_registry_app as app


SOURCE = "1" * 40
TAG_SHA = "2" * 40
APP_TOKEN = "fixture-token"
TAG_PATH = f"repos/{app.REPOSITORY}/git/tags"
REF_PATH = f"repos/{app.REPOSITORY}/git/refs"
INSTALLATION_PATH = f"app/installations/{app.INSTALLATION_ID}/access_tokens"


@pytest.fixture
def github(monkeypatch):
    grant = {
        "token": APP_TOKEN,
        "permissions": {"contents": "write", "metadata": "read"},
        "repositories": [{"id": app.REPOSITORY_ID, "full_name": app.REPOSITORY}],
    }

    def respond(path, bearer, body):
        if path == INSTALLATION_PATH:
            assert bearer == "fixture-jwt"
            assert body == {"repository_ids": [app.REPOSITORY_ID], "permissions": app.PERMISSIONS}
            return grant
        assert bearer == APP_TOKEN
        if path == TAG_PATH:
            return {"tag": body["tag"], "sha": TAG_SHA}
        assert path == REF_PATH
        return {"ref": body["ref"], "object": {"sha": body["sha"]}}

    signer = Mock(return_value="fixture-jwt")
    post = Mock(side_effect=respond)
    monkeypatch.setattr(app, "_app_jwt", signer)
    monkeypatch.setattr(app, "_github_post", post)
    return grant, post, signer


def test_registry_record_uses_app_for_both_writes(github):
    _, post, signer = github
    api = registry.GitHub(app.REPOSITORY, app_writer=app.RegistryAppWriter(5999577)).api
    registry.create_record(api, "baseline", SOURCE, {"schema": 1})
    signer.assert_called_once_with(5999577, None)
    assert [entry.args[0] for entry in post.call_args_list] == [INSTALLATION_PATH, TAG_PATH, REF_PATH]
    assert post.call_args.args[2] == {"ref": "refs/tags/android-release-code/baseline", "sha": TAG_SHA}


@pytest.mark.parametrize(("route", "tag"), [
    ("releases", "android-release-code/1005"),
    ("git/refs", "android-release-code/1005"),
    ("git/tags", "worker-v0.1.4"),
    ("git/tags", "windows-release-code/1005"),
    ("git/tags", "macos-release-code/1005"),
    ("git/tags", "android-release-code/1005/extra"),
])
def test_app_writer_rejects_other_routes_and_namespaces_before_signing(github, route, tag):
    _, post, signer = github
    writer = app.RegistryAppWriter(5999577)
    with pytest.raises(ValueError):
        writer.write(route, {"tag": tag, "type": "commit", "object": SOURCE, "message": "{}"})
    post.assert_not_called()
    signer.assert_not_called()


@pytest.mark.parametrize("ref", [
    "refs/heads/main", "refs/tags/android-release-code/1006",
])
def test_app_writer_rejects_mismatched_ref_and_consumes_pending_grant(github, ref):
    _, post, _ = github
    writer = app.RegistryAppWriter(5999577)
    writer.write("git/tags", {"tag": f"{app.TAG_PREFIX}1005", "type": "commit",
                              "object": SOURCE, "message": "{}"})
    with pytest.raises(ValueError):
        writer.write("git/refs", {"ref": ref, "sha": TAG_SHA})
    with pytest.raises(ValueError):
        writer.write("git/refs", {"ref": "refs/tags/android-release-code/1005", "sha": TAG_SHA})
    assert [entry.args[0] for entry in post.call_args_list] == [INSTALLATION_PATH, TAG_PATH]


@pytest.mark.parametrize("override", [
    {"permissions": {"contents": "write", "metadata": "read", "workflows": "write"}},
    {"repositories": []},
    {"repositories": [{"id": app.REPOSITORY_ID + 1, "full_name": app.REPOSITORY}]},
])
def test_bad_token_scope_blocks_writes_without_gh_fallback(monkeypatch, github, override):
    grant, post, _ = github
    grant.update(override)
    fallback = Mock(side_effect=AssertionError("unexpected gh fallback"))
    monkeypatch.setattr(registry.subprocess, "run", fallback)
    api = registry.GitHub(app.REPOSITORY, app_writer=app.RegistryAppWriter(5999577)).api
    with pytest.raises(registry.RegistryError, match="token scope"):
        registry.create_record(api, "1005", SOURCE, {"schema": 1})
    assert [entry.args[0] for entry in post.call_args_list] == [INSTALLATION_PATH]
    fallback.assert_not_called()


def test_app_mode_preserves_operator_credentials_for_reads(monkeypatch, github):
    _, post, _ = github
    run = Mock(return_value=Mock(returncode=0, stdout='{"id": 42}'))
    monkeypatch.setattr(registry.subprocess, "run", run)
    api = registry.GitHub(app.REPOSITORY, app_writer=app.RegistryAppWriter(5999577)).api
    assert api("rulesets/42") == {"id": 42}
    assert run.call_args.args[0] == ["gh", "api", f"repos/{app.REPOSITORY}/rulesets/42"]
    post.assert_not_called()


def test_migration_ref_is_available_only_to_local_app_writer(github):
    _, post, _ = github
    key = registry.MIGRATION_KEY
    source = registry.MIGRATION_SOURCE
    body = {"tag": app.TAG_PREFIX + key, "object": source,
            "message": "{}", "type": "commit"}
    service_writer = app.RegistryAppWriter(5999577, key_path="/run/example/github-app.pem")
    with pytest.raises(ValueError, match="invalid annotated registry tag"):
        service_writer.write("git/tags", body)
    post.assert_not_called()

    local_writer = app.RegistryAppWriter(5999577)
    api = registry.GitHub(app.REPOSITORY, app_writer=local_writer).api
    registry.create_record(api, key, source, registry.migration_record())
    assert post.call_args.args[2] == {"ref": registry.PREFIX + key, "sha": TAG_SHA}
