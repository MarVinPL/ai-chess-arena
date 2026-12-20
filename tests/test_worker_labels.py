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


def test_worker_can_rename_itself_with_its_own_token(tmp_path):
    import http.client, json, threading, sqlite3
    from remote_worker_http_ingest import create_loopback_server
    from remote_worker_tokens import WorkerTokenStore
    import worker_labels
    path = tmp_path / 'a.sqlite3'
    token = WorkerTokenStore(path).issue('worker_12345678', ttl_seconds=600)
    server = create_loopback_server(path)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    def send(body):
        c = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
        c.request('POST', '/internal/remote-worker/label', json.dumps(body), {'Content-Type': 'application/json'})
        r = c.getresponse(); r.read(); c.close()
        return r.status
    try:
        ok = {'worker_id': 'worker_12345678', 'token': token, 'label': 'Telefon Marcina'}
        assert send({**ok, 'token': 'wrong'}) == 401
        assert send({**ok, 'label': 'x' * 41}) == 400
        assert send({**ok, 'extra': 1}) == 401
        assert send(ok) == 202
        assert worker_labels.read_labels(path) == {'worker_id'.replace('worker_id', 'worker_12345678'): 'Telefon Marcina'}
    finally:
        server.shutdown(); server.server_close(); t.join(timeout=3)


HIDE = wla.HIDE_PATH


def hide(http, cookie, csrf, payload):
    return call(http, HIDE, "POST", payload, cookie=cookie, csrf=csrf)


def registry(db):
    """Run the real registry read route against ``db`` with a minimal handler."""
    import threading
    import web_panel_read_api

    class Handler:
        sent = None

        def send_json(self, data, status=200):
            self.sent = (status, data)

    handler = Handler()
    web_panel_read_api.dispatch_panel_read(
        handler, "/api/remote-workers/registry", "/api/remote-workers/registry", "arena",
        DB=db, lock=threading.Lock(), state={}, get_live=lambda: {}, search_hf_models=None,
        _read_tournament_events=None, _event_journal=None, tournament_preflight=None)
    assert handler.sent[0] == 200
    return handler.sent[1]


def test_admin_hides_and_shows_worker_in_registry(http, store_db):
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = hide(http, cookie, csrf, {"worker_id": "phone-worker-01", "hidden": True})
    assert status == 200 and json.loads(raw) == {"ok": True, "worker_id": "phone-worker-01", "hidden": True}
    assert worker_labels.read_hidden(store_db) == {"phone-worker-01"}
    data = registry(store_db)
    assert data["workers"] == [] and data["hidden_workers"] == ["phone-worker-01"]
    # The credential itself is untouched.
    with sqlite3.connect(store_db) as conn:
        assert conn.execute("SELECT revoked_at FROM worker_tokens").fetchone() == (None,)
    assert hide(http, cookie, csrf, {"worker_id": "phone-worker-01", "hidden": False})[0] == 200
    assert worker_labels.read_hidden(store_db) == set()
    data = registry(store_db)
    assert [w["worker_id"] for w in data["workers"]] == ["phone-worker-01"] and "hidden_workers" not in data


@pytest.mark.parametrize("user", ["op", "view"])
def test_hide_denied_for_non_admin(http, store_db, user):
    cookie, csrf, _ = login(http, user)
    assert hide(http, cookie, csrf, {"worker_id": "phone-worker-01", "hidden": True})[0] == 403
    assert worker_labels.read_hidden(store_db) == set()


def test_hide_anonymous_denied(http, store_db):
    assert call(http, HIDE, "POST", {"worker_id": "phone-worker-01", "hidden": True})[0] == 401


@pytest.mark.parametrize("payload,status", [
    ({"worker_id": "unknown-worker-99", "hidden": True}, 404),
    ({"worker_id": "phone-worker-01", "hidden": "yes"}, 400),
    ({"worker_id": "phone-worker-01"}, 400),
    ({"worker_id": "phone-worker-01", "hidden": True, "x": 1}, 400),
    ({"worker_id": "short", "hidden": True}, 400)])
def test_hide_validation(http, store_db, payload, status):
    cookie, csrf, _ = login(http, "arena")
    assert hide(http, cookie, csrf, payload)[0] == status
    assert worker_labels.read_hidden(store_db) == set()
