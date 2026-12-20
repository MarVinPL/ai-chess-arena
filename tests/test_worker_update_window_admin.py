"""Admin "allow update now" (#473 physical test): fresh idle attestation only.

The attestation writes the same 30-second ``idle_confirmed`` evidence a
committed terminal result writes. It never creates a hold, never permits
installation by itself and refuses whenever any job or outstanding state
exists. HTTP route: ADMIN + step-up via the RBAC V2 gate, default OFF.
"""
import json
import sqlite3

import pytest

import server
import worker_update_window_admin as wuw
from remote_worker_job_registry import WorkerJobRegistry
from remote_worker_tokens import WorkerTokenStore
from tests.test_arena_auth_v2_http import (  # noqa: F401  (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)

WORKER = "phone-worker-01"
PATH = wuw.OPEN_PATH


def registry(db, now):
    return WorkerJobRegistry(db, clock=lambda: now[0])


def with_token(db, now, worker=WORKER):
    store = WorkerTokenStore(db, clock=lambda: now[0])
    receipt = store.create_new(worker, ttl_seconds=3600, operation_id="0" * 31 + "1", actor="arena")
    return receipt.token


def test_attestation_is_fresh_idle_for_thirty_seconds_then_reserve_works(tmp_path):
    db = tmp_path / "w.db"
    now = [1000.0]
    jobs = registry(db, now)
    token = with_token(db, now)
    assert jobs.update_safety_snapshot(WORKER) == ("unknown", None)
    assert jobs.attest_idle_for_update(WORKER, operator_confirmed=True) == 1000.0
    assert jobs.update_safety_snapshot(WORKER) == ("idle_confirmed", 0)
    now[0] += 31
    assert jobs.update_safety_snapshot(WORKER) == ("unknown", None)
    with pytest.raises(ValueError, match="freshly"):
        jobs.reserve_update(WORKER, hold_token="a" * 64, machine_token=token)
    jobs.attest_idle_for_update(WORKER, operator_confirmed=True)
    assert jobs.reserve_update(WORKER, hold_token="a" * 64, machine_token=token) == "a" * 64
    # An update hold is outstanding state: no second window on top of it.
    with pytest.raises(ValueError, match="outstanding"):
        jobs.attest_idle_for_update(WORKER, operator_confirmed=True)


def test_requires_explicit_confirmation_and_active_credential(tmp_path):
    db = tmp_path / "w.db"
    now = [1000.0]
    jobs = registry(db, now)
    with pytest.raises(ValueError, match="credential"):
        jobs.attest_idle_for_update(WORKER, operator_confirmed=True)
    with_token(db, now)
    with pytest.raises(ValueError, match="confirmation"):
        jobs.attest_idle_for_update(WORKER, operator_confirmed=1)
    now[0] += 3601
    with pytest.raises(ValueError, match="credential"):
        jobs.attest_idle_for_update(WORKER, operator_confirmed=True)


def test_running_job_is_never_overwritten(tmp_path):
    db = tmp_path / "w.db"
    now = [1000.0]
    jobs = registry(db, now)
    with_token(db, now)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO worker_job_safety VALUES (?,?,'running',?,?)",
                     (WORKER, "job_12345678", now[0] + 60, now[0]))
    with pytest.raises(ValueError, match="job"):
        jobs.attest_idle_for_update(WORKER, operator_confirmed=True)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT state,job_id FROM worker_job_safety").fetchone() == ("running", "job_12345678")
    # Even an expired running lease needs real reconciliation, not an attestation.
    now[0] += 120
    with pytest.raises(ValueError, match="job"):
        jobs.attest_idle_for_update(WORKER, operator_confirmed=True)


def _insert_minimal(conn, table, **values):
    """Insert one row filling every NOT NULL column, so only presence matters."""
    cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
    names, params = [], []
    for _, name, ctype, notnull, _, _ in cols:
        if name in values:
            names.append(name); params.append(values[name])
        elif notnull:
            names.append(name); params.append(0 if "INT" in ctype.upper() or "REAL" in ctype.upper() else "x")
    conn.execute(f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join('?' * len(names))})", params)


@pytest.mark.parametrize("table, extra", [
    ("worker_update_pause_requests", {"phase": "requested"}),
    ("worker_update_resume", {}),
    ("worker_model_maintenance_holds", {}),
    ("worker_journal_init_fences", {}),
    ("worker_result_journal", {"state": "pending_application", "job_id": "job_12345678"}),
])
def test_outstanding_state_refuses(tmp_path, table, extra):
    db = tmp_path / "w.db"
    now = [1000.0]
    jobs = registry(db, now)
    with_token(db, now)
    import remote_worker_result_journal, remote_worker_update_pause  # noqa: F401  (create tables)
    remote_worker_update_pause.WorkerUpdatePause(db, clock=lambda: now[0])
    remote_worker_result_journal.WorkerResultJournal(db, clock=lambda: now[0])
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (table,)).fetchone(), table
        conn.execute("PRAGMA foreign_keys=OFF")
        for trigger, in conn.execute("SELECT name FROM sqlite_schema WHERE type='trigger'").fetchall():
            conn.execute(f"DROP TRIGGER {trigger}")
        _insert_minimal(conn, table, worker_id=WORKER, **extra)
    with pytest.raises(ValueError, match="outstanding|unapplied"):
        jobs.attest_idle_for_update(WORKER, operator_confirmed=True)


# --- HTTP ---------------------------------------------------------------

def body(**over):
    data = {"worker_id": WORKER, "confirm_worker_id": WORKER, "step_up_password": PASSWORD}
    data.update(over)
    return data


@pytest.fixture
def store_db(monkeypatch, tmp_path):
    db = tmp_path / "workers.sqlite3"
    db.touch()
    monkeypatch.setattr(server, "DB", db)
    monkeypatch.setenv(wuw.ENV_SWITCH, "1")
    return db


def post(http, cookie, csrf, payload):
    return call(http, PATH, "POST", payload, cookie=cookie, csrf=csrf)


def test_disabled_by_default(http, monkeypatch):
    monkeypatch.delenv(wuw.ENV_SWITCH, raising=False)
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, body())
    assert status == 503 and json.loads(raw)["reason_code"] == "disabled"


@pytest.mark.parametrize("user", ["op", "view"])
def test_non_admin_denied_before_handler(http, store_db, user):
    cookie, csrf, _ = login(http, user)
    assert post(http, cookie, csrf, body())[0] == 403


def test_anonymous_denied(http, store_db):
    assert call(http, PATH, "POST", body())[0] == 401


def test_admin_opens_window_with_step_up(http, store_db):
    now = [__import__("time").time()]
    with_token(store_db, now)
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, body(step_up_password="wrong-password"))
    assert status == 401 and json.loads(raw)["reason_code"] == "unauthorized"
    status, raw, _ = post(http, cookie, csrf, body(confirm_worker_id="phone-worker-02"))
    assert status == 400
    status, raw, _ = post(http, cookie, csrf, body())
    data = json.loads(raw)
    assert status == 200 and data["opened"] is True and data["install_allowed"] is False
    assert data["window_seconds"] == 30 and PASSWORD.encode() not in raw
    assert WorkerJobRegistry(store_db).update_safety_snapshot(WORKER) == ("idle_confirmed", 0)


def test_unknown_worker_is_not_idle(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, body())
    assert status == 409 and json.loads(raw)["reason_code"] == "not_idle"
