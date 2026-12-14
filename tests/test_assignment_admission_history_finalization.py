"""Offline J2 integration against the actual Arena finalization transaction."""
import json
import sqlite3
from contextlib import closing

import chess
import pytest
import tournament_checkpoint

from assignment_admission_fixture import FIXTURE_SELECTOR
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_result_journal import WorkerResultJournal
from remote_worker_update_pause import WorkerUpdatePause
from test_assignment_admission_v3 import assignment_fixture
from test_worker_phone_move_provider import (
    initialize_arena_checkpoint, next_arena_checkpoint,
)


def prepare_terminal(tmp_path, version=1):
    path, delivery, worker, job = assignment_fixture(tmp_path)
    old = initialize_arena_checkpoint(path)
    job["version"] = version
    if version >= 2:
        job["legal_moves"] = sorted(move.uci() for move in chess.Board().legal_moves)
    if version >= 3:
        job["variant"] = "standard"
    delivery.assign_from_arena(worker, job, admission=FIXTURE_SELECTOR)
    result = {"version": 1, "job_id": job["job_id"], "uci": "e2e4"}
    if version == 4:
        result.update(version=2, lease_token=delivery.poll_assigned_job(worker)["job"]["lease_token"])
    assert delivery.submit_inference_result(worker, result)["state"] == "received_not_applied"
    upcoming, _ = next_arena_checkpoint(old, "e2e4")
    return path, delivery, worker, job, old, upcoming, result


def finalize(delivery, worker, job, upcoming):
    return delivery.finalize_arena_result(
        worker, job["job_id"], "e2e4", tournament_id=1, checkpoint=upcoming)


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return tuple(db.execute("SELECT * FROM " + name).fetchall() for name in (
            "worker_inference_assignments", "worker_inference_results",
            "worker_job_safety", "tournament_checkpoints", "worker_result_journal"))


def read_history(path, job_id):
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN")
        return WorkerResultJournal.read_admission_history_in_snapshot(db, job_id)


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_atomic_history_finalization_and_original_identity(tmp_path, version):
    path, delivery, worker, job, old, upcoming, result = prepare_terminal(tmp_path, version)
    before = snapshot(path)
    assert before[4] == []
    assert before[2][0][2] == "running"
    original_admission = json.loads(before[0][0][-1])
    assert finalize(delivery, worker, job, upcoming).uci() == "e2e4"
    after = snapshot(path)
    assert after[0] == after[1] == []
    assert after[2][0][1:4] == (None, "idle_confirmed", None)
    assert tournament_checkpoint.load(path, 1) == upcoming
    evidence = read_history(path, job["job_id"])
    assert evidence["admission"] == original_admission
    assert evidence["worker_id"] == worker
    assert evidence["checkpoint"] == dict(
        tournament_id=1, pairing_id=42, ply=1,
        predecessor_sha256=before[3][0][3], successor_sha256=after[3][0][3])
    assert evidence["completion"]["state"] == "applied"
    assert len(after[4]) == 1
    assert json.loads(after[4][0][2]) == {
        "version": 1, "job_id": job["job_id"], "uci": "e2e4"}
    if version == 4:
        assert result["lease_token"] not in repr(after[4])
        assert "lease_token" not in repr(after[4])
    journal = WorkerResultJournal(path, clock=delivery.clock)
    assert journal.pending() == []
    assert not journal.apply_atomically(job["job_id"], lambda *_: pytest.fail("replay"))
    reopened = WorkerInferenceDelivery(path, clock=delivery.clock)
    with pytest.raises(ValueError):
        finalize(reopened, worker, job, upcoming)
    with pytest.raises(ValueError, match="already recorded"):
        reopened.assign_from_arena(worker, job, admission=FIXTURE_SELECTOR)
    assert snapshot(path) == after


