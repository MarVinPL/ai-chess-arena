"""#830: Admin releases an EXPIRED, unreported phone preparation hold. Offline, V2 injected."""
import json
import sqlite3
from contextlib import closing

import pytest

import league
import server
import worker_preparation_admin as wpa
from remote_worker_jobs import DurableWorkerJobs
from remote_worker_tokens import WorkerTokenStore
from tests.test_arena_auth_v2_http import (  # noqa: F401  (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)
from tests.test_worker_preparation_requests import seed_admitted

W = "phone-worker-01"
PATH = wpa.RELEASE_PATH


@pytest.fixture
def held(monkeypatch, tmp_path):
    db = tmp_path / "workers.sqlite3"
    monkeypatch.setattr(league, "DB", db)
    league.init()
    token = WorkerTokenStore(db).issue(W)
    DurableWorkerJobs(db)
    seed_admitted(db)
    from remote_worker_resource_reservations import WorkerPreparationRequests
    import time
    rid = WorkerPreparationRequests(db, clock=time.time).request(W, 1, 2, machine_token=token)["reservation_id"]
    monkeypatch.setattr(server, "DB", db)
    return db, rid


def expire(db):
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("UPDATE worker_resource_reservations SET expires_at=1")


def count(db):
    with closing(sqlite3.connect(db)) as c:
        return c.execute("SELECT count(*) FROM worker_resource_reservations").fetchone()[0]


def test_admin_releases_only_expired_hold(http, held):
    db, rid = held
    cookie, csrf, _ = login(http, "arena")
    body = {"worker_id": W, "confirm_worker_id": W}
    status, raw, _ = call(http, PATH, "POST", body, cookie=cookie, csrf=csrf)
    assert status == 409 and json.loads(raw)["reason_code"] == "not_expired" and count(db) == 1
    expire(db)
    status, raw, _ = call(http, PATH, "POST", body, cookie=cookie, csrf=csrf)
    assert status == 200 and json.loads(raw)["reservation_id"] == rid and count(db) == 0
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("SELECT outcome,actor FROM worker_resource_worker_reports").fetchall() == [
            ("admin_released", "admin:arena")]
    status, raw, _ = call(http, PATH, "POST", body, cookie=cookie, csrf=csrf)
    assert status == 409 and json.loads(raw)["reason_code"] == "no_reservation"


@pytest.mark.parametrize("user", ["op", "view"])
def test_non_admin_and_bad_input_denied(http, held, user):
    db, _ = held
    expire(db)
    cookie, csrf, _ = login(http, user)
    assert call(http, PATH, "POST", {"worker_id": W, "confirm_worker_id": W}, cookie=cookie, csrf=csrf)[0] == 403
    assert call(http, PATH, "POST", {"worker_id": W, "confirm_worker_id": W})[0] == 401
    cookie, csrf, _ = login(http, "arena")
    assert call(http, PATH, "POST", {"worker_id": W, "confirm_worker_id": W}, cookie=cookie)[0] == 403
    assert call(http, PATH, "POST", {"worker_id": W, "confirm_worker_id": "other-worker-1"},
                cookie=cookie, csrf=csrf)[0] == 400
    assert count(db) == 1
