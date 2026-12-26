import json
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest

from tools import android_release_registry as registry

SOURCE = "a" * 40
WORKFLOW = "b" * 40
BUILD = "1" * 64
RULESET = {
    "id": 42, "target": "tag", "enforcement": "active",
    "conditions": {"ref_name": {"include": [registry.PREFIX + "*"], "exclude": []}},
    "rules": [{"type": "update"}, {"type": "deletion"}],
    "bypass_actors": [],
}


class FakeGitHub:
    def __init__(self):
        self.refs = {}
        self.tags = {}
        self.releases = []
        self.worker_tags = []
        self.published_refs = {}
        self.published_assets = {}
        self.lock = Lock()
        self.create_barrier = None
        self.lose_receipt_response = False
        self.ci_fault = None

    def __call__(self, route, *, body=None, pages=False):
        if route.startswith("actions/workflows/"):
            from urllib.parse import parse_qs, urlsplit
            q = parse_qs(urlsplit(route).query)
            return {"workflow_runs": [{"head_sha": q["head_sha"][0] if self.ci_fault != "sha" else "0" * 40,
                    "event": q["event"][0], "status": "completed", "conclusion": "failure" if self.ci_fault == "run" else "success", "id": 1}]}
        if route.startswith("actions/runs/"):
            return {"jobs": [{"name": job, "conclusion": "skipped" if self.ci_fault == "job" else "success"}
                             for job in ("tests", "android / apk", "android_main / apk")]}
        if route == "rulesets/42":
            return RULESET.copy()
        if route == "git/matching-refs/tags/android-release-code/":
            with self.lock:
                return list(self.refs.values())
        if route.startswith("git/matching-refs/tags/worker-"):
            prefix = route.removeprefix("git/matching-refs/tags/")
            return [{"ref": f"refs/tags/{tag}"} for tag in self.worker_tags if tag.startswith(prefix)]
        if route == "releases?per_page=100":
            return self.releases
        if route.startswith("git/ref/tags/"):
            tag = route.removeprefix("git/ref/tags/")
            if tag not in self.published_refs:
                raise registry.RegistryError("release tag missing")
            return self.published_refs[tag]
        if route.startswith("releases/tags/"):
            tag = route.removeprefix("releases/tags/")
            for release in self.releases:
                if release["tag_name"] == tag:
                    return release
            raise registry.RegistryError("release missing")
        if route.startswith("releases/") and route.endswith("/assets?per_page=100"):
            assert pages
            return self.published_assets[int(route.split("/")[1])]
        if route.startswith("git/tags/"):
            return self.tags[route.rsplit("/", 1)[1]]
        if route == "git/tags":
            with self.lock:
                sha = f"{len(self.tags) + 1:040x}"
                tag = {**body, "sha": sha, "object": {"sha": body["object"], "type": "commit"}}
                self.tags[sha] = tag
                return tag
        if route == "git/refs":
            if self.create_barrier:
                self.create_barrier.wait(timeout=2)
            with self.lock:
                if body["ref"] in self.refs:
                    raise registry.RegistryError("ref exists")
                ref = {"ref": body["ref"], "object": {"type": "tag", "sha": body["sha"]}}
                self.refs[body["ref"]] = ref
                if self.lose_receipt_response and "/published-" in body["ref"]:
                    raise registry.RegistryError("receipt response lost")
                return ref
        raise AssertionError(route)


def request(sequence="6", source=SOURCE, channel="Pre-release"):
    return registry.release_identity("511", source, WORKFLOW, "0.1.4", channel, sequence)


def initialized(maximum=1003):
    api = FakeGitHub()
    registry.initialize(api, maximum, WORKFLOW)
    return api


def test_reservation_resume_and_latest_share_one_sequence():
    api = initialized()
    assert registry.process_release(api, request(), reserve=True) == 1004
    assert registry.process_release(api, request(), reserve=True) == 1004
    assert registry.process_release(api, request(), reserve=False, expected=1004) == 1004
    with pytest.raises(registry.RegistryError, match="different inputs"):
        registry.process_release(api, request(source="c" * 40), reserve=True)
    registry.abandon_release(api, request(), 1004, "operator-cancelled")
    latest = request(source=WORKFLOW, channel="Latest")
    assert registry.process_release(api, latest, reserve=True) == 1005
    with pytest.raises(registry.RegistryError, match="highest reservation"):
        registry.process_release(api, request(), reserve=False, expected=1004)
    with pytest.raises(registry.RegistryError, match="does not match reservation"):
        registry.process_release(api, latest, reserve=False, expected=1004)


def test_concurrent_reservations_create_one_reference():
    api = initialized()
    api.create_barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(registry.process_release, api, request(str(n)), reserve=True)
                    for n in (6, 7)]
    results = []
    for attempt in attempts:
        try:
            results.append(attempt.result())
        except registry.RegistryError as error:
            assert str(error) == "ref exists"
    assert results == [1004]
    assert list(registry.read_registry(api)[1]) == [1004]


def test_publication_claim_survives_deleted_or_missing_release(claimed_release):
    api, operation, code = claimed_release
    api.releases.clear()
    api.published_refs.clear()
    with pytest.raises(registry.RegistryError, match="publication already claimed"):
        registry.process_release(api, operation, reserve=True)
    with pytest.raises(registry.RegistryError, match="publication already claimed"):
        registry.process_release(api, operation, reserve=False, expected=code)
    with pytest.raises(registry.RegistryError, match="unreconciled publication"):
        registry.process_release(api, request("7"), reserve=True)


@pytest.fixture
def claimed_release(tmp_path):
    api, operation = initialized(), request()
    return api, operation, prepare_claimed_release(api, operation, tmp_path)


def prepare_claimed_release(api, operation, tmp_path, release_id=81):
    code = registry.process_release(api, operation, reserve=True)
    contents = {name: name.encode() for name in registry.expected_names(operation)}
    for name, data in contents.items():
        (tmp_path / name).write_bytes(data)
    signed = sha256(contents[registry.apk_name(operation)]).hexdigest()
    with pytest.raises(registry.RegistryError, match="claim assets differ"):
        registry.claim_publication(api, operation, code, "0" * 64, tmp_path)
    with pytest.raises(registry.RegistryError, match="signed lifecycle"):
        registry.claim_publication(api, operation, code, signed, tmp_path)
    unsigned = "b" * 64
    evidence = dict(fingerprint=registry.fingerprint_for(operation, code, unsigned, BUILD),
                    unsigned_sha256=unsigned, build_fingerprint=BUILD)
    for stage in ("built", "verified"):
        registry.record_stage(api, operation, code, stage, **evidence)
    registry.record_stage(api, operation, code, "signed", **evidence,
                          signed_sha256=signed,
                          provenance_sha256=sha256(contents["PROVENANCE.txt"]).hexdigest(),
                          sign_origin={"repository": registry.REPOSITORY, "run_id": 41,
                                       "run_attempt": 2, "job_id": 51, "artifact_id": 61})
    registry.claim_publication(api, operation, code, signed, tmp_path)
    tag = operation["release_tag"]
    api.published_refs[tag] = {"ref": f"refs/tags/{tag}",
                               "object": {"type": "commit", "sha": operation["source_sha"]}}
    api.releases.append({"id": release_id, "tag_name": tag, "draft": False,
                         "prerelease": operation["channel"] == "Pre-release"})
    api.published_assets[release_id] = [
        {"id": 10 + index + 10 * (release_id - 81), "name": name, "state": "uploaded", "size": len(data),
         "digest": "sha256:" + sha256(data).hexdigest()}
        for index, (name, data) in enumerate(sorted(contents.items()))
    ]
    return code


def test_reconcile_after_lost_release_and_receipt_responses(claimed_release):
    api, operation, code = claimed_release
    # An earlier publish committed the release but a later attempt only sees the claim.
    with pytest.raises(registry.RegistryError, match="already exists"):
        registry.process_release(api, operation, reserve=False, expected=code)
    api.lose_receipt_response = True
    with pytest.raises(registry.RegistryError, match="response lost"):
        registry.reconcile_publication(api, operation, code)
    receipt = registry.reconcile_publication(api, operation, code)
    assert receipt["release_id"] == 81
    assert receipt["assets"][registry.apk_name(operation)]["id"] in (10, 11, 12)
    assert registry.read_registry(api)[3][code][0] == receipt
    api.published_assets[81][0]["id"] = 99
    with pytest.raises(registry.RegistryError, match="IDs changed"):
        registry.reconcile_publication(api, operation, code)


@pytest.mark.parametrize("fault", ["missing tag", "wrong source", "missing release",
                                  "draft", "wrong channel", "missing asset", "missing digest",
                                  "wrong digest", "wrong size", "duplicate asset"])
def test_reconcile_rejects_conflicts_or_partial_publication(claimed_release, fault):
    api, operation, code = claimed_release
    tag = operation["release_tag"]
    if fault == "missing tag":
        api.published_refs.clear()
    elif fault == "wrong source":
        api.published_refs[tag]["object"]["sha"] = "c" * 40
    elif fault == "missing release":
        api.releases.clear()
    elif fault == "draft":
        api.releases[0]["draft"] = True
    elif fault == "wrong channel":
        api.releases[0]["prerelease"] = False
    elif fault == "missing asset":
        api.published_assets[81].pop()
    elif fault == "missing digest":
        api.published_assets[81][0].pop("digest")
    elif fault == "wrong digest":
        api.published_assets[81][0]["digest"] = "sha256:" + "0" * 64
    elif fault == "wrong size":
        api.published_assets[81][0]["size"] += 1
    elif fault == "duplicate asset":
        api.published_assets[81].append(api.published_assets[81][0])
    with pytest.raises(registry.RegistryError):
        registry.reconcile_publication(api, operation, code)
    assert registry.read_registry(api)[3] == {}


def test_incomplete_history_malformed_registry_and_limit_fail_closed():
    api = FakeGitHub()
    with pytest.raises(registry.RegistryError, match="initialize"):
        registry.process_release(api, request(), reserve=True)
    api.worker_tags.append("worker-v0.1.4-test.6")
    with pytest.raises(registry.RegistryError, match="unaccounted"):
        registry.initialize(api, 1003, WORKFLOW)
    api = initialized(registry.LIMIT)
    with pytest.raises(registry.RegistryError, match="limit"):
        registry.process_release(api, request(), reserve=True)
    api = initialized()
    registry.create_record(api, "1005", SOURCE, {"schema": 1, "version_code": 1005, **request()})
    with pytest.raises(registry.RegistryError, match="not contiguous"):
        registry.read_registry(api)


def test_ruleset_protection_required():
    registry.verify_protection(FakeGitHub(), "42", writing=True)
    reader_rule = {key: value for key, value in RULESET.items() if key != "bypass_actors"}
    registry.verify_protection(lambda route: reader_rule, "42", writing=False)
    with pytest.raises(registry.RegistryError, match="bypass"):
        registry.verify_protection(lambda route: reader_rule, "42", writing=True)
    for override in ({"enforcement": "disabled"}, {"rules": [{"type": "deletion"}]},
                     {"bypass_actors": [{"actor_id": 1}]}):
        with pytest.raises(registry.RegistryError):
            registry.verify_protection(lambda route: RULESET | override, "42", writing=True)