@pytest.mark.parametrize("condition", ["legacy", "corrupt", "revoked", "changed_decision", "missing_authority", "changed_artifact"])
def test_admission_refusal_does_not_consume_pending_result(tmp_path, condition):
    path, delivery, worker, job, old, upcoming, _ = prepare_terminal(tmp_path)
    with closing(sqlite3.connect(path)) as db, db:
        if condition == "changed_decision":
            db.execute("""INSERT INTO model_admission_history
                SELECT 2,model_id,event,repo_id,revision,snapshot_json
                FROM model_admission_history WHERE id=1""")
        else:
            db.execute({
                "legacy": "UPDATE worker_inference_assignments SET admission_json=NULL",
                "corrupt": "UPDATE worker_inference_assignments SET admission_json='{}'",
                "revoked": "UPDATE model_admission_decisions SET status='revoked'",
                "missing_authority": "DROP TABLE model_admission_decisions",
                "changed_artifact": "UPDATE model_versions SET size_bytes=size_bytes+1",
            }[condition])
    before = snapshot(path)
    with pytest.raises(ValueError):
        finalize(delivery, worker, job, upcoming)
    assert snapshot(path) == before
    assert tournament_checkpoint.load(path, 1) == old
    assert read_history(path, job["job_id"]) is None
    pause = WorkerUpdatePause(path, clock=delivery.clock)
    req = pause.request(worker, job["job_id"])
    assert pause.poll_stop_instruction(worker) == {
        "action": "stop_checkpoint", "job_id": job["job_id"], "request_id": req}
    assert delivery.jobs.state(worker) == "running"


@pytest.mark.parametrize("fault", ["history_insert", "receipt_delete", "assignment_delete", "lease_update"])
def test_terminal_storage_fault_rolls_back_entire_transaction(tmp_path, fault):
    path, delivery, worker, job, _, upcoming, _ = prepare_terminal(tmp_path)
    event = {
        "history_insert": "BEFORE INSERT ON worker_result_journal",
        "receipt_delete": "BEFORE DELETE ON worker_inference_results",
        "assignment_delete": "BEFORE DELETE ON worker_inference_assignments",
        "lease_update": "BEFORE UPDATE ON worker_job_safety WHEN NEW.state='idle_confirmed'",
    }[fault]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"CREATE TRIGGER fixture_fail {event} BEGIN SELECT RAISE(ABORT,'fixture fault'); END")
    before = snapshot(path)
    with pytest.raises(sqlite3.IntegrityError, match="fixture fault"):
        finalize(delivery, worker, job, upcoming)
    assert snapshot(path) == before
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER fixture_fail")
    assert finalize(delivery, worker, job, upcoming).uci() == "e2e4"
    assert read_history(path, job["job_id"])["completion"]["state"] == "applied"


@pytest.mark.parametrize("state", ["pending_application", "applied"])
def test_legacy_journal_collision_preserves_all_existing_records(tmp_path, state):
    path, delivery, worker, job, _, upcoming, _ = prepare_terminal(tmp_path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""INSERT INTO worker_result_journal
            (job_id,worker_id,result_json,state,created_at) VALUES (?,?,?,?,?)""",
            (job["job_id"], worker, "{}", state, 1))
    before = snapshot(path)
    with pytest.raises(ValueError, match="Conflicting"):
        finalize(delivery, worker, job, upcoming)
    assert snapshot(path) == before


def test_history_survives_revocation_and_next_checkpoint(tmp_path):
    path, delivery, worker, job, _, upcoming, _ = prepare_terminal(tmp_path)
    finalize(delivery, worker, job, upcoming)
    original = read_history(path, job["job_id"])
    following, _ = next_arena_checkpoint(upcoming, "e7e5")
    tournament_checkpoint.save(path, 1, following)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE model_admission_decisions SET status='revoked'")
    WorkerInferenceDelivery(path, clock=delivery.clock)
    assert read_history(path, job["job_id"]) == original
    assert tournament_checkpoint.load(path, 1) == following


def test_uncertain_restart_does_not_finalize_or_recover_authority(tmp_path):
    path, delivery, worker, job, old, upcoming, _ = prepare_terminal(tmp_path)
    delivery.jobs.recover_after_restart()
    before = snapshot(path)
    assert delivery.jobs.state(worker) == "unknown"
    with pytest.raises(ValueError):
        finalize(WorkerInferenceDelivery(path, clock=delivery.clock), worker, job, upcoming)
    assert snapshot(path) == before
    assert tournament_checkpoint.load(path, 1) == old


def test_stop_pending_preserves_received_result_and_prevents_history(tmp_path):
    path, delivery, worker, job, _, upcoming, _ = prepare_terminal(tmp_path)
    pause = WorkerUpdatePause(path, clock=delivery.clock)
    request_id = pause.request(worker, job["job_id"])
    before = snapshot(path)
    with pytest.raises(ValueError, match="pause"):
        finalize(delivery, worker, job, upcoming)
    assert snapshot(path) == before
    assert pause.poll_stop_instruction(worker)["request_id"] == request_id
