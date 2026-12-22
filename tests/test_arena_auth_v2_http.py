"""RBAC V2 route policy and isolated HTTP gate. Offline; V2 is injected, never default."""
import itertools
import json
import re
import sqlite3
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import arena_auth as auth
import arena_route_policy as policy
import server
import web_panel_backend
from remote_worker_coordinator_lock import CoordinatorLock

ORIGIN = "https://arena.example"
PASSWORD = "example-test-only-password"
ROLES = list(auth.WebRole)
ROOT = Path(__file__).resolve().parent.parent


# ---------------- pure policy ----------------

def test_deny_by_default_and_malformed():
    for method, path in [("PUT", "/api/state"), ("GET", "/api/unknown"), ("GET", "api/state"),
                         ("GET", "/api/games/../storage"), ("GET", "//api/state"),
                         ("GET", "/api/state\x00"), ("GET", "/api/games/a/b"),
                         ("GET", "/api/tournaments/0/view"), ("GET", "/api/tournaments/x/view"),
                         ("POST", "/api/state"), ("GET", "/api/step"), ("GET", "/x" * 300)]:
        assert policy.required_role(method, path) is None, (method, path)
        for role in ROLES:
            assert policy.decide(method, path, role) is False
    assert policy.decide("GET", "/api/state", None) is False
    assert policy.decide("GET", "/api/state", "ADMIN") is False


def test_workers_and_graph_reads_are_operator_level():
    for path in ("/graph", "/api/arena-graph/model", "/api/remote-workers/metrics",
                 "/api/remote-workers/registry", "/api/remote-workers/versions",
                 "/api/remote-workers/update-history"):
        assert policy.required_role("GET", path).name == "OPERATOR", path
    assert policy.required_role("GET", "/api/not-a-route") is None


@pytest.mark.parametrize("method,path,minimum", [
    ("GET", "/api/state", "VIEWER"), ("GET", "/assets/js/arena.js", "VIEWER"),
    ("GET", "/api/games/abc-1.2", "VIEWER"), ("GET", "/api/games/abc/pgn", "VIEWER"),
    ("GET", "/api/tournaments/12/view", "VIEWER"), ("GET", "/api/tournaments/12/statistics", "VIEWER"),
    ("GET", "/api/model-admission", "OPERATOR"), ("GET", "/remote-workers", "OPERATOR"),
    ("GET", "/api/tournaments/12/preflight", "OPERATOR"),
    ("GET", "/api/storage", "ADMIN"), ("GET", "/api/tournaments/12/bundle", "ADMIN"),
    ("GET", "/api/hf-candidates/download-jobs", "ADMIN"), ("GET", "/api/export/csv", "ADMIN"),
    ("POST", "/api/tournament-notifications/read", "VIEWER"),
    ("POST", "/api/tournaments/start", "OPERATOR"), ("POST", "/api/step", "OPERATOR"),
    ("POST", "/api/reset", "ADMIN"), ("POST", "/api/models/register", "ADMIN"),
    ("POST", "/api/hf-candidates/runtime-enable", "ADMIN"),
])
def test_matrix_roles(method, path, minimum):
    need = auth.WebRole[minimum]
    assert policy.required_role(method, path) is need
    order = {auth.WebRole.VIEWER: 0, auth.WebRole.OPERATOR: 1, auth.WebRole.ADMIN: 2}
    for role in ROLES:
        assert policy.decide(method, path, role) == (order[role] >= order[need])


