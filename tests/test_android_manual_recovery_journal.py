"""APK-5C.2: anchored recovery claim/receipt, exclusively FakeGitHub.

No publisher, signing, production credentials or network. A prepared tag
and any observed release are fixture inputs, not actions of the adapter.
"""
from copy import deepcopy
import sqlite3

import jwt
import pytest

from tools import android_release_registry as registry
from test_android_manual_authenticated_lifecycle import (
    pipeline, complete_signed, issue_token, actor,
)
from test_android_release_registry_remote import modules, signing_key
from test_android_manual_write_lifecycle import digest


class RecoveryJournal:
    def __init__(self, gate):
        self.gate = gate
        self.model = gate.base
        self.ack = None
        self.ref_attempts = 0
        self.directory = None
        self.main_changed = None

    def pending(self):
        _, _, claims, receipts = registry.read_registry(self.model.read)
        return (self.model.operation in self.model.authority.attempted
                or self.model.code in claims or self.model.code in receipts)

    def plan(self, directory):
        m = self.model
        who = self.gate.roles["claim"]
        return registry.plan_manual_recovery_claim(m.read, m.request, m.code,
                                                   directory, who["workflow_sha"])

    def claim(self, directory, approved, token, *, before_ref=lambda: None,
              after_ref=lambda: None, fault=None):
        m, gate = self.model, self.gate
        if self.pending():
            return "RECONCILE"
        who = gate.roles["claim"]
        plan = self.plan(directory)
        registry.require(digest(plan) == digest(approved), "approved recovery claim differs")
        gate.require("claim", who, plan, token)
        if not m.authority.begin_claim(m.operation, who, plan):
            return "RECONCILE"
        started = False

        def create(route, *, body=None, pages=False):
            nonlocal started
            assert route in ("git/tags", "git/refs") and body is not None
            if route == "git/refs":
                before_ref()
                registry.require(self.plan(directory) == plan, "claim evidence changed")
                gate.require("claim", who, plan, token)
                registry.require(registry.observe_main(m.read) == plan["target"],
                                 "recovery main changed before claim")
                started = True
                self.ref_attempts += 1
                if fault == "lost_before_commit":
                    raise registry.RegistryError("simulated loss before commit")
            result = deepcopy(m.journal(route, body=body, pages=pages))
            if route == "git/refs":
                after_ref()
                if fault == "lost_ack":
                    raise registry.RegistryError("simulated loss after commit")
                if fault == "wrong_ack":
                    result["object"]["sha"] = "f" * 40
            return result

        try:
            tag, ref = registry.create_record(create, plan["key"], plan["target"], plan["record"])
            refs = m.read("git/matching-refs/tags/android-release-code/", pages=True)
            registry.require([r for r in refs if r["ref"] == registry.PREFIX + plan["key"]] == [ref],
                             "recovery claim ref differs")
            durable = m.read("git/tags/" + ref["object"]["sha"])
            registry.require(durable == tag
                             and durable["object"] == {"type": "commit", "sha": plan["target"]}
                             and registry.strict_json(durable["message"]) == plan["record"],
                             "recovery claim tag differs")
            _, records, claims, receipts = registry.read_registry(m.read)
            registry.require(records.current_code == m.code and records[m.code] == m.request
                             and records.operation_keys[m.code] == m.operation
                             and claims.get(m.code) == (plan["record"], plan["target"])
                             and m.code not in receipts, "recovery claim history differs")
            registry.require(registry.release_tag_sha(m.read, m.request)
                             == plan["record"]["recovery"]["tag_sha"], "prepared tag moved")
            m.authority.record_ack(m.operation, who, plan, ref["object"]["sha"])
            self.ack = deepcopy(plan)
            self.directory = directory
        except (registry.RegistryError, OSError, KeyError, TypeError, ValueError,
                sqlite3.Error, jwt.InvalidTokenError):
            return "RECONCILE" if started else "STOP"
        return self.snapshot(token)

    def snapshot(self, token):
        if self.ack is None:
            return "RECONCILE"
        m, gate, plan = self.model, self.gate, self.ack
        try:
            gate.require("claim", gate.roles["claim"], plan, token)
        except (registry.RegistryError, ValueError, jwt.InvalidTokenError):
            return "STOP"
        try:
            _, records, claims, receipts = registry.read_registry(m.read)
            registry.require(records.current_code == m.code and records.get(m.code) == m.request
                             and records.operation_keys[m.code] == m.operation
                             and claims.get(m.code) == (plan["record"], plan["target"])
                             and m.code not in receipts
                             and registry.release_tag_sha(m.read, m.request)
                             == plan["record"]["recovery"]["tag_sha"], "claim no longer matches")
            registry.require(registry.manual_recovery_assets(m.request, self.directory)
                             == plan["record"]["assets"], "recovered bytes changed")
            self.main_changed = registry.observe_main(m.read) != plan["target"]
        except (registry.RegistryError, OSError, KeyError, TypeError, ValueError):
            return "RECONCILE"
        try:
            gate.require("claim", gate.roles["claim"], plan, token)
        except (registry.RegistryError, ValueError, jwt.InvalidTokenError):
            return "STOP"
        # This is an isolated decision only; no code publishes or signs.
        return "PINNED SNAPSHOT"

    def receipt_plan(self):
        m = self.model
        return registry.plan_manual_recovery_receipt(
            m.read, m.request, m.code, self.gate.roles["receipt"]["workflow_sha"])

    def receipt(self, approved, token, *, before_write=lambda: None):
        m, gate = self.model, self.gate
        who = gate.roles["receipt"]
        plan = self.receipt_plan()
        registry.require(digest(plan) == digest(approved), "approved recovery receipt differs")
        gate.require("receipt", who, plan, token)
        before_write()
        registry.require(self.receipt_plan() == plan, "recovery receipt observation changed")
        gate.require("receipt", who, plan, token)
        def create(route, *, body=None, pages=False):
            if body is None:
                return m.read(route, pages=pages)
            assert route in ("git/tags", "git/refs")
            if route == "git/refs":
                registry.require(self.receipt_plan() == plan,
                                 "recovery receipt observation changed before ref")
                gate.require("receipt", who, plan, token)
            return m.journal(route, body=body, pages=pages)

        if not plan["existing"]:
            registry.create_or_confirm(create, plan["key"], plan["target"], plan["record"])
        confirmed = self.receipt_plan()
        registry.require(confirmed["existing"] and digest(confirmed) == digest(plan),
                         "recovery receipt readback differs")
        gate.require("receipt", who, confirmed, token)
        return confirmed["record"]


