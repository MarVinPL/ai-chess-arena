"""Arena-owned inference assignment transport, no duplicate game state on phone."""
from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
from remote_worker_tokens import WorkerTokenStore
import json
import sqlite3

import chess
import pytest

from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_jobs import DurableWorkerJobs

JOB = {
    "version": 1,
    "job_id": "game_12345678",
    "fen": chess.STARTING_FEN,
    "model_sha256": "a" * 64,
    "max_tokens": 256,
    "timeout_seconds": 100,
}
WORKER = "android_1234567890abcdef"


def setup(tmp_path):
    path = tmp_path / "arena.sqlite"
    seed_assignment_admission(path, JOB["model_sha256"])
    delivery = WorkerInferenceDelivery(path, clock=lambda: 1000.0)
    token = WorkerTokenStore(path, clock=delivery.clock).issue(WORKER)
    assert delivery.register_local_ready(WORKER, JOB["model_sha256"], machine_token=token) == "ready"
    return path, delivery, token


def test_assigned_job_is_replayed_read_only_to_same_worker(tmp_path):
    path, delivery, _ = setup(tmp_path)
    assert delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR) == JOB["job_id"]
    status = delivery.poll_assigned_job(WORKER)
    assert status == {"state": "assigned", "job": JOB}
    assert delivery.poll_assigned_job("android_other_worker") == {"state": "none"}
    assert delivery.poll_assigned_job(WORKER) == status
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == ("running", JOB["job_id"], 1100.0)


def test_no_work_when_not_registered_or_idle(tmp_path):
    path, delivery, _ = setup(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE worker_job_safety SET state='unknown' WHERE worker_id=?",
            (WORKER,),
        )
    with pytest.raises(ValueError):
        delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    assert delivery.poll_assigned_job(WORKER) == {"state": "none"}


def test_update_hold_blocks_assignment_and_job_reads(tmp_path):
    path, delivery, _ = setup(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO worker_update_holds VALUES (?,?,?,?)",
            (WORKER, "b" * 64, 1000.0, 1300.0),
        )
    with pytest.raises(ValueError):
        delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    assert delivery.poll_assigned_job(WORKER) == {"state": "blocked"}


def test_pause_blocks_existing_inference_job(tmp_path):
    path, delivery, _ = setup(tmp_path)
    delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO worker_update_pause_requests (worker_id,job_id,request_id,phase,created_at,acknowledged_at) VALUES (?,?,?,?,?,?)",
            (WORKER, JOB["job_id"], "c" * 32, "requested", 1001.0, None),
        )
    assert delivery.poll_assigned_job(WORKER) == {"state": "blocked"}


def test_expired_lease_never_comes_back_to_life(tmp_path):
    path, delivery, _ = setup(tmp_path)
    delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    late = WorkerInferenceDelivery(path, clock=lambda: 1100.0)
    assert late.poll_assigned_job(WORKER) == {"state": "expired"}
    assert delivery.poll_assigned_job(WORKER)["state"] == "assigned"
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE worker_job_safety SET state='unknown' WHERE worker_id=?",
            (WORKER,),
        )
    assert delivery.poll_assigned_job(WORKER) == {"state": "blocked"}


def test_bad_job_does_not_create_lease(tmp_path):
    path, delivery, _ = setup(tmp_path)
    for invalid in (
        {**JOB, "fen": "not chess"},
        {**JOB, "model_sha256": "abc"},
        {**JOB, "max_tokens": 100000},
        {**JOB, "timeout_seconds": 601},
        {**JOB, "job_id": "../escape"},
    ):
        with pytest.raises(ValueError):
            delivery.assign_from_arena(WORKER, invalid, admission=FIXTURE_SELECTOR)
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT count(*) FROM worker_inference_assignments"
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT state FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone()[0] == "idle_confirmed"


def test_existing_assignment_cannot_be_overwritten(tmp_path):
    path, delivery, _ = setup(tmp_path)
    delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    with pytest.raises(ValueError):
        delivery.assign_from_arena(WORKER, {**JOB, "job_id": "game_99999999"}, admission=FIXTURE_SELECTOR)
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT count(*) FROM worker_inference_assignments"
        ).fetchone()[0] == 1


def test_transport_endpoint_has_no_worker_control_actions():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    server = (root / "worker_backend.py").read_text(encoding="utf-8")
    native = (root / "remote_worker_gui/src-tauri/src/lib.rs").read_text(encoding="utf-8")
    transport = (root / "remote_worker_gui/src-tauri/src/android_update_coordinator.rs").read_text(encoding="utf-8")
    gateway = (root / "remote_worker_phone_api.py").read_text(encoding="utf-8")
    assert 'if path in ROUTES:' in server
    assert 'WorkerTokenStore(db).authenticate(worker_id, token)' in gateway
    assert gateway.index('WorkerTokenStore(db).authenticate') < gateway.index('poll_authenticated_assignment(')
    assert 'WorkerInferenceDelivery(db).poll_assigned_job(' not in gateway
    assert 'worker_id, machine_token=token,' in gateway
    assert '"nonce": nonce' in gateway
    assert 'assign_from_arena(' not in gateway
    assert 'set_live(' not in gateway
    assert 'board.push' not in gateway
    assert 'finalize_arena_result(' not in gateway
    assert '"job-poll"' in transport
    assert "async fn poll_my_inference_job(" in native
    assert "fetch_my_inference_job(" in native


