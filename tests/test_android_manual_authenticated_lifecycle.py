"""APK-5C isolation: synthetic identity provider, artifacts, and journal.

No real tokens, APK signer, release API, writer service or network are used.
The existing JWT verifier and build-evidence verifier are exercised with
ephemeral test keys and independently pinned fixture observations.
"""
from copy import deepcopy
from hashlib import sha256
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import jwt
import pytest

from tools import android_release_fingerprint as fp
from tools import android_release_registry as registry
from test_android_release_fingerprint import evidence as build_evidence
from test_android_release_registry_remote import modules, signing_key
from test_android_manual_ci_evidence import FakeManualCI, request
from test_android_manual_write_lifecycle import (
    SyntheticAuthority, IsolatedLifecycle, digest,
)
from test_android_release_registry import initialized


def actor(request, run, attempt, job, *, workflow_sha=None):
    return {"repository": registry.REPOSITORY, "workflow_ref": registry.SOURCE_WORKFLOW_REF,
            "workflow_sha": workflow_sha or request["workflow_sha"], "run_id": run,
            "run_attempt": attempt, "job_id": job}


def add_trusted_origins(ci, source):
    path = ".github/workflows/worker-android-trusted-release.yml"
    repo = registry.REPOSITORY
    ci.data["actions/workflows/worker-android-trusted-release.yml"] = {"id": 77, "path": path}
    for run, attempt, jobs in (
        (31, 1, [(35, "reserve", ("Reserve an Android versionCode for the exact source",))]),
        (41, 2, [(49, "build", (
            "Compile Android Worker in an untrusted job WITHOUT secrets",
            "Verify unsigned-by-original APK identity and make content-addressed artifact")),
                 (50, "attest", ("Independently verify build APK before attestation",
                                 "Record independently verified build evidence")),
                 (51, "sign", ("Verify immutable attestation before accessing signing secrets",
                               registry.SIGNING_STEP,
                               "Independently verify original signature, version and provenance"))]),
    ):
        route = f"actions/runs/{run}/attempts/{attempt}"
        ci.data[route] = {"id": run, "run_attempt": attempt, "workflow_id": 77,
                          "path": path, "event": "workflow_dispatch", "head_branch": "main",
                          "head_sha": source, "repository": {"full_name": repo},
                          "head_repository": {"full_name": repo},
                          "status": "completed", "conclusion": "success"}
        ci.data[route + "/jobs?per_page=100"] = {"total_count": len(jobs), "jobs": [
            {"id": job, "name": name, "run_id": run, "run_attempt": attempt,
             "head_sha": source, "head_branch": "main", "status": "completed",
             "conclusion": "success", "labels": ["ubuntu-24.04"],
             "runner_name": "GitHub Actions 1",
             "steps": [{"name": step, "status": "completed", "conclusion": "success"}
                       for step in steps]} for job, name, steps in jobs]}
    ci.data["actions/artifacts/61"] = {
        "id": 61, "name": registry.SIGNED_ARTIFACT, "expired": False, "size_in_bytes": 1000,
        "workflow_run": {"id": 41, "head_sha": source}}


