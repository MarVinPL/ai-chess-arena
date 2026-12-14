"""Offline qualification of the V3 internal evidence and additive storage.

No dispatch, model transfer, physical Worker or production database.
"""
import json
import sqlite3

import pytest

from remote_worker_inference_delivery import (
    WorkerInferenceDelivery,
    _capture_assignment_admission,
    _revalidate_assignment_admission,
)
from test_model_artifact_admission import db, DIGEST  # existing synthetic authority


def capture(connection, **overrides):
    args = dict(model_id=1, version_id=1, decision_id=9,
                scope="PURE_AI", model_sha256=DIGEST)
    args.update(overrides)
    return _capture_assignment_admission(connection, **args)


def test_exact_evidence_is_canonical_read_only(db):
    db.execute("BEGIN")
    before = db.total_changes
    raw = capture(db)
    assert json.loads(raw)["decision_id"] == 9
    assert _revalidate_assignment_admission(db, raw, model_sha256=DIGEST) == raw
    assert db.total_changes == before


@pytest.mark.parametrize("overrides", [
    {"model_id": 2}, {"version_id": 2}, {"decision_id": 10},
    {"decision_id": True}, {"scope": "OTHER"}, {"model_sha256": "c" * 64},
])
def test_exact_selector_is_required(db, overrides):
    db.execute("BEGIN")
    with pytest.raises(ValueError):
        capture(db, **overrides)


def test_no_implicit_transaction_or_missing_authority(db):
    with pytest.raises(ValueError):
        capture(db)
    with sqlite3.connect(":memory:") as empty:
        empty.execute("BEGIN")
        with pytest.raises(ValueError):
            capture(empty)


@pytest.mark.parametrize("stored", [None, "", "null", "[]", "{}", "{invalid"])
def test_missing_or_malformed_evidence_is_denied(db, stored):
    db.execute("BEGIN")
    with pytest.raises(ValueError):
        _revalidate_assignment_admission(db, stored, model_sha256=DIGEST)


def test_revalidation_is_not_a_new_decision(db):
    db.execute("BEGIN IMMEDIATE")
    raw = capture(db)
    db.execute("UPDATE model_admission_decisions SET status='revoked'")
    with pytest.raises(ValueError):
        _revalidate_assignment_admission(db, raw, model_sha256=DIGEST)
    db.rollback()
    db.execute("BEGIN IMMEDIATE")
    raw = capture(db)
    db.execute("""INSERT INTO model_admission_history
        SELECT 10,model_id,event,repo_id,revision,snapshot_json
        FROM model_admission_history WHERE id=9""")
    with pytest.raises(ValueError):
        _revalidate_assignment_admission(db, raw, model_sha256=DIGEST)
    db.rollback()


def test_evidence_tamper_fails_closed(db):
    db.execute("BEGIN")
    raw = capture(db)
    changed = json.loads(raw)
    changed["size_bytes"] += 1
    with pytest.raises(ValueError):
        _revalidate_assignment_admission(db, json.dumps(changed, sort_keys=True,
            separators=(",", ":")), model_sha256=DIGEST)


