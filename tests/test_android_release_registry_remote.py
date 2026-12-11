from importlib import import_module
from io import BytesIO
import json
from pathlib import Path
import re
import time
from types import SimpleNamespace
from unittest.mock import Mock

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest


ROOT = Path(__file__).resolve().parents[1]
PIN = "a" * 40
TARGET = "b" * 40
TAG_SHA = "c" * 40
URL = "https://arena.example/android-release-registry/v1/records"


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    service = import_module("android_release_registry_service")
    remote = import_module("android_release_registry_remote")
    return service, remote


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_authenticated_workflow_can_write_only_the_bound_record(monkeypatch, modules, signing_key, caplog):
    service, remote = modules
    monkeypatch.setenv("ANDROID_RELEASE_WRITER_WORKFLOW_SHA", PIN)
    monkeypatch.setenv("ANDROID_RELEASE_RULESET_ID", "42")
    monkeypatch.setenv("ANDROID_RELEASE_CREATION_RULESET_ID", "43")
    key = SimpleNamespace(key=signing_key.public_key())
    monkeypatch.setattr(service, "PyJWKClient",
                        lambda *args, **kwargs: Mock(get_signing_key_from_jwt=Mock(return_value=key)))
    audit = Mock()
    monkeypatch.setattr(service, "verify_registry_rulesets", audit)
    monkeypatch.setattr(service, "service_credential", lambda name: Path(name))
    monkeypatch.setattr(service, "ruleset_reader", lambda path: Mock())
    recorded = Mock(return_value=({"tag": "android-release-code/1005", "sha": TAG_SHA},
                                  {"ref": "refs/tags/android-release-code/1005", "object": {"sha": TAG_SHA}}))
    monkeypatch.setattr(service, "create_record", recorded)
    app = service.create_app()
    record = {"schema": 1, "version_code": 1005}
    body = remote.encode_record("built-1005", TARGET, record)
    now = int(time.time())
    claims = {
        "iss": service.ISSUER, "aud": remote.audience(body),
        "iat": now - 1, "nbf": now - 1, "exp": now + 60,
        "repository": service.REPOSITORY, "repository_id": str(service.REPOSITORY_ID),
        "repository_owner_id": "5693770", "ref": "refs/heads/main",
        "event_name": "workflow_dispatch", "workflow_ref": service.TRUSTED_WORKFLOW,
        "workflow_sha": PIN, "sha": PIN, "runner_environment": "github-hosted",
    }

    def request(payload, token):
        start = Mock()
        response, = app({
            "PATH_INFO": remote.WRITE_PATH, "REQUEST_METHOD": "POST",
            "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(payload)),
            "HTTP_AUTHORIZATION": "Bearer " + token, "wsgi.input": BytesIO(payload),
        }, start)
        return start.call_args.args[0], json.loads(response)

    token = jwt.encode(claims, signing_key, algorithm="RS256")
    changed = remote.encode_record("1006", TARGET, record | {"version_code": 1006})
    assert request(changed, token)[0] == "401 Unauthorized"
    for override in (
        {"event_name": "pull_request"}, {"runner_environment": "self-hosted"},
        {"workflow_sha": TARGET}, {"ref": "refs/heads/feature"}, {"exp": now - 1},
    ):
        rejected = jwt.encode(claims | override, signing_key, algorithm="RS256")
        assert request(body, rejected)[0] == "401 Unauthorized"
    unsigned = jwt.encode(claims, key="", algorithm="none")
    assert request(body, unsigned)[0] == "401 Unauthorized"
    for invalid_key in ("baseline", "1005", "windows-release-code/1005", "published-1006"):
        bad_body = remote.encode_record(invalid_key, TARGET, record)
        signed = jwt.encode(claims | {"aud": remote.audience(bad_body)}, signing_key, algorithm="RS256")
        assert request(bad_body, signed)[0] == "400 Bad Request"
    recorded.assert_not_called()
    audit.assert_not_called()

    # Even a valid synthetic token for the exact current writer cannot activate schema 3.
    source = {
        "pr": "42", "source_sha": TARGET, "workflow_sha": PIN,
        "version": "0.1.4", "channel": "Pre-release", "sequence": "6",
        "release_tag": "worker-v0.1.4-test.6",
    }
    candidate = {
        "schema": 3, "version_code": 1006, "revision": 1, **source,
        "source_kind": "pr-head", "source_policy_version": 1,
        "source_authorization": {
            "repository": service.REPOSITORY, "pr": "42",
            "source_sha": TARGET, "workflow_sha": PIN,
            "workflow_ref": service.TRUSTED_WORKFLOW,
            "run_id": 41, "run_attempt": 2, "job_id": 51,
        },
    }
    pending = remote.encode_record("allocation-1", TARGET, candidate)
    pending_claims = claims | {"aud": remote.audience(pending)}
    assert request(pending, jwt.encode(pending_claims, signing_key, algorithm="RS256"))[0] == "400 Bad Request"
    for override in (
        {"workflow_sha": TARGET, "sha": TARGET},
        {"workflow_ref": "foreign/workflow@refs/heads/main"},
        {"repository": "foreign/repo"},
    ):
        wrong = jwt.encode(pending_claims | override, signing_key, algorithm="RS256")
        assert request(pending, wrong)[0] == "401 Unauthorized"
    recorded.assert_not_called()
    audit.assert_not_called()

    audit.side_effect = service.RegistryError("creation ruleset is disabled")
    assert request(body, token)[0] == "502 Bad Gateway"
    recorded.assert_not_called()
    audit.side_effect = None
    status, payload = request(body, token)
    assert status == "201 Created"
    assert payload["ref"]["object"]["sha"] == TAG_SHA
    assert recorded.call_args.args[1:] == ("built-1005", TARGET, record)

    intent = remote.encode_record("sign-intent-123-1005", TARGET,
                                  {"schema": 2, "version_code": 1005, "run_id": "123",
                                   "operation_id": "d" * 64, "fingerprint": "e" * 64})
    intent_claims = claims | {"aud": remote.audience(intent)}
    recorded.reset_mock()
    wrong_run = jwt.encode(intent_claims | {"run_id": "456"}, signing_key, algorithm="RS256")
    assert request(intent, wrong_run)[0] == "401 Unauthorized"
    recorded.assert_not_called()
    same_run = jwt.encode(intent_claims | {"run_id": "123"}, signing_key, algorithm="RS256")
    assert request(intent, same_run)[0] == "201 Created"
    assert recorded.call_args.args[1] == "sign-intent-123-1005"

    identity = {"pr": "42", "source_sha": TARGET, "workflow_sha": PIN, "version": "0.1.4",
                "channel": "Pre-release", "sequence": "6", "release_tag": "worker-v0.1.4-test.6"}
    allocation = remote.encode_record("allocation-1", TARGET,
                                       {"schema": 2, "version_code": 1006, "revision": 1, **identity})
    allocation_token = jwt.encode(claims | {"aud": remote.audience(allocation)}, signing_key, algorithm="RS256")
    assert request(allocation, allocation_token)[0] == "201 Created"
    assert recorded.call_args.args[1] == "allocation-1"
    clearance = remote.encode_record(f"op-{'d' * 64}-reusable-1006", TARGET,
                                      {"schema": 2, "version_code": 1006, "evidence_sha": PIN})
    clearance_token = jwt.encode(claims | {"aud": remote.audience(clearance)}, signing_key, algorithm="RS256")
    assert request(clearance, clearance_token)[0] == "400 Bad Request"

    for kind, fields in (
        ("publish", {"recovery": {"source_sha": TARGET, "workflow_sha": PIN, "tag_sha": TARGET}}),
        ("published", {"recovery_workflow_sha": PIN}),
    ):
        key = f"op-{'d' * 64}-{kind}-1006"
        anchored = {"schema": 2, "version_code": 1006, **fields}
        good = remote.encode_record(key, PIN, anchored)
        good_token = jwt.encode(claims | {"aud": remote.audience(good)}, signing_key, algorithm="RS256")
        assert request(good, good_token)[0] == "201 Created"
        foreign = {"recovery": fields["recovery"] | {"workflow_sha": TARGET}} if kind == "publish" else {
            "recovery_workflow_sha": TARGET}
        bad = remote.encode_record(key, TARGET, anchored | foreign)
        bad_token = jwt.encode(claims | {"aud": remote.audience(bad)}, signing_key, algorithm="RS256")
        assert request(bad, bad_token)[0] == "401 Unauthorized"

    recorded.side_effect = service.RegistryGitHubHTTPError("repos/owner/repo/git/refs", 403)
    assert request(body, token)[0] == "502 Bad Gateway"
    assert "create-reference failed: GitHub HTTP 403" in caplog.text