class IsolatedAuthenticatedGate:
    """Only public test key and independent role catalog at the execution boundary."""

    def __init__(self, base, roles, service, remote, public_key):
        self.base, self.roles, self.service, self.remote = base, deepcopy(roles), service, remote
        self.jwks = Mock(get_signing_key_from_jwt=Mock(return_value=SimpleNamespace(key=public_key)))
        self.admitted_build = None

    def require(self, phase, who, plan, token):
        registry.require(self.roles.get(phase) == who, "independent role identity differs")
        body = self.remote.encode_record(plan["key"], plan["target"], plan["record"])
        claims = self.service.verify_identity(token, body, who["workflow_sha"], self.jwks)
        # These explicit phase/job claims are synthetic fixture claims, not
        # an assertion that real GitHub OIDC provides a numeric job ID.
        registry.require(all(claims.get(k) == v for k, v in {
            "run_id": str(who["run_id"]), "run_attempt": str(who["run_attempt"]),
            "synthetic_job_id": str(who["job_id"]), "synthetic_phase": phase,
        }.items()), "authenticated phase or job identity differs")
        registry.require(self.base.authority.check(self.base.operation, phase, who, plan),
                         "independent synthetic approval missing or revoked")

    def model(self, who):
        base = self.base
        return IsolatedLifecycle(base.journal, base.ci, base.authority, base.request, base.code, who)

    def start_build(self, approved, token, build, *, before_build=lambda: None):
        model = self.base
        who = self.roles["build-admission"]
        plan = registry.plan_manual_build_admission(model.read, model.request, model.code)
        registry.require(digest(plan) == digest(approved), "approved build admission changed")
        self.require("build-admission", who, plan, token)
        before_build()
        current = registry.plan_manual_build_admission(model.read, model.request, model.code)
        registry.require(digest(current) == digest(plan), "build admission changed")
        self.require("build-admission", who, current, token)
        model.main_is_current()
        registry.require(self.admitted_build is None, "build already admitted in this session")
        directory = build()
        model.main_is_current()
        self.require("build-admission", who, current, token)
        self.admitted_build = directory
        return directory

    def record_built(self, directory, record, token):
        registry.require(self.admitted_build == directory and directory is not None,
                         "missing same-session build admission")
        actual = fp.file_digest(directory / "worker-untrusted-debug.apk")
        manifest_path = directory / "BUILD-EVIDENCE.json"
        registry.require(manifest_path.is_file() and not manifest_path.is_symlink()
                         and 0 < manifest_path.stat().st_size <= 1048576,
                         "missing or unsafe build manifest")
        manifest = registry.strict_json(manifest_path.read_text())
        registry.require(actual == record["unsigned_sha256"]
                         and fp.build_fingerprint(manifest) == record["build_fingerprint"],
                         "built bytes differ")
        return self._write_stage("built", record, token)

    def _write_stage(self, phase, record, token):
        who = self.roles[phase]
        model = self.model(who)
        plan = (registry.plan_manual_sign_intent(model.read, model.request, model.code, record["run_id"])
                if phase == "intent" else
                registry.plan_manual_stage(model.read, model.request, model.code, phase, record))
        self.require(phase, who, plan, token)
        original = model.require_authorized

        def fresh_authorization(current_phase, current_plan):
            self.require(current_phase, who, current_plan, token)
            original(current_phase, current_plan)

        # The isolated journal adapter checks this immediately before and
        # after its write, not just before doing CI/source qualification.
        model.require_authorized = fresh_authorization
        return model.write_stage(phase, record)

    def attest(self, directory, trusted, record, token):
        model = self.base
        # Observe immutable built stage, not a builder-supplied approval.
        _, stages, _ = registry.manual_write_plan_context(model.read, model.request, model.code)
        built = stages["built"][0]
        registry.require(self.roles["verified"]["job_id"] != self.roles["built"]["job_id"],
                         "attester is not independent")
        registry.require(fp.file_digest(directory / "worker-untrusted-debug.apk")
                         == built["unsigned_sha256"] == trusted["unsigned_sha256"],
                         "independent unsigned digest differs")
        observed = fp.verify_build_evidence(directory / "BUILD-EVIDENCE.json", **trusted["fingerprint_args"])
        registry.require(observed == built["build_fingerprint"] == record["build_fingerprint"],
                         "independent build fingerprint differs")
        registry.require(record == {**built, "stage": "verified"}, "attestation changes build evidence")
        return self._write_stage("verified", record, token)

    def verify_signed(self, directory, observed, record, token):
        model = self.base
        _, stages, intents = registry.manual_write_plan_context(model.read, model.request, model.code)
        verified = stages["verified"][0]
        origin = registry.verify_manual_signed_origin(model.read, model.request, record)
        who = self.roles["signed"]
        registry.require((origin["run_id"], origin["run_attempt"], origin["job_id"])
                         == (who["run_id"], who["run_attempt"], who["job_id"]),
                         "signed observation origin differs")
        registry.require((model.code, str(origin["run_id"])) in intents,
                         "missing original signing intent")
        apk = directory / "worker-arm64.apk"
        provenance = directory / "PROVENANCE.txt"
        sums = directory / "SHA256SUMS"
        registry.require(directory.is_dir() and not directory.is_symlink()
                         and {p.name for p in directory.iterdir()}
                         == {"worker-arm64.apk", "PROVENANCE.txt", "SHA256SUMS"},
                         "unexpected signed files")
        registry.require(sums.is_file() and not sums.is_symlink() and sums.stat().st_size <= 256,
                         "unsafe signed checksum")
        expected = {
            "certificate": registry.CERTIFICATE, "signature_verified": True,
            "package": registry.PACKAGE, "abi": "arm64-v8a",
            "version_code": model.code, "version_name": model.request["version"],
            "zipalign": True, "backup_disabled": True,
            "native_libs": ["arena_llama_bridge", "ggml", "ggml-base", "ggml-cpu-android_armv8.0_1", "ggml-cpu-android_armv8.2_1", "ggml-cpu-android_armv8.2_2", "ggml-cpu-android_armv8.6_1", "llama"],
            "sha256": fp.file_digest(apk), "size": apk.stat().st_size,
        }
        registry.require(isinstance(observed, dict) and observed.keys() == expected.keys()
                         and all(type(observed[k]) is type(v) and observed[k] == v
                                 for k, v in expected.items())
                         and 0 < expected["size"] < 209715200,
                         "independent signed APK observation differs")
        registry.require(record["signed_sha256"] == expected["sha256"]
                         and record["provenance_sha256"] == fp.file_digest(provenance)
                         and record["build_fingerprint"] == verified["build_fingerprint"]
                         and sums.read_text() == record["signed_sha256"] + "  worker-arm64.apk\n",
                         "signed bytes or fingerprint differ")
        registry.require(provenance.read_text() == provenance_text(model, record),
                         "signed provenance differs")
        return self._write_stage("signed", record, token)

    def recover(self, directory, approved, token, *, before_recheck=lambda: None):
        model = self.base
        # No re-use of a historical claim ACK, including an uncertain attempt.
        _, _, claims, receipts = registry.read_registry(model.read)
        if model.operation in model.authority.attempted or model.code in claims or model.code in receipts:
            return {"decision": "RECONCILE", "release_authorized": False}
        who = self.roles["recovery"]
        plan = registry.plan_manual_recovery(model.read, model.request, model.code,
                                             directory, who["workflow_sha"])
        registry.require(digest(plan) == digest(approved), "approved recovery differs")
        self.require("recovery", who, plan, token)
        before_recheck()
        current = registry.plan_manual_recovery(model.read, model.request, model.code,
                                                directory, who["workflow_sha"])
        registry.require(digest(current) == digest(plan), "recovery evidence changed")
        self.require("recovery", who, current, token)
        if model.operation in model.authority.attempted:
            return {"decision": "RECONCILE", "release_authorized": False}
        return {"decision": "RECOVERED_BYTES_VERIFIED", "operation_id": model.operation,
                "signed_evidence": current["record"]["signed_evidence"],
                "release_authorized": False, "writer_activation": "HOLD"}


