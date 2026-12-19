"""#691 create route: Admin-only, step-up, strict framing, one-time token. Offline, V2 injected."""
import json
import sqlite3

import pytest

import arena_auth as auth
import server
import worker_credential_admin as wca
from tests.test_arena_auth_v2_http import (  # noqa: F401  (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)

PATH = wca.CREATE_PATH
GOOD = "0123456789abcdef0123456789abcdef"


def body(**over):
    data = {"operation_id": GOOD, "worker_id": "phone-worker-01", "ttl_seconds": 3600,
            "confirm_worker_id": "phone-worker-01", "step_up_password": PASSWORD}
    data.update(over)
    return data


@pytest.fixture
def store_db(monkeypatch, tmp_path):
    db = tmp_path / "workers.sqlite3"
    db.touch()
    monkeypatch.setattr(server, "DB", db)
    monkeypatch.setenv(wca.ENV_SWITCH, "1")
    return db


def post(http, cookie, csrf, payload, **kw):
    return call(http, PATH, "POST", payload, cookie=cookie, csrf=csrf, **kw)


def test_disabled_by_default(http, monkeypatch):
    monkeypatch.delenv(wca.ENV_SWITCH, raising=False)
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, body())
    assert status == 503 and json.loads(raw)["reason_code"] == "disabled"


@pytest.mark.parametrize("user", ["op", "view"])
def test_non_admin_denied_before_handler(http, store_db, user):
    cookie, csrf, _ = login(http, user)
    assert post(http, cookie, csrf, body())[0] == 403
    assert call(http, wca.OPERATION_PATH + "?operation_id=" + GOOD, cookie=cookie)[0] == 403


def test_anonymous_denied(http, store_db):
    assert call(http, PATH, "POST", body())[0] == 401


def test_create_once_token_and_replay(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    status, raw, headers = post(http, cookie, csrf, body())
    assert status == 201
    first = json.loads(raw)
    assert first["committed"] and first["worker_id"] == "phone-worker-01" and len(first["token"]) >= 32
    assert headers["Cache-Control"] == "no-store"
    assert PASSWORD.encode() not in raw
    # Same operation again: historical receipt, no second secret.
    status, raw, _ = post(http, cookie, csrf, body())
    again = json.loads(raw)
    assert status == 200 and again["replayed"] is True and "token" not in again
    assert again["credential_revision"] == first["credential_revision"]
    # Only a digest is stored, never the token.
    with sqlite3.connect(store_db) as db:
        dump = "\n".join(str(r) for t in ("worker_tokens", "worker_credential_operations")
                         for r in db.execute(f"SELECT * FROM {t}"))
    assert first["token"] not in dump and PASSWORD not in dump


def test_operation_status_is_historical_only(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    post(http, cookie, csrf, body())
    status, raw, _ = call(http, wca.OPERATION_PATH + "?operation_id=" + GOOD, cookie=cookie)
    data = json.loads(raw)
    assert status == 200 and data["action"] == "create" and "token" not in data and "actor" not in data
    assert call(http, wca.OPERATION_PATH + "?operation_id=" + "f" * 32, cookie=cookie)[0] == 404
    assert call(http, wca.OPERATION_PATH + "?operation_id=bad", cookie=cookie)[0] == 400
    assert call(http, wca.OPERATION_PATH, cookie=cookie)[0] == 400


def test_wrong_step_up_password_denied_without_mutation(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, body(step_up_password="wrong-password-xx"))
    assert status == 401 and b"phone-worker" not in raw
    assert call(http, wca.OPERATION_PATH + "?operation_id=" + GOOD, cookie=cookie)[0] == 404


def test_step_up_rate_limited(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    for _ in range(auth.LOGIN_MAX_FAILURES):
        assert post(http, cookie, csrf, body(step_up_password="wrong-password-xx"))[0] == 401
    # Even the right password is refused while the bucket is exhausted.
    assert post(http, cookie, csrf, body())[0] == 401
    assert call(http, wca.OPERATION_PATH + "?operation_id=" + GOOD, cookie=cookie)[0] == 404


@pytest.mark.parametrize("override", [
    {"worker_id": "short", "confirm_worker_id": "short"},
    {"confirm_worker_id": "other-worker-01"},
    {"ttl_seconds": True}, {"ttl_seconds": "3600"}, {"ttl_seconds": 59}, {"ttl_seconds": 90 * 86400 + 1},
    {"operation_id": "ABC"}, {"worker_id": "bad id!!!!!"}, {"step_up_password": 1},
])
def test_invalid_fields(http, store_db, override):
    cookie, csrf, _ = login(http, "arena")
    payload = body(**override)
    if "worker_id" in override and "confirm_worker_id" not in override:
        payload["confirm_worker_id"] = payload["worker_id"]
    status, raw, _ = post(http, cookie, csrf, payload)
    assert status == 400, (override, status)
    assert call(http, wca.OPERATION_PATH + "?operation_id=" + GOOD, cookie=cookie)[0] == 404


def test_extra_or_missing_fields_and_framing(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    extra = body(); extra["x"] = 1
    missing = body(); del missing["ttl_seconds"]
    assert post(http, cookie, csrf, extra)[0] == 400
    assert post(http, cookie, csrf, missing)[0] == 400
    assert call(http, PATH, "POST", cookie=cookie, csrf=csrf, raw=b"{}", ctype="text/plain")[0] == 415
    assert call(http, PATH, "POST", cookie=cookie, csrf=csrf, raw=b"x" * 3000)[0] == 413
    dup = b'{"operation_id":"%s","operation_id":"%s"}' % (GOOD.encode(), GOOD.encode())
    assert call(http, PATH, "POST", cookie=cookie, csrf=csrf, raw=dup)[0] == 400


def test_existing_identity_conflict_and_operation_conflict(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    assert post(http, cookie, csrf, body())[0] == 201
    status, raw, _ = post(http, cookie, csrf, body(operation_id="1" * 32))
    assert status == 409 and json.loads(raw)["reason_code"] == "identity_exists"
    status, raw, _ = post(http, cookie, csrf, body(ttl_seconds=7200))
    assert status == 409 and json.loads(raw)["reason_code"] == "operation_conflict"


def test_csrf_and_origin_still_required(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    assert post(http, cookie, None, body())[0] == 403
    assert post(http, cookie, csrf, body(), origin="https://evil.example")[0] == 403
    assert call(http, wca.OPERATION_PATH + "?operation_id=" + GOOD, cookie=cookie)[0] == 404


def test_v1_server_has_no_such_route(monkeypatch):
    # Without an injected authority the V1 path does not know this route at all.
    assert server.ARENA_AUTH_V2 is None
    import web_panel_write_api, web_panel_read_api
    for module in (web_panel_write_api, web_panel_read_api):
        assert "worker-credentials" not in open(module.__file__, encoding="utf-8").read()
