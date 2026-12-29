"""Accounts and roles of the panel (#692): changes, audit, owner limits and what each role reads."""
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

import arena_auth as auth
import arena_route_policy as policy
import league
import model_permissions
import model_review_submissions
import server
import web_account_admin
import web_role_projection as projection
from tests.test_arena_auth_v2_http import DISPATCHED, ORIGIN, PASSWORD, call, http, login, v2  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
NEW = "another-test-only-password"
OP, VIEW = f"{1:032x}", f"{2:032x}"


def admin(v2):
    session = v2.login("arena", PASSWORD, "peer", ORIGIN)
    cookie = f"{auth.V2_COOKIE_NAME}={session.token}"
    return v2.principal(cookie), cookie


def rows(v2, sql, *args):
    with sqlite3.connect(v2._path) as db:
        return db.execute(sql, args).fetchall()


def refused(reason, v2, *args, **kwargs):
    with pytest.raises(auth.AccountRefused) as error:
        v2.change_account(*args, **kwargs)
    assert error.value.reason == reason


# ---------------- account changes ----------------

def test_create_role_password_status_and_audit(v2):
    who, cookie = admin(v2)
    made = v2.change_account(who, cookie, "create", username="nowy", role=auth.WebRole.VIEWER, password=NEW)
    assert v2.login("nowy", NEW, "p", ORIGIN)
    target = made["account_id"]
    made = v2.change_account(who, cookie, "role", account_id=target, generation=0, role=auth.WebRole.OPERATOR)
    assert made["generation"] == 1
    v2.change_account(who, cookie, "password", account_id=target, generation=1, password=PASSWORD + "2")
    assert v2.login("nowy", NEW, "p", ORIGIN) is None
    assert v2.login("nowy", PASSWORD + "2", "p", ORIGIN)
    v2.change_account(who, cookie, "status", account_id=target, generation=2, active=False)
    assert v2.login("nowy", PASSWORD + "2", "p", ORIGIN) is None
    listed = v2.list_accounts()
    assert [e["action"] for e in listed["events"]] == ["status", "password", "role", "create"]
    assert (listed["events"][2]["previous"], listed["events"][2]["new"]) == ("VIEWER", "OPERATOR")
    text = json.dumps(listed)
    assert NEW not in text and "pbkdf2" not in text.lower() and "hash" not in text


def test_every_change_ends_the_sessions_of_that_account_only(v2):
    who, cookie = admin(v2)
    other = v2.login("op", PASSWORD, "p", ORIGIN)
    header = f"{auth.V2_COOKIE_NAME}={other.token}"
    assert v2.principal(header)
    v2.change_account(who, cookie, "revoke", account_id=OP, generation=0)
    assert v2.principal(header) is None
    assert v2.principal(cookie) == who


def test_refusals_change_nothing(v2):
    who, cookie = admin(v2)
    before = rows(v2, "SELECT * FROM web_accounts_v2 ORDER BY account_id")
    owner = who.account_id
    for reason, args in {
        "protected": dict(action="status", account_id=owner, generation=0, active=False),
        "conflict": dict(action="role", account_id=OP, generation=5, role=auth.WebRole.VIEWER),
        "unchanged": dict(action="role", account_id=OP, generation=0, role=auth.WebRole.OPERATOR),
        "not_found": dict(action="revoke", account_id="f" * 32, generation=0),
        "exists": dict(action="create", username="op", role=auth.WebRole.VIEWER, password=NEW),
        "weak_password": dict(action="create", username="x", role=auth.WebRole.VIEWER, password="short"),
        "invalid": dict(action="create", username="Zła nazwa", role=auth.WebRole.VIEWER, password=NEW),
    }.items():
        refused(reason, v2, who, cookie, args.pop("action"), **args)
    assert rows(v2, "SELECT * FROM web_accounts_v2 ORDER BY account_id") == before
    assert v2.list_accounts()["events"] == []


def test_an_admin_demoted_in_the_meantime_cannot_finish(v2):
    who, cookie = admin(v2)
    v2.change_account(who, cookie, "create", username="drugi", role=auth.WebRole.ADMIN, password=NEW)
    session = v2.login("drugi", NEW, "p", ORIGIN)
    second = f"{auth.V2_COOKIE_NAME}={session.token}"
    principal = v2.principal(second)
    v2.change_account(who, cookie, "role", account_id=principal.account_id, generation=0, role=auth.WebRole.VIEWER)
    refused("unauthorized", v2, principal, second, "revoke", account_id=OP, generation=0)