def provenance_text(model, record):
    request = model.request
    return "\n".join((
        f"Source PR: {request['pr']}", f"Source SHA: {request['source_sha']}",
        f"Version: {request['version']} ({model.code})", f"Channel: {request['channel']}",
        f"Certificate SHA-256: {registry.CERTIFICATE}",
        f"Unsigned APK SHA-256: {record['unsigned_sha256']}",
        f"Signed APK SHA-256: {record['signed_sha256']}", "ABI: arm64-v8a",
        f"Workflow run: {record['sign_origin']['run_id']}",
        f"Workflow SHA: {request['workflow_sha']}", f"Fingerprint: {record['fingerprint']}",
        f"Build fingerprint: {record['build_fingerprint']}",
    )) + "\n"


@pytest.fixture
def pipeline(tmp_path, modules, signing_key):
    service, remote = modules
    operation = request()
    ci = FakeManualCI()
    add_trusted_origins(ci, operation["source_sha"])
    authority = SyntheticAuthority(tmp_path / "authority.sqlite")
    code = 1004
    reserve = actor(operation, 31, 1, 35)
    base = IsolatedLifecycle(initialized(), ci, authority, operation, code, reserve)
    origin = {**reserve, "pr": operation["pr"], "source_sha": operation["source_sha"]}
    plan = registry.plan_manual_allocation(base.read, operation, origin)
    authority.approve(base.operation, "allocation", reserve, plan)
    base.allocate(origin)
    builder = actor(operation, 41, 2, 49)
    attester = actor(operation, 41, 2, 50)
    signer = actor(operation, 41, 2, 51)
    recovery = actor(operation, 71, 1, 81, workflow_sha="b" * 40)
    roles = {"build-admission": builder, "built": builder, "verified": attester,
             "intent": attester, "signed": signer, "recovery": recovery}
    gate = IsolatedAuthenticatedGate(base, roles, service, remote, signing_key.public_key())
    return gate, signing_key


