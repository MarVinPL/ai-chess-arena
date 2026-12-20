"""#691 ROTATE: new token for an EXISTING worker id, Admin-only, step-up, own switch, one-time token."""
import json
import sqlite3

import pytest

import server
import worker_credential_admin as wca
from remote_worker_tokens import WorkerTokenStore
from tests.test_arena_auth_v2_http import (  # noqa: F401  (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)

PATH = wca.ROTATE_PATH
OP1 = "0123456789abcdef0123456789abcdef"
OP2 = "fedcba9876543210fedcba9876543210"
WORKER = "phone-worker-01"


def body(**over):
    data = {"operation_id": OP1, "worker_id": WORKER, "ttl_seconds": 3600,
            "confirm_worker_id": WORKER, "step_up_password": PASSWORD}
    data.update(over)
    return data


@pytest.fixture
def store_db(monkeypatch, tmp_path):
    db = tmp_path / "workers.sqlite3"
    old = WorkerTokenStore(db).issue(WORKER, ttl_seconds=3600)
    monkeypatch.setattr(server, "DB", db)
    monkeypatch.setenv(wca.ENV_SWITCH, "1")
    monkeypatch.setenv(wca.ROTATE_ENV_SWITCH, "1")
    return db, old


def post(http, cookie, csrf, payload, **kw):
    return call(http, PATH, "POST", payload, cookie=cookie, csrf=csrf, **kw)


def test_disabled_without_rotate_switch(http, store_db, monkeypatch):
    monkeypatch.delenv(wca.ROTATE_ENV_SWITCH, raising=False)
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, body())
    assert status == 503 and json.loads(raw)["reason_code"] == "disabled"


@pytest.mark.parametrize("user", ["op", "view"])
def test_non_admin_denied(http, store_db, user):
    cookie, csrf, _ = login(http, user)
    assert post(http, cookie, csrf, body())[0] == 403


def test_anonymous_denied(http, store_db):
    assert call(http, PATH, "POST", body())[0] == 401


def test_rotate_replaces_token_keeps_id_and_replays_without_token(http, store_db):
    db, old = store_db
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, body())
    first = json.loads(raw)
    assert status == 201 and first["worker_id"] == WORKER and len(first["token"]) >= 32
    store = WorkerTokenStore(db)
    assert not store.authenticate(WORKER, old)
    assert store.authenticate(WORKER, first["token"])
    status, raw, _ = post(http, cookie, csrf, body())
    again = json.loads(raw)
    assert status == 200 and again["replayed"] and "token" not in again
    assert store.authenticate(WORKER, first["token"])
    status, raw, _ = post(http, cookie, csrf, body(ttl_seconds=7200))
    assert status == 409 and json.loads(raw)["reason_code"] == "operation_conflict"


def test_second_operation_rotates_again(http, store_db):
    db, _ = store_db
    cookie, csrf, _ = login(http, "arena")
    one = json.loads(post(http, cookie, csrf, body())[1])
    two = json.loads(post(http, cookie, csrf, body(operation_id=OP2))[1])
    store = WorkerTokenStore(db)
    assert not store.authenticate(WORKER, one["token"]) and store.authenticate(WORKER, two["token"])


def test_unknown_worker_404_and_no_row_created(http, store_db):
    db, _ = store_db
    cookie, csrf, _ = login(http, "arena")
    other = "other-worker-9"
    status, raw, _ = post(http, cookie, csrf, body(worker_id=other, confirm_worker_id=other))
    assert status == 404 and json.loads(raw)["reason_code"] == "unknown_worker"
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM worker_tokens WHERE worker_id=?", (other,)).fetchone()[0] == 0


@pytest.mark.parametrize("over", [{"confirm_worker_id": "different-id-77"}, {"ttl_seconds": 5},
                                  {"operation_id": "x"}, {"worker_id": "short"}, {"extra": 1}])
def test_invalid_payload(http, store_db, over):
    cookie, csrf, _ = login(http, "arena")
    assert post(http, cookie, csrf, body(**over))[0] == 400


def test_wrong_password_is_401_and_token_untouched(http, store_db):
    db, old = store_db
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, body(step_up_password="wrong-password"))
    assert status == 401
    assert WorkerTokenStore(db).authenticate(WORKER, old)
