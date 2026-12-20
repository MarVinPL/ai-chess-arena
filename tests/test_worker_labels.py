"""#691 worker display labels: Admin-only route, strict body, cosmetic only. Offline, V2 injected."""
import json
import sqlite3

import pytest

import server
import worker_label_admin as wla
import worker_labels
from remote_worker_tokens import WorkerTokenStore
from tests.test_arena_auth_v2_http import (  # noqa: F401  (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)

PATH = wla.SET_PATH


@pytest.fixture
def store_db(monkeypatch, tmp_path):
    db = tmp_path / "workers.sqlite3"
    db.touch()
    WorkerTokenStore(db).create_new("phone-worker-01", ttl_seconds=3600,
                                    operation_id="0123456789abcdef0123456789abcdef", actor="arena")
    monkeypatch.setattr(server, "DB", db)
    return db


def post(http, cookie, csrf, payload):
    return call(http, PATH, "POST", payload, cookie=cookie, csrf=csrf)


def test_admin_sets_and_clears_label(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, {"worker_id": "phone-worker-01", "label": "  Telefon Marcina "})
    assert status == 200 and json.loads(raw) == {"ok": True, "worker_id": "phone-worker-01", "label": "Telefon Marcina"}
    assert worker_labels.read_labels(store_db) == {"phone-worker-01": "Telefon Marcina"}
    assert post(http, cookie, csrf, {"worker_id": "phone-worker-01", "label": ""})[0] == 200
    assert worker_labels.read_labels(store_db) == {}


@pytest.mark.parametrize("user", ["op", "view"])
def test_non_admin_denied(http, store_db, user):
    cookie, csrf, _ = login(http, user)
    assert post(http, cookie, csrf, {"worker_id": "phone-worker-01", "label": "x" * 3})[0] == 403
    assert worker_labels.read_labels(store_db) == {}


def test_anonymous_denied_and_csrf_required(http, store_db):
    assert call(http, PATH, "POST", {"worker_id": "phone-worker-01", "label": "abc"})[0] == 401
    cookie, csrf, _ = login(http, "arena")
    assert call(http, PATH, "POST", {"worker_id": "phone-worker-01", "label": "abc"}, cookie=cookie)[0] == 403


@pytest.mark.parametrize("payload,code", [
    ({"worker_id": "phone-worker-01"}, 400),
    ({"worker_id": "phone-worker-01", "label": "ok", "extra": 1}, 400),
    ({"worker_id": "bad id!", "label": "ok"}, 400),
    ({"worker_id": "phone-worker-01", "label": "x" * 41}, 400),
    ({"worker_id": "phone-worker-01", "label": "line\nbreak"}, 400),
    ({"worker_id": "phone-worker-01", "label": 5}, 400),
    ({"worker_id": "unknown-worker-99", "label": "ok"}, 404),
])
def test_invalid_payloads(http, store_db, payload, code):
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = post(http, cookie, csrf, payload)
    assert status == code
    assert worker_labels.read_labels(store_db) == {}


def test_registry_includes_label(store_db):
    worker_labels.set_label(store_db, "phone-worker-01", "Telefon", "arena")
    assert worker_labels.read_labels(store_db) == {"phone-worker-01": "Telefon"}
    with sqlite3.connect(store_db) as db:
        assert db.execute("SELECT updated_by FROM worker_labels").fetchone() == ("arena",)