def issue_token(pipeline, phase, plan, *, approve=True, who=None, changes=None):
    gate, private_key = pipeline
    service, remote = gate.service, gate.remote
    who = who or gate.roles[phase]
    if approve:
        gate.base.authority.approve(gate.base.operation, phase, who, plan)
    now = int(time.time())
    claims = {
        "iss": service.ISSUER,
        "aud": remote.audience(remote.encode_record(plan["key"], plan["target"], plan["record"])),
        "iat": now - 1, "nbf": now - 1, "exp": now + 60,
        "repository": service.REPOSITORY, "repository_id": str(service.REPOSITORY_ID),
        "repository_owner_id": "5693770", "ref": "refs/heads/main",
        "event_name": "workflow_dispatch", "workflow_ref": service.TRUSTED_WORKFLOW,
        "workflow_sha": who["workflow_sha"], "sha": who["workflow_sha"],
        "runner_environment": "github-hosted",
        "run_id": str(who["run_id"]), "run_attempt": str(who["run_attempt"]),
        "synthetic_job_id": str(who["job_id"]), "synthetic_phase": phase,
    }
    return jwt.encode(claims | (changes or {}), private_key, algorithm="RS256")


def admission(pipeline):
    gate, _ = pipeline
    model = gate.base
    plan = registry.plan_manual_build_admission(model.read, model.request, model.code)
    return plan, issue_token(pipeline, "build-admission", plan)


def prepare_build(pipeline, tmp_path):
    gate, _ = pipeline
    model = gate.base
    directory = tmp_path / "build"
    directory.mkdir()
    workflow = tmp_path / "trusted-workflow.yml"
    workflow.write_text("synthetic independent workflow")
    value = build_evidence()
    value["source"]["sha"] = model.request["source_sha"]
    value["workflow_sha"] = model.request["workflow_sha"]
    value["version_code"] = model.code
    value["version_name"] = model.request["version"]
    value["files"]["workflow"] = {"trusted-release.yml": fp.file_digest(workflow)}
    expected = fp.build_fingerprint(value)
    unsigned = b"fixture-only unsigned bytes"
    trusted = {
        "unsigned_sha256": sha256(unsigned).hexdigest(),
        "fingerprint_args": dict(expected=expected, source_sha=model.request["source_sha"],
            source_tree=value["source"]["tree"], workflow_sha=model.request["workflow_sha"],
            workflow_file=workflow, version_code=model.code, version_name=model.request["version"],
            source_tree_response={"sha": value["source"]["tree"], "truncated": False,
                "tree": [{"path": k, "sha": v, "mode": "160000", "type": "commit"}
                         for k, v in value["source"]["gitlinks"].items()]}),
    }

    def build():
        (directory / "worker-untrusted-debug.apk").write_bytes(unsigned)
        (directory / "BUILD-EVIDENCE.json").write_text(json.dumps(value))
        return directory

    plan, token = admission(pipeline)
    assert gate.start_build(plan, token, build) == directory
    record = {"schema": 2, "version_code": model.code, "stage": "built",
              "release_tag": model.request["release_tag"],
              "fingerprint": registry.fingerprint_for(model.request, model.code, trusted["unsigned_sha256"], expected),
              "unsigned_sha256": trusted["unsigned_sha256"], "build_fingerprint": expected}
    stage_plan = registry.plan_manual_stage(model.read, model.request, model.code, "built", record)
    assert gate.record_built(directory, record, issue_token(pipeline, "built", stage_plan)) == record
    return directory, trusted, record