CREATION_RULESET = RULESET | {
    "id": 43,
    "rules": [{"type": "creation"}],
    "bypass_actors": [
        {"actor_id": 5999577, "actor_type": "Integration", "bypass_mode": "always"},
    ],
}


def test_verify_registry_rulesets_cli_uses_only_two_reads(monkeypatch, capsys):
    requests = []

    def api(route):
        requests.append(route)
        return {"rulesets/42": RULESET, "rulesets/43": CREATION_RULESET}[route]

    monkeypatch.setattr(registry.GitHub, "api", lambda self, route: api(route))
    monkeypatch.setattr("sys.argv", ["android_release_registry.py", "verify-rulesets"])
    monkeypatch.setenv("GITHUB_REPOSITORY", registry.REPOSITORY)
    monkeypatch.setenv("ANDROID_RELEASE_RULESET_ID", "42")
    monkeypatch.setenv("ANDROID_RELEASE_CREATION_RULESET_ID", "43")
    registry.main()

    assert requests == ["rulesets/42", "rulesets/43"]
    assert capsys.readouterr().out == "Registry rulesets verified.\n"


@pytest.mark.parametrize(("immutable", "creation", "creation_id"), [
    (RULESET, CREATION_RULESET, "42"),
    ({k: v for k, v in RULESET.items() if k != "bypass_actors"}, CREATION_RULESET, "43"),
    (RULESET | {"rules": RULESET["rules"] + [{"type": "creation"}]}, CREATION_RULESET, "43"),
    (RULESET, CREATION_RULESET | {"enforcement": "disabled"}, "43"),
    (RULESET, CREATION_RULESET | {"target": "branch"}, "43"),
    (RULESET, CREATION_RULESET | {"conditions": {"ref_name": {"include": ["~ALL"], "exclude": []}}}, "43"),
    (RULESET, CREATION_RULESET | {"rules": [{"type": "creation"}, {"type": "update"}]}, "43"),
    (RULESET, {k: v for k, v in CREATION_RULESET.items() if k != "bypass_actors"}, "43"),
    (RULESET, CREATION_RULESET | {"bypass_actors": []}, "43"),
    (RULESET, CREATION_RULESET | {"bypass_actors": [{"actor_id": 187647091, "actor_type": "Integration", "bypass_mode": "always"}]}, "43"),
    (RULESET, CREATION_RULESET | {"bypass_actors": CREATION_RULESET["bypass_actors"] + [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]}, "43"),
    (RULESET, CREATION_RULESET | {"bypass_actors": [CREATION_RULESET["bypass_actors"][0] | {"bypass_mode": "pull_request"}]}, "43"),
])
def test_verify_registry_rulesets_rejects_configuration_drift(immutable, creation, creation_id):
    def api(route):
        return {"rulesets/42": immutable, "rulesets/43": creation}[route]

    with pytest.raises(registry.RegistryError):
        registry.verify_registry_rulesets(api, "42", creation_id)


def test_configure_generator_overrides_automatic_code(tmp_path):
    path = tmp_path / "tauri.conf.json"
    path.write_text(json.dumps({"version": "0.1.4", "bundle": {
        "android": {"minSdkVersion": 24, "autoIncrementVersionCode": True}
    }}))
    registry.configure(path, 1004)
    config = json.loads(path.read_text())
    assert config["version"] == "0.1.4"
    assert config["bundle"]["android"] == {
        "minSdkVersion": 24, "autoIncrementVersionCode": False, "versionCode": 1004
    }


def test_workflow_gates_at_each_trust_boundary():
    from pathlib import Path

    workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
    workflow = (workflows / "worker-android-trusted-release.yml").read_text()
    reservation, release = workflow.split("\n  build:\n", 1)
    assert "group: worker-android-trusted-release" in reservation
    assert "cancel-in-progress: false" in reservation
    assert "inputs.operation == 'reserve'" in reservation
    assert 'android_release_registry.py" reserve' in reservation
    assert "secrets." not in reservation
    build, trusted = release.split("\n  sign:\n")
    sign, publication = trusted.split("\n  publish:\n")
    publish, reconcile = publication.split("\n  reconcile:\n")
    reconcile = reconcile.split("\n  recovery:\n")[0]
    for job in (build, sign, publish):
        assert "inputs.operation == 'release'" in job
        assert "tools/android_release_registry.py?ref=$GITHUB_SHA" in job
        assert 'android_release_registry.py" verify' in job
    assert build.index('android_release_registry.py" configure') < build.index("tauri android init")
    assert sign.index('android_release_registry.py" verify') < sign.index("KEYSTORE_B64:")
    assert publish.index('test "$signed_sha256" = "$SIGNED_SHA256"') < publish.index("claim-publication")
    assert publish.index("claim-publication") < publish.index("gh release create")
    assert publish.index("gh release create") < publish.index("reconcile-publication")
    assert "inputs.operation == 'reconcile'" in reconcile
    assert 'android_release_registry.py" reconcile-publication' in reconcile
    assert "inputs.reservation_workflow_sha" in reconcile
    assert "gh release create" not in reconcile and "secrets." not in reconcile
    for legacy in workflows.glob("worker-android-*release.yml"):
        if legacy.name != "worker-android-trusted-release.yml":
            job_guards = [line for line in legacy.read_text().splitlines() if line.startswith("    if:")]
            assert job_guards and all(line.startswith("    if: false &&") for line in job_guards)


def test_lifecycle_create_only_order_and_digest_binding():
    api = initialized(1004)
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    evidence = dict(fingerprint=registry.fingerprint_for(operation, code, "b" * 64, BUILD),
                    unsigned_sha256="b" * 64, build_fingerprint=BUILD)
    def stage(name, **changes):
        return registry.record_stage(api, operation, code, name, **(evidence | changes))
    with pytest.raises(registry.RegistryError, match="preceding"):
        stage("verified")
    first = stage("built")
    assert stage("built") == first
    with pytest.raises(registry.RegistryError, match="immutable"):
        stage("built", unsigned_sha256="c" * 64,
              fingerprint=registry.fingerprint_for(operation, code, "c" * 64, BUILD))
    with pytest.raises(registry.RegistryError, match="changed"):
        stage("verified", fingerprint="c" * 64)
    stage("verified")
    stage("signed", signed_sha256="d" * 64, provenance_sha256="e" * 64)
    with pytest.raises(registry.RegistryError, match="immutable"):
        stage("signed", signed_sha256="f" * 64, provenance_sha256="e" * 64)
    assert set(registry.read_registry(api, include_lifecycle=True)[4][code]) == set(registry.STAGES)


def test_signing_intent_is_bound_to_the_run_and_is_retained_on_abandonment():
    api = initialized(1004)
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    digest = "b" * 64
    fingerprint = registry.fingerprint_for(operation, code, digest, BUILD)
    for stage in ("built", "verified"):
        registry.record_stage(api, operation, code, stage, fingerprint=fingerprint,
                              unsigned_sha256=digest, build_fingerprint=BUILD)

    def verify(run):
        return registry.verify_stage(api, operation, code, "verified", digest, BUILD,
                                     before_sign=True, signing_run_id=run)

    with pytest.raises(registry.RegistryError, match="missing signing intent"):
        verify("123")
    registry.authorize_signing(api, operation, code, digest, BUILD, "123")
    refs = dict(api.refs)
    registry.authorize_signing(api, operation, code, digest, BUILD, "123")
    assert api.refs == refs
    assert verify("123")["fingerprint"] == fingerprint
    with pytest.raises(registry.RegistryError, match="missing signing intent"):
        verify("456")
    registry.abandon_release(api, operation, code, "operator-cancelled")
    with pytest.raises(registry.RegistryError, match="invalid lifecycle reservation"):
        verify("123")
    assert registry.read_registry(api, include_sign_intents=True)[-1][code, "123"][0]["fingerprint"] == fingerprint


def test_lifecycle_blocks_mismatched_publication(tmp_path):
    api = initialized(1004)
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    evidence = dict(fingerprint=registry.fingerprint_for(operation, code, "b" * 64, BUILD),
                    unsigned_sha256="b" * 64, build_fingerprint=BUILD)
    registry.record_stage(api, operation, code, "built", **evidence)
    for name in registry.expected_names(operation):
        (tmp_path / name).write_bytes(name.encode())
    signed = sha256(registry.apk_name(operation).encode()).hexdigest()
    with pytest.raises(registry.RegistryError, match="signed lifecycle"):
        registry.claim_publication(api, operation, code, signed, tmp_path)
    registry.record_stage(api, operation, code, "verified", **evidence)
    registry.record_stage(api, operation, code, "signed", **evidence,
                          signed_sha256=signed, provenance_sha256="e" * 64)
    with pytest.raises(registry.RegistryError, match="signed lifecycle"):
        registry.claim_publication(api, operation, code, signed, tmp_path)
    assert not registry.read_registry(api)[2]


def test_verify_attestation_rejects_missing_or_swapped_evidence():
    api = initialized(1004)
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    unsigned = "b" * 64
    fingerprint = registry.fingerprint_for(operation, code, unsigned, BUILD)
    with pytest.raises(registry.RegistryError, match="lifecycle evidence"):
        registry.verify_stage(api, operation, code, "verified", unsigned, BUILD)
    for stage in ("built", "verified"):
        registry.record_stage(api, operation, code, stage, fingerprint=fingerprint,
                              unsigned_sha256=unsigned, build_fingerprint=BUILD)
    assert registry.verify_stage(api, operation, code, "verified", unsigned, BUILD)["fingerprint"] == fingerprint
    with pytest.raises(registry.RegistryError, match="lifecycle evidence"):
        registry.verify_stage(api, operation, code, "verified", "c" * 64, BUILD)

@pytest.mark.parametrize("missing", [("built", "verified", "signed"), ("signed",), ("verified",), ("built",)])
def test_claim_read_and_reconcile_require_complete_lifecycle(claimed_release, missing):
    api, operation, code = claimed_release
    for stage in missing:
        del api.refs[f"{registry.PREFIX}{stage}-{code}"]
    for action in (lambda: registry.read_registry(api),
                   lambda: registry.reconcile_publication(api, operation, code)):
        with pytest.raises(registry.RegistryError, match="signed lifecycle|preceding"):
            action()
    assert f"{registry.PREFIX}published-{code}" not in api.refs


def test_consistent_but_forged_fingerprint_rejected(claimed_release):
    api, operation, code = claimed_release
    for stage in registry.STAGES:
        ref = api.refs[f"{registry.PREFIX}{stage}-{code}"]
        tag = api.tags[ref["object"]["sha"]]
        record = json.loads(tag["message"])
        record["fingerprint"] = "0" * 64
        tag["message"] = json.dumps(record)
    with pytest.raises(registry.RegistryError, match="invalid lifecycle fingerprint"):
        registry.read_registry(api)
    with pytest.raises(registry.RegistryError, match="invalid lifecycle fingerprint"):
        registry.reconcile_publication(api, operation, code)