def test_every_literal_route_in_handlers_is_classified_or_denied_on_purpose():
    """Drift guard: a new route literal in the dispatchers must be handled here."""
    deliberately_denied = set()
    found = set()
    for name in ("web_panel_read_api.py", "web_panel_write_api.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        found |= set(re.findall(r"'(/api/[a-z][a-z0-9/-]*)'", text))
        found |= {"/remote-workers", "/graph"} & set(re.findall(r"'(/[a-z-]+)'", text))
    found -= {"/api/games/", "/api/tournaments/"}  # prefixes, covered by patterns below
    assert found
    for path in sorted(found):
        known = any(policy.required_role(m, path) is not None for m in ("GET", "POST"))
        assert known or path in deliberately_denied, f"unclassified route {path}"
    read_text = (ROOT / "web_panel_read_api.py").read_text(encoding="utf-8")
    write_text = (ROOT / "web_panel_write_api.py").read_text(encoding="utf-8")
    # Every route the dispatchers know is a classified GET (read) or POST (write), never both unmatched.
    for path in sorted(found):
        if path in deliberately_denied:
            continue
        in_read, in_write = f"'{path}'" in read_text, f"'{path}'" in write_text
        if in_read:
            assert policy.required_role("GET", path) is not None, path
        if in_write:
            assert policy.required_role("POST", path) is not None, path


def test_decision_matrix_size():
    """Exact route families x roles (+ anonymous is a separate 401 in the gate)."""
    exact = policy.all_routes()
    assert len(exact) > 50
    decisions = [policy.decide(m, p, r) for (m, p) in exact for r in ROLES]
    assert len(decisions) == len(exact) * 3


# ---------------- HTTP gate ----------------

@pytest.fixture
def v2(tmp_path):
    path = tmp_path / "arena.sqlite3"
    path.touch()
    legacy = auth.hash_password(PASSWORD, salt=b"test-only-salt!!")
    with CoordinatorLock(path) as lock:
        authority = auth.ArenaAuthV2(path, lock, origin=ORIGIN)
        authority.initialize_empty_fixture("arena", legacy)
        authority.start_epoch()
        for i, role in enumerate(("OPERATOR", "VIEWER")):
            with sqlite3.connect(path) as db:
                db.execute("INSERT INTO web_accounts_v2 VALUES (?, ?, ?, ?, 1, 0)",
                           (f"{i + 1:032x}", ("op", "view")[i], legacy, role))
        yield authority


DISPATCHED = []


@pytest.fixture
def http(v2, monkeypatch):
    monkeypatch.setattr(server, "ARENA_AUTH_V2", v2)
    DISPATCHED.clear()

    def fake_read(handler, path, raw_path, user, **kwargs):
        DISPATCHED.append(("GET", path, user))
        handler.send_json({"ok": True})

    def fake_write(handler, path, user, **kwargs):
        DISPATCHED.append(("POST", path, user))
        handler.send_json({"ok": True})

    monkeypatch.setattr(web_panel_backend, "dispatch_panel_read", fake_read)
    monkeypatch.setattr(web_panel_backend, "dispatch_panel_write", fake_write)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown(); srv.server_close(); thread.join(timeout=2)


def call(base, path, method="GET", payload=None, cookie=None, csrf=None, origin=ORIGIN,
         extra=(), raw=None, ctype="application/json"):
    headers = {}
    body = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
    if body is not None:
        headers["Content-Type"] = ctype
    if cookie:
        headers["Cookie"] = cookie
    if csrf:
        headers["X-CSRF-Token"] = csrf
    if origin:
        headers["Origin"] = origin
    req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
    for name, value in extra:
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def login(base, user):
    status, body, headers = call(base, "/api/auth/login", "POST", {"username": user, "password": PASSWORD})
    assert status == 200, body
    cookie = headers["Set-Cookie"].split(";", 1)[0]
    return cookie, json.loads(body)["csrf"], headers


@pytest.mark.parametrize("user,role", [("arena", "ADMIN"), ("op", "OPERATOR"), ("view", "VIEWER")])
def test_login_status_and_cookie(http, user, role):
    cookie, csrf, headers = login(http, user)
    assert headers["Set-Cookie"].startswith(auth.V2_COOKIE_NAME + "=")
    assert "HttpOnly" in headers["Set-Cookie"] and "Secure" in headers["Set-Cookie"]
    status, body, _ = call(http, "/api/auth/status", cookie=cookie)
    assert json.loads(body) == {"authenticated": True, "username": user, "role": role}


def test_anonymous_is_401_and_status_is_open(http):
    assert call(http, "/api/state")[0] == 401
    assert call(http, "/api/storage")[0] == 401
    assert call(http, "/api/step", "POST", {})[0] == 401
    assert json.loads(call(http, "/api/auth/status")[1])["authenticated"] is False


def test_anonymous_page_navigation_redirects_to_login(http):
    host, port = http.replace("http://", "").split(":")
    for path in ("/graph", "/remote-workers"):
        conn = http_client_connect(host, port)
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 303, path
        assert resp.getheader("Location") == "/login?expired=1"
        conn.close()
    # API calls keep the machine-readable 401.
    assert call(http, "/api/state")[0] == 401


def http_client_connect(host, port):
    import http.client as hc
    return hc.HTTPConnection(host, int(port), timeout=10)


def test_gate_decisions_over_http(http):
    sessions = {role: login(http, user)[0:2] for user, role in
                (("arena", "ADMIN"), ("op", "OPERATOR"), ("view", "VIEWER"))}
    for role, (cookie, csrf) in sessions.items():
        wrole = auth.WebRole[role]
        for path in ("/api/storage", "/api/model-admission", "/api/state",
                     "/graph", "/api/remote-workers/registry", "/api/nope"):
            status = call(http, path, cookie=cookie)[0]
            if policy.decide("GET", path, wrole):
                assert status == 200, (role, path, status)
            else:
                assert status == 403, (role, path, status)
        for path in ("/api/reset", "/api/tournaments/start", "/api/tournament-notifications/read",
                     "/api/not-a-route"):
            status = call(http, path, "POST", {}, cookie=cookie, csrf=csrf)[0]
            if policy.decide("POST", path, wrole):
                assert status == 200, (role, path, status)
            else:
                assert status == 403, (role, path, status)
    # Denied requests never reached a dispatcher: only allowed ones were recorded.
    for method, path, _user in DISPATCHED:
        assert any(policy.decide(method, path, r) for r in ROLES)
    assert not any(p in ("/api/nope", "/api/not-a-route") for _, p, _ in DISPATCHED)


def test_mutation_requires_csrf_and_origin(http):
    cookie, csrf, _ = login(http, "arena")
    path = "/api/tournament-notifications/read"
    assert call(http, path, "POST", {}, cookie=cookie)[0] == 403
    assert call(http, path, "POST", {}, cookie=cookie, csrf="x" * 43)[0] == 403
    assert call(http, path, "POST", {}, cookie=cookie, csrf=csrf, origin="https://evil.example")[0] == 403
    assert call(http, path, "POST", {}, cookie=cookie, csrf=csrf, origin=None)[0] == 403
    assert call(http, path, "POST", {}, cookie=cookie, csrf=csrf)[0] == 200
    assert len(DISPATCHED) == 1


def raw_status(base, path, method, headers, body=b""):
    import http.client
    conn = http.client.HTTPConnection(base.split("//", 1)[1])
    conn.putrequest(method, path)
    for name, value in headers:
        conn.putheader(name, value)
    conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body)
    status = conn.getresponse().status
    conn.close()
    return status