def prepare_verified(pipeline, tmp_path):
    gate, _ = pipeline
    model = gate.base
    directory, trusted, built = prepare_build(pipeline, tmp_path)
    verified = {**built, "stage": "verified"}
    plan = registry.plan_manual_stage(model.read, model.request, model.code, "verified", verified)
    assert gate.attest(directory, trusted, verified, issue_token(pipeline, "verified", plan)) == verified
    intent = registry.sign_intent_record(model.request, model.code, "41", verified["fingerprint"])
    plan = registry.plan_manual_sign_intent(model.read, model.request, model.code, "41")
    assert gate._write_stage("intent", intent, issue_token(pipeline, "intent", plan)) == intent
    return verified


def prepare_signed_observation(pipeline, tmp_path):
    gate, _ = pipeline
    model = gate.base
    verified = prepare_verified(pipeline, tmp_path)
    directory = tmp_path / "signed"
    directory.mkdir()
    # Synthetic bytes and independently pinned observation; no signing tool.
    original = b"fixture-only original signed bytes"
    signed = {**verified, "stage": "signed", "signed_sha256": sha256(original).hexdigest(),
              "sign_origin": {"repository": registry.REPOSITORY, "run_id": 41,
                              "run_attempt": 2, "job_id": 51, "artifact_id": 61}}
    provenance = provenance_text(model, signed)
    signed["provenance_sha256"] = sha256(provenance.encode()).hexdigest()
    observed = {"certificate": registry.CERTIFICATE, "signature_verified": True,
                "package": registry.PACKAGE, "abi": "arm64-v8a",
                "version_code": model.code, "version_name": model.request["version"],
                "zipalign": True, "backup_disabled": True,
                "native_libs": ["arena_llama_bridge", "ggml", "ggml-base", "ggml-cpu-android_armv8.0_1", "ggml-cpu-android_armv8.2_1", "ggml-cpu-android_armv8.2_2", "ggml-cpu-android_armv8.6_1", "llama"],
                "sha256": sha256(original).hexdigest(), "size": len(original)}
    (directory / "worker-arm64.apk").write_bytes(original)
    (directory / "PROVENANCE.txt").write_text(provenance)
    (directory / "SHA256SUMS").write_text(signed["signed_sha256"] + "  worker-arm64.apk\n")
    return directory, observed, signed


def complete_signed(pipeline, tmp_path):
    gate, _ = pipeline
    model = gate.base
    directory, observed, signed = prepare_signed_observation(pipeline, tmp_path)
    plan = registry.plan_manual_stage(model.read, model.request, model.code, "signed", signed)
    token = issue_token(pipeline, "signed", plan)
    assert gate.verify_signed(directory, observed, signed, token) == signed
    return directory, signed, token


def test_prebuild_admission_checks_current_main_before_callback(pipeline):
    gate, _ = pipeline
    model = gate.base
    plan, token = admission(pipeline)
    callback = Mock()
    model.ci.data["git/ref/heads/main"]["object"]["sha"] = "b" * 40
    with pytest.raises(registry.RegistryError, match="main changed"):
        gate.start_build(plan, token, callback)
    callback.assert_not_called()
    assert registry.read_registry(model.read, include_lifecycle=True)[4] == {}


@pytest.mark.parametrize("fault", ["main", "revoke", "ci"])
def test_prebuild_last_checkpoint_stops_on_change(pipeline, fault):
    gate, _ = pipeline
    model = gate.base
    plan, token = admission(pipeline)
    callback = Mock()
    before = deepcopy(model.journal.refs)

    def change():
        if fault == "main":
            model.ci.data["git/ref/heads/main"]["object"]["sha"] = "b" * 40
        elif fault == "revoke":
            model.authority.revoke(model.operation, "build-admission")
        else:
            model.ci.runs["python-tests.yml"]["workflow_runs"][-1]["conclusion"] = "failure"

    with pytest.raises(registry.RegistryError):
        gate.start_build(plan, token, callback, before_build=change)
    callback.assert_not_called()
    assert model.journal.refs == before