@pytest.fixture
def prepared(pipeline, tmp_path):
    gate, _ = pipeline
    m = gate.base
    directory, signed, old_token = complete_signed(pipeline, tmp_path)
    who = gate.roles["recovery"]
    gate.roles["claim"] = who
    gate.roles["receipt"] = actor(m.request, 72, 1, 82, workflow_sha="c" * 40)
    m.ci.data["git/ref/heads/main"]["object"]["sha"] = who["workflow_sha"]
    tag = m.request["release_tag"]
    m.journal.worker_tags.append(tag)
    m.journal.published_refs[tag] = {"ref": f"refs/tags/{tag}",
                                    "object": {"type": "commit", "sha": m.request["source_sha"]}}
    return pipeline, RecoveryJournal(gate), directory, signed, old_token


def approved_claim(prepared):
    pipeline, executor, directory, _, _ = prepared
    plan = executor.plan(directory)
    return plan, issue_token(pipeline, "claim", plan)


def observe_release(executor, plan, *, draft=False):
    m = executor.model
    # Inject independently observed metadata, not a publication API call.
    m.journal.releases.append({"id": 81, "tag_name": m.request["release_tag"],
                               "draft": draft, "prerelease": True})
    m.journal.published_assets[81] = [
        {"id": 100 + i, "name": name, "state": "uploaded", "size": row["size"],
         "digest": "sha256:" + row["sha256"]}
        for i, (name, row) in enumerate(sorted(plan["record"]["assets"].items()))]
    m.ci.data["git/ref/heads/main"]["object"]["sha"] = executor.gate.roles["receipt"]["workflow_sha"]