def test_legacy_claim_without_lifecycle_fails_closed():
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    registry.create_record(api, f"publish-{code}", SOURCE,
                           {"schema": 1, "version_code": code,
                            "release_tag": operation["release_tag"], "signed_sha256": "1" * 64})
    with pytest.raises(registry.RegistryError, match="signed lifecycle"):
        registry.read_registry(api)
    with pytest.raises(registry.RegistryError, match="signed lifecycle"):
        registry.reconcile_publication(api, operation, code)

@pytest.mark.parametrize("bad", [None, "", "A" * 64, "0" * 63, 42])
def test_invalid_build_fingerprint_rejected(bad):
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    with pytest.raises(registry.RegistryError, match="build fingerprint"):
        registry.fingerprint_for(operation, code, "b" * 64, bad)
    with pytest.raises(registry.RegistryError):
        registry.record_stage(api, operation, code, "built", fingerprint="0" * 64,
                              unsigned_sha256="b" * 64, build_fingerprint=bad)
    assert not registry.read_registry(api, include_lifecycle=True)[4]


def test_build_fingerprint_bound_and_immutable():
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    unsigned = "b" * 64
    def evidence(build):
        return dict(fingerprint=registry.fingerprint_for(operation, code, unsigned, build),
                    unsigned_sha256=unsigned, build_fingerprint=build)
    assert evidence(BUILD)["fingerprint"] != evidence("2" * 64)["fingerprint"]
    registry.record_stage(api, operation, code, "built", **evidence(BUILD))
    with pytest.raises(registry.RegistryError, match="immutable"):
        registry.record_stage(api, operation, code, "built", **evidence("2" * 64))
    with pytest.raises(registry.RegistryError, match="changed"):
        registry.record_stage(api, operation, code, "verified", **evidence("2" * 64))
    registry.record_stage(api, operation, code, "verified", **evidence(BUILD))
    with pytest.raises(registry.RegistryError, match="mismatched"):
        registry.verify_stage(api, operation, code, "verified", unsigned, "2" * 64)
    with pytest.raises(registry.RegistryError, match="changed"):
        registry.record_stage(api, operation, code, "signed", **evidence("2" * 64),
                              signed_sha256="d" * 64, provenance_sha256="e" * 64)


@pytest.mark.parametrize("fault", ["missing", "swapped"])
@pytest.mark.parametrize("stage", registry.STAGES)
def test_registry_rejects_tampered_build_fingerprint(claimed_release, fault, stage):
    api, operation, code = claimed_release
    ref = api.refs[f"{registry.PREFIX}{stage}-{code}"]
    tag = api.tags[ref["object"]["sha"]]
    record = json.loads(tag["message"])
    if fault == "missing":
        del record["build_fingerprint"]
    else:
        record["build_fingerprint"] = "2" * 64
    tag["message"] = json.dumps(record)
    with pytest.raises(registry.RegistryError):
        registry.read_registry(api)

@pytest.mark.parametrize("fault", ["sha", "run", "job"])
def test_failed_ci_never_reserves(fault):
    api = initialized()
    api.ci_fault = fault
    before = dict(api.refs)
    with pytest.raises(registry.RegistryError, match="CI"):
        registry.process_release(api, request(), reserve=True)
    assert api.refs == before


def test_abandonment_terminal_and_monotonic():
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    assert registry.recovery_status(api, operation, code)["state"] == "RESERVED"
    with pytest.raises(registry.RegistryError, match="active reservation"):
        registry.process_release(api, request("7"), reserve=True)
    decision = registry.abandon_release(api, operation, code, "artifact-unrecoverable")
    assert registry.abandon_release(api, operation, code, "artifact-unrecoverable") == decision
    assert registry.recovery_status(api, operation, code)["state"] == "ABANDONED"
    with pytest.raises(registry.RegistryError, match="immutable"):
        registry.abandon_release(api, operation, code, "operator-cancelled")
    with pytest.raises(registry.RegistryError, match="abandoned"):
        registry.process_release(api, operation, reserve=False, expected=code)
    assert registry.process_release(api, request("7"), reserve=True) == code + 1


def test_abandonment_and_claim_share_atomic_ref(tmp_path):
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    for name in registry.expected_names(operation):
        (tmp_path / name).write_bytes(name.encode())
    signed = sha256(registry.apk_name(operation).encode()).hexdigest()
    evidence = dict(fingerprint=registry.fingerprint_for(operation, code, BUILD, BUILD),
                    unsigned_sha256=BUILD, build_fingerprint=BUILD)
    for stage in ("built", "verified"):
        registry.record_stage(api, operation, code, stage, **evidence)
    registry.record_stage(api, operation, code, "signed", **evidence,
                          signed_sha256=signed, provenance_sha256=sha256(b"PROVENANCE.txt").hexdigest())
    api.create_barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(registry.abandon_release, api, operation, code, "operator-cancelled"),
                   pool.submit(registry.claim_publication, api, operation, code, signed, tmp_path)]
        successes = 0
        for future in futures:
            try:
                future.result()
                successes += 1
            except registry.RegistryError:
                pass
    assert successes == 1
    _, _, claims, _, abandoned = registry.read_registry(api, include_abandoned=True)
    assert (code in claims) != (code in abandoned)


def test_lost_stage_response_and_exact_rebuild():
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    original = api.__class__.__call__
    class LostResponse(FakeGitHub):
        def __call__(self, route, **kwargs):
            result = original(self, route, **kwargs)
            if route == "git/refs" and "/built-" in kwargs["body"]["ref"]:
                raise registry.RegistryError("response lost")
            return result
    api.__class__ = LostResponse
    evidence = dict(fingerprint=registry.fingerprint_for(operation, code, BUILD, BUILD),
                    unsigned_sha256=BUILD, build_fingerprint=BUILD)
    first = registry.record_stage(api, operation, code, "built", **evidence)
    assert registry.recovery_status(api, operation, code)["evidence"] == first
    assert registry.record_stage(api, operation, code, "built", **evidence) == first
    changed = "2" * 64
    with pytest.raises(registry.RegistryError, match="immutable"):
        registry.record_stage(api, operation, code, "built", unsigned_sha256=changed,
                              build_fingerprint=BUILD,
                              fingerprint=registry.fingerprint_for(operation, code, changed, BUILD))


def test_signed_recovery_requires_original_artifact(tmp_path):
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    evidence = dict(fingerprint=registry.fingerprint_for(operation, code, BUILD, BUILD),
                    unsigned_sha256=BUILD, build_fingerprint=BUILD)
    for stage in ("built", "verified"):
        registry.record_stage(api, operation, code, stage, **evidence)
    assert registry.verify_stage(api, operation, code, "verified", BUILD, BUILD, before_sign=True)
    for name in registry.expected_names(operation):
        (tmp_path / name).write_bytes(name.encode())
    apk = tmp_path / registry.apk_name(operation)
    signed = sha256(apk.read_bytes()).hexdigest()
    registry.record_stage(api, operation, code, "signed", **evidence,
                          signed_sha256=signed, provenance_sha256=sha256(b"PROVENANCE.txt").hexdigest())
    assert registry.recovery_status(api, operation, code)["action"] == "recover-original-signed-artifact"
    with pytest.raises(registry.RegistryError, match="already signed"):
        registry.verify_stage(api, operation, code, "verified", BUILD, BUILD, before_sign=True)
    apk.unlink()
    with pytest.raises(registry.RegistryError, match="missing or unsafe"):
        registry.claim_publication(api, operation, code, signed, tmp_path)
    apk.write_bytes(b"replacement")
    with pytest.raises(registry.RegistryError):
        registry.claim_publication(api, operation, code, signed, tmp_path)
    apk.write_bytes(apk.name.encode())
    registry.claim_publication(api, operation, code, signed, tmp_path)
    assert registry.recovery_status(api, operation, code)["action"] == "reconcile-only"


def test_abandoned_external_release_is_conflict():
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    registry.abandon_release(api, operation, code, "operator-cancelled")
    api.releases.append({"tag_name": operation["release_tag"]})
    with pytest.raises(registry.RegistryError, match="unexpectedly exists"):
        registry.recovery_status(api, operation, code)


def test_recovery_workflow_has_no_signing_and_claims_before_publish():
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/worker-android-trusted-release.yml").read_text()
    recovery = workflow.split("\n  recover_signed:\n")[1]
    assert "inputs.operation == 'recover-signed'" in recovery
    assert "secrets." not in recovery and "actions/checkout" not in recovery
    assert "apksigner" not in recovery and "environment: android-signing" not in recovery
    assert recovery.index("recovery-status") < recovery.index("download-artifact")
    assert recovery.index("verify-recovered-signed") < recovery.index("claim-recovered-publication")
    assert recovery.index("claim-recovered-publication") < recovery.index("gh release create")
    assert recovery.index("gh release create") < recovery.index("reconcile-publication")
    assert '[[ "$RESERVATION_WORKFLOW_SHA" != "$GITHUB_SHA" ]]' in recovery
    assert "release_target=(--verify-tag --draft)" in recovery
    assert recovery.index("gh release create") < recovery.index("verify-recovered-draft")
    assert 'repo "$GITHUB_REPOSITORY" "${release_target[@]}"' in recovery


@pytest.mark.parametrize("fault", [None, "apk", "provenance", "checksum", "missing", "extra", "symlink", "abandoned"])
def test_verify_recovered_signed_bytes(tmp_path, fault):
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    evidence = dict(fingerprint=registry.fingerprint_for(operation, code, BUILD, BUILD),
                    unsigned_sha256=BUILD, build_fingerprint=BUILD)
    for stage in ("built", "verified"):
        registry.record_stage(api, operation, code, stage, **evidence)
    apk = tmp_path / "worker-arm64.apk"
    provenance = tmp_path / "PROVENANCE.txt"
    sums = tmp_path / "SHA256SUMS"
    apk.write_bytes(b"original")
    provenance.write_bytes(b"provenance")
    signed = sha256(apk.read_bytes()).hexdigest()
    sums.write_text(signed + "  worker-arm64.apk\n")
    pinned = registry.record_stage(api, operation, code, "signed", **evidence,
                                    signed_sha256=signed, provenance_sha256=sha256(provenance.read_bytes()).hexdigest())
    if fault == "apk":
        apk.write_bytes(b"replacement")
    elif fault == "provenance":
        provenance.write_bytes(b"replacement")
    elif fault == "checksum":
        sums.write_text("invalid")
    elif fault == "missing":
        apk.unlink()
    elif fault == "extra":
        (tmp_path / "extra").write_text("extra")
    elif fault == "symlink":
        apk.unlink()
        apk.symlink_to(provenance)
    elif fault == "abandoned":
        registry.abandon_release(api, operation, code, "operator-cancelled")
    if fault is None:
        assert registry.verify_recovered_signed(api, operation, code, tmp_path) == pinned
    else:
        with pytest.raises(registry.RegistryError):
            registry.verify_recovered_signed(api, operation, code, tmp_path)