@pytest.mark.parametrize("fault", ["no_approval", "expired", "wrong_repository", "wrong_sha",
                                   "wrong_run", "wrong_attempt", "wrong_job", "wrong_phase", "wrong_audience"])
def test_prebuild_rejects_invalid_independent_authorization(pipeline, fault):
    gate, _ = pipeline
    model = gate.base
    plan = registry.plan_manual_build_admission(model.read, model.request, model.code)
    changes = {
        "expired": {"exp": int(time.time()) - 1},
        "wrong_repository": {"repository": "other/repo"},
        "wrong_sha": {"sha": "b" * 40},
        "wrong_run": {"run_id": "71"},
        "wrong_attempt": {"run_attempt": "3"},
        "wrong_job": {"synthetic_job_id": "50"},
        "wrong_phase": {"synthetic_phase": "verified"},
        "wrong_audience": {"aud": "wrong"},
    }.get(fault)
    token = issue_token(pipeline, "build-admission", plan, approve=fault != "no_approval", changes=changes)
    callback = Mock()
    with pytest.raises((registry.RegistryError, ValueError, jwt.InvalidTokenError)):
        gate.start_build(plan, token, callback)
    callback.assert_not_called()


@pytest.mark.parametrize("fault", ["reservation_job", "reservation_attempt"])
def test_prebuild_checks_reservation_origin(pipeline, fault):
    gate, _ = pipeline
    model = gate.base
    if fault == "reservation_job":
        model.ci.data["actions/runs/31/attempts/1/jobs?per_page=100"]["jobs"][0]["id"] = 36
    else:
        model.ci.data["actions/runs/31/attempts/1"]["run_attempt"] = 2
    with pytest.raises(registry.RegistryError):
        registry.plan_manual_build_admission(model.read, model.request, model.code)


def test_authenticated_separate_phases_and_original_recovery(pipeline, tmp_path):
    gate, _ = pipeline
    model = gate.base
    directory, signed, signing_token = complete_signed(pipeline, tmp_path)
    before = deepcopy(model.journal.refs)
    with pytest.raises(registry.RegistryError, match="build already started"):
        registry.plan_manual_build_admission(model.read, model.request, model.code)
    model.ci.data["git/ref/heads/main"]["object"]["sha"] = "b" * 40
    plan = registry.plan_manual_recovery(model.read, model.request, model.code, directory, "b" * 40)
    with pytest.raises((registry.RegistryError, ValueError, jwt.InvalidTokenError)):
        gate.recover(directory, plan, signing_token)
    token = issue_token(pipeline, "recovery", plan)
    result = gate.recover(directory, plan, token)
    assert result == {"decision": "RECOVERED_BYTES_VERIFIED", "operation_id": model.operation,
                      "signed_evidence": signed, "release_authorized": False, "writer_activation": "HOLD"}
    assert registry.verify_recovered_signed(model.read, model.request, model.code, directory) == signed
    assert model.journal.refs == before and not model.authority.attempted
    assert not model.journal.releases
    model.authority.revoke(model.operation, "recovery")
    with pytest.raises(registry.RegistryError, match="revoked"):
        gate.recover(directory, plan, token)


@pytest.mark.parametrize("fault", ["unsigned", "fingerprint", "self_attestation", "tree",
                                   "workflow", "revoked", "wrong_phase"])