def test_legal_move_is_received_but_not_applied_to_arena(tmp_path):
    path, delivery, _ = setup(tmp_path)
    delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    result = {"version": 1, "job_id": JOB["job_id"], "uci": "e2e4"}
    assert delivery.submit_inference_result(WORKER, result) == {
        "state": "received_not_applied", "job_id": JOB["job_id"]
    }
    assert delivery.submit_inference_result(WORKER, result) == {
        "state": "already_received", "job_id": JOB["job_id"]
    }
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT result_json FROM worker_inference_results WHERE job_id=?",
            (JOB["job_id"],),
        ).fetchone()[0] == json.dumps(
            result, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        # Only Arena's tournament runner may apply UCI and close its lease.
        assert db.execute(
            "SELECT state FROM worker_job_safety WHERE worker_id=?", (WORKER,)
        ).fetchone()[0] == "running"


def test_illegal_wrong_or_changed_result_cannot_replace_first_move(tmp_path):
    path, delivery, _ = setup(tmp_path)
    delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    for invalid in (
        {"version": 1, "job_id": JOB["job_id"], "uci": "e2e5"},
        {"version": 1, "job_id": "game_othergame", "uci": "e2e4"},
        {"version": 1, "job_id": JOB["job_id"], "uci": "e9e4"},
        {"version": 1, "job_id": JOB["job_id"], "uci": "e2e4", "fen": JOB["fen"]},
    ):
        with pytest.raises(ValueError):
            delivery.submit_inference_result(WORKER, invalid)
    good = {"version": 1, "job_id": JOB["job_id"], "uci": "e2e4"}
    delivery.submit_inference_result(WORKER, good)
    with pytest.raises(ValueError):
        delivery.submit_inference_result(
            WORKER, {"version": 1, "job_id": JOB["job_id"], "uci": "d2d4"}
        )
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT count(*) FROM worker_inference_results"
        ).fetchone()[0] == 1


def test_expired_lease_and_update_barriers_reject_submissions(tmp_path):
    path, delivery, _ = setup(tmp_path)
    delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    late = WorkerInferenceDelivery(path, clock=lambda: 1100.0)
    good = {"version": 1, "job_id": JOB["job_id"], "uci": "e2e4"}
    with pytest.raises(ValueError):
        late.submit_inference_result(WORKER, good)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO worker_update_holds VALUES (?,?,?,?)",
            (WORKER, "b" * 64, 1000.0, 1300.0),
        )
    with pytest.raises(ValueError):
        delivery.submit_inference_result(WORKER, good)


def test_result_api_is_authenticated_and_never_applies_moves():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    server = (root / "worker_backend.py").read_text(encoding="utf-8")
    rust = (root / "remote_worker_gui/src-tauri/src/android_update_coordinator.rs").read_text(encoding="utf-8")
    gateway = (root / "remote_worker_phone_api.py").read_text(encoding="utf-8")
    assert 'if path in ROUTES:' in server
    assert 'WorkerTokenStore(db).authenticate(worker_id, token)' in gateway
    assert gateway.index('WorkerTokenStore(db).authenticate') < gateway.index('submit_authenticated_inference_result(')
    assert 'WorkerInferenceDelivery(db).submit_inference_result(' not in gateway
    assert 'worker_id, payload["result"], machine_token=token,' in gateway
    assert '"nonce": nonce' in gateway
    assert 'assign_from_arena(' not in gateway
    assert 'set_live(' not in gateway
    assert 'board.push' not in gateway
    assert 'finalize_arena_result(' not in gateway
    assert '"job-result"' in rust
    assert "submit_my_inference_move(" in rust


def test_android_ui_polls_only_its_assigned_job_and_does_not_claim_inference():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    ui = (root / "remote_worker_gui/public/index.html").read_text(encoding="utf-8")
    assert "invoke('poll_my_inference_job'" in ui
    assert 'id="myAssignedModel"' in ui
    assert 'id="myAssignedGame"' in ui
    assert 'id="myAssignedStatus"' in ui
    assert "Przydzielone — oczekiwanie na wykonawcę telefonu" in ui
    assert "document.hidden" in ui
    assert "setInterval(()=>{void refreshMyInferenceAssignment();},8000)" in ui