def test_additive_schema_preserves_legacy_and_binding_on_restart(db, tmp_path):
    path = tmp_path / "synthetic.sqlite"
    with sqlite3.connect(path) as target:
        db.backup(target)
        target.execute("""CREATE TABLE worker_inference_assignments(
            worker_id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE,
            job_json TEXT NOT NULL, created_at REAL NOT NULL)""")
        target.execute("INSERT INTO worker_inference_assignments VALUES(?,?,?,?)",
                       ("legacy_worker", "legacy_job", "{}", 1.0))
    WorkerInferenceDelivery(path)
    with sqlite3.connect(path) as target:
        assert target.execute("""SELECT job_id,job_json,admission_json
            FROM worker_inference_assignments WHERE worker_id=?""",
            ("legacy_worker",)).fetchone() == ("legacy_job", "{}", None)
        target.execute("BEGIN IMMEDIATE")
        raw = capture(target)
        # Direct fixture write, not a production assignment or a second writer.
        target.execute("""INSERT INTO worker_inference_assignments
            (worker_id,job_id,job_json,created_at,admission_json) VALUES(?,?,?,?,?)""",
            ("fixture_worker", "fixture_job", "{}", 2.0, raw))
    WorkerInferenceDelivery(path)
    with sqlite3.connect(path) as target:
        target.execute("BEGIN")
        stored = target.execute("""SELECT admission_json FROM worker_inference_assignments
            WHERE worker_id=?""", ("fixture_worker",)).fetchone()[0]
        assert stored == raw
        assert _revalidate_assignment_admission(target, stored, model_sha256=DIGEST) == raw
        assert target.execute("""SELECT admission_json FROM worker_inference_assignments
            WHERE worker_id=?""", ("legacy_worker",)).fetchone() == (None,)


def assignment_fixture(tmp_path):
    import chess
    from assignment_admission_fixture import seed_assignment_admission
    from remote_worker_tokens import WorkerTokenStore

    path = tmp_path / "assignment.sqlite"
    seed_assignment_admission(path, DIGEST)
    delivery = WorkerInferenceDelivery(path, clock=lambda: 1000)
    worker = "worker_fixture_638"
    token = WorkerTokenStore(path, clock=delivery.clock).issue(worker)
    assert delivery.register_local_ready(worker, DIGEST, 4, machine_token=token) == "ready"
    job = dict(version=1, job_id="job_fixture_638", fen=chess.STARTING_FEN,
               model_sha256=DIGEST, max_tokens=16, timeout_seconds=60)
    return path, delivery, worker, job


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_assignment_persists_exact_internal_evidence(tmp_path, version):
    import chess
    from assignment_admission_fixture import FIXTURE_SELECTOR
    path, delivery, worker, job = assignment_fixture(tmp_path)
    job["version"] = version
    if version >= 2:
        job["legal_moves"] = sorted(m.uci() for m in chess.Board().legal_moves)
    if version >= 3:
        job["variant"] = "standard"
    assert delivery.assign_from_arena(worker, job, admission=FIXTURE_SELECTOR) == job["job_id"]
    restarted = WorkerInferenceDelivery(path, clock=delivery.clock)
    with sqlite3.connect(path) as db:
        raw, wire = db.execute("SELECT admission_json,job_json FROM worker_inference_assignments").fetchone()
        assert json.loads(raw)["decision_id"] == 1
        assert json.loads(raw)["sha256"] == DIGEST
        assert "admission_json" not in json.loads(wire)
        db.execute("BEGIN")
        assert _revalidate_assignment_admission(db, raw, model_sha256=DIGEST) == raw
    assert restarted.poll_assigned_job(worker)["state"] == "assigned"


@pytest.mark.parametrize("selector", [None, {}, dict(model_id=1,version_id=1,decision_id=2,scope="PURE_AI"),
    dict(model_id=1,version_id=9,decision_id=1,scope="PURE_AI")])