def test_independent_attestation_denies_changed_evidence(pipeline, tmp_path, fault):
    gate, _ = pipeline
    model = gate.base
    directory, trusted, built = prepare_build(pipeline, tmp_path)
    verified = {**built, "stage": "verified"}
    plan = registry.plan_manual_stage(model.read, model.request, model.code, "verified", verified)
    token = issue_token(pipeline, "verified", plan,
                        changes={"synthetic_phase": "built"} if fault == "wrong_phase" else None)
    if fault == "unsigned":
        (directory / "worker-untrusted-debug.apk").write_bytes(b"substitution")
    elif fault == "fingerprint":
        path = directory / "BUILD-EVIDENCE.json"
        value = json.loads(path.read_text())
        value["toolchain"]["rustc"] = "9.9.9"
        path.write_text(json.dumps(value))
    elif fault == "self_attestation":
        gate.roles["verified"] = gate.roles["built"]
    elif fault == "tree":
        trusted["fingerprint_args"]["source_tree_response"]["truncated"] = True
    elif fault == "workflow":
        trusted["fingerprint_args"]["workflow_file"].write_text("substitution")
    elif fault == "revoked":
        model.authority.revoke(model.operation, "verified")
    before = deepcopy(model.journal.refs)
    with pytest.raises((registry.RegistryError, fp.FingerprintError, jwt.InvalidTokenError)):
        gate.attest(directory, trusted, verified, token)
    assert model.journal.refs == before
    assert "verified" not in registry.read_registry(model.read, include_lifecycle=True)[4][model.code]


@pytest.mark.parametrize("fault", ["certificate", "fingerprint", "apk", "package", "abi",
                                   "zipalign", "backup", "signature", "provenance", "checksum",
                                   "artifact", "job", "version_code", "version_name",
                                   "native_libs", "size", "bool_type", "unsafe_checksum"])
def test_signed_observation_denies_mismatch_before_journal_write(pipeline, tmp_path, fault):
    gate, _ = pipeline
    model = gate.base
    directory, observed, signed = prepare_signed_observation(pipeline, tmp_path)
    plan = registry.plan_manual_stage(model.read, model.request, model.code, "signed", signed)
    token = issue_token(pipeline, "signed", plan)
    if fault == "certificate":
        observed["certificate"] = "f" * 64
    elif fault == "fingerprint":
        signed["build_fingerprint"] = "f" * 64
    elif fault == "apk":
        (directory / "worker-arm64.apk").write_bytes(b"substitution")
    elif fault == "package":
        observed["package"] = "other.package"
    elif fault == "abi":
        observed["abi"] = "x86_64"
    elif fault == "zipalign":
        observed["zipalign"] = False
    elif fault == "backup":
        observed["backup_disabled"] = False
    elif fault == "signature":
        observed["signature_verified"] = False
    elif fault == "provenance":
        (directory / "PROVENANCE.txt").write_text("changed")
    elif fault == "checksum":
        (directory / "SHA256SUMS").write_text("changed")
    elif fault == "artifact":
        model.ci.data["actions/artifacts/61"]["expired"] = True
    elif fault == "job":
        model.ci.data["actions/runs/41/attempts/2/jobs?per_page=100"]["jobs"][1]["conclusion"] = "failure"
    elif fault == "version_code":
        observed["version_code"] += 1
    elif fault == "version_name":
        observed["version_name"] = "0.0.1"
    elif fault == "native_libs":
        observed["native_libs"].pop()
    elif fault == "size":
        observed["size"] += 1
    elif fault == "bool_type":
        observed["signature_verified"] = 1
    elif fault == "unsafe_checksum":
        path = directory / "SHA256SUMS"
        target = tmp_path / "substituted-checksum"
        path.rename(target)
        path.symlink_to(target)
    before = deepcopy(model.journal.refs)
    with pytest.raises((registry.RegistryError, fp.FingerprintError, jwt.InvalidTokenError)):
        gate.verify_signed(directory, observed, signed, token)
    assert model.journal.refs == before
    assert "signed" not in registry.read_registry(model.read, include_lifecycle=True)[4][model.code]


@pytest.mark.parametrize("fault", ["apk", "provenance", "checksum", "main", "revoked",
                                   "artifact", "origin_attempt", "no_approval", "wrong_recovery_job"])