def test_recovery_claim_receipt_preserve_identity_and_project_v1(prepared):
    pipeline, executor, directory, signed, old_token = prepared
    m = executor.model
    history = deepcopy(m.journal.refs)
    original = deepcopy(m.request)
    plan, token = approved_claim(prepared)
    assert plan["record"]["recovery"] == {"source_sha": original["source_sha"],
        "workflow_sha": "b" * 40, "tag_sha": original["source_sha"]}
    assert plan["key"] == f"op-{m.operation}-publish-{m.code}"
    with pytest.raises((registry.RegistryError, ValueError, jwt.InvalidTokenError)):
        executor.claim(directory, plan, old_token)
    assert not m.authority.attempted
    assert executor.claim(directory, plan, token) == "PINNED SNAPSHOT"
    assert executor.ref_attempts == 1
    assert not m.journal.releases
    fresh = RecoveryJournal(executor.gate)
    assert fresh.snapshot(token) == "RECONCILE"
    assert fresh.claim(directory, plan, token) == "RECONCILE"
    observe_release(executor, plan, draft=True)
    with pytest.raises(registry.RegistryError):
        executor.receipt_plan()
    m.journal.releases[0]["draft"] = False
    receipt_plan = fresh.receipt_plan()
    assert receipt_plan["target"] == "c" * 40
    with pytest.raises((registry.RegistryError, ValueError, jwt.InvalidTokenError)):
        fresh.receipt(receipt_plan, token)
    receipt_token = issue_token(pipeline, "receipt", receipt_plan)
    receipt = fresh.receipt(receipt_plan, receipt_token)
    assert fresh.receipt(receipt_plan, receipt_token) == receipt
    _, records, claims, receipts = registry.read_registry(m.read)
    assert records[m.code] == original
    assert records.operation_keys[m.code] == m.operation
    assert claims[m.code] == (plan["record"], "b" * 40)
    assert receipts[m.code] == (receipt, "c" * 40)
    assert all(m.journal.refs[k] == v for k, v in history.items())
    assert len(m.journal.refs) == len(history) + 2
    metadata = registry.release_metadata(m.read, m.code)
    assert metadata["source_sha"] == original["source_sha"]
    assert metadata["workflow_sha"] == original["workflow_sha"]
    assert metadata["release_operation_id"] == m.operation
    assert metadata["signed_apk_sha256"] == signed["signed_sha256"]
    assert executor.snapshot(token) == "RECONCILE"


@pytest.mark.parametrize("fault", ["lost_before_commit", "lost_ack", "wrong_ack"])
def test_recovery_claim_uncertain_never_retries(prepared, fault):
    pipeline, executor, directory, _, _ = prepared
    m = executor.model
    plan, token = approved_claim(prepared)
    assert executor.claim(directory, plan, token, fault=fault) == "RECONCILE"
    assert executor.ack is None and executor.ref_attempts == 1
    assert (m.code in registry.read_registry(m.read)[2]) is (fault != "lost_before_commit")
    fresh = RecoveryJournal(executor.gate)
    assert fresh.claim(directory, plan, token) == "RECONCILE"
    assert fresh.ref_attempts == 0
    assert not m.journal.releases


@pytest.mark.parametrize("fault", ["main", "tag", "bytes", "revoked"])
def test_recovery_claim_last_observation_stops(prepared, fault):
    pipeline, executor, directory, _, _ = prepared
    m = executor.model
    plan, token = approved_claim(prepared)
    refs = deepcopy(m.journal.refs)

    def change():
        if fault == "main":
            m.ci.data["git/ref/heads/main"]["object"]["sha"] = "c" * 40
        elif fault == "tag":
            m.journal.published_refs[m.request["release_tag"]]["object"]["sha"] = "f" * 40
        elif fault == "bytes":
            (directory / "worker-arm64.apk").write_bytes(b"substitution")
        else:
            m.authority.revoke(m.operation, "claim")

    assert executor.claim(directory, plan, token, before_ref=change) == "STOP"
    assert executor.ref_attempts == 0 and executor.ack is None
    assert m.journal.refs == refs


@pytest.mark.parametrize("fault", ["main", "revoked", "tag", "bytes", "unavailable_main"])
def test_recovery_post_ack_snapshot(prepared, fault):
    pipeline, executor, directory, _, _ = prepared
    m = executor.model
    plan, token = approved_claim(prepared)

    def change():
        if fault == "main":
            m.ci.data["git/ref/heads/main"]["object"]["sha"] = "c" * 40
        elif fault == "revoked":
            m.authority.revoke(m.operation, "claim")
        elif fault == "bytes":
            (directory / "worker-arm64.apk").write_bytes(b"substitution")
        elif fault == "unavailable_main":
            m.ci.data["git/ref/heads/main"] = {}
        else:
            m.journal.published_refs[m.request["release_tag"]]["object"]["sha"] = "f" * 40

    expected = {"main": "PINNED SNAPSHOT", "revoked": "STOP", "tag": "RECONCILE",
                "bytes": "RECONCILE", "unavailable_main": "RECONCILE"}[fault]
    assert executor.claim(directory, plan, token, after_ref=change) == expected
    if fault == "main":
        assert executor.main_changed is True
    assert RecoveryJournal(executor.gate).claim(directory, plan, token) == "RECONCILE"