def test_release_metadata_is_read_only_and_bound_to_receipt(claimed_release):
    api, operation, code = claimed_release
    before = dict(api.refs)
    with pytest.raises(registry.RegistryError, match="receipt"):
        registry.release_metadata(api, code)
    assert api.refs == before
    receipt = registry.reconcile_publication(api, operation, code)
    before = dict(api.refs)
    row = registry.release_metadata(api, code)
    assert registry.validate_release_metadata(row) == row
    assert row == registry.release_metadata(api, code)
    assert row["schema_version"] == 1 and row["state"] == "PUBLISHED"
    assert row["version_code"] == code
    assert row["version_name"] == operation["version"]
    assert row["release_id"] == receipt["release_id"]
    assert row["asset_id"] == receipt["assets"][registry.apk_name(operation)]["id"]
    assert row["signed_apk_sha256"] == receipt["assets"][registry.apk_name(operation)]["sha256"]
    assert row["source_sha"] == operation["source_sha"]
    assert row["build_fingerprint"] == BUILD
    assert (row["run_id"], row["run_attempt"], row["job_id"], row["artifact_id"]) == (41, 2, 51, 61)
    assert api.refs == before


def test_release_candidates_share_snapshot_and_ignore_historical_releases(claimed_release):
    api, operation, code = claimed_release
    registry.reconcile_publication(api, operation, code)
    expected = registry.release_metadata(api, code)
    api.releases += [
        {"tag_name": "worker-v0.1.3-test.5", "draft": False, "prerelease": True},
        {"tag_name": "arena-v2.0.0", "draft": False, "prerelease": False},
    ]
    routes = []

    def read_only(route, *, pages=False):
        routes.append(route)
        return api(route, pages=pages)

    assert registry.release_candidates(read_only) == [expected]
    assert routes.count("git/matching-refs/tags/android-release-code/") == 1
    assert routes.count("releases?per_page=100") == 1


def test_release_candidates_include_both_channels_at_same_base_version(tmp_path, claimed_release):
    api, pre, pre_code = claimed_release
    registry.reconcile_publication(api, pre, pre_code)
    latest = request(source=WORKFLOW, channel="Latest")
    latest_code = prepare_claimed_release(api, latest, tmp_path, release_id=82)
    registry.reconcile_publication(api, latest, latest_code)
    rows = registry.release_candidates(api)
    assert [(row["channel"], row["version_code"], row["version_name"]) for row in rows] == [
        ("Pre-release", pre_code, "0.1.4"), ("Latest", latest_code, "0.1.4"),
    ]


@pytest.mark.parametrize("fault", ["not-reconciled", "duplicate", "changed-asset", "changed-tag"])
def test_release_candidates_reject_incomplete_publications(claimed_release, fault):
    api, operation, code = claimed_release
    if fault != "not-reconciled":
        registry.reconcile_publication(api, operation, code)
    if fault == "duplicate":
        api.releases.append(dict(api.releases[0]))
    elif fault == "changed-asset":
        api.published_assets[81][0]["id"] += 500
    elif fault == "changed-tag":
        api.published_refs[operation["release_tag"]]["object"]["sha"] = "0" * 40
    with pytest.raises(registry.RegistryError):
        registry.release_candidates(api)


def test_tag_name_depends_only_on_the_version(monkeypatch, capsys):
    # Old reservations must keep their tag, so the rule cannot use dates or flags (#981).
    for version, prefix in (("0.1.4", "worker-v"), ("0.1.19", "worker-v"), ("0.1.20", "worker-android-v"),
                            ("0.1.100", "worker-android-v"), ("0.2.0", "worker-android-v")):
        latest = registry.release_identity("1", WORKFLOW, WORKFLOW, version, "Latest", "1")
        test = registry.release_identity("1", "b" * 40, WORKFLOW, version, "Pre-release", "7")
        assert latest["release_tag"] == f"{prefix}{version}"
        assert registry.apk_name(latest) == f"ai-chess-arena-{prefix}{version}-arm64.apk"
        assert test["release_tag"] == f"{prefix}{version}-test.7"
        assert registry.apk_name(test) == f"ai-chess-arena-{prefix}{version}-test7-arm64.apk"
        for request in (latest, test):
            for key, name in (("APP_VERSION", "version"), ("RELEASE_CHANNEL", "channel"), ("TEST_NUMBER", "sequence")):
                monkeypatch.setenv(key, request[name])
            monkeypatch.setattr("sys.argv", ["registry", "release-names"])
            registry.main()
            assert capsys.readouterr().out.split() == [request["release_tag"], registry.apk_name(request)]


def test_old_and_renamed_releases_share_one_registry(tmp_path):
    api = initialized()
    for index, version in enumerate(("0.1.19", "0.1.20")):
        operation = registry.release_identity("511", WORKFLOW, WORKFLOW, version, "Latest", "1")
        code = prepare_claimed_release(api, operation, tmp_path, release_id=81 + index)
        registry.reconcile_publication(api, operation, code)
    rows = registry.release_candidates(api)
    assert [row["release_tag"] for row in rows] == ["worker-v0.1.19", "worker-android-v0.1.20"]
    assert [registry.validate_release_metadata(row) for row in rows] == rows
    with pytest.raises(registry.RegistryError):
        registry.validate_release_metadata(rows[1] | {"release_tag": "worker-v0.1.20"})
    api.worker_tags.append("worker-android-v9.9.9")
    with pytest.raises(registry.RegistryError, match="unaccounted"):
        registry.release_candidates(api)


def test_windows_worker_tags_are_not_android_history(claimed_release):
    # Windows updater publishes worker-windows-* tags; they must not poison
    # the Android registry (feed, metadata and the next APK release).
    api, operation, code = claimed_release
    registry.reconcile_publication(api, operation, code)
    expected = registry.release_candidates(api)
    api.worker_tags += ["worker-windows-v0.1.8", "worker-windows-stable"]
    api.releases += [
        {"tag_name": "worker-windows-v0.1.8", "draft": False, "prerelease": False},
        {"tag_name": "worker-windows-stable", "draft": False, "prerelease": False},
    ]
    assert registry.release_candidates(api) == expected
    registry.release_metadata(api, code)
    assert not registry.is_android_worker_tag("worker-windows-v0.1.8")
    assert registry.is_android_worker_tag("worker-v0.1.8")
    # An Android-shaped tag that the registry does not know still fails closed.
    api.worker_tags.append("worker-v9.9.9")
    with pytest.raises(registry.RegistryError, match="unaccounted"):
        registry.release_candidates(api)


def test_release_candidates_allow_empty_only_after_registry_read():
    assert registry.release_candidates(initialized()) == []
    with pytest.raises(registry.RegistryError, match="not initialized"):
        registry.release_candidates(FakeGitHub())


@pytest.mark.parametrize("key,value", [
    ("schema_version", 2), ("schema_version", True), ("state", "SIGNED"),
    ("version_code", 0), ("version_code", True), ("version_code", 1000000000),
    ("asset_id", False), ("asset_size", 209715200), ("release_id", "81"),
    ("artifact_id", 0), ("run_attempt", 0), ("run_id", -1), ("job_id", None),
    ("channel", "Unknown"), ("channel", "Latest"), ("release_tag", "worker-v0.1.4-test.0"),
    ("asset_name", "../evil.apk"), ("package_id", "other"), ("abi", "x86"),
    ("certificate_sha256", "0" * 64), ("repository", "other/repo"),
    ("build_fingerprint", "bad"), ("provenance_sha256", "bad"),
    ("signed_apk_sha256", "A" * 64), ("source_sha", "bad")
])
def test_release_metadata_rejects_bad_fields(claimed_release, key, value):
    api, operation, code = claimed_release
    registry.reconcile_publication(api, operation, code)
    row = registry.release_metadata(api, code)
    row[key] = value
    with pytest.raises(registry.RegistryError):
        registry.validate_release_metadata(row)


@pytest.mark.parametrize("fault", ["missing", "extra", "duplicate-id", "changed-asset", "deleted-release", "changed-tag", "missing-origin"])
def test_release_metadata_fails_closed(claimed_release, fault):
    api, operation, code = claimed_release
    registry.reconcile_publication(api, operation, code)
    row = registry.release_metadata(api, code)
    if fault == "missing":
        del row["asset_id"]
    elif fault == "extra":
        row["unexpected"] = True
    elif fault == "duplicate-id":
        row["provenance_asset_id"] = row["asset_id"]
    elif fault == "changed-asset":
        api.published_assets[81][0]["id"] += 500
    elif fault == "deleted-release":
        api.releases.clear()
    elif fault == "changed-tag":
        api.published_refs[operation["release_tag"]]["object"]["sha"] = "c" * 40
    elif fault == "missing-origin":
        ref = api.refs[registry.PREFIX + f"signed-{code}"]
        tag = api.tags[ref["object"]["sha"]]
        record = json.loads(tag["message"])
        del record["sign_origin"]
        tag["message"] = json.dumps(record)
    before = dict(api.refs)
    with pytest.raises(registry.RegistryError):
        if fault in ("missing", "extra", "duplicate-id"):
            registry.validate_release_metadata(row)
        else:
            registry.release_metadata(api, code)
    assert api.refs == before


def test_recovery_download_is_pinned_to_signed_origin():
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/worker-android-trusted-release.yml").read_text()
    recovery = workflow.split("\n  recover_signed:\n")[1]
    assert ".evidence.sign_origin" in recovery
    assert ".run_id == $run" in recovery
    assert "actions/jobs/$job_id" in recovery
    assert "actions/artifacts/$artifact_id" in recovery
    assert ("artifact-ids: ${{ steps.recovery_origin.outputs.artifact_id }}\n"
            "          path: recovered\n"
            "          merge-multiple: true") in recovery
    assert "name: worker-release-original-key-verified" not in recovery
    publish = workflow.split("\n  publish:\n")[1].split("\n  reconcile:\n")[0]
    assert ("artifact-ids: ${{ needs.sign.outputs.artifact_id }}\n"
            "          path: dist\n"
            "          merge-multiple: true") in publish
    assert '--sign-origin "$sign_origin"' in publish


def test_release_metadata_latest_shape(claimed_release):
    api, operation, code = claimed_release
    registry.reconcile_publication(api, operation, code)
    row = registry.release_metadata(api, code)
    row.update(channel="Latest", release_tag="worker-v0.1.4",
               asset_name="ai-chess-arena-worker-v0.1.4-arm64.apk",
               source_sha=row["workflow_sha"])
    row["release_operation_id"] = registry.release_operation_id(request(source=WORKFLOW, channel="Latest"), code)
    assert registry.validate_release_metadata(row) == row


def test_metadata_rejects_reserved_and_abandoned():
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True)
    for abandoned in (False, True):
        if abandoned:
            registry.abandon_release(api, operation, code, "operator-cancelled")
        before = dict(api.refs)
        with pytest.raises(registry.RegistryError, match="receipt"):
            registry.release_metadata(api, code)
        assert before == api.refs


@pytest.mark.parametrize("field,value", [
    ("release_operation_id", "f" * 64), ("source_pr", 512), ("sequence", 7),
    ("version_code", 1005), ("source_sha", "c" * 40), ("workflow_sha", "c" * 40),
    ("checksum_sha256", "invalid"), ("checksum_size", False), ("provenance_size", 0)
])
def test_metadata_identity_and_companion_evidence(claimed_release, field, value):
    api, operation, code = claimed_release
    receipt = registry.reconcile_publication(api, operation, code)
    row = registry.release_metadata(api, code)
    assert row["checksum_sha256"] == receipt["assets"]["SHA256SUMS"]["sha256"]
    assert row["checksum_size"] == receipt["assets"]["SHA256SUMS"]["size"]
    assert row["provenance_size"] == receipt["assets"]["PROVENANCE.txt"]["size"]
    row[field] = value
    with pytest.raises(registry.RegistryError):
        registry.validate_release_metadata(row)