def test_duplicate_headers_rejected(http):
    cookie, csrf, _ = login(http, "arena")
    assert raw_status(http, "/api/state", "GET", [("Cookie", cookie), ("Cookie", cookie)]) == 400
    assert raw_status(http, "/api/state", "GET", [("Cookie", cookie), ("Origin", ORIGIN), ("Origin", ORIGIN)]) == 400
    assert raw_status(http, "/api/tournament-notifications/read", "POST",
                      [("Cookie", cookie), ("Origin", ORIGIN), ("X-CSRF-Token", csrf), ("X-CSRF-Token", csrf)],
                      b"{}") == 400
    assert raw_status(http, "/api/state", "GET", [("Cookie", cookie)]) == 200
    assert DISPATCHED == [("GET", "/api/state", "arena")]


def test_login_framing_and_uniform_denial(http):
    bad = [dict(raw=b"{}", ctype="text/plain"), dict(raw=b""), dict(raw=b"[]"),
           dict(raw=b"x" * 5000), dict(raw=json.dumps({"username": 1, "password": "x"}).encode())]
    for kwargs in bad:
        assert call(http, "/api/auth/login", "POST", **kwargs)[0] == 400
    wrong = call(http, "/api/auth/login", "POST", {"username": "arena", "password": "wrong-password-xx"})
    unknown = call(http, "/api/auth/login", "POST", {"username": "nobody", "password": "wrong-password-xx"})
    badorigin = call(http, "/api/auth/login", "POST", {"username": "arena", "password": PASSWORD},
                     origin="https://evil.example")
    assert wrong[0] == unknown[0] == badorigin[0] == 401
    assert wrong[1] == unknown[1] == badorigin[1]
    assert b"Set-Cookie" not in bytes(str(wrong[2]), "ascii") and "Set-Cookie" not in wrong[2]


def test_logout_needs_origin_but_not_csrf(http):
    cookie, _, _ = login(http, "arena")
    assert call(http, "/api/auth/logout", "POST", {}, cookie=cookie, origin="https://evil.example")[0] == 403
    assert call(http, "/api/state", cookie=cookie)[0] == 200
    for _ in range(2):  # a browser holding a dead session still gets its cookie dropped
        status, _, headers = call(http, "/api/auth/logout", "POST", {}, cookie=cookie)
        assert status == 200 and "Max-Age=0" in headers["Set-Cookie"]
    assert call(http, "/api/state", cookie=cookie)[0] == 401


def test_v1_cookie_and_secret_free_errors(http):
    status, body, _ = call(http, "/api/state", cookie="arena_session=abc")
    assert status == 401 and b"Traceback" not in body and b"sqlite" not in body.lower()


def test_default_is_dormant(monkeypatch):
    assert server.ARENA_AUTH_V2 is None
    assert server.Handler._v2_authority(object.__new__(server.Handler)) is None