def test_recovery_rechecks_original_bytes_origin_and_separate_grant(pipeline, tmp_path, fault):
    gate, _ = pipeline
    model = gate.base
    directory, signed, _ = complete_signed(pipeline, tmp_path)
    model.ci.data["git/ref/heads/main"]["object"]["sha"] = "b" * 40
    plan = registry.plan_manual_recovery(model.read, model.request, model.code, directory, "b" * 40)
    token = issue_token(pipeline, "recovery", plan, approve=fault != "no_approval",
                        changes={"synthetic_job_id": "51"} if fault == "wrong_recovery_job" else None)
    before = deepcopy(model.journal.refs)

    def change():
        if fault in ("apk", "provenance", "checksum"):
            name = {"apk": "worker-arm64.apk", "provenance": "PROVENANCE.txt", "checksum": "SHA256SUMS"}[fault]
            (directory / name).write_bytes(b"substitution")
        elif fault == "main":
            model.ci.data["git/ref/heads/main"]["object"]["sha"] = "c" * 40
        elif fault == "revoked":
            model.authority.revoke(model.operation, "recovery")
        elif fault == "artifact":
            model.ci.data["actions/artifacts/61"]["workflow_run"]["id"] = 71
        elif fault == "origin_attempt":
            model.ci.data["actions/runs/41/attempts/2"]["run_attempt"] = 3

    with pytest.raises((registry.RegistryError, jwt.InvalidTokenError)):
        gate.recover(directory, plan, token, before_recheck=change)
    assert model.journal.refs == before and not model.authority.attempted
    assert not model.journal.releases


@pytest.mark.parametrize("fault", ["uncertain", "confirmed"])
def test_recovery_never_recreates_claim_after_attempt(pipeline, tmp_path, fault):
    gate, _ = pipeline
    model = gate.base
    directory, signed, _ = complete_signed(pipeline, tmp_path)
    assets = {}
    for name in registry.expected_names(model.request):
        path = directory / ("worker-arm64.apk" if name == registry.apk_name(model.request) else name)
        assets[name] = {"size": path.stat().st_size, "sha256": fp.file_digest(path)}
    claim = {"schema": 2, "version_code": model.code, "release_tag": model.request["release_tag"],
             "signed_sha256": signed["signed_sha256"], "assets": assets}
    plan = registry.plan_manual_claim(model.read, model.request, model.code, claim)
    who = gate.roles["signed"]
    model.authority.approve(model.operation, "claim", who, plan)
    claimant = gate.model(who)
    if fault == "uncertain":
        assert model.authority.begin_claim(model.operation, who, plan)
    else:
        assert claimant.claim(claim)["decision"] == "PINNED SNAPSHOT"
    model.ci.data["git/ref/heads/main"]["object"]["sha"] = "b" * 40
    before = deepcopy(model.journal.refs)
    assert gate.recover(directory, None, None) == {"decision": "RECONCILE", "release_authorized": False}
    assert model.journal.refs == before and not model.journal.releases


def test_built_stage_requires_same_session_admission(pipeline, tmp_path):
    gate, _ = pipeline
    model = gate.base
    directory = tmp_path / "not-admitted"
    directory.mkdir()
    with pytest.raises(registry.RegistryError, match="missing same-session"):
        gate.record_built(directory, {}, "not-a-token")
    assert registry.read_registry(model.read, include_lifecycle=True)[4] == {}


@pytest.mark.parametrize("fault", ["main", "revoked"])
def test_build_result_not_admitted_when_authority_changes_during_callback(pipeline, tmp_path, fault):
    gate, _ = pipeline
    model = gate.base
    plan, token = admission(pipeline)
    directory = tmp_path / "unadmitted-output"

    def callback():
        directory.mkdir()
        if fault == "main":
            model.ci.data["git/ref/heads/main"]["object"]["sha"] = "b" * 40
        else:
            model.authority.revoke(model.operation, "build-admission")
        return directory

    with pytest.raises(registry.RegistryError):
        gate.start_build(plan, token, callback)
    assert gate.admitted_build is None
    with pytest.raises(registry.RegistryError, match="missing same-session"):
        gate.record_built(directory, {}, "not-a-token")
    assert registry.read_registry(model.read, include_lifecycle=True)[4] == {}