@pytest.mark.parametrize("fault", ["missing", "digest", "size", "tag", "draft", "revoked", "main"])
def test_recovery_receipt_rejects_changed_observation(prepared, fault):
    pipeline, executor, directory, _, _ = prepared
    m = executor.model
    plan, token = approved_claim(prepared)
    assert executor.claim(directory, plan, token, fault="lost_ack") == "RECONCILE"
    observe_release(executor, plan)
    receipt_plan = executor.receipt_plan()
    receipt_token = issue_token(pipeline, "receipt", receipt_plan)
    refs = deepcopy(m.journal.refs)

    def change():
        if fault == "missing":
            m.journal.published_assets[81].pop()
        elif fault == "digest":
            m.journal.published_assets[81][0]["digest"] = "sha256:" + "f" * 64
        elif fault == "size":
            m.journal.published_assets[81][0]["size"] += 1
        elif fault == "tag":
            m.journal.published_refs[m.request["release_tag"]]["object"]["sha"] = "f" * 40
        elif fault == "draft":
            m.journal.releases[0]["draft"] = True
        elif fault == "revoked":
            m.authority.revoke(m.operation, "receipt")
        else:
            m.ci.data["git/ref/heads/main"]["object"]["sha"] = "d" * 40

    with pytest.raises((registry.RegistryError, jwt.InvalidTokenError)):
        executor.receipt(receipt_plan, receipt_token, before_write=change)
    assert not registry.read_registry(m.read)[3]
    assert m.journal.refs == refs


def test_recovery_receipt_lost_response_exact_readback(prepared, monkeypatch):
    pipeline, executor, directory, _, _ = prepared
    m = executor.model
    plan, token = approved_claim(prepared)
    assert executor.claim(directory, plan, token, fault="lost_ack") == "RECONCILE"
    observe_release(executor, plan)
    receipt_plan = executor.receipt_plan()
    receipt_token = issue_token(pipeline, "receipt", receipt_plan)
    original = registry.create_record
    calls = []

    def lost(api, key, target, record):
        calls.append(key)
        original(api, key, target, record)
        raise registry.RegistryError("simulated lost receipt response")

    monkeypatch.setattr(registry, "create_record", lost)
    fresh = RecoveryJournal(executor.gate)
    assert fresh.receipt(receipt_plan, receipt_token) == receipt_plan["record"]
    assert fresh.receipt(receipt_plan, receipt_token) == receipt_plan["record"]
    assert calls == [receipt_plan["key"]]
    assert fresh.claim(directory, plan, token) == "RECONCILE"


@pytest.mark.parametrize("fault", ["missing_tag", "existing_release", "same_workflow"])
def test_prepared_recovery_requires_exact_unpublished_original_tag(prepared, fault):
    pipeline, executor, directory, _, _ = prepared
    m = executor.model
    if fault == "missing_tag":
        del m.journal.published_refs[m.request["release_tag"]]
    elif fault == "existing_release":
        m.journal.releases.append({"id": 81, "tag_name": m.request["release_tag"],
                                   "draft": True, "prerelease": True})
    else:
        executor.gate.roles["claim"] = actor(m.request, 71, 1, 81)
        m.ci.data["git/ref/heads/main"]["object"]["sha"] = m.request["source_sha"]
    before = deepcopy(m.journal.refs)
    with pytest.raises(registry.RegistryError):
        executor.plan(directory)
    assert m.journal.refs == before and not m.authority.attempted


def test_recovery_claim_competing_session_is_reconcile_only(prepared):
    pipeline, executor, directory, _, _ = prepared
    plan, token = approved_claim(prepared)
    competing = RecoveryJournal(executor.gate)
    assert executor.claim(directory, plan, token, before_ref=lambda:
        assert_reconcile(competing, directory, plan, token)) == "PINNED SNAPSHOT"
    assert executor.ref_attempts == 1 and competing.ref_attempts == 0


def assert_reconcile(executor, directory, plan, token):
    assert executor.claim(directory, plan, token) == "RECONCILE"


def test_recovery_receipt_rejects_replaced_asset_id(prepared):
    pipeline, executor, directory, _, _ = prepared
    m = executor.model
    plan, token = approved_claim(prepared)
    assert executor.claim(directory, plan, token) == "PINNED SNAPSHOT"
    observe_release(executor, plan)
    receipt_plan = executor.receipt_plan()
    receipt_token = issue_token(pipeline, "receipt", receipt_plan)
    assert executor.receipt(receipt_plan, receipt_token) == receipt_plan["record"]
    refs = deepcopy(m.journal.refs)
    m.journal.published_assets[81][0]["id"] = 999
    with pytest.raises(registry.RegistryError, match="IDs changed"):
        executor.receipt_plan()
    assert m.journal.refs == refs
