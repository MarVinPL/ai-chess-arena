"""APK-4C: isolated write-side prototype. No GitHub writer or credentials.

The independent authority and journal transport are strictly synthetic.
This module is not a CLI, runtime adapter, or deployment artifact.
"""
from copy import deepcopy
from hashlib import sha256
import json
from threading import Lock

import pytest

from tools import android_release_registry as registry
from test_android_manual_ci_evidence import FakeManualCI, request
from test_android_release_registry import FakeGitHub, initialized, schema3_allocation, append_fake_allocation, BUILD


def digest(value):
    immutable = {k: value[k] for k in ("key", "target", "record")}
    return sha256(json.dumps(immutable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class SyntheticAuthority:
    """Independent, operation/phase/actor/bytes-bound approval ledger for tests."""

    def __init__(self):
        self.approvals = {}
        self.attempted = set()
        self.lock = Lock()

    def approve(self, operation, phase, actor, plan):
        with self.lock:
            self.approvals[operation, phase] = (deepcopy(actor), digest(plan))

    def revoke(self, operation, phase):
        with self.lock:
            self.approvals.pop((operation, phase), None)

    def check(self, operation, phase, actor, plan):
        with self.lock:
            return self.approvals.get((operation, phase)) == (actor, digest(plan))

    def begin_claim(self, operation, actor, plan):
        with self.lock:
            if (operation in self.attempted or
                    self.approvals.get((operation, "claim")) != (actor, digest(plan))):
                return False
            self.attempted.add(operation)
            return True


class IsolatedLifecycle:
    def __init__(self, journal, ci, authority, operation, code, actor):
        assert type(journal) is FakeGitHub and type(ci) is FakeManualCI
        assert type(authority) is SyntheticAuthority
        self.journal, self.ci, self.authority = journal, ci, authority
        self.request, self.code, self.actor = deepcopy(operation), code, deepcopy(actor)
        self.operation = registry.release_operation_id(operation, code)
        self.ack = None
        self.ref_attempts = 0

    def read(self, route, *, body=None, pages=False):
        assert body is None, "no remote write route"
        if route in self.ci.data:
            return self.ci(route)
        return deepcopy(self.journal(route, pages=pages))

    def authorized(self, phase, plan):
        return self.authority.check(self.operation, phase, self.actor, plan)

    def require_authorized(self, phase, plan):
        registry.require(self.authorized(phase, plan), "independent synthetic approval missing or revoked")
        registry.require(self.actor["repository"] == registry.REPOSITORY
                         and self.actor["workflow_ref"] == registry.SOURCE_WORKFLOW_REF
                         and self.actor["workflow_sha"] == self.request["workflow_sha"]
                         and all(registry.positive_integer(self.actor.get(k))
                                 for k in ("run_id", "run_attempt", "job_id")),
                         "synthetic actor identity differs")

    def main_is_current(self):
        registry.require(registry.observe_main(self.read) == self.request["source_sha"],
                         "main changed before write")

    def write_stage(self, phase, record):
        registry.qualify_manual_release(self.read, self.request)
        if phase == "intent":
            registry.require(record["run_id"] == str(self.actor["run_id"]), "intent actor run differs")
            plan = registry.plan_manual_sign_intent(self.read, self.request, self.code, record["run_id"])
            registry.require(plan["record"] == record, "intent evidence differs")
        else:
            plan = registry.plan_manual_stage(self.read, self.request, self.code, phase, record)
        self.require_authorized(phase, plan)
        self.main_is_current()
        if not plan["existing"]:
            registry.create_record(self.journal, plan["key"], plan["target"], plan["record"])
        self.require_authorized(phase, plan)
        self.main_is_current()
        confirmed = (registry.plan_manual_sign_intent(self.read, self.request, self.code, record["run_id"])
                     if phase == "intent" else
                     registry.plan_manual_stage(self.read, self.request, self.code, phase, record))
        registry.require(confirmed["existing"] and digest(confirmed) == digest(plan),
                         "stage readback differs")
        return plan["record"]


    def claim(self, record, *, before_ref=lambda: None, after_ref=lambda: None, fault=None):
        # A new caller never reconstructs an ACK from persisted history.
        if self.operation in self.authority.attempted or self.code in registry.read_registry(self.read)[2]:
            return {"decision": "RECONCILE", "main_changed": None}
        registry.qualify_manual_release(self.read, self.request)
        plan = registry.plan_manual_claim(self.read, self.request, self.code, record)
        self.require_authorized("claim", plan)
        if not self.authority.begin_claim(self.operation, self.actor, plan):
            return {"decision": "RECONCILE", "main_changed": None}
        started = False

        def create(route, *, body=None, pages=False):
            nonlocal started
            assert route in ("git/tags", "git/refs") and body is not None
            if route == "git/refs":
                before_ref()
                self.require_authorized("claim", plan)
                self.main_is_current()
                started = True
                self.ref_attempts += 1
                if fault == "lost_before_commit":
                    raise registry.RegistryError("synthetic transport loss before commit")
            result = deepcopy(self.journal(route, body=body, pages=pages))
            if route == "git/refs":
                after_ref()
                if fault == "lost_ack":
                    raise registry.RegistryError("synthetic transport loss after commit")
                if fault == "wrong_ack":
                    result["object"]["sha"] = "f" * 40
            return result

        try:
            tag, ref = registry.create_record(create, plan["key"], plan["target"], plan["record"])
            # Exact ACK plus readback; never use readback to manufacture an ACK.
            refs = self.read("git/matching-refs/tags/android-release-code/", pages=True)
            matches = [r for r in refs if r["ref"] == registry.PREFIX + plan["key"]]
            registry.require(matches == [ref], "claim ref readback differs")
            durable = self.read("git/tags/" + ref["object"]["sha"])
            registry.require(durable == tag
                             and durable["object"] == {"type": "commit", "sha": plan["target"]}
                             and registry.strict_json(durable["message"]) == plan["record"],
                             "claim tag readback differs")
            self.ack = deepcopy(plan)
        except (registry.RegistryError, OSError, KeyError, TypeError, ValueError):
            return {"decision": "RECONCILE" if started else "STOP", "main_changed": None}
        return self.snapshot_decision(record)

    def snapshot_decision(self, record):
        if self.ack is None or self.ack["record"] != record:
            return {"decision": "RECONCILE", "main_changed": None}
        result = registry.tr08_snapshot_decision(
            self.read, self.request, self.code, claim_outcome="confirmed",
            authorization_valid=self.authorized("claim", self.ack),
            confirmed_claim=self.ack["record"])
        if not self.authorized("claim", self.ack):
            return {"decision": "STOP", "main_changed": None}
        return result


@pytest.fixture
def isolated():
    operation = request()
    journal = initialized()
    code = 1004  # synthetic fixture only; no real reservation
    append_fake_allocation(journal, schema3_allocation(operation, code, kind="merged-main"))
    authority = SyntheticAuthority()
    ci = FakeManualCI()
    actor = {"repository": registry.REPOSITORY, "workflow_ref": registry.SOURCE_WORKFLOW_REF,
             "workflow_sha": operation["workflow_sha"], "run_id": 41, "run_attempt": 2, "job_id": 51}
    return IsolatedLifecycle(journal, ci, authority, operation, code, actor)


def stage_record(model, stage):
    record = {"schema": 2, "version_code": model.code, "stage": stage,
              "release_tag": model.request["release_tag"],
              "fingerprint": registry.fingerprint_for(model.request, model.code, BUILD, BUILD),
              "unsigned_sha256": BUILD, "build_fingerprint": BUILD}
    if stage == "signed":
        record.update(signed_sha256="2" * 64, provenance_sha256="3" * 64,
                      sign_origin={"repository": registry.REPOSITORY, "run_id": 41,
                                   "run_attempt": 2, "job_id": 51, "artifact_id": 61})
    return record


def approve_stage(model, stage, record):
    plan = (registry.plan_manual_sign_intent(model.read, model.request, model.code, record["run_id"])
            if stage == "intent" else
            registry.plan_manual_stage(model.read, model.request, model.code, stage, record))
    model.authority.approve(model.operation, stage, model.actor, plan)
    return model.write_stage(stage, record)


def complete_signed(model):
    for stage in ("built", "verified"):
        approve_stage(model, stage, stage_record(model, stage))
    intent = registry.sign_intent_record(model.request, model.code, "41",
                                         stage_record(model, "verified")["fingerprint"])
    approve_stage(model, "intent", intent)
    approve_stage(model, "signed", stage_record(model, "signed"))
    assets = {name: {"size": 20, "sha256": "4" * 64}
              for name in registry.expected_names(model.request)}
    assets[registry.apk_name(model.request)]["sha256"] = "2" * 64
    assets["PROVENANCE.txt"]["sha256"] = "3" * 64
    return {"schema": 2, "version_code": model.code, "release_tag": model.request["release_tag"],
            "signed_sha256": "2" * 64, "assets": assets}


def approve_claim(model, record):
    plan = registry.plan_manual_claim(model.read, model.request, model.code, record)
    model.authority.approve(model.operation, "claim", model.actor, plan)


def test_full_isolated_write_lifecycle_and_exact_ack(isolated):
    model = isolated
    record = stage_record(model, "built")
    with pytest.raises(registry.RegistryError, match="approval"):
        model.write_stage("built", record)
    claim = complete_signed(model)
    before = len(model.journal.refs)
    assert model.write_stage("built", record) == record
    assert len(model.journal.refs) == before
    with pytest.raises(registry.RegistryError, match="approval"):
        model.claim(claim)
    approve_claim(model, claim)
    def advance_main():
        model.ci.data["git/ref/heads/main"]["object"]["sha"] = "d" * 40
    assert model.claim(claim, after_ref=advance_main) == {
        "decision": "PINNED SNAPSHOT", "main_changed": True}
    assert model.ref_attempts == 1
    assert model.snapshot_decision(claim)["decision"] == "PINNED SNAPSHOT"
    assert model.snapshot_decision({**claim, "signed_sha256": "e" * 64})["decision"] == "RECONCILE"
    _, records, claims, receipts = registry.read_registry(model.read)
    assert claims[model.code][0] == claim and not receipts
    assert records.source_identities[model.operation]["source_kind"] == "merged-main"
    assert not model.journal.releases
    fresh = IsolatedLifecycle(model.journal, model.ci, model.authority, model.request,
                              model.code, model.actor)
    assert fresh.snapshot_decision(claim)["decision"] == "RECONCILE"
    assert fresh.claim(claim)["decision"] == "RECONCILE"
    assert fresh.ref_attempts == 0
    model.authority.revoke(model.operation, "claim")
    assert model.snapshot_decision(claim)["decision"] == "STOP"


@pytest.mark.parametrize("fault", ["lost_before_commit", "lost_ack", "wrong_ack"])
def test_claim_uncertainty_never_retries_even_after_readback(isolated, fault):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    assert model.claim(claim, fault=fault)["decision"] == "RECONCILE"
    assert model.ref_attempts == 1 and model.ack is None
    persisted = registry.read_registry(model.read)[2]
    assert (model.code in persisted) is (fault != "lost_before_commit")
    assert model.claim(claim)["decision"] == "RECONCILE"
    assert model.snapshot_decision(claim)["decision"] == "RECONCILE"
    fresh = IsolatedLifecycle(model.journal, model.ci, model.authority, model.request,
                              model.code, model.actor)
    assert fresh.claim(claim)["decision"] == "RECONCILE"
    assert fresh.ref_attempts == 0
    assert not model.journal.releases


@pytest.mark.parametrize("fault", ["main_changed", "revoked"])
def test_last_observation_before_ref_commit(isolated, fault):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    def before_ref():
        if fault == "main_changed":
            model.ci.data["git/ref/heads/main"]["object"]["sha"] = "d" * 40
        else:
            model.authority.revoke(model.operation, "claim")
    assert model.claim(claim, before_ref=before_ref)["decision"] == "STOP"
    assert model.ref_attempts == 0 and not registry.read_registry(model.read)[2]
    assert model.ack is None


def test_revoke_after_commit_stops_snapshot(isolated):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    assert model.claim(claim, after_ref=lambda: model.authority.revoke(model.operation, "claim"))[
        "decision"] == "STOP"
    assert model.ref_attempts == 1 and registry.read_registry(model.read)[2]
    assert model.claim(claim)["decision"] == "RECONCILE"


def test_independent_approval_binds_phase_actor_and_exact_assets(isolated):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    other = IsolatedLifecycle(model.journal, model.ci, model.authority, model.request,
                              model.code, {**model.actor, "job_id": 52})
    with pytest.raises(registry.RegistryError, match="approval"):
        other.claim(claim)
    changed = deepcopy(claim)
    changed["assets"]["SHA256SUMS"]["sha256"] = "e" * 64
    with pytest.raises(registry.RegistryError, match="approval"):
        model.claim(changed)
    assert not model.authority.attempted
    assert not registry.read_registry(model.read)[2]
    assert model.claim(claim)["decision"] == "PINNED SNAPSHOT"


def test_invalid_stage_order_and_envelope_never_write(isolated):
    model = isolated
    snapshot = deepcopy(model.journal.refs)
    with pytest.raises(registry.RegistryError, match="preceding lifecycle"):
        registry.plan_manual_stage(model.read, model.request, model.code,
                                   "verified", stage_record(model, "verified"))
    with pytest.raises(registry.RegistryError, match="envelope"):
        registry.plan_manual_stage(model.read, model.request, model.code,
                                   "built", {**stage_record(model, "built"), "schema": 2.0})
    with pytest.raises(registry.RegistryError, match="verified unsigned"):
        registry.plan_manual_sign_intent(model.read, model.request, model.code, "41")
    assert model.journal.refs == snapshot


def test_main_change_before_build_or_claim_stops_without_ref(isolated):
    model = isolated
    record = stage_record(model, "built")
    plan = registry.plan_manual_stage(model.read, model.request, model.code, "built", record)
    model.authority.approve(model.operation, "built", model.actor, plan)
    main = model.ci.data["git/ref/heads/main"]["object"]
    original = main["sha"]
    main["sha"] = "d" * 40
    with pytest.raises(registry.RegistryError, match="main changed"):
        model.write_stage("built", record)
    assert len(model.journal.refs) == 2  # synthetic baseline and allocation
    main["sha"] = original
    claim = complete_signed(model)
    approve_claim(model, claim)
    main["sha"] = "d" * 40
    with pytest.raises(registry.RegistryError, match="main changed"):
        model.claim(claim)
    assert model.ref_attempts == 0 and not model.authority.attempted


def test_competing_claim_sessions_only_one_ref_attempt(isolated):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    other = IsolatedLifecycle(model.journal, model.ci, model.authority, model.request,
                              model.code, model.actor)
    entered, resume = Event(), Event()

    def before_ref():
        entered.set()
        assert resume.wait(3)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(model.claim, claim, before_ref=before_ref)
        try:
            assert entered.wait(3)
            assert other.claim(claim)["decision"] == "RECONCILE"
        finally:
            resume.set()
        assert future.result(timeout=3)["decision"] == "PINNED SNAPSHOT"
    assert model.ref_attempts == 1 and other.ref_attempts == 0
    assert other.snapshot_decision(claim)["decision"] == "RECONCILE"