def test_metadata_rejects_unaccounted_release_and_duplicate_record(claimed_release):
    api, operation, code = claimed_release
    registry.reconcile_publication(api, operation, code)
    api.releases.append({"tag_name": "worker-v9.9.9"})
    with pytest.raises(registry.RegistryError, match="unaccounted"):
        registry.release_metadata(api, code)
    api.releases.pop()
    ref = api.refs[registry.PREFIX + f"signed-{code}"]
    tag = api.tags[ref["object"]["sha"]]
    tag["message"] = tag["message"].replace('"schema": 2', '"schema": 2, "schema": 2')
    with pytest.raises(registry.RegistryError, match="duplicate JSON key"):
        registry.release_metadata(api, code)


def reviewed_withdrawal(api, operation, code, *, signing="not-signed", status="completed",
                       artifacts=(), signing_result="skipped"):
    import base64

    evidence = "f" * 40
    op_id = registry.release_operation_id(operation, code)
    path = f"contents/docs/release-withdrawals/{op_id}.json?ref={evidence}"
    review = {"schema": 1, "operation_id": op_id, "version_code": code,
              "distribution": "none", "signing": signing}

    def audited_api(route, **kwargs):
        if route == path:
            return {"encoding": "base64", "content": base64.b64encode(json.dumps(review).encode()).decode()}
        if route == "actions/runs/123":
            return {"id": 123, "status": status, "head_sha": operation["workflow_sha"]}
        if route == "actions/runs/123/artifacts?per_page=100":
            return {"total_count": len(artifacts), "artifacts": artifacts}
        if route == "actions/runs/123/jobs?filter=all&per_page=100":
            step = {"name": registry.SIGNING_STEP, "conclusion": signing_result}
            return {"total_count": 1, "jobs": [{"name": "sign", "status": "completed",
                    "conclusion": "failure", "steps": [step]}]}
        return api(route, **kwargs)

    return registry.clear_abandoned_code(audited_api, operation, code, evidence)


def test_allocation_journal_reuses_independent_codes_and_fences_old_operations():
    api = initialized(1004)
    legacy = request("1")
    assert registry.process_release(api, legacy, reserve=True) == 1005
    registry.abandon_release(api, legacy, 1005, "operator-cancelled")
    with pytest.raises(registry.RegistryError, match="not eligible for reuse clearance"):
        reviewed_withdrawal(api, legacy, 1005)

    for number, sequence in ((1006, "2"), (1007, "3")):
        old = request(sequence)
        assert registry.process_release(api, old, reserve=True, journal=True) == number
        registry.abandon_release(api, old, number, "operator-cancelled")
        with pytest.raises(registry.RegistryError, match="not eligible for reuse"):
            registry.process_release(api, request("9"), reserve=True, journal=True, reuse_code=number)
        reviewed_withdrawal(api, old, number)

    for number, previous, sequence in ((1006, "2", "4"), (1007, "3", "5")):
        operation = request(sequence)
        assert registry.process_release(api, operation, reserve=True, journal=True, reuse_code=number) == number
        assert registry.process_release(api, operation, reserve=False, expected=number) == number
        with pytest.raises(registry.RegistryError, match="highest reservation"):
            registry.process_release(api, request(previous), reserve=False, expected=number)
        with pytest.raises(registry.RegistryError, match="not current"):
            registry.record_stage(api, request(previous), number, "built",
                                  fingerprint="0" * 64, unsigned_sha256="b" * 64, build_fingerprint=BUILD)
        registry.abandon_release(api, operation, number, "operator-cancelled")

    assert registry.process_release(api, request("6"), reserve=True, journal=True) == 1008
    for revision in range(1, 6):
        assert f"{registry.PREFIX}allocation-{revision}" in api.refs


@pytest.mark.parametrize("both_reuse", [True, False])
def test_new_and_reused_allocations_share_one_atomic_revision(both_reuse):
    api = initialized(1004)
    old = request("1")
    assert registry.process_release(api, old, reserve=True, journal=True) == 1005
    registry.abandon_release(api, old, 1005, "operator-cancelled")
    reviewed_withdrawal(api, old, 1005)
    api.create_barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(registry.process_release, api, request("2"), reserve=True, journal=True, reuse_code=1005)
        second = pool.submit(registry.process_release, api, request("3"), reserve=True, journal=True,
                             reuse_code=1005 if both_reuse else None)
        successes = [job.result() for job in (first, second) if job.exception() is None]
        assert len(successes) == 1
        assert any(isinstance(job.exception(), registry.RegistryError) for job in (first, second))
    records = registry.read_registry(api)[1]
    assert records.revision == 2 and records.current_code == successes[0]


def test_withdrawal_reconciles_signing_before_releasing_number():
    api = initialized(1004)
    old = request("1")
    code = registry.process_release(api, old, reserve=True, journal=True)
    digest = "b" * 64
    fingerprint = registry.fingerprint_for(old, code, digest, BUILD)
    for stage in ("built", "verified"):
        registry.record_stage(api, old, code, stage, fingerprint=fingerprint,
                              unsigned_sha256=digest, build_fingerprint=BUILD)
    registry.authorize_signing(api, old, code, digest, BUILD, "123")
    registry.abandon_release(api, old, code, "operator-cancelled")
    with pytest.raises(registry.RegistryError, match="run is not reconciled"):
        reviewed_withdrawal(api, old, code, status="in_progress")
    with pytest.raises(registry.RegistryError, match="artifact has not been retired"):
        reviewed_withdrawal(api, old, code, signing="artifact-withdrawn",
                            artifacts=[{"name": registry.SIGNED_ARTIFACT}])
    with pytest.raises(registry.RegistryError, match="requires artifact withdrawal"):
        reviewed_withdrawal(api, old, code, signing_result="success")
    reviewed_withdrawal(api, old, code, signing="artifact-withdrawn", signing_result="success")
    assert registry.process_release(api, request("2"), reserve=True, journal=True, reuse_code=code) == code


def test_publication_journal_keeps_a_deleted_release_above_the_reuse_floor(tmp_path):
    api = initialized(1004)
    old, newer, third = (request(sequence) for sequence in ("1", "2", "3"))
    assert registry.process_release(api, old, reserve=True, journal=True) == 1005
    registry.abandon_release(api, old, 1005, "artifact-unrecoverable")
    reviewed_withdrawal(api, old, 1005)
    code = registry.process_release(api, newer, reserve=True, journal=True)
    assert code == 1006
    contents = {name: name.encode() for name in registry.expected_names(newer)}
    for name, data in contents.items():
        (tmp_path / name).write_bytes(data)
    digest = "b" * 64
    evidence = {"fingerprint": registry.fingerprint_for(newer, code, digest, BUILD),
                "unsigned_sha256": digest, "build_fingerprint": BUILD}
    for stage in ("built", "verified"):
        registry.record_stage(api, newer, code, stage, **evidence)
    registry.authorize_signing(api, newer, code, digest, BUILD, "123")
    signed = sha256(contents[registry.apk_name(newer)]).hexdigest()
    registry.record_stage(api, newer, code, "signed", **evidence, signed_sha256=signed,
                          provenance_sha256=sha256(contents["PROVENANCE.txt"]).hexdigest(),
                          sign_origin={"repository": registry.REPOSITORY, "run_id": 123,
                                       "run_attempt": 1, "job_id": 51, "artifact_id": 61})
    registry.claim_publication(api, newer, code, signed, tmp_path)
    with pytest.raises(registry.RegistryError, match="unreconciled publication"):
        registry.process_release(api, third, reserve=True, journal=True, reuse_code=1005)
    tag = newer["release_tag"]
    api.published_refs[tag] = {"ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": SOURCE}}
    api.releases = [{"id": 81, "tag_name": tag, "draft": False, "prerelease": True}]
    api.published_assets[81] = [
        {"id": 10 + i, "name": name, "state": "uploaded", "size": len(data),
         "digest": "sha256:" + sha256(data).hexdigest()}
        for i, (name, data) in enumerate(sorted(contents.items()))
    ]
    registry.reconcile_publication(api, newer, code)
    assert registry.release_metadata(api, code)["release_operation_id"] == registry.release_operation_id(newer, code)
    api.releases.clear()
    api.published_refs.clear()
    for retired_code in (1005, 1006):
        with pytest.raises(registry.RegistryError, match="not eligible for reuse"):
            registry.process_release(api, third, reserve=True, journal=True, reuse_code=retired_code)
    assert registry.process_release(api, third, reserve=True, journal=True) == 1007


@pytest.fixture
def prepared_recovery(tmp_path):
    return prepare_journal_recovery(tmp_path, request(source=WORKFLOW, channel="Latest"))


def prepare_journal_recovery(tmp_path, operation):
    api = initialized()
    code = registry.process_release(api, operation, reserve=True, journal=True)
    contents = {name: name.encode() for name in registry.expected_names(operation)}
    for name, data in contents.items():
        (tmp_path / name).write_bytes(data)
    signed = sha256(contents[registry.apk_name(operation)]).hexdigest()
    evidence = dict(fingerprint=registry.fingerprint_for(operation, code, BUILD, BUILD),
                    unsigned_sha256=BUILD, build_fingerprint=BUILD)
    for stage in ("built", "verified"):
        registry.record_stage(api, operation, code, stage, **evidence)
    registry.record_stage(api, operation, code, "signed", **evidence,
                          signed_sha256=signed, provenance_sha256=sha256(contents["PROVENANCE.txt"]).hexdigest(),
                          sign_origin={"repository": registry.REPOSITORY, "run_id": 41,
                                       "run_attempt": 2, "job_id": 51, "artifact_id": 61})
    tag = operation["release_tag"]
    api.worker_tags.append(tag)
    api.published_refs[tag] = {"ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": operation["source_sha"]}}
    api.published_assets[81] = [
        {"id": 10 + i, "name": name, "state": "uploaded", "size": len(data),
         "digest": "sha256:" + sha256(data).hexdigest()}
        for i, (name, data) in enumerate(sorted(contents.items()))
    ]
    return api, operation, code, signed, tmp_path