def test_requires_recent_matching_on_phone_model_before_assignment(tmp_path):
    path = tmp_path / "ready.sqlite"
    seed_assignment_admission(path, JOB["model_sha256"])
    delivery = WorkerInferenceDelivery(path, clock=lambda: 1000.0)
    token = WorkerTokenStore(path, clock=delivery.clock).issue(WORKER)
    with pytest.raises(ValueError):
        delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    with pytest.raises(ValueError):
        delivery.register_local_ready(WORKER, "x" * 64, machine_token=token)
    assert delivery.register_local_ready(WORKER, "b" * 64, machine_token=token) == "ready"
    with pytest.raises(ValueError):
        delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    assert delivery.register_local_ready(WORKER, JOB["model_sha256"], machine_token=token) == "ready"
    stale = WorkerInferenceDelivery(path, clock=lambda: 1031.0)
    with pytest.raises(ValueError):
        stale.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    # Registered model is now fresh again.
    assert stale.register_local_ready(WORKER, JOB["model_sha256"], machine_token=token) == "ready"
    assert stale.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR) == JOB["job_id"]
    assert stale.register_local_ready(WORKER, JOB["model_sha256"], machine_token=token) == "blocked"


def test_ready_endpoint_is_machine_authenticated_not_an_assignment():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    server = (root / "worker_backend.py").read_text(encoding="utf-8")
    coordinator = (
        root / "remote_worker_gui/src-tauri/src/android_update_coordinator.rs"
    ).read_text(encoding="utf-8")
    gateway = (root / "remote_worker_phone_api.py").read_text(encoding="utf-8")
    assert 'if path in ROUTES:' in server
    assert 'WorkerTokenStore(db).authenticate(worker_id, token)' in gateway
    assert gateway.index('WorkerTokenStore(db).authenticate') < gateway.index('register_local_ready(')
    assert '"nonce": nonce' in gateway
    assert 'assign_from_arena(' not in gateway
    assert 'set_live(' not in gateway
    assert 'board.push' not in gateway
    assert 'finalize_arena_result(' not in gateway
    assert "async fn announce_phone_ready(" in coordinator
    assert 'model_sha256.len() != 64' in coordinator


def test_unknown_or_failed_worker_lease_cannot_be_rearmed_by_phone_ready(tmp_path):
    path, delivery, token = setup(tmp_path)
    for state in ("unknown",):
        with sqlite3.connect(path) as db:
            db.execute(
                "UPDATE worker_job_safety SET state=?,job_id=NULL WHERE worker_id=?",
                (state, WORKER),
            )
        assert delivery.register_local_ready(WORKER, JOB["model_sha256"], machine_token=token) == "blocked"
        with sqlite3.connect(path) as db:
            assert db.execute(
                "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
                (WORKER,),
            ).fetchone() == (state, None)
        with pytest.raises(ValueError):
            delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)


def test_first_authenticated_ready_registration_is_idle_not_running(tmp_path):
    path = tmp_path / "empty.sqlite"
    delivery = WorkerInferenceDelivery(path, clock=lambda: 1000.0)
    token = WorkerTokenStore(path, clock=delivery.clock).issue(WORKER)
    assert delivery.register_local_ready(WORKER, JOB["model_sha256"], machine_token=token) == "ready"
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == ("idle_confirmed", None)

@pytest.mark.parametrize("expires", ["credential", "lease"])
def test_authenticated_result_samples_time_after_writer_lock(tmp_path, monkeypatch, expires):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Event

    path, delivery, token = setup(tmp_path)
    delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    now = [1000.0]
    delivery.clock = lambda: now[0]
    if expires == "credential":
        with sqlite3.connect(path) as db:
            db.execute("UPDATE worker_tokens SET expires_at=? WHERE worker_id=?",
                       (1050, WORKER))
    reached_begin = Event()
    connect = delivery.jobs._db

    def traced_connection():
        db = connect()
        db.set_trace_callback(lambda sql: reached_begin.set()
                              if sql == "BEGIN IMMEDIATE" else None)
        return db

    monkeypatch.setattr(delivery.jobs, "_db", traced_connection)
    result = {"version": 1, "job_id": JOB["job_id"], "uci": "e2e4"}
    with ThreadPoolExecutor(max_workers=1) as pool, closing(sqlite3.connect(path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        future = pool.submit(delivery.submit_authenticated_inference_result,
                             WORKER, result, machine_token=token)
        try:
            assert reached_begin.wait(3)
            now[0] = 1050.0 if expires == "credential" else 1100.0
        finally:
            writer.rollback()
        with pytest.raises(PermissionError if expires == "credential" else ValueError):
            future.result(timeout=5)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM worker_inference_results").fetchone() == (0,)
        assert db.execute("SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                          (WORKER,)).fetchone() == ("running", JOB["job_id"], 1100.0)


@pytest.mark.parametrize("token_kind", ["missing", "invalid"])
def test_authenticated_entrypoints_never_use_trusted_fallback(tmp_path, token_kind):
    path, delivery, _ = setup(tmp_path)
    delivery.assign_from_arena(WORKER, JOB, admission=FIXTURE_SELECTOR)
    supplied = None if token_kind == "missing" else "x" * 40
    with pytest.raises(PermissionError):
        delivery.poll_authenticated_assignment(WORKER, machine_token=supplied)
    with pytest.raises(PermissionError):
        delivery.submit_authenticated_inference_result(
            WORKER, {"version": 1, "job_id": JOB["job_id"], "uci": "e2e4"},
            machine_token=supplied,
        )
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM worker_inference_results").fetchone() == (0,)
