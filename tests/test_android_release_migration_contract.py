"""APK-5D migration evidence. All state and records here are synthetic."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import subprocess
from types import ModuleType

import pytest

from tools import android_release_registry as registry
from tools import android_release_migration_contract as contract
from test_android_manual_write_lifecycle import isolated, complete_signed, approve_claim
from test_android_release_registry import (
    initialized, request, prepare_claimed_release, reviewed_withdrawal,
    append_fake_allocation, schema3_allocation, WORKFLOW,
)

OLD = "58aae00059c60ccfc2bcc6e04cf193e3c4ca3ba1"
CANDIDATE = "39553b3a34b2d14d643a1cca31200f193ae803cb"


def observation(snapshot, generation):
    return {"admission_closed": True, "inflight": [], "unknown_attempts": [],
            "legacy_projection": snapshot["projection"],
            "readers": {name: {"sha": CANDIDATE, "schemas": [1, 2, 3],
                               "projection": snapshot["projection"],
                               "journal": contract.digest(snapshot),
                               "generation": generation} for name in contract.READERS},
            "writers": {name: {"fenced": True, "inflight": 0, "generation": generation}
                        for name in contract.WRITERS}}


class IsolatedFence:
    """SQLite model of monotonically fenced generations, not a real writer."""
    def __init__(self, path, initial):
        self.path = path
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, body TEXT)")
            db.execute("INSERT OR IGNORE INTO state VALUES (1, ?)", (json.dumps(initial),))

    def state(self):
        with sqlite3.connect(self.path) as db:
            return json.loads(db.execute("SELECT body FROM state WHERE id=1").fetchone()[0])

    def transition(self, snapshot, observed, action, generation):
        with sqlite3.connect(self.path, isolation_level=None) as db:
            db.execute("BEGIN IMMEDIATE")
            state = json.loads(db.execute("SELECT body FROM state WHERE id=1").fetchone()[0])
            registry.require(state["generation"] == generation, "stale generation")
            plan = contract.migration_decision(
                state["snapshot"], snapshot, observed, old_sha=OLD,
                candidate_sha=CANDIDATE, generation=generation, action=action)
            registry.require(set(state.get("unknown_attempts", [])) <= set(plan["unknown_attempts"]),
                             "uncertain attempts cannot disappear without reconciliation")
            state = {**plan, "snapshot": snapshot}
            db.execute("UPDATE state SET body=? WHERE id=1", (json.dumps(state),))
            db.commit()
            return state

    def probe(self, generation, sha):
        # Even the matching current candidate is a diagnostic only.
        state = self.state()
        if generation != state["generation"]:
            return "STALE_GENERATION"
        if sha != state.get("candidate_writer_sha"):
            return "WRONG_PIN"
        assert state["writer_sha"] is None and state["admission_closed"]
        return "HOLD"


@pytest.fixture
def history(tmp_path):
    api = initialized()
    first = request()
    first_code = prepare_claimed_release(api, first, tmp_path, release_id=81)
    registry.reconcile_publication(api, first, first_code)
    second = request("7", source=WORKFLOW, channel="Latest")
    second_code = registry.process_release(api, second, reserve=True, journal=True)
    registry.abandon_release(api, second, second_code, "operator-cancelled")
    reviewed_withdrawal(api, second, second_code)
    before = contract.journal_snapshot(api)
    return api, first, first_code, second_code, before


def add_schema3(api, code):
    third = request("8", source=WORKFLOW)
    append_fake_allocation(api, schema3_allocation(third, code, revision=2, kind="merged-main"))
    return third


def decision(snapshot, observed, action="prepare", previous=None, generation=1):
    return contract.migration_decision(
        previous or snapshot, snapshot, observed, old_sha=OLD,
        candidate_sha=CANDIDATE, generation=generation, action=action)


def test_readers_first_closed_candidate(history, tmp_path):
    api, _, _, _, snapshot = history
    refs = deepcopy(api.refs)
    gate = IsolatedFence(tmp_path / "fence.sqlite", {"generation": 1, "snapshot": snapshot})
    plan = gate.transition(snapshot, observation(snapshot, 1), "prepare", 1)
    assert plan["mode"] == "SCHEMA3_CANDIDATE"
    assert plan["writer_sha"] is None and plan["writer_activation"] == "HOLD"
    assert plan["release_authorized"] is False
    assert gate.probe(1, OLD) == "STALE_GENERATION"
    assert gate.probe(2, OLD) == "WRONG_PIN"
    assert gate.probe(2, CANDIDATE) == "HOLD"
    assert api.refs == refs


@pytest.mark.parametrize("role", sorted(contract.READERS))
def test_every_reader_must_be_compatible(history, role):
    *_, snapshot = history
    observed = observation(snapshot, 1)
    observed["readers"][role]["schemas"] = [1, 2]
    with pytest.raises(registry.RegistryError, match="reader incompatible"):
        decision(snapshot, observed)


@pytest.mark.parametrize("role", sorted(contract.WRITERS))
def test_every_writer_must_be_fenced(history, role):
    *_, snapshot = history
    observed = observation(snapshot, 1)
    observed["writers"][role]["fenced"] = False
    with pytest.raises(registry.RegistryError, match="writer fence"):
        decision(snapshot, observed)


@pytest.mark.parametrize("fault", ["missing_reader", "extra_reader", "missing_writer",
                                  "wrong_sha", "wrong_projection", "stale_snapshot",
                                  "stale_generation", "inflight", "open", "unknown"])
def test_inventory_and_quiescence_fail_closed(history, fault):
    *_, snapshot = history
    observed = observation(snapshot, 1)
    reader = observed["readers"]["metadata-cli"]
    if fault == "missing_reader":
        del observed["readers"]["metadata-cli"]
    elif fault == "extra_reader":
        observed["readers"]["untracked"] = deepcopy(reader)
    elif fault == "missing_writer":
        del observed["writers"]["remote-writer"]
    elif fault == "wrong_sha":
        reader["sha"] = OLD
    elif fault == "wrong_projection":
        reader["projection"] = "0" * 64
    elif fault == "stale_snapshot":
        reader["journal"] = "0" * 64
    elif fault == "stale_generation":
        observed["writers"]["remote-writer"]["generation"] = 0
    elif fault == "inflight":
        observed["inflight"] = ["operation"]
    elif fault == "open":
        observed["admission_closed"] = False
    else:
        observed["unknown_attempts"] = ["operation"]
    for action in ("prepare", "rollback"):
        with pytest.raises(registry.RegistryError):
            decision(snapshot, observed, action)


def test_rollback_before_first_schema3_fences_old_session(history, tmp_path):
    api, _, _, _, snapshot = history
    gate = IsolatedFence(tmp_path / "fence.sqlite", {"generation": 1, "snapshot": snapshot})
    first = gate.transition(snapshot, observation(snapshot, 1), "prepare", 1)
    assert first["generation"] == 2
    gate = IsolatedFence(gate.path, {"generation": 1, "snapshot": snapshot})
    assert gate.state() == first
    with pytest.raises(registry.RegistryError, match="stale generation"):
        gate.transition(snapshot, observation(snapshot, 1), "rollback", 1)
    observed = observation(snapshot, 2)
    observed["legacy_projection"] = "0" * 64
    with pytest.raises(registry.RegistryError, match="legacy reader projection"):
        gate.transition(snapshot, observed, "rollback", 2)
    assert gate.state() == first
    second = gate.transition(snapshot, observation(snapshot, 2), "rollback", 2)
    assert second["mode"] == "LEGACY_ROLLBACK" and second["reader_sha"] == OLD
    assert second["generation"] == 3 and second["writer_sha"] is None
    assert gate.probe(2, CANDIDATE) == "STALE_GENERATION"
    assert contract.journal_snapshot(api) == snapshot


def test_after_schema3_keep_readers_history_and_counter(history, tmp_path):
    api, first, first_code, code, before = history
    gate = IsolatedFence(tmp_path / "fence.sqlite", {"generation": 1, "snapshot": before})
    gate.transition(before, observation(before, 1), "prepare", 1)
    third = add_schema3(api, code)
    snapshot = contract.journal_snapshot(api)
    observed = observation(snapshot, 2)
    observed["unknown_attempts"] = ["unresolved synthetic attempt"]
    result = gate.transition(snapshot, observed, "rollback", 2)
    assert result["mode"] == "SCHEMA3_READ_ONLY" and result["reader_sha"] == CANDIDATE
    assert result["writer_sha"] is None and result["candidate_writer_sha"] is None
    assert result["reconcile_only"] == [code]
    assert result["unknown_attempts"] == ["unresolved synthetic attempt"]
    assert IsolatedFence(gate.path, {}).state() == result
    assert registry.recovery_status(api, third, code)["state"] == "RESERVED"
    assert registry.recovery_status(api, first, first_code)["state"] == "PUBLISHED"
    assert snapshot["projection"] == before["projection"]
    assert snapshot["high_code"] == before["high_code"]
    assert gate.probe(2, CANDIDATE) == "STALE_GENERATION"
    assert contract.journal_snapshot(api) == snapshot
    with pytest.raises(registry.RegistryError, match="history changed"):
        gate.transition(before, observation(before, 3), "rollback", 3)
    with pytest.raises(registry.RegistryError, match="writer activation is on HOLD"):
        registry.require_legacy_writer(registry.read_registry(api)[1])


@pytest.mark.parametrize("fault", ["delete_ref", "replace_ref", "reset_counter", "erase_operation", "downgrade"])
def test_history_preservation_detects_regression(history, fault):
    api, _, _, code, before = history
    add_schema3(api, code)
    snapshot = contract.journal_snapshot(api)
    broken = deepcopy(snapshot)
    key = next(iter(broken["refs"]))
    if fault == "delete_ref":
        del broken["refs"][key]
    elif fault == "replace_ref":
        broken["refs"][key] = "0" * 64
    elif fault == "reset_counter":
        broken["high_code"] -= 1
    elif fault == "erase_operation":
        broken["operations"].pop()
    else:
        broken["schema3_seen"] = False
    with pytest.raises(registry.RegistryError, match="history changed"):
        decision(broken, observation(broken, 1), "rollback", previous=snapshot)


def test_active_schema3_prevents_prepare_or_legacy_rollback(history):
    api, _, _, code, before = history
    add_schema3(api, code)
    snapshot = contract.journal_snapshot(api)
    with pytest.raises(registry.RegistryError, match="quiescent"):
        decision(snapshot, observation(snapshot, 1), previous=before)


def test_exact_old_reader_local_comparison(history):
    # CI's default checkout is shallow. Do not fetch history just for a test.
    # This additional local evidence executes only when the pinned base exists.
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["git", "show", f"{OLD}:tools/android_release_registry.py"],
                            cwd=root, capture_output=True, text=True)
    if result.returncode:
        pytest.skip("pinned historical source not available in shallow checkout")
    old = ModuleType("isolated_old_reader")
    old.__file__ = str(root / "tools/android_release_registry.py")
    exec(compile(result.stdout, old.__file__, "exec"), old.__dict__)
    api, _, _, code, before = history
    assert old.release_candidates(api) == registry.release_candidates(api)
    assert dict(old.read_registry(api)[1]) == dict(registry.read_registry(api)[1])
    add_schema3(api, code)
    with pytest.raises(old.RegistryError):
        old.release_candidates(api)
    assert contract.journal_snapshot(api)["projection"] == before["projection"]


def test_competing_transitions_have_one_generation_winner(history, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    *_, snapshot = history
    gate = IsolatedFence(tmp_path / "fence.sqlite", {"generation": 1, "snapshot": snapshot})

    def compete():
        other = IsolatedFence(gate.path, {})
        try:
            return other.transition(snapshot, observation(snapshot, 1), "prepare", 1)["generation"]
        except registry.RegistryError as error:
            assert "stale generation" in str(error)
            return 0

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: compete(), range(2))) == [0, 2]
    assert gate.state()["generation"] == 2


def test_uncertain_attempt_cannot_be_forgotten_after_schema3(history, tmp_path):
    api, _, _, code, before = history
    gate = IsolatedFence(tmp_path / "fence.sqlite", {"generation": 1, "snapshot": before})
    add_schema3(api, code)
    snapshot = contract.journal_snapshot(api)
    observed = observation(snapshot, 1)
    observed["unknown_attempts"] = ["claim-attempt"]
    state = gate.transition(snapshot, observed, "rollback", 1)
    with pytest.raises(registry.RegistryError, match="uncertain attempts"):
        gate.transition(snapshot, observation(snapshot, 2), "rollback", 2)
    assert gate.state() == state


def test_snapshot_detects_concurrent_journal_change(history):
    api, _, _, code, _ = history
    count = 0

    def reader(route, *, pages=False):
        nonlocal count
        if route == "git/matching-refs/tags/android-release-code/":
            count += 1
            if count == 2:
                add_schema3(api, code)
        return api(route, pages=pages)

    with pytest.raises(registry.RegistryError, match="journal changed"):
        contract.journal_snapshot(reader)


def test_unresolved_legacy_reservation_blocks_pre_schema3_rollback(history):
    api, _, _, _, before = history
    operation = request("8", source=WORKFLOW)
    registry.process_release(api, operation, reserve=True, journal=True)
    snapshot = contract.journal_snapshot(api)
    assert snapshot["unresolved"]
    for action in ("prepare", "rollback"):
        with pytest.raises(registry.RegistryError, match="quiescent"):
            decision(snapshot, observation(snapshot, 1), action, previous=before)


def test_schema3_uncertain_claim_retained_in_read_only_rollback(isolated, tmp_path):
    model = isolated
    claim = complete_signed(model)
    approve_claim(model, claim)
    assert model.claim(claim, fault="lost_ack")["decision"] == "RECONCILE"
    snapshot = contract.journal_snapshot(model.read)
    before = deepcopy(model.journal.refs)
    gate = IsolatedFence(tmp_path / "migration.sqlite", {"generation": 1, "snapshot": snapshot})
    observed = observation(snapshot, 1)
    observed["unknown_attempts"] = sorted(model.authority.attempted)
    state = gate.transition(snapshot, observed, "rollback", 1)
    assert state["mode"] == "SCHEMA3_READ_ONLY"
    assert state["reconcile_only"] == [model.code]
    assert state["unknown_attempts"] == [model.operation]
    assert registry.read_registry(model.read)[2][model.code][0] == claim
    assert model.claim(claim)["decision"] == "RECONCILE"
    assert model.journal.refs == before