def test_audit_is_append_only_and_dead_sessions_are_removed(v2):
    who, cookie = admin(v2)
    v2.change_account(who, cookie, "revoke", account_id=OP, generation=0)
    for sql in ("UPDATE web_account_audit_v2 SET action='x'", "DELETE FROM web_account_audit_v2"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            rows(v2, sql)
    assert rows(v2, "SELECT count(*) FROM web_sessions_v2")[0][0] > 0
    v2._epoch = None  # a new process
    v2.start_epoch()
    assert rows(v2, "SELECT count(*) FROM web_sessions_v2") == [(0,)]


# ---------------- HTTP ----------------

def body(**changes):
    return {"account_id": OP, "generation": 0, "step_up_password": PASSWORD, **changes}


def test_http_changes(http, monkeypatch):  # noqa: F811
    cookie, csrf, _ = login(http, "arena")
    revoke = "/api/admin/users/revoke"
    assert call(http, "/api/admin/users", cookie=cookie)[0] == 503
    assert call(http, revoke, "POST", body(), cookie, csrf)[0] == 503
    monkeypatch.setenv("ARENA_WEB_ACCOUNT_ADMIN", "1")
    assert {a["username"] for a in json.loads(call(http, "/api/admin/users", cookie=cookie)[1])["accounts"]} == {
        "arena", "op", "view"}
    status, answer, _ = call(http, revoke, "POST", body(step_up_password="wrong"), cookie, csrf)
    # Not 401: the panel reads a 401 as an expired session.
    assert (status, json.loads(answer)["reason_code"]) == (403, "unauthorized")
    assert call(http, revoke, "POST", body(extra=1), cookie, csrf)[0] == 400
    assert call(http, revoke, "POST", body(), cookie, None)[0] == 403
    assert call(http, revoke, "POST", body(), cookie, csrf)[0] == 200
    assert call(http, revoke, "POST", body(), cookie, csrf)[0] == 409
    created = {"username": "nowy", "role": "VIEWER", "password": NEW, "step_up_password": PASSWORD}
    assert call(http, "/api/admin/users/create", "POST", {**created, "role": "ROOT"}, cookie, csrf)[0] == 400
    assert call(http, "/api/admin/users/create", "POST", created, cookie, csrf)[0] == 201


def test_accounts_are_admin_only_and_pages_name_the_role(http, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ARENA_WEB_ACCOUNT_ADMIN", "1")
    for user, role in (("op", "OPERATOR"), ("view", "VIEWER")):
        cookie, csrf, _ = login(http, user)
        for path in ("/users", "/api/admin/users"):
            assert call(http, path, cookie=cookie)[0] == 403
        for path in web_account_admin.CHANGES:
            assert call(http, path, "POST", body(), cookie, csrf)[0] == 403
    cookie, _, _ = login(http, "arena")
    status, page, _ = call(http, "/users", cookie=cookie)
    assert status == 200
    assert b'<html lang="pl" data-arena-role="ADMIN" data-arena-user="arena"' in page
    assert b"data-arena-role" not in (ROOT / "users.html").read_bytes()


def test_second_admin_cannot_sign_owner_decisions(http, v2):  # noqa: F811
    who, own = admin(v2)
    v2.change_account(who, own, "create", username="drugi", role=auth.WebRole.ADMIN, password=PASSWORD)
    second, second_csrf, _ = login(http, "drugi")
    first, first_csrf, _ = login(http, "arena")
    for _, path in policy.OWNER_ONLY:
        assert call(http, path, "POST", {}, second, second_csrf)[0] == 403
        assert call(http, path, "POST", {}, first, first_csrf)[0] == 200
    assert call(http, "/api/models/register", "POST", {}, second, second_csrf)[0] == 200


# ---------------- what each role reads ----------------

SECRET = "SECRET-worker-/srv/models/x.gguf"


def sample(path):
    return re.sub(r"\[A-Za-z0-9\._-\]\{1,128\}", "7", path.replace("[1-9][0-9]{0,17}", "7"))


def test_every_viewer_json_route_has_a_projection():
    paths = [path for (method, path), role in policy._EXACT.items()
             if method == "GET" and role is auth.WebRole.VIEWER and path != "/"]
    paths += [sample(regex.pattern) for method, regex, role in policy._PATTERNS
              if method == "GET" and role is auth.WebRole.VIEWER
              and "assets" not in regex.pattern and not regex.pattern.endswith("/pgn")]
    assert len(paths) > 9
    for path in paths:
        hostile = {"worker_id": SECRET, "path": SECRET, "live": {"stage": "x", "message": SECRET, "worker_id": SECRET},
                   "moves": [{"san": "e4", "worker_id": SECRET, "raw": SECRET}], "error": SECRET}
        for payload in (hostile, [hostile]):
            assert SECRET not in json.dumps(projection.project(auth.WebRole.VIEWER, path, payload)), path
    with pytest.raises(projection.ProjectionRefused):
        projection.project(auth.WebRole.VIEWER, "/api/storage", {})


def test_viewer_keeps_useful_fields_and_admin_gets_everything():
    state = {"fen": "x", "running": True, "memory_mb": {"MemAvailable": 1}, "error": "boom",
             "live": {"stage": "game_running", "message": "Partia trwa", "worker_id": "w"}}
    seen = projection.project(auth.WebRole.VIEWER, "/api/state", state)
    assert seen["live"] == {"stage": "game_running", "message": "Partia trwa"}
    assert (seen["fen"], seen["memory_mb"], seen["error"]) == ("x", {}, projection.HIDDEN_MESSAGE)
    assert projection.project(auth.WebRole.ADMIN, "/api/state", state) is state
    entry = {"model_id": 1, "can_admit": True, "can_revoke": True, "history": [1], "evidence": SECRET}
    operator = projection.project(auth.WebRole.OPERATOR, "/api/model-admission", [entry])[0]
    assert operator == {"model_id": 1, "can_admit": False, "can_revoke": False, "history": []}


def test_real_viewer_and_operator_reads(v2, monkeypatch, tmp_path):  # noqa: F811
    """The real read dispatcher on a real schema: 200 with the keys the panel uses."""
    import threading
    from http.server import ThreadingHTTPServer
    path = tmp_path / "panel.sqlite3"
    monkeypatch.setattr(server, "DB", path)
    monkeypatch.setattr(league, "DB", path)
    monkeypatch.setattr(server, "ARENA_AUTH_V2", v2)
    server.db_init()
    league.register_model("Model A", source="https://example.org/a")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        viewer, _, _ = login(base, "view")
        owner, _, _ = login(base, "arena")
        model = json.loads(call(base, "/api/models", cookie=viewer)[1])[0]
        assert model["name"] == "Model A" and "source" not in model
        assert "source" in json.loads(call(base, "/api/models", cookie=owner)[1])[0]
        for path in ("/api/state", "/api/live", "/api/games", "/api/league", "/api/tournaments",
                     "/api/tournament-notifications"):
            assert call(base, path, cookie=viewer)[0] == 200, path
        # The error text of a failed read stays on the server.
        status, answer, _ = call(base, "/api/tournaments/999/view", cookie=viewer)
        assert status >= 400 and json.loads(answer) == {"error": "Nie udało się odczytać danych."}
    finally:
        srv.shutdown(); srv.server_close(); thread.join(timeout=2)


def test_client_read_lists_match_the_route_policy():
    if not shutil.which("node"):
        pytest.skip("node required")
    cases = [path for (method, path) in policy._EXACT if method == "GET"]
    cases += ["/api/games/7", "/api/games/7/pgn", "/api/tournaments/7/view", "/api/tournaments/7/statistics",
              "/api/tournaments/7/preflight", "/api/tournaments/7/bundle", "/api/passkey-tests/7"]
    script = """const fs=require('fs'),vm=require('vm');const out={};
for(const role of ['VIEWER','OPERATOR','ADMIN',undefined]){
 const window={location:{href:'https://a.test/',origin:'https://a.test'},fetch:()=>Promise.resolve({}),
  document:{readyState:'complete',getElementById:()=>null,documentElement:{dataset:role?{arenaRole:role}:{}}}};
 vm.runInNewContext(fs.readFileSync('web/js/csrf-client.js','utf8'),{window,URL,Headers,Object,String});
 out[role||'V1']=JSON.parse(process.argv[1]).map(p=>window.arenaMayRead(p));}
console.log(JSON.stringify(out));"""
    out = json.loads(subprocess.run(["node", "-e", script, json.dumps(cases)], cwd=ROOT, capture_output=True,
                                    text=True, check=True, timeout=30).stdout)
    assert all(out["V1"]) and all(out["ADMIN"])
    for role in (auth.WebRole.VIEWER, auth.WebRole.OPERATOR):
        for path, allowed in zip(cases, out[role.value]):
            if path.startswith("/api/"):
                assert allowed == policy.decide("GET", path, role), (role, path)


# ---------------- own requests ----------------

def test_operator_lists_are_limited_to_their_own_entries(monkeypatch):
    seen = {}
    monkeypatch.setattr(model_permissions, "list_permissions", lambda c, owner=None: seen.update(p=owner) or [])
    monkeypatch.setattr(model_review_submissions, "list_submissions", lambda c, owner=None: seen.update(s=owner) or [])
    monkeypatch.setattr(league, "connect", lambda: sqlite3.connect(":memory:"))
    from web_panel_read_api import dispatch_panel_read

    class Sink:
        def send_json(self, *_args):
            pass
    for role, owner in ((auth.WebRole.OPERATOR, "op"), (auth.WebRole.ADMIN, None), (None, None)):
        for path in ("/api/model-permissions", "/api/model-review-submissions"):
            dispatch_panel_read(Sink(), path, path, "op", role=role, DB=None, lock=None, state=None, get_live=None,
                                search_hf_models=None, _read_tournament_events=None, _event_journal=None,
                                tournament_preflight=None)
        assert seen == {"p": owner, "s": owner}


def test_v2_writes_never_ask_the_v1_cookie_for_the_actor():
    source = (ROOT / "web_panel_write_api.py").read_text(encoding="utf-8")
    assert "self.authenticated_user(" not in source and "or 'arena'" not in source