def test_operator_credential_is_only_used_to_read_rulesets(monkeypatch, modules, tmp_path):
    service, _ = modules
    secret = tmp_path / "audit"
    secret.write_text("synthetic-token\n")
    run = Mock(return_value=SimpleNamespace(stdout='{"id":42}'))
    monkeypatch.setattr(service.subprocess, "run", run)
    read = service.ruleset_reader(secret)
    with pytest.raises(service.RegistryError, match="audit route"):
        read("git/refs")
    run.assert_not_called()
    assert read("rulesets/42") == {"id": 42}
    assert run.call_args.args[0] == [
        "/usr/bin/gh", "api", "--method", "GET",
        f"repos/{service.REPOSITORY}/rulesets/42",
    ]
    assert run.call_args.kwargs["env"]["GH_TOKEN"] == "synthetic-token"


def test_service_refuses_to_start_without_systemd_credentials(monkeypatch, modules):
    service, _ = modules
    monkeypatch.setenv("ANDROID_RELEASE_WRITER_WORKFLOW_SHA", PIN)
    monkeypatch.setenv("ANDROID_RELEASE_RULESET_ID", "42")
    monkeypatch.setenv("ANDROID_RELEASE_CREATION_RULESET_ID", "43")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    with pytest.raises(KeyError, match="CREDENTIALS_DIRECTORY"):
        service.create_app()


