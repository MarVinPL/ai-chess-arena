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
