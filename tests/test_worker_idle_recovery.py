"""#899: clean-restart auto-recovery for idle workers + Admin confirm-idle endpoint."""
import json
import sqlite3
from contextlib import closing

import pytest

import league
import server
import worker_idle_recovery_admin as wira
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_job_registry import WorkerJobRegistry
from remote_worker_jobs import DurableWorkerJobs
from remote_worker_resource_reservations import WorkerPreparationRequests
from remote_worker_tokens import WorkerTokenStore
from tests.test_arena_auth_v2_http import (  # noqa: F401 (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)
from tests.test_worker_preparation_requests import seed_admitted

W_IDLE = "phone-idle-0001"
W_BUSY = "phone-busy-0002"
SHA = "a" * 64
PATH = wira.CONFIRM_IDLE_PATH


def test_clean_shutdown_auto_recovers_idle_worker_on_ready_but_not_busy(tmp_path):
    db = tmp_path / "arena.sqlite3"
    now = [1000.0]
    clock = lambda: now[0]
    tokens = WorkerTokenStore(db, clock=clock)
    t_idle = tokens.issue(W_IDLE)
    t_busy = tokens.issue(W_BUSY)
    delivery = WorkerInferenceDelivery(db, clock=clock)
    assert delivery.register_local_ready(W_IDLE, SHA, 4, machine_token=t_idle) == "ready"
    assert delivery.register_local_ready(W_BUSY, SHA, 4, machine_token=t_busy) == "ready"
    from remote_worker_heartbeat import WorkerHeartbeatStore
    WorkerHeartbeatStore(db, clock=clock).record(W_BUSY, t_busy)
    delivery.jobs.assign(W_BUSY, "job_12345678", timeout_seconds=120)

    # Graceful shutdown records ticket only for cleanly idle worker.
    assert WorkerJobRegistry(db, clock=clock).mark_clean_shutdown() == 1
    now[0] += 5
    # Boot always invalidates worker_job_safety to unknown.
    WorkerJobRegistry(db, clock=clock).recover_after_restart()
    assert DurableWorkerJobs(db, clock=clock).state(W_IDLE) == "unknown"
    assert DurableWorkerJobs(db, clock=clock).state(W_BUSY) == "unknown"

    # Cleanly idle worker auto-recovers on authenticated ready; ticket is one-time.
    now[0] += 5
    assert delivery.register_local_ready(W_IDLE, SHA, 4, machine_token=t_idle) == "ready"
    assert DurableWorkerJobs(db, clock=clock).state(W_IDLE) == "idle_confirmed"
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("SELECT count(*) FROM worker_clean_restart_recovery").fetchone()[0] == 0

    # Worker that was running before shutdown stays fail-closed blocked.
    assert delivery.register_local_ready(W_BUSY, SHA, 4, machine_token=t_busy) == "blocked"
    assert DurableWorkerJobs(db, clock=clock).state(W_BUSY) == "unknown"


def test_clean_shutdown_auto_recovers_idle_worker_on_prepare_gguf_request(tmp_path, monkeypatch):
    db = tmp_path / "arena.sqlite3"
    monkeypatch.setattr(league, "DB", db)
    league.init()
    now = [2000.0]
    clock = lambda: now[0]
    token = WorkerTokenStore(db, clock=clock).issue(W_IDLE)
    delivery = WorkerInferenceDelivery(db, clock=clock)
    seed_admitted(db)
    assert delivery.register_local_ready(W_IDLE, SHA, 4, machine_token=token) == "ready"

    assert WorkerJobRegistry(db, clock=clock).mark_clean_shutdown() == 1
    now[0] += 2
    WorkerJobRegistry(db, clock=clock).recover_after_restart()
    assert DurableWorkerJobs(db, clock=clock).state(W_IDLE) == "unknown"

    now[0] += 2
    snap = WorkerPreparationRequests(db, clock=clock).request(W_IDLE, 1, 2, machine_token=token)
    assert snap["state"] == "resource_reserved"
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("SELECT state FROM worker_job_safety WHERE worker_id=?", (W_IDLE,)).fetchone() == ("idle_confirmed",)
        assert c.execute("SELECT count(*) FROM worker_clean_restart_recovery").fetchone()[0] == 0


def test_crash_or_expired_ticket_or_invalidation_stays_fail_closed(tmp_path, monkeypatch):
    db = tmp_path / "arena.sqlite3"
    monkeypatch.setattr(league, "DB", db)
    league.init()
    now = [3000.0]
    clock = lambda: now[0]
    token = WorkerTokenStore(db, clock=clock).issue(W_IDLE)
    delivery = WorkerInferenceDelivery(db, clock=clock)
    seed_admitted(db)
    assert delivery.register_local_ready(W_IDLE, SHA, 4, machine_token=token) == "ready"

    # Crash (no mark_clean_shutdown): stays blocked.
    WorkerJobRegistry(db, clock=clock).recover_after_restart()
    assert delivery.register_local_ready(W_IDLE, SHA, 4, machine_token=token) == "blocked"
    with pytest.raises(ValueError, match="not confirmed idle"):
        WorkerPreparationRequests(db, clock=clock).request(W_IDLE, 1, 2, machine_token=token)

    # Expired clean-shutdown ticket (> 86400s): stays blocked.
    from remote_worker_job_binding import BoundWorkerResults
    BoundWorkerResults(db, clock=clock).confirm_idle_after_restart(
        W_IDLE, operator_confirmed=True, worker_reconnected=True)
    assert WorkerJobRegistry(db, clock=clock).mark_clean_shutdown() == 1
    WorkerJobRegistry(db, clock=clock).recover_after_restart()
    now[0] += 90000
    assert delivery.register_local_ready(W_IDLE, SHA, 4, machine_token=token) == "blocked"

    # Explicit invalidate clears any pending ticket.
    BoundWorkerResults(db, clock=clock).confirm_idle_after_restart(
        W_IDLE, operator_confirmed=True, worker_reconnected=True)
    assert WorkerJobRegistry(db, clock=clock).mark_clean_shutdown() == 1
    DurableWorkerJobs(db, clock=clock).invalidate(W_IDLE)
    assert delivery.register_local_ready(W_IDLE, SHA, 4, machine_token=token) == "blocked"


def test_admin_confirm_idle_endpoint_and_rbac(http, monkeypatch, tmp_path):
    db = tmp_path / "workers.sqlite3"
    monkeypatch.setattr(league, "DB", db)
    league.init()
    token = WorkerTokenStore(db).issue(W_IDLE)
    delivery = WorkerInferenceDelivery(db)
    assert delivery.register_local_ready(W_IDLE, SHA, 4, machine_token=token) == "ready"
    WorkerJobRegistry(db).recover_after_restart()
    monkeypatch.setattr(server, "DB", db)

    # Non-admin, anonymous, missing CSRF, mismatched confirm_worker_id all refused.
    body = {"worker_id": W_IDLE, "confirm_worker_id": W_IDLE}
    assert call(http, PATH, "POST", body)[0] == 401
    for user in ("op", "view"):
        c_u, csrf_u, _ = login(http, user)
        assert call(http, PATH, "POST", body, cookie=c_u, csrf=csrf_u)[0] == 403
    cookie, csrf, _ = login(http, "arena")
    assert call(http, PATH, "POST", body, cookie=cookie)[0] == 403
    assert call(http, PATH, "POST", {"worker_id": W_IDLE, "confirm_worker_id": W_BUSY},
                cookie=cookie, csrf=csrf)[0] == 400

    # Admin confirms eligible unknown worker.
    status, raw, _ = call(http, PATH, "POST", body, cookie=cookie, csrf=csrf)
    assert status == 200
    data = json.loads(raw)
    assert data == {"ok": True, "worker_id": W_IDLE, "state": "idle_confirmed"}
    assert DurableWorkerJobs(db).state(W_IDLE) == "idle_confirmed"

    # Repeating on already idle_confirmed returns 409 not_eligible.
    status, raw, _ = call(http, PATH, "POST", body, cookie=cookie, csrf=csrf)
    assert status == 409 and json.loads(raw)["reason_code"] == "not_eligible"