def test_prepared_recovery_preserves_original_source_with_new_workflow_anchor(prepared_recovery):
    api, operation, code, signed, directory = prepared_recovery
    anchor, receipt_anchor = "c" * 40, "d" * 40
    tag = operation["release_tag"]
    assert registry.recovery_status(api, operation, code, prepared=True)["state"] == "SIGNED"
    with pytest.raises(registry.RegistryError, match="release tag already exists"):
        registry.claim_publication(api, operation, code, signed, directory)
    registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)
    _, _, claims, _ = registry.read_registry(api)
    assert claims[code][1] == anchor
    assert claims[code][0]["recovery"] == {"source_sha": WORKFLOW, "workflow_sha": anchor, "tag_sha": WORKFLOW}
    with pytest.raises(registry.RegistryError, match="publication already claimed"):
        registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)
    with pytest.raises(registry.RegistryError, match="release missing"):
        registry.reconcile_publication(api, operation, code, recovery_workflow_sha=anchor)
    api.releases.append({"id": 81, "tag_name": tag, "draft": True, "prerelease": False})
    before = dict(api.refs)
    last_asset = api.published_assets[81].pop()
    with pytest.raises(registry.RegistryError, match="draft release assets"):
        registry.reconcile_publication(api, operation, code, verify_draft=True)
    api.published_assets[81].append(last_asset)
    assert registry.reconcile_publication(api, operation, code, verify_draft=True)["release_id"] == 81
    assert api.refs == before
    with pytest.raises(registry.RegistryError, match="published release identity"):
        registry.reconcile_publication(api, operation, code, recovery_workflow_sha=anchor)
    api.releases[0]["draft"] = False
    receipt = registry.reconcile_publication(api, operation, code, recovery_workflow_sha=receipt_anchor)
    assert registry.read_registry(api)[3][code] == (receipt, receipt_anchor)
    assert registry.release_metadata(api, code)["source_sha"] == WORKFLOW


@pytest.mark.parametrize("condition", ["missing", "foreign", "existing-release", "same-workflow"])
def test_prepared_recovery_requires_exact_unpublished_tag_and_new_workflow(prepared_recovery, condition):
    api, operation, code, signed, directory = prepared_recovery
    tag = operation["release_tag"]
    if condition == "missing":
        del api.published_refs[tag]
    elif condition == "foreign":
        api.published_refs[tag]["object"]["sha"] = SOURCE
    elif condition == "existing-release":
        api.releases.append({"tag_name": tag, "draft": True})
    anchor = WORKFLOW if condition == "same-workflow" else "c" * 40
    refs = dict(api.refs)
    with pytest.raises(registry.RegistryError, match="release tag|recovery claim identity"):
        registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)
    assert api.refs == refs


def test_prepared_recovery_rejects_moved_tag_after_claim(prepared_recovery):
    api, operation, code, signed, directory = prepared_recovery
    anchor = "c" * 40
    registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)
    tag = operation["release_tag"]
    replacement = "e" * 40
    api.tags[replacement] = {"tag": tag, "object": {"type": "commit", "sha": WORKFLOW}}
    api.published_refs[tag]["object"] = {"type": "tag", "sha": replacement}
    with pytest.raises(registry.RegistryError, match="tag changed after claim"):
        registry.reconcile_publication(api, operation, code, recovery_workflow_sha=anchor)
    assert not registry.read_registry(api)[3]


def test_prepared_recovery_lost_claim_response_does_not_authorize_another_publish(prepared_recovery):
    api, operation, code, signed, directory = prepared_recovery
    anchor = "c" * 40

    def loses_claim_response(route, *, body=None, pages=False):
        response = api(route, body=body, pages=pages)
        if route == "git/refs" and body["ref"].endswith(f"-publish-{code}"):
            raise registry.RegistryError("claim response lost")
        return response

    with pytest.raises(registry.RegistryError, match="claim response lost"):
        registry.claim_publication(loses_claim_response, operation, code, signed, directory,
                                   recovery_workflow_sha=anchor)
    assert registry.recovery_status(api, operation, code, prepared=True)["state"] == "PUBLICATION_CLAIMED"
    with pytest.raises(registry.RegistryError, match="publication already claimed"):
        registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)


def schema3_allocation(operation, code, revision=1, kind="pr-head"):
    return {
        "schema": 3, "version_code": code, "revision": revision, **operation,
        "source_kind": kind, "source_policy_version": 1,
        "source_authorization": {
            "repository": registry.REPOSITORY, "pr": operation["pr"],
            "source_sha": operation["source_sha"],
            "workflow_sha": operation["workflow_sha"],
            "workflow_ref": registry.SOURCE_WORKFLOW_REF,
            "run_id": 41, "run_attempt": 2, "job_id": 51,
        },
    }


def append_fake_allocation(api, record):
    registry.create_record(api, f"allocation-{record['revision']}",
                           record["source_sha"], record)


@pytest.mark.parametrize("kind", ["pr-head", "merged-main"])
def test_schema3_read_preserves_operation_id(kind):
    api = initialized()
    operation = request(source=SOURCE if kind == "pr-head" else WORKFLOW)
    record = schema3_allocation(operation, 1004, kind=kind)
    append_fake_allocation(api, record)
    before = json.dumps(api.tags, sort_keys=True)
    records = registry.read_registry(api)[1]
    op_id = registry.release_operation_id(operation, 1004)
    assert records[1004] == operation
    assert records.operation_keys[1004] == op_id
    assert records.source_identities[op_id] == {
        key: record[key] for key in ("source_kind", "source_policy_version", "source_authorization")
    }
    assert records.schema3_seen
    assert registry.read_registry(api)[1].source_identities == records.source_identities
    assert json.dumps(api.tags, sort_keys=True) == before


@pytest.mark.parametrize("field,value", [
    ("schema", 4), ("source_kind", "unknown"), ("source_policy_version", True),
    ("source_policy_version", 2), ("source_kind", "merged-main"),
    ("source_authorization", {}), ("extra", True),
])
def test_schema3_rejects_unknown_envelopes(field, value):
    api = initialized()
    record = schema3_allocation(request(), 1004)
    record[field] = value
    append_fake_allocation(api, record)
    with pytest.raises(registry.RegistryError):
        registry.read_registry(api)


@pytest.mark.parametrize("field,value", [
    ("repository", "other/repo"), ("pr", "512"), ("source_sha", "c" * 40),
    ("workflow_sha", "c" * 40), ("run_id", True), ("run_attempt", 0),
    ("job_id", "51"), ("workflow_ref", "other/workflow"),
    ("token", "unexpected"),
])
def test_schema3_rejects_mismatched_authorization(field, value):
    api = initialized()
    record = schema3_allocation(request(), 1004)
    record["source_authorization"][field] = value
    append_fake_allocation(api, record)
    with pytest.raises(registry.RegistryError):
        registry.read_registry(api)


def test_schema3_preserves_legacy_history_and_reused_code_identity():
    api = initialized()
    old = request("1")
    code = registry.process_release(api, old, reserve=True, journal=True)
    registry.abandon_release(api, old, code, "operator-cancelled")
    reviewed_withdrawal(api, old, code)
    before = dict(api.refs)
    old_id = registry.release_operation_id(old, code)
    new = request("2")
    append_fake_allocation(api, schema3_allocation(new, code, revision=2))
    records = registry.read_registry(api)[1]
    new_id = registry.release_operation_id(new, code)
    assert old_id != new_id and records.operation_keys[code] == new_id
    assert records.source_identities[old_id]["source_kind"] == "pr-head"
    assert records.source_identities[old_id]["source_authorization"] is None
    assert records.source_identities[new_id]["source_policy_version"] == 1
    assert all(api.refs[key] == value for key, value in before.items())


def test_schema3_rejects_historical_operation_collision():
    api = initialized()
    operation = request()
    code = registry.process_release(api, operation, reserve=True, journal=True)
    registry.abandon_release(api, operation, code, "operator-cancelled")
    reviewed_withdrawal(api, operation, code)
    append_fake_allocation(api, schema3_allocation(operation, code, revision=2))
    with pytest.raises(registry.RegistryError, match="duplicate allocation operation identity"):
        registry.read_registry(api)


def test_schema3_blocks_old_writer_and_keeps_history():
    api = initialized()
    operation = request()
    code = 1004
    append_fake_allocation(api, schema3_allocation(operation, code))
    before = json.dumps(api.tags, sort_keys=True)
    for action in (
        lambda: registry.process_release(api, operation, reserve=True, journal=True),
        lambda: registry.process_release(api, operation, reserve=False, expected=code),
        lambda: registry.abandon_release(api, operation, code, "operator-cancelled"),
        lambda: registry.record_stage(api, operation, code, "built",
                                      fingerprint=BUILD, unsigned_sha256=BUILD, build_fingerprint=BUILD),
        lambda: registry.verify_stage(api, operation, code, "verified", BUILD, BUILD),
    ):
        with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
            action()
    assert registry.recovery_status(api, operation, code)["state"] == "RESERVED"
    assert json.dumps(api.tags, sort_keys=True) == before


def test_schema3_rejects_journal_downgrade():
    api = initialized()
    operation = request()
    code = 1004
    append_fake_allocation(api, schema3_allocation(operation, code))
    key = f"op-{registry.release_operation_id(operation, code)}-publish-{code}"
    registry.create_record(api, key, SOURCE,
                           registry.abandonment_record(operation, code, "operator-cancelled"))
    append_fake_allocation(api, {"schema": 2, "version_code": 1005, "revision": 2, **request("7")})
    with pytest.raises(registry.RegistryError, match="schema downgrade"):
        registry.read_registry(api)


def test_schema1_and_schema2_keep_historical_source_policy():
    api = initialized()
    first = request()
    registry.process_release(api, first, reserve=True)
    registry.abandon_release(api, first, 1004, "operator-cancelled")
    second = request(source=WORKFLOW, channel="Latest")
    registry.process_release(api, second, reserve=True, journal=True)
    before = json.dumps(api.tags, sort_keys=True)
    records = registry.read_registry(api)[1]
    assert not records.schema3_seen
    for operation, code, kind in ((first, 1004, "pr-head"), (second, 1005, "merged-main")):
        op_id = registry.release_operation_id(operation, code)
        assert records.source_identities[op_id] == {
            "source_kind": kind, "source_policy_version": 0, "source_authorization": None
        }
        assert records[code] == operation
    assert json.dumps(api.tags, sort_keys=True) == before


@pytest.mark.parametrize("kind,channel", [
    ("pr-head", "Pre-release"), ("merged-main", "Pre-release"), ("merged-main", "Latest"),
])
def test_schema3_public_v1_projection_and_recovery(tmp_path, kind, channel):
    operation = request(source=SOURCE if kind == "pr-head" else WORKFLOW, channel=channel)
    api, operation, code, signed, directory = prepare_journal_recovery(tmp_path, operation)
    anchor = "c" * 40
    registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)
    api.releases.append({"id": 81, "tag_name": operation["release_tag"],
                         "draft": False, "prerelease": channel == "Pre-release"})
    registry.reconcile_publication(api, operation, code, recovery_workflow_sha=anchor)
    expected = registry.release_metadata(api, code)
    # Construct a synthetic historical snapshot, not a registry update.
    allocation = api.refs[registry.PREFIX + "allocation-1"]["object"]["sha"]
    api.tags[allocation]["message"] = json.dumps(schema3_allocation(operation, code, kind=kind))
    before = json.dumps(api.tags, sort_keys=True)
    assert registry.release_metadata(api, code) == expected
    assert registry.release_candidates(api) == [expected]
    assert registry.recovery_status(api, operation, code) == {
        "state": "PUBLISHED", "action": "reconcile-only"
    }
    assert json.dumps(api.tags, sort_keys=True) == before


