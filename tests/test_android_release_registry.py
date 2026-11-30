import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest

from tools import android_release_registry as registry

SOURCE = "a" * 40
WORKFLOW = "b" * 40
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
        self.lock = Lock()
        self.create_barrier = None

    def __call__(self, route, *, body=None, pages=False):
        if route == "rulesets/42":
            return RULESET.copy()
        if route == "git/matching-refs/tags/android-release-code/":
            with self.lock:
                return list(self.refs.values())
        if route == "git/matching-refs/tags/worker-":
            return [{"ref": f"refs/tags/{tag}"} for tag in self.worker_tags]
        if route == "releases?per_page=100":
            return self.releases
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


def test_publication_claim_survives_deleted_or_missing_release():
    api = initialized()
    code = registry.process_release(api, request(), reserve=True)
    claim = {"schema": 1, "version_code": code, "release_tag": request()["release_tag"],
             "signed_sha256": "1" * 64}
    registry.create_record(api, f"publish-{code}", SOURCE, claim)
    with pytest.raises(registry.RegistryError, match="publication already claimed"):
        registry.process_release(api, request(), reserve=True)
    with pytest.raises(registry.RegistryError, match="publication already claimed"):
        registry.process_release(api, request(), reserve=False, expected=code)
    assert registry.process_release(api, request("7"), reserve=True) == 1005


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
    sign, publish = trusted.split("\n  publish:\n")
    for job in (build, sign, publish):
        assert "inputs.operation == 'release'" in job
        assert "tools/android_release_registry.py?ref=$GITHUB_SHA" in job
        assert 'android_release_registry.py" verify' in job
    assert build.index('android_release_registry.py" configure') < build.index("tauri android init")
    assert sign.index('android_release_registry.py" verify') < sign.index("KEYSTORE_B64:")
    assert publish.index('test "$signed_sha256" = "$SIGNED_SHA256"') < publish.index("claim-publication")
    assert publish.index("claim-publication") < publish.index("gh release create")
    for legacy in workflows.glob("worker-android-*release.yml"):
        if legacy.name != "worker-android-trusted-release.yml":
            job_guards = [line for line in legacy.read_text().splitlines() if line.startswith("    if:")]
            assert job_guards and all(line.startswith("    if: false &&") for line in job_guards)