def test_assignment_refusal_leaves_no_payload_or_lease(tmp_path, selector):
    path, delivery, worker, job = assignment_fixture(tmp_path)
    with pytest.raises(ValueError):
        delivery.assign_from_arena(worker, job, admission=selector)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM worker_inference_assignments").fetchone() == (0,)
        assert db.execute("SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                          (worker,)).fetchone() == ("idle_confirmed", None, None)


def test_revoked_authority_refuses_assignment_without_changing_worker(tmp_path):
    from assignment_admission_fixture import FIXTURE_SELECTOR
    path, delivery, worker, job = assignment_fixture(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE model_admission_decisions SET status='revoked'")
    with pytest.raises(ValueError):
        delivery.assign_from_arena(worker, job, admission=FIXTURE_SELECTOR)
    assert delivery.jobs.state(worker) == "idle_confirmed"
    assert delivery.poll_assigned_job(worker) == {"state": "none"}


def test_assignment_rollback_preserves_idle_and_admission(tmp_path):
    from assignment_admission_fixture import FIXTURE_SELECTOR
    path, delivery, worker, job = assignment_fixture(tmp_path)
    with sqlite3.connect(path) as db:
        # A synthetic storage fault at the existing lease write.
        db.execute("""CREATE TRIGGER fixture_fail_lease BEFORE UPDATE ON worker_job_safety
                      WHEN NEW.state='running' BEGIN SELECT RAISE(ABORT,'fixture fault'); END""")
        before = db.execute("SELECT * FROM model_admission_history").fetchall()
    with pytest.raises(sqlite3.IntegrityError, match="fixture fault"):
        delivery.assign_from_arena(worker, job, admission=FIXTURE_SELECTOR)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM worker_inference_assignments").fetchone() == (0,)
        assert db.execute("SELECT state,job_id,deadline FROM worker_job_safety").fetchone() == (
            "idle_confirmed", None, None)
        assert db.execute("SELECT * FROM model_admission_history").fetchall() == before


def test_new_decision_does_not_replace_selected_decision(tmp_path):
    from assignment_admission_fixture import FIXTURE_SELECTOR
    path, delivery, worker, job = assignment_fixture(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("""INSERT INTO model_admission_history
            SELECT 2,model_id,event,repo_id,revision,snapshot_json
            FROM model_admission_history WHERE id=1""")
    with pytest.raises(ValueError):
        delivery.assign_from_arena(worker, job, admission=FIXTURE_SELECTOR)
    assert delivery.jobs.state(worker) == "idle_confirmed"
    assert delivery.poll_assigned_job(worker) == {"state": "none"}


@pytest.mark.parametrize("condition", ["legacy", "invalid", "revoked", "new_decision",
                                      "missing_authority", "changed_artifact"])
def test_delivery_requires_persisted_current_admission(tmp_path, condition):
    from assignment_admission_fixture import FIXTURE_SELECTOR
    from remote_worker_update_pause import WorkerUpdatePause

    path, delivery, worker, job = assignment_fixture(tmp_path)
    delivery.assign_from_arena(worker, job, admission=FIXTURE_SELECTOR)
    with sqlite3.connect(path) as db:
        statements = {
            "legacy": "UPDATE worker_inference_assignments SET admission_json=NULL",
            "invalid": "UPDATE worker_inference_assignments SET admission_json='{}'",
            "revoked": "UPDATE model_admission_decisions SET status='revoked'",
            "missing_authority": "DROP TABLE model_admission_decisions",
            "changed_artifact": "UPDATE model_versions SET size_bytes=size_bytes+1",
        }
        if condition == "new_decision":
            # The minimal synthetic fixture has the six authority columns.
            db.execute("""INSERT INTO model_admission_history
                SELECT 2,model_id,event,repo_id,revision,snapshot_json
                FROM model_admission_history WHERE id=1""")
        else:
            db.execute(statements[condition])
        before = db.execute("SELECT * FROM worker_inference_assignments").fetchall()
    restarted = WorkerInferenceDelivery(path, clock=delivery.clock)
    assert restarted.poll_assigned_job(worker) == {"state": "blocked"}
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM worker_inference_assignments").fetchall() == before
        assert db.execute("SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                          (worker,)).fetchone() == ("running", job["job_id"], 1060)
    # Admission refusal is not an ACK or a release. Independent STOP stays available.
    pause = WorkerUpdatePause(path, clock=delivery.clock)
    request = pause.request(worker, job["job_id"])
    assert pause.poll_stop_instruction(worker) == {
        "action": "stop_checkpoint", "job_id": job["job_id"], "request_id": request,
    }
    assert restarted.jobs.state(worker) == "running"