def test_schema3_pending_claim_remains_reconcile_only(prepared_recovery):
    api, operation, code, signed, directory = prepared_recovery
    anchor = "c" * 40
    registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)
    allocation = api.refs[registry.PREFIX + "allocation-1"]["object"]["sha"]
    api.tags[allocation]["message"] = json.dumps(schema3_allocation(operation, code, kind="merged-main"))
    before = json.dumps(api.tags, sort_keys=True)
    assert registry.recovery_status(api, operation, code) == {
        "state": "PUBLICATION_CLAIMED", "action": "reconcile-only"
    }
    with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
        registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)
    assert json.dumps(api.tags, sort_keys=True) == before


def test_schema3_exact_retry_does_not_replace_authorization():
    api = initialized()
    operation = request()
    record = schema3_allocation(operation, 1004)
    append_fake_allocation(api, record)
    ref = api.refs[registry.PREFIX + "allocation-1"]
    original = api.tags[ref["object"]["sha"]]["message"]
    registry.create_or_confirm(api, "allocation-1", SOURCE, record)
    changed = {**record, "source_authorization": {
        **record["source_authorization"], "run_id": 42
    }}
    with pytest.raises(registry.RegistryError):
        registry.create_or_confirm(api, "allocation-1", SOURCE, changed)
    assert api.refs[registry.PREFIX + "allocation-1"] == ref
    assert api.tags[ref["object"]["sha"]]["message"] == original
    assert registry.read_registry(api)[1].source_identities[
        registry.release_operation_id(operation, 1004)
    ]["source_authorization"]["run_id"] == 41


def test_schema3_mixed_history_consumers_and_rollback(tmp_path):
    import android_release_feed as feed
    from tools.visual_preview import source_from_release

    api = initialized()
    first = request()
    first_code = prepare_claimed_release(api, first, tmp_path, release_id=81)
    registry.reconcile_publication(api, first, first_code)
    second = request("7", source=WORKFLOW, channel="Latest")
    second_code = registry.process_release(api, second, reserve=True, journal=True)
    registry.abandon_release(api, second, second_code, "operator-cancelled")
    reviewed_withdrawal(api, second, second_code)
    old_refs = json.dumps(api.refs, sort_keys=True)
    old_tags = dict(api.tags)
    expected = registry.release_candidates(api)
    assert len(expected) == 1
    old_source = source_from_release(expected[0])
    before = registry.read_registry(api)[1]
    assert not before.schema3_seen
    registry.require_legacy_writer(before)

    third = request("8", source=WORKFLOW)
    append_fake_allocation(api, schema3_allocation(third, second_code, revision=2, kind="merged-main"))
    records = registry.read_registry(api)[1]
    assert records.schema3_seen
    assert records.current_code == second_code and records.revision == 2
    assert len(records.source_identities) == 3
    assert all(api.tags[key] == value for key, value in old_tags.items())
    assert json.dumps({k: api.refs[k] for k in json.loads(old_refs)}, sort_keys=True) == old_refs

    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)
    with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
        registry.require_legacy_writer(records)
    assert registry.release_candidates(api) == expected
    cache = feed.ReleaseCandidateFeed(lambda: registry.release_candidates(api))
    assert cache.read()["candidates"] == expected
    assert source_from_release(expected[0]) == old_source
    assert registry.recovery_status(api, first, first_code)["state"] == "PUBLISHED"
    assert registry.recovery_status(api, third, second_code)["state"] == "RESERVED"
    with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
        registry.process_release(api, request("9"), reserve=True, journal=True)
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot


def test_historical_pr_head_with_equal_shas_is_not_reclassified():
    api = initialized()
    operation = request(source=WORKFLOW)
    code = registry.process_release(api, operation, reserve=True, journal=True)
    records = registry.read_registry(api)[1]
    identity = records.source_identities[registry.release_operation_id(operation, code)]
    assert identity["source_kind"] == "pr-head"
    assert identity["source_authorization"] is None


def test_schema3_is_not_a_lifecycle_evidence_schema():
    api = initialized()
    record = schema3_allocation(request(), 1004)
    append_fake_allocation(api, record)
    op_id = registry.release_operation_id(request(), 1004)
    registry.create_record(api, f"op-{op_id}-built-1004", SOURCE, record)
    with pytest.raises(registry.RegistryError, match="schema 3 only applies to allocations"):
        registry.read_registry(api)


def test_schema3_rejects_operation_id_collision_between_distinct_requests(monkeypatch):
    api = initialized()
    first = request()
    first_code = registry.process_release(api, first, reserve=True)
    registry.abandon_release(api, first, first_code, "operator-cancelled")
    second = request("7", source=WORKFLOW)
    second_code = first_code + 1
    append_fake_allocation(api, schema3_allocation(second, second_code, kind="merged-main"))
    original = registry.release_operation_id
    collision = original(first, first_code)

    def collision_for_second(operation, code):
        if operation == second and code == second_code:
            return collision
        return original(operation, code)

    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)
    monkeypatch.setattr(registry, "release_operation_id", collision_for_second)
    with pytest.raises(registry.RegistryError, match="duplicate allocation operation identity"):
        registry.read_registry(api)
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot


def test_schema3_pending_receipt_does_not_authorize_legacy_write(prepared_recovery):
    api, operation, code, signed, directory = prepared_recovery
    anchor = "c" * 40
    registry.claim_publication(api, operation, code, signed, directory, recovery_workflow_sha=anchor)
    api.releases.append({"id": 81, "tag_name": operation["release_tag"],
                         "draft": False, "prerelease": False})
    # Synthetic persisted history: not an update to any real journal.
    allocation = api.refs[registry.PREFIX + "allocation-1"]["object"]["sha"]
    api.tags[allocation]["message"] = json.dumps(schema3_allocation(operation, code, kind="merged-main"))
    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)
    assert registry.recovery_status(api, operation, code) == {
        "state": "PUBLICATION_CLAIMED", "action": "reconcile-only"
    }
    with pytest.raises(registry.RegistryError, match="receipt required"):
        registry.reconcile_publication(api, operation, code, read_only=True, recovery_workflow_sha=anchor)
    with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
        registry.reconcile_publication(api, operation, code, recovery_workflow_sha="d" * 40)
    assert registry.read_registry(api)[3] == {}
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot


def test_tr08_snapshot_model_preserves_journal_and_never_grants_write(tmp_path):
    operation = request(source=WORKFLOW, channel="Pre-release")
    api, _, code, signed, directory = prepare_journal_recovery(tmp_path, operation)
    # A normal unclaimed synthetic release, not prepared-tag recovery.
    api.worker_tags.clear()
    api.published_refs.clear()
    allocation_sha = api.refs[registry.PREFIX + "allocation-1"]["object"]["sha"]
    legacy = api.tags[allocation_sha]["message"]
    schema3 = json.dumps(schema3_allocation(operation, code, kind="merged-main"))
    api.tags[allocation_sha]["message"] = schema3
    main = [WORKFLOW]

    def read_only(route, *, body=None, pages=False):
        assert body is None, "decision model must never write"
        if route == "git/ref/heads/main":
            if main[0] is None:
                raise registry.RegistryError("main unavailable")
            return {"ref": "refs/heads/main",
                    "object": {"type": "commit", "sha": main[0]}}
        return api(route, pages=pages)

    def decide(outcome, valid=True, claim=None):
        return registry.tr08_snapshot_decision(
            read_only, operation, code, claim_outcome=outcome,
            authorization_valid=valid, confirmed_claim=claim)

    before = json.dumps([api.refs, api.tags], sort_keys=True)
    assert decide("not-attempted") == {"decision": "ELIGIBLE", "main_changed": False}
    main[0] = "c" * 40
    assert decide("not-attempted") == {"decision": "STOP", "main_changed": True}
    assert decide("unknown") == {"decision": "RECONCILE", "main_changed": None}
    main[0] = None
    assert decide("not-attempted") == {"decision": "STOP", "main_changed": None}
    assert decide("not-attempted", valid=False)["decision"] == "STOP"
    with pytest.raises(registry.RegistryError, match="matching durable evidence"):
        decide("confirmed")
    assert json.dumps([api.refs, api.tags], sort_keys=True) == before

    # Generate a synthetic claim using the existing fixture writer, then
    # represent the same history as schema 3 for read-only decision tests.
    api.tags[allocation_sha]["message"] = legacy
    registry.claim_publication(api, operation, code, signed, directory)
    claim = registry.read_registry(api)[2][code][0]
    api.tags[allocation_sha]["message"] = schema3
    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)
    main[0] = "d" * 40
    assert decide("confirmed", claim=claim) == {"decision": "PINNED SNAPSHOT", "main_changed": True}
    assert decide("unknown", claim=claim) == {"decision": "RECONCILE", "main_changed": None}
    assert decide("not-attempted")["decision"] == "RECONCILE"
    assert decide("confirmed", valid=False, claim=claim)["decision"] == "STOP"
    with pytest.raises(registry.RegistryError, match="matching durable evidence"):
        decide("confirmed", claim={**claim, "signed_sha256": "f" * 64})
    main[0] = None
    assert decide("confirmed", claim=claim)["decision"] == "RECONCILE"
    with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
        registry.claim_publication(api, operation, code, signed, directory)
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot


def test_tr08_lost_claim_response_and_concurrent_main_change(tmp_path):
    operation = request(source=WORKFLOW, channel="Pre-release")
    api, _, code, signed, directory = prepare_journal_recovery(tmp_path, operation)
    api.worker_tags.clear()
    api.published_refs.clear()
    main = [WORKFLOW]
    claims_attempted = []

    def lost_response(route, *, body=None, pages=False):
        result = api(route, body=body, pages=pages)
        if route == "git/refs" and body and "-publish-" in body.get("ref", ""):
            claims_attempted.append(body["ref"])
            main[0] = "d" * 40
            raise registry.RegistryError("synthetic claim response lost")
        return result

    # Existing fixture writer models a committed claim with a lost ACK.
    with pytest.raises(registry.RegistryError, match="claim response lost"):
        registry.claim_publication(lost_response, operation, code, signed, directory)
    assert len(claims_attempted) == 1
    allocation_sha = api.refs[registry.PREFIX + "allocation-1"]["object"]["sha"]
    api.tags[allocation_sha]["message"] = json.dumps(
        schema3_allocation(operation, code, kind="merged-main"))
    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)

    def reader(route, *, body=None, pages=False):
        assert body is None
        if route == "git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": main[0]}}
        return api(route, pages=pages)

    assert registry.tr08_snapshot_decision(
        reader, operation, code, claim_outcome="unknown",
        authorization_valid=True)["decision"] == "RECONCILE"
    assert registry.tr08_snapshot_decision(
        reader, operation, code, claim_outcome="not-attempted",
        authorization_valid=True)["decision"] == "RECONCILE"
    assert registry.recovery_status(api, operation, code)["action"] == "reconcile-only"
    with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
        registry.claim_publication(lost_response, operation, code, signed, directory)
    assert len(claims_attempted) == 1
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot


@pytest.fixture
def manual_lifecycle(tmp_path, monkeypatch):
    from copy import deepcopy
    operation = request(source=WORKFLOW, channel="Pre-release")
    api, _, code, signed, directory = prepare_journal_recovery(tmp_path, operation)
    api.worker_tags.clear()
    api.published_refs.clear()
    allocation_sha = api.refs[registry.PREFIX + "allocation-1"]["object"]["sha"]
    legacy = api.tags[allocation_sha]["message"]
    allocation = schema3_allocation(operation, code, kind="merged-main")
    allocation["source_authorization"].update(run_id=31, run_attempt=1, job_id=35)
    # Model the independently recorded signing intent in synthetic history only.
    records = registry.read_registry(api)[1]
    registry.create_record(api, records.evidence_key("sign-intent-41", code), WORKFLOW,
                           registry.sign_intent_record(operation, code, "41",
                                                       registry.fingerprint_for(operation, code, BUILD, BUILD)))
    api.tags[allocation_sha]["message"] = json.dumps(allocation)
    repo = registry.REPOSITORY
    path = ".github/workflows/worker-android-trusted-release.yml"
    data = {
        "pulls/" + operation["pr"]: {"number": int(operation["pr"]),
            "state": "closed", "merged": True, "merge_commit_sha": WORKFLOW,
            "base": {"ref": "main", "repo": {"full_name": repo}},
            "head": {"repo": {"full_name": repo}, "sha": SOURCE}},
        "git/ref/heads/main": {"ref": "refs/heads/main",
                              "object": {"type": "commit", "sha": WORKFLOW}},
        "actions/workflows/worker-android-trusted-release.yml": {"id": 77, "path": path},
        "actions/artifacts/61": {"id": 61, "name": registry.SIGNED_ARTIFACT,
                                 "expired": False, "size_in_bytes": 1000,
                                 "workflow_run": {"id": 41, "head_sha": WORKFLOW}},
    }
    for run_id, attempt, job_id, name, step in (
        (31, 1, 35, "reserve", "Reserve an Android versionCode for the exact source"),
        (41, 2, 51, "sign", registry.SIGNING_STEP),
    ):
        route = f"actions/runs/{run_id}/attempts/{attempt}"
        data[route] = {"id": run_id, "run_attempt": attempt, "workflow_id": 77,
                       "path": path, "event": "workflow_dispatch", "head_branch": "main",
                       "head_sha": WORKFLOW, "repository": {"full_name": repo},
                       "head_repository": {"full_name": repo},
                       "status": "completed" if name == "reserve" else "in_progress",
                       "conclusion": "success" if name == "reserve" else None}
        data[route + "/jobs?per_page=100"] = {"total_count": 1, "jobs": [
            {"id": job_id, "name": name, "run_id": run_id, "run_attempt": attempt,
             "head_sha": WORKFLOW, "head_branch": "main", "status": "completed",
             "conclusion": "success", "labels": ["ubuntu-24.04"],
             "runner_name": "GitHub Actions 1",
             "steps": [{"name": step, "status": "completed", "conclusion": "success"}]}]}
    sign_page = data["actions/runs/41/attempts/2/jobs?per_page=100"]
    sign_job = sign_page["jobs"][0]
    def completed_steps(*names):
        return [{"name": name, "status": "completed", "conclusion": "success"} for name in names]
    sign_job["steps"] = completed_steps("Verify immutable attestation before accessing signing secrets",
                                       registry.SIGNING_STEP,
                                       "Independently verify original signature, version and provenance")
    sign_page["jobs"] += [
        {**sign_job, "id": 49, "name": "build",
         "steps": completed_steps("Compile Android Worker in an untrusted job WITHOUT secrets",
                                   "Verify unsigned-by-original APK identity and make content-addressed artifact")},
        {**sign_job, "id": 50, "name": "attest",
         "steps": completed_steps("Independently verify build APK before attestation",
                                   "Record independently verified build evidence")},
    ]
    sign_page["total_count"] = 3
    routes = []

    def reader(route, *, body=None, pages=False):
        assert body is None, "inspection is read-only"
        routes.append(route)
        if route in data:
            return deepcopy(data[route])
        return api(route, pages=pages)

    def verify_ci(reader, request, *, source_kind=None):
        assert request == operation and source_kind == "merged-main"
        return [{"source_sha": WORKFLOW, "run_id": 10}]

    monkeypatch.setattr(registry, "verify_test_ci", verify_ci)
    return api, reader, data, routes, operation, code, signed, directory, allocation_sha, legacy


def test_manual_lifecycle_inspection_binds_origin_and_preserves_hold(manual_lifecycle, monkeypatch, capsys):
    import sys
    api, reader, _, routes, operation, code, *_ = manual_lifecycle
    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)
    result = registry.inspect_manual_lifecycle(reader, operation, code)
    assert result["decision"] == "HOLD" and result["state"] == "SIGNED"
    assert result["release_authorized"] is False and result["writer_activation"] == "HOLD"
    assert result["operation_id"] == registry.release_operation_id(operation, code)
    assert result["reservation_origin"] == {"run_id": 31, "run_attempt": 1, "job_id": 35}
    assert result["lifecycle_evidence"]["sign_origin"]["artifact_id"] == 61
    assert routes.count("git/ref/heads/main") == 3
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot
    monkeypatch.setattr(registry.GitHub, "api", lambda self, route, **kwargs: reader(route, **kwargs))
    monkeypatch.setattr(sys, "argv", ["registry", "inspect-manual-lifecycle", "--code", str(code)])
    for key, value in {"GITHUB_REPOSITORY": registry.REPOSITORY, "PR_NUMBER": operation["pr"],
                       "SOURCE_SHA": WORKFLOW, "RESERVATION_WORKFLOW_SHA": WORKFLOW,
                       "APP_VERSION": operation["version"], "RELEASE_CHANNEL": operation["channel"],
                       "TEST_NUMBER": operation["sequence"]}.items():
        monkeypatch.setenv(key, value)
    registry.main()
    assert json.loads(capsys.readouterr().out) == result
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot


@pytest.mark.parametrize("fault", ["wrong_run", "wrong_attempt", "wrong_workflow", "foreign_repo",
                                  "wrong_sha", "reserve_failed", "job_failed", "job_id", "step_skipped",
                                  "sign_job", "artifact_expired", "artifact_run", "artifact_sha",
                                  "artifact_size", "missing_job", "main_changed"])
def test_manual_lifecycle_origin_denials(manual_lifecycle, fault):
    api, reader, data, _, operation, code, *_ = manual_lifecycle
    run = data["actions/runs/31/attempts/1"]
    page = data["actions/runs/31/attempts/1/jobs?per_page=100"]
    job = page["jobs"][0]
    artifact = data["actions/artifacts/61"]
    if fault == "wrong_run":
        run["id"] = 32
    elif fault == "wrong_attempt":
        run["run_attempt"] = 2
    elif fault == "wrong_workflow":
        run["workflow_id"] = 78
    elif fault == "foreign_repo":
        run["repository"]["full_name"] = "other/repo"
    elif fault == "wrong_sha":
        run["head_sha"] = SOURCE
    elif fault == "reserve_failed":
        run["conclusion"] = "failure"
    elif fault == "job_failed":
        job["conclusion"] = "failure"
    elif fault == "job_id":
        job["id"] = 36
    elif fault == "step_skipped":
        job["steps"][0]["conclusion"] = "skipped"
    elif fault == "sign_job":
        data["actions/runs/41/attempts/2/jobs?per_page=100"]["jobs"][0]["conclusion"] = "skipped"
    elif fault == "artifact_expired":
        artifact["expired"] = True
    elif fault == "artifact_run":
        artifact["workflow_run"]["id"] = 42
    elif fault == "artifact_sha":
        artifact["workflow_run"]["head_sha"] = SOURCE
    elif fault == "artifact_size":
        artifact["size_in_bytes"] = 0
    elif fault == "missing_job":
        page["total_count"] = 2
    else:
        def reader_with_race(route, **kwargs):
            result = reader(route, **kwargs)
            if route == "actions/artifacts/61":
                data["git/ref/heads/main"]["object"]["sha"] = SOURCE
            return result
    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)
    with pytest.raises(registry.RegistryError):
        registry.inspect_manual_lifecycle(reader_with_race if fault == "main_changed" else reader,
                                          operation, code)
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot


@pytest.mark.parametrize("concurrent", [False, True])
def test_manual_lifecycle_existing_or_concurrent_claim_is_reconcile_only(manual_lifecycle, concurrent):
    api, reader, _, routes, operation, code, signed, directory, allocation_sha, legacy = manual_lifecycle
    schema3 = api.tags[allocation_sha]["message"]

    def commit_synthetic_claim():
        api.tags[allocation_sha]["message"] = legacy
        try:
            registry.claim_publication(api, operation, code, signed, directory)
        finally:
            api.tags[allocation_sha]["message"] = schema3

    if not concurrent:
        commit_synthetic_claim()
    def observed(route, **kwargs):
        result = reader(route, **kwargs)
        if concurrent and route == "actions/artifacts/61":
            commit_synthetic_claim()
        return result

    result = registry.inspect_manual_lifecycle(observed, operation, code)
    assert result["decision"] == "RECONCILE" and result["state"] == "PUBLICATION_CLAIMED"
    assert result["release_authorized"] is False
    if not concurrent:
        assert not any(route.startswith("actions/") for route in routes)
    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)
    assert registry.inspect_manual_lifecycle(reader, operation, code) == result
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot


@pytest.mark.parametrize("option", ["--app-writes", "--remote-writes"])
def test_manual_lifecycle_cli_rejects_writers_before_api(option, monkeypatch):
    import sys
    monkeypatch.setenv("GITHUB_REPOSITORY", registry.REPOSITORY)
    monkeypatch.setattr(sys, "argv", ["registry", "inspect-manual-lifecycle", "--code", "1004", option])
    def no_api(*args, **kwargs):
        pytest.fail("unexpected API access")
    monkeypatch.setattr(registry.GitHub, "__init__", no_api)
    with pytest.raises(SystemExit) as exc:
        registry.main()
    assert exc.value.code != 0


@pytest.mark.parametrize("fault", ["build_skipped", "attest_skipped", "sign_verifier_skipped",
                                   "missing_sign_intent", "duplicate_job_id"])
def test_manual_lifecycle_requires_independent_attestation(manual_lifecycle, fault):
    api, reader, data, _, operation, code, *_ = manual_lifecycle
    jobs = data["actions/runs/41/attempts/2/jobs?per_page=100"]["jobs"]
    if fault == "build_skipped":
        jobs[1]["conclusion"] = "skipped"
    elif fault == "attest_skipped":
        jobs[2]["steps"][-1]["conclusion"] = "skipped"
    elif fault == "sign_verifier_skipped":
        jobs[0]["steps"][-1]["conclusion"] = "skipped"
    elif fault == "duplicate_job_id":
        jobs[2]["id"] = jobs[1]["id"]
    else:
        # Simulate incomplete imported history; no actual journal mutation.
        key = registry.read_registry(api)[1].evidence_key("sign-intent-41", code)
        api.refs.pop(registry.PREFIX + key)
    snapshot = json.dumps([api.refs, api.tags], sort_keys=True)
    with pytest.raises(registry.RegistryError):
        registry.inspect_manual_lifecycle(reader, operation, code)
    assert json.dumps([api.refs, api.tags], sort_keys=True) == snapshot
