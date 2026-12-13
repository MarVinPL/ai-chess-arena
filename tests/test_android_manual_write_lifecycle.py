"""APK-4C: isolated write-side prototype. No GitHub writer or credentials.

The independent authority and journal transport are strictly synthetic.
This module is not a CLI, runtime adapter, or deployment artifact.
"""
from copy import deepcopy
from hashlib import sha256
import json
from contextlib import contextmanager
import sqlite3

import pytest

from tools import android_release_registry as registry
from test_android_manual_ci_evidence import FakeManualCI, request
from test_android_release_registry import FakeGitHub, initialized, BUILD, reviewed_withdrawal


def digest(value):
    immutable = {k: value[k] for k in ("key", "target", "record")}
    return sha256(json.dumps(immutable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class SyntheticAuthority:
    """Test-only independent durable approval and claim-attempt ledger."""

    def __init__(self, path):
        self.path = path
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS approvals (operation TEXT, phase TEXT, "
                       "actor TEXT NOT NULL, plan TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, "
                       "PRIMARY KEY(operation, phase))")
            db.execute("CREATE TABLE IF NOT EXISTS attempts (operation TEXT PRIMARY KEY, "
                       "actor TEXT NOT NULL, plan TEXT NOT NULL, ack TEXT)")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def actor_json(actor):
        return json.dumps(actor, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def approve(self, operation, phase, actor, plan):
        identity = (self.actor_json(actor), digest(plan), 0)
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO approvals VALUES (?, ?, ?, ?, ?)",
                       (operation, phase, *identity))
            actual = db.execute("SELECT actor, plan, revoked FROM approvals "
                                "WHERE operation=? AND phase=?", (operation, phase)).fetchone()
            registry.require(actual == identity, "immutable approval differs or revoked")

    def revoke(self, operation, phase):
        with self.transaction() as db:
            db.execute("UPDATE approvals SET revoked=1 WHERE operation=? AND phase=?",
                       (operation, phase))

    def _check(self, db, operation, phase, actor, plan):
        return db.execute("SELECT actor, plan, revoked FROM approvals WHERE operation=? AND phase=?",
                          (operation, phase)).fetchone() == (self.actor_json(actor), digest(plan), 0)

    def check(self, operation, phase, actor, plan):
        with self.transaction() as db:
            return self._check(db, operation, phase, actor, plan)

    @property
    def attempted(self):
        with self.transaction() as db:
            return {row[0] for row in db.execute("SELECT operation FROM attempts")}

    def begin_claim(self, operation, actor, plan):
        with self.transaction() as db:
            if not self._check(db, operation, "claim", actor, plan):
                return False
            return db.execute("INSERT OR IGNORE INTO attempts VALUES (?, ?, ?, NULL)",
                              (operation, self.actor_json(actor), digest(plan))).rowcount == 1

    def record_ack(self, operation, actor, plan, tag_sha):
        # Audit only: another session never uses this persisted ACK as permission.
        with self.transaction() as db:
            registry.require(db.execute("UPDATE attempts SET ack=? WHERE operation=? AND actor=? "
                                        "AND plan=? AND ack IS NULL",
                                        (tag_sha, operation, self.actor_json(actor), digest(plan))).rowcount == 1,
                             "claim acknowledgement is not owned by this attempt")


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

    def allocate(self, source_authorization, *, reuse_code=None):
        registry.qualify_release_ci_gate(self.read, self.request, phase="reserve", source_kind="merged-main")
        plan = registry.plan_manual_allocation(self.read, self.request, source_authorization,
                                              reuse_code=reuse_code)
        registry.require(plan["record"]["version_code"] == self.code,
                         "allocation code differs")
        registry.require(source_authorization == {**self.actor, "pr": self.request["pr"],
                                                 "source_sha": self.request["source_sha"]},
                         "allocation origin differs from approved actor")
        self.require_authorized("allocation", plan)
        self.main_is_current()
        if not plan["existing"]:
            registry.create_or_confirm(self.journal, plan["key"], plan["target"], plan["record"])
        confirmed = registry.plan_manual_allocation(self.read, self.request, source_authorization,
                                                   reuse_code=reuse_code)
        registry.require(confirmed["existing"] and digest(confirmed) == digest(plan),
                         "allocation readback differs")
        self.require_authorized("allocation", plan)
        return plan["record"]

    def reconcile_receipt(self):
        # A receipt is observed evidence, not permission to publish.
        plan = registry.plan_manual_receipt(self.read, self.request, self.code)
        self.require_authorized("receipt", plan)
        if not plan["existing"]:
            registry.create_or_confirm(self.journal, plan["key"], plan["target"], plan["record"])
        confirmed = registry.plan_manual_receipt(self.read, self.request, self.code)
        registry.require(confirmed["existing"] and digest(confirmed) == digest(plan),
                         "receipt readback differs")
        self.require_authorized("receipt", plan)
        return confirmed["record"]

    def write_stage(self, phase, record):
        if phase == "built":
            registry.qualify_release_ci_gate(self.read, self.request, phase="build",
                                             source_kind="merged-main", code=self.code)
        else:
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
            self.authority.record_ack(self.operation, self.actor, plan, ref["object"]["sha"])
            self.ack = deepcopy(plan)
        except (registry.RegistryError, OSError, KeyError, TypeError, ValueError, sqlite3.Error):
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
def isolated(tmp_path):
    operation = request()
    journal = initialized()
    code = 1004  # synthetic fixture only; no real reservation
    authority = SyntheticAuthority(tmp_path / "authority.sqlite")
    ci = FakeManualCI()
    actor = {"repository": registry.REPOSITORY, "workflow_ref": registry.SOURCE_WORKFLOW_REF,
             "workflow_sha": operation["workflow_sha"], "run_id": 41, "run_attempt": 2, "job_id": 51}
    model = IsolatedLifecycle(journal, ci, authority, operation, code, actor)
    origin = {**actor, "pr": operation["pr"], "source_sha": operation["source_sha"]}
    plan = registry.plan_manual_allocation(model.read, operation, origin)
    authority.approve(model.operation, "allocation", actor, plan)
    model.allocate(origin)
    return model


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
    other = reopened(model)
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


def reopened(model):
    return IsolatedLifecycle(model.journal, model.ci, SyntheticAuthority(model.authority.path),
                              model.request, model.code, model.actor)


def synthetic_published_observation(model, claim):
    """Inject independently observed release metadata, never call a publisher."""
    tag = model.request["release_tag"]
    model.journal.published_refs[tag] = {
        "ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": model.request["source_sha"]}}
    model.journal.releases.append({"id": 81, "tag_name": tag, "draft": False, "prerelease": True})
    model.journal.published_assets[81] = [
        {"id": 100 + i, "name": name, "state": "uploaded", "size": asset["size"],
         "digest": "sha256:" + asset["sha256"]}
        for i, (name, asset) in enumerate(sorted(claim["assets"].items()))]


def test_allocation_exact_retry_and_changed_origin_denied_after_reopen(isolated):
    model = reopened(isolated)
    auth = {**model.actor, "pr": model.request["pr"], "source_sha": model.request["source_sha"]}
    refs = deepcopy(model.journal.refs)
    assert model.allocate(auth)["schema"] == 3
    with pytest.raises(registry.RegistryError, match="authorization differs"):
        model.allocate({**auth, "run_attempt": 3})
    assert refs == model.journal.refs
    with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
        registry.process_release(model.journal, model.request, reserve=True, journal=True)


@pytest.mark.parametrize("fault", [None, "lost_ack", "lost_before_commit"])
def test_claim_attempt_and_ack_survive_ledger_reopen(isolated, fault):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    approved_plan = registry.plan_manual_claim(model.read, model.request, model.code, claim)
    model.claim(claim, fault=fault)
    fresh = reopened(model)
    with fresh.authority.transaction() as db:
        row = db.execute("SELECT actor, plan, ack FROM attempts WHERE operation=?",
                         (model.operation,)).fetchone()
    assert row is not None
    assert (row[2] is not None) == (fault is None)
    assert fresh.claim(claim)["decision"] == "RECONCILE"
    assert fresh.snapshot_decision(claim)["decision"] == "RECONCILE"
    assert fresh.ref_attempts == 0
    assert fresh.authorized("claim", approved_plan)
    fresh.authority.revoke(model.operation, "claim")
    assert not reopened(model).authorized("claim", approved_plan)
    with pytest.raises(registry.RegistryError, match="revoked"):
        fresh.authority.approve(model.operation, "claim", model.actor, approved_plan)


def test_receipt_requires_independent_approval_and_exact_observed_assets(isolated):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    assert model.claim(claim, fault="lost_ack")["decision"] == "RECONCILE"
    fresh = reopened(model)
    with pytest.raises(registry.RegistryError, match="release tag missing"):
        fresh.reconcile_receipt()
    synthetic_published_observation(fresh, claim)
    fresh.ci.data["git/ref/heads/main"]["object"]["sha"] = "d" * 40
    plan = registry.plan_manual_receipt(fresh.read, fresh.request, fresh.code)
    with pytest.raises(registry.RegistryError, match="approval"):
        fresh.reconcile_receipt()
    fresh.authority.approve(fresh.operation, "receipt", fresh.actor, plan)
    receipt = fresh.reconcile_receipt()
    assert receipt == plan["record"]
    assert registry.reconcile_publication(fresh.read, fresh.request, fresh.code, read_only=True) == receipt
    refs = deepcopy(fresh.journal.refs)
    assert reopened(fresh).reconcile_receipt() == receipt
    assert refs == fresh.journal.refs
    assert fresh.claim(claim)["decision"] == "RECONCILE"
    fresh.journal.published_assets[81][0]["id"] = 999
    with pytest.raises(registry.RegistryError, match="IDs changed"):
        fresh.reconcile_receipt()
    assert refs == fresh.journal.refs


def test_committed_attempt_survives_abrupt_subprocess_exit(isolated):
    import os
    from pathlib import Path
    import subprocess
    import sys

    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    plan = registry.plan_manual_claim(model.read, model.request, model.code, claim)
    payload = json.dumps([str(model.authority.path), model.operation, model.actor, plan])
    script = """import json, os, sys
sys.path.insert(0, sys.argv[1])
from test_android_manual_write_lifecycle import SyntheticAuthority
path, operation, actor, plan = json.loads(sys.argv[2])
assert SyntheticAuthority(path).begin_claim(operation, actor, plan)
os._exit(23)
"""
    result = subprocess.run([sys.executable, "-c", script,
                             str(Path(__file__).parent.resolve()), payload],
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 23, result.stderr
    fresh = reopened(model)
    assert fresh.claim(claim)["decision"] == "RECONCILE"
    assert fresh.ref_attempts == 0 and not registry.read_registry(fresh.read)[2]


@pytest.mark.parametrize("fault", ["missing", "digest", "size", "draft", "tag"])
def test_receipt_rejects_unproven_publication(isolated, fault):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    model.claim(claim)
    synthetic_published_observation(model, claim)
    if fault == "missing":
        model.journal.published_assets[81].pop()
    elif fault == "digest":
        model.journal.published_assets[81][0]["digest"] = "sha256:" + "f" * 64
    elif fault == "size":
        model.journal.published_assets[81][0]["size"] += 1
    elif fault == "draft":
        model.journal.releases[0]["draft"] = True
    else:
        model.journal.published_refs[model.request["release_tag"]]["object"]["sha"] = "f" * 40
    refs = deepcopy(model.journal.refs)
    with pytest.raises(registry.RegistryError):
        model.reconcile_receipt()
    assert refs == model.journal.refs
    assert not registry.read_registry(model.read)[3]


def test_ack_storage_failure_reconciles_without_second_claim(isolated, monkeypatch):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    def failed_ack(*args):
        raise sqlite3.OperationalError("synthetic ACK storage failure")
    monkeypatch.setattr(model.authority, "record_ack", failed_ack)
    assert model.claim(claim)["decision"] == "RECONCILE"
    assert model.ack is None and model.ref_attempts == 1
    assert registry.read_registry(model.read)[2]
    assert reopened(model).claim(claim)["decision"] == "RECONCILE"


def test_reviewed_legacy_reuse_preserves_history(tmp_path):
    api = initialized()
    previous = registry.release_identity("511", "b" * 40, "c" * 40, "0.1.4", "Pre-release", "6")
    code = registry.process_release(api, previous, reserve=True, journal=True)
    registry.abandon_release(api, previous, code, "operator-cancelled")
    reviewed_withdrawal(api, previous, code)
    history = deepcopy(api.refs)
    old_tags = deepcopy(api.tags)
    operation = request()
    actor = {"repository": registry.REPOSITORY, "workflow_ref": registry.SOURCE_WORKFLOW_REF,
             "workflow_sha": operation["workflow_sha"], "run_id": 41, "run_attempt": 2, "job_id": 51}
    model = IsolatedLifecycle(api, FakeManualCI(), SyntheticAuthority(tmp_path / "authority.sqlite"),
                              operation, code, actor)
    origin = {**actor, "pr": operation["pr"], "source_sha": operation["source_sha"]}
    plan = registry.plan_manual_allocation(model.read, operation, origin, reuse_code=code)
    assert plan["record"]["revision"] == 2
    model.authority.approve(model.operation, "allocation", actor, plan)
    assert model.allocate(origin, reuse_code=code) == plan["record"]
    records = registry.read_registry(model.read)[1]
    assert records.get(code) == operation and records.current_code == code
    assert records.source_identities[registry.release_operation_id(previous, code)]["source_policy_version"] == 0
    assert records.source_identities[model.operation]["source_kind"] == "merged-main"
    assert all(api.refs[key] == value for key, value in history.items())
    assert all(api.tags[key] == value for key, value in old_tags.items())
    assert model.allocate(origin, reuse_code=code) == plan["record"]
    assert len(api.refs) == len(history) + 1


def test_independent_processes_cannot_both_begin_claim(isolated):
    import os
    from pathlib import Path
    import subprocess
    import sys

    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    plan = registry.plan_manual_claim(model.read, model.request, model.code, claim)
    payload = json.dumps([str(model.authority.path), model.operation, model.actor, plan])
    script = """import json, sys
sys.path.insert(0, sys.argv[1])
from test_android_manual_write_lifecycle import SyntheticAuthority
path, operation, actor, plan = json.loads(sys.argv[2])
sys.exit(0 if SyntheticAuthority(path).begin_claim(operation, actor, plan) else 7)
"""
    command = [sys.executable, "-c", script, str(Path(__file__).parent.resolve()), payload]
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    with subprocess.Popen(command, env=env) as first, subprocess.Popen(command, env=env) as second:
        assert sorted([first.wait(timeout=15), second.wait(timeout=15)]) == [0, 7]
    assert reopened(model).claim(claim)["decision"] == "RECONCILE"
    assert not registry.read_registry(model.read)[2]


def test_allocation_blocked_by_active_or_unreconciled_operation(isolated):
    model = isolated
    other = registry.release_identity(model.request["pr"], model.request["source_sha"],
                                     model.request["workflow_sha"], model.request["version"],
                                     "Pre-release", str(int(model.request["sequence"]) + 1))
    origin = {**model.actor, "pr": other["pr"], "source_sha": other["source_sha"]}
    with pytest.raises(registry.RegistryError, match="active allocation"):
        registry.plan_manual_allocation(model.read, other, origin)
    claim = complete_signed(model)
    approve_claim(model, claim)
    model.claim(claim, fault="lost_ack")
    with pytest.raises(registry.RegistryError, match="unreconciled claim"):
        registry.plan_manual_allocation(model.read, other, origin)
    assert len(registry.read_registry(model.read)[1]) == 1


def test_receipt_response_loss_is_exact_readback_not_publication(isolated, monkeypatch):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    model.claim(claim, fault="lost_ack")
    synthetic_published_observation(model, claim)
    plan = registry.plan_manual_receipt(model.read, model.request, model.code)
    model.authority.approve(model.operation, "receipt", model.actor, plan)
    original = registry.create_record
    calls = []

    def lost_response(api, key, target, record):
        assert key == plan["key"] and record == plan["record"]
        calls.append(key)
        original(api, key, target, record)
        raise registry.RegistryError("synthetic receipt response lost")

    monkeypatch.setattr(registry, "create_record", lost_response)
    assert reopened(model).reconcile_receipt() == plan["record"]
    assert reopened(model).reconcile_receipt() == plan["record"]
    assert calls == [plan["key"]]
    assert reopened(model).claim(claim)["decision"] == "RECONCILE"


@pytest.mark.parametrize("old_channel", ["Pre-release", "Latest"])
def test_schema3_next_code_shares_legacy_published_floor(tmp_path, old_channel):
    from test_android_release_registry import prepare_claimed_release
    journal = initialized()
    previous = registry.release_identity("511", "b" * 40, "b" * 40, "0.1.4", old_channel, "6")
    old_code = prepare_claimed_release(journal, previous, tmp_path)
    old_receipt = registry.reconcile_publication(journal, previous, old_code)
    history = deepcopy(journal.refs)
    old_tags = deepcopy(journal.tags)
    operation = request()
    actor = {"repository": registry.REPOSITORY, "workflow_ref": registry.SOURCE_WORKFLOW_REF,
             "workflow_sha": operation["workflow_sha"], "run_id": 41, "run_attempt": 2, "job_id": 51}
    model = IsolatedLifecycle(journal, FakeManualCI(), SyntheticAuthority(tmp_path / "authority.sqlite"),
                              operation, old_code + 1, actor)
    origin = {**actor, "pr": operation["pr"], "source_sha": operation["source_sha"]}
    plan = registry.plan_manual_allocation(model.read, operation, origin)
    assert plan["record"]["version_code"] == old_code + 1
    model.authority.approve(model.operation, "allocation", actor, plan)
    assert model.allocate(origin) == plan["record"]
    assert registry.reconcile_publication(model.read, previous, old_code, read_only=True) == old_receipt
    assert all(journal.refs[k] == v for k, v in history.items())
    assert all(journal.tags[k] == v for k, v in old_tags.items())


def test_competing_schema3_allocation_plans_share_one_revision(tmp_path):
    journal = initialized()
    operation = request()
    actor = {"repository": registry.REPOSITORY, "workflow_ref": registry.SOURCE_WORKFLOW_REF,
             "workflow_sha": operation["workflow_sha"], "run_id": 41, "run_attempt": 2, "job_id": 51}
    authority = SyntheticAuthority(tmp_path / "authority.sqlite")
    first = IsolatedLifecycle(journal, FakeManualCI(), authority, operation, 1004, actor)
    other_request = registry.release_identity(operation["pr"], operation["source_sha"],
                    operation["workflow_sha"], operation["version"], "Pre-release", "8")
    second = IsolatedLifecycle(journal, first.ci, authority, other_request, 1004, actor)
    origin = {**actor, "pr": operation["pr"], "source_sha": operation["source_sha"]}
    plans = [registry.plan_manual_allocation(m.read, m.request, origin) for m in (first, second)]
    assert plans[0]["key"] == plans[1]["key"] == "allocation-1"
    assert plans[0]["record"] != plans[1]["record"]
    first.authority.approve(first.operation, "allocation", actor, plans[0])
    first.allocate(origin)
    refs = deepcopy(journal.refs)
    with pytest.raises(registry.RegistryError, match="active allocation"):
        second.allocate(origin)
    with pytest.raises(registry.RegistryError):
        registry.create_or_confirm(journal, plans[1]["key"], plans[1]["target"], plans[1]["record"])
    assert journal.refs == refs
    assert registry.read_registry(first.read)[1] == {1004: operation}


@pytest.mark.parametrize("fault", [None, "apk", "provenance", "checksum"])
def test_schema3_recovery_reads_only_original_signed_bytes(isolated, tmp_path, fault):
    model = isolated
    for stage in ("built", "verified"):
        approve_stage(model, stage, stage_record(model, stage))
    intent = registry.sign_intent_record(model.request, model.code, "41",
                                         stage_record(model, "verified")["fingerprint"])
    approve_stage(model, "intent", intent)
    directory = tmp_path / "synthetic-recovery"
    directory.mkdir()
    apk = directory / "worker-arm64.apk"
    provenance = directory / "PROVENANCE.txt"
    sums = directory / "SHA256SUMS"
    apk.write_bytes(b"synthetic-not-an-apk")
    provenance.write_bytes(b"synthetic-provenance")
    signed = stage_record(model, "signed")
    signed.update(signed_sha256=sha256(apk.read_bytes()).hexdigest(),
                  provenance_sha256=sha256(provenance.read_bytes()).hexdigest())
    sums.write_text(signed["signed_sha256"] + "  worker-arm64.apk\n")
    approve_stage(model, "signed", signed)
    fresh = reopened(model)
    if fault:
        {"apk": apk, "provenance": provenance, "checksum": sums}[fault].write_bytes(b"changed")
    before = deepcopy(model.journal.refs)
    if fault:
        with pytest.raises(registry.RegistryError):
            registry.verify_recovered_signed(fresh.read, fresh.request, fresh.code, directory)
    else:
        assert registry.verify_recovered_signed(fresh.read, fresh.request, fresh.code, directory) == signed
        assert registry.recovery_status(fresh.read, fresh.request, fresh.code)["action"] == "recover-original-signed-artifact"
    assert model.journal.refs == before
    assert not fresh.authority.attempted
    assert not model.journal.releases


def test_both_manual_ci_gates_share_exact_scope_and_keep_writer_hold(isolated):
    model = isolated
    before = deepcopy(model.journal.refs)
    reserve = registry.qualify_release_ci_gate(model.read, model.request,
                                               phase="reserve", source_kind="merged-main")
    build = registry.qualify_release_ci_gate(model.read, model.request,
                                             phase="build", source_kind="merged-main", code=model.code)
    assert reserve["gate"] == "reserve" and build["gate"] == "build"
    assert reserve["ci"] == build["ci"] and reserve["source"] == build["source"]
    assert len(build["ci"]) == 5
    assert reserve["release_authorized"] is build["release_authorized"] is False
    assert reserve["writer_activation"] == build["writer_activation"] == "HOLD"
    for phase, code in (("reserve", None), ("build", model.code)):
        model.ci.jobs["docs-check.yml"]["jobs"][0]["steps"][-1]["conclusion"] = "skipped"
        with pytest.raises(registry.RegistryError):
            registry.qualify_release_ci_gate(model.read, model.request,
                                            phase=phase, source_kind="merged-main", code=code)
    assert model.journal.refs == before


def test_manual_build_gate_requires_exact_active_allocation(isolated):
    model = isolated
    before = deepcopy(model.journal.refs)
    for code in (None, model.code + 1):
        with pytest.raises(registry.RegistryError):
            registry.qualify_release_ci_gate(model.read, model.request, phase="build",
                                             source_kind="merged-main", code=code)
    with pytest.raises(registry.RegistryError):
        registry.qualify_release_ci_gate(model.read, model.request, phase="reserve",
                                         source_kind="merged-main", code=model.code)
    assert model.journal.refs == before


@pytest.mark.parametrize("phase", ["reserve", "build"])
def test_manual_gate_cli_is_read_only(isolated, monkeypatch, capsys, phase):
    import sys
    model = isolated
    before = deepcopy(model.journal.refs)
    monkeypatch.setattr(registry.GitHub, "api", lambda self, route, **kwargs: model.read(route, **kwargs))
    for key, value in {"GITHUB_REPOSITORY": registry.REPOSITORY, "PR_NUMBER": model.request["pr"],
                       "SOURCE_SHA": model.request["source_sha"], "GITHUB_SHA": model.request["workflow_sha"],
                       "APP_VERSION": model.request["version"], "RELEASE_CHANNEL": "Pre-release",
                       "TEST_NUMBER": model.request["sequence"]}.items():
        monkeypatch.setenv(key, value)
    args = ["registry", "verify-ci", "--ci-source-kind", "merged-main", "--ci-phase", phase]
    if phase == "build":
        args += ["--code", str(model.code)]
    monkeypatch.setattr(sys, "argv", args)
    registry.main()
    output = json.loads(capsys.readouterr().out)
    assert output["gate"] == phase and output["writer_activation"] == "HOLD"
    assert output["release_authorized"] is False and len(output["ci"]) == 5
    assert model.journal.refs == before
    for option in ("--remote-writes", "--app-writes"):
        monkeypatch.setattr(sys, "argv", args + [option])
        with pytest.raises(SystemExit) as exc:
            registry.main()
        assert exc.value.code != 0
    assert model.journal.refs == before