def test_registry_client_uses_one_request_for_a_tag_pair(monkeypatch, modules):
    _, remote = modules
    token = Mock(return_value="oidc-fixture-token")
    monkeypatch.setattr(remote, "_oidc_token", token)
    tag = "android-release-code/1005"
    ref = {"ref": f"refs/tags/{tag}", "object": {"sha": TAG_SHA}}
    request = Mock(return_value={"tag": {"tag": tag, "sha": TAG_SHA}, "ref": ref})
    monkeypatch.setattr(remote, "_request_json", request)
    writer = remote.RemoteRegistryWriter(URL)
    assert writer.write("git/tags", {"tag": tag, "object": TARGET,
                                     "message": '{"schema":1,"version_code":1005}'})["sha"] == TAG_SHA
    assert writer.write("git/refs", {"ref": ref["ref"], "sha": TAG_SHA}) == ref
    request.assert_called_once()
    actual = request.call_args.args[0]
    assert actual.get_method() == "POST"
    token.assert_called_once_with(remote.audience(actual.data))
    with pytest.raises(ValueError):
        writer.write("git/refs", {"ref": ref["ref"], "sha": TAG_SHA})


def test_workflow_uses_oidc_for_every_write_but_not_build_sign_or_readback():
    path = ROOT / ".github/workflows/worker-android-trusted-release.yml"
    workflow = path.read_text().split("\njobs:\n", 1)[1]
    jobs = {chunk.split(":", 1)[0].strip(): chunk
            for chunk in re.split(r"(?m)(?=^  [a-z_]+:\n)", workflow) if chunk}
    writable = {"reserve", "attest", "publish", "reconcile", "abandon", "recover_signed"}
    assert {name for name, job in jobs.items() if "id-token: write" in job} == writable
    writes = r'(?:reserve|attest|record-signed|claim-publication|reconcile-publication|abandon|claim-recovered-publication)'
    calls = re.findall(r'android_release_registry\.py" ' + writes + r'[^\n]*', workflow)
    assert len(calls) == 9
    assert all(" --remote-writes" in call for call in calls)
    assert "attest --remote-writes --record-signing-intent" in jobs["attest"]
    assert jobs["sign"].index("verify-attestation --require-signing-intent") < jobs["sign"].index("KEYSTORE_B64:")
    assert {name for name, job in jobs.items() if "contents: write" in job} == {"publish", "recover_signed"}


def test_schema3_allocation_is_not_accepted_by_current_writer(modules):
    service, _ = modules
    registry = import_module("android_release_registry")
    request = registry.release_identity("623", TARGET, PIN, "0.1.4", "Pre-release", "6")
    record = {
        "schema": 3, "version_code": 1005, "revision": 1, **request,
        "source_kind": "pr-head", "source_policy_version": 1,
        "source_authorization": {
            "repository": registry.REPOSITORY, "pr": request["pr"],
            "source_sha": TARGET, "workflow_sha": PIN,
            "workflow_ref": registry.SOURCE_WORKFLOW_REF,
            "run_id": 41, "run_attempt": 2, "job_id": 51,
        },
    }
    body = json.dumps({"key": "allocation-1", "target": TARGET, "record": record}).encode()
    with pytest.raises(ValueError, match="invalid registry record"):
        service.parse_record(body)
