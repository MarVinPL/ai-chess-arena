"""Frozen stage-2 route inventory and real HTTP boundary regression."""
import ast
from http.client import HTTPConnection
import json
from pathlib import Path
import threading
from http.server import ThreadingHTTPServer

import pytest
import server
import web_panel_assets
import web_panel_backend
import web_panel_read_api
import web_panel_write_api
from remote_worker_tokens import WorkerTokenStore

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://arena.example.test"
GET_PATTERNS = (
    '/',
    '/api/auth/status',
    '/api/export/csv',
    '/api/export/pgn',
    '/api/games',
    '/api/games/*',
    '/api/games/*/pgn',
    '/api/hf-candidates',
    '/api/hf-candidates/audit',
    '/api/hf-candidates/audit-queue',
    '/api/hf-candidates/download-events',
    '/api/hf-candidates/download-files',
    '/api/hf-candidates/download-history',
    '/api/hf-candidates/download-jobs',
    '/api/hf-candidates/download-plan',
    '/api/hf-candidates/hardware',
    '/api/hf-candidates/review',
    '/api/hf-candidates/review-queue',
    '/api/hf-candidates/runtime-jobs',
    '/api/hf-candidates/runtime-preflight',
    '/api/league',
    '/api/league/engine',
    '/api/live',
    '/api/model-admission',
    '/api/model-permissions',
    '/api/model-review-submissions',
    '/api/models',
    '/api/models/search*',
    '/api/passkey-tests*',
    '/api/remote-workers/metrics',
    '/api/remote-workers/registry',
    '/api/remote-workers/versions',
    '/api/remote-workers/update-history',
    '/api/remote-workers/commands', '/api/remote-workers/limit-proposals',
    '/api/state',
    '/api/storage',
    '/api/tournament-events',
    '/api/tournament-notifications',
    '/api/tournaments',
    '/api/tournaments/*/preflight',
    '/api/tournaments/*/view',
    '/api/tournaments/[1-9][0-9]{0,17}/bundle [regex]',
    '/api/tournaments/[1-9][0-9]{0,17}/statistics [regex]',
    '/assets/*',
    '/login',
    '/remote-workers',
    '/graph',
    '/api/arena-graph/model',
)
POST_PATTERNS = (
    '/api/auth/login',
    '/api/auth/logout',
    '/api/hf-candidates/audit',
    '/api/hf-candidates/download-cancel',
    '/api/hf-candidates/download-plan/refresh',
    '/api/hf-candidates/download-resume',
    '/api/hf-candidates/download-start',
    '/api/hf-candidates/review',
    '/api/hf-candidates/review-action',
    '/api/hf-candidates/runtime-batch-approve',
    '/api/hf-candidates/runtime-batch-create',
    '/api/hf-candidates/runtime-batch-revoke',
    '/api/hf-candidates/runtime-cancel',
    '/api/hf-candidates/runtime-enable',
    '/api/hf-candidates/runtime-enqueue',
    '/api/model-admission/admit',
    '/api/model-admission/revoke',
    '/api/model-permissions/decision',
    '/api/model-permissions/request',
    '/api/model-review-submissions',
    '/api/model-review-submissions/action',
    '/api/models/cleanup',
    '/api/models/download',
    '/api/models/license-evidence',
    '/api/models/register',
    '/api/models/verify-license',
    '/api/remote-workers/smoke-test',
    '/api/reset',
    '/api/run',
    '/api/step',
    '/api/stop',
    '/api/tournament-notifications/read',
    '/api/tournaments',
    '/api/tournaments/admissions',
    '/api/tournaments/entries',
    '/api/tournaments/start',
    '/api/tournaments/stop',
)

def _route_patterns(module, name):
    """Count outer route branches, not repeated response-status comparisons."""
    fn = next(n for n in ast.parse(Path(module.__file__).read_text()).body
              if isinstance(n, ast.FunctionDef) and n.name == name)
    result = set()
    for stmt in fn.body:
        while isinstance(stmt, ast.If):
            expr = stmt.test
            if isinstance(expr, ast.BoolOp):
                text = ast.unparse(expr)
                if "path.endswith('/pgn')" in text:
                    result.add("/api/games/*/pgn")
                elif "path.endswith('/view')" in text:
                    result.add("/api/tournaments/*/view")
                elif "path.endswith('/preflight')" in text:
                    result.add("/api/tournaments/*/preflight")
                elif "path == '/'" in text:
                    result.add("/")
                else:
                    raise AssertionError(text)
            elif isinstance(expr, ast.Compare) and isinstance(expr.left, ast.Name) and expr.left.id == "path":
                comp = expr.comparators[0]
                result.update(ast.literal_eval(comp) if isinstance(comp, ast.Tuple)
                              else [ast.literal_eval(comp)])
            elif isinstance(expr, ast.Call) and ast.unparse(expr.func) == "path.startswith":
                result.add(expr.args[0].value + "*")
            elif isinstance(expr, ast.Call) and ast.unparse(expr.func) == "re.fullmatch":
                result.add(expr.args[0].value + " [regex]")
            stmt = stmt.orelse[0] if len(stmt.orelse) == 1 else None
    return result


def test_frozen_inventory():
    reads = (_route_patterns(web_panel_backend, "dispatch_panel_get")
             | _route_patterns(web_panel_read_api, "dispatch_panel_read"))
    writes = (_route_patterns(web_panel_backend, "dispatch_panel_post")
              | _route_patterns(web_panel_write_api, "dispatch_panel_write"))
    assert reads == set(GET_PATTERNS) and len(reads) == 49
    assert writes == set(POST_PATTERNS) and len(writes) == 37


def concrete(pattern):
    if pattern.endswith(("search*", "tests*")):
        return pattern[:-1]
    return (pattern.replace("[1-9][0-9]{0,17}/bundle [regex]", "1/bundle").replace("[1-9][0-9]{0,17}/statistics [regex]", "1/statistics")
            .replace("/assets/*", "/assets/arena.css").replace("*", "1"))


@pytest.fixture
def http(tmp_path, monkeypatch):
    auth = server.arena_auth
    monkeypatch.setenv("ARENA_AUTH_USERNAME", "arena")
    monkeypatch.setenv("ARENA_AUTH_PASSWORD_HASH", auth.hash_password("fixture-password-only"))
    monkeypatch.setenv("ARENA_AUTH_SESSION_SECRET", auth._b64e(b"isolated-fixture-session-secret-314"))
    monkeypatch.setenv("ARENA_AUTH_ORIGIN", ORIGIN)
    monkeypatch.setenv("ARENA_PHONE_INFERENCE_ENABLED", "0")
    db = tmp_path / "arena.sqlite3"
    monkeypatch.setattr(server, "DB", db)
    token = WorkerTokenStore(db).issue("worker_test_314")
    cookie = auth.session_cookie(auth.create_session_token("arena")).split(";", 1)[0]
    listener = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()

    def call(method, path, *, session=False, origin=ORIGIN, machine=False, payload=None):
        headers = {"Origin": origin}
        if session:
            headers["Cookie"] = cookie
        if machine:
            headers["Authorization"] = "Bearer " + token
        if method == "POST":
            headers["Content-Type"] = "application/json"
            if payload is None and machine:
                payload = {"worker_id": "worker_test_314", "token": token,
                           "nonce": "0123456789abcdef0123456789abcdef"}
            body = json.dumps(payload if payload is not None else {}).encode()
        else:
            body = None
        conn = HTTPConnection("127.0.0.1", listener.server_port, timeout=4)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            conn.close()

    try:
        yield call
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=4)


def test_all_panel_routes_require_their_original_authentication(http):
    public_get = {"/", "/login", "/api/auth/status"}
    for pattern in GET_PATTERNS:
        path = concrete(pattern)
        expected = 200 if pattern in public_get else (303 if pattern in {"/remote-workers", "/graph"} else 401)
        code, _, _ = http("GET", path, machine=True)
        assert code == expected, (pattern, code)
    for path in POST_PATTERNS:
        # Auth login/logout are special routes: both must reject wrong Origin,
        # without touching login rate state or any domain mutation.
        if path in {"/api/auth/login", "/api/auth/logout"}:
            assert http("POST", path, machine=True, origin="https://invalid.example")[0] == 403
        else:
            assert http("POST", path, machine=True)[0] == 401, path
            assert http("POST", path, session=True, origin="https://invalid.example")[0] == 403, path
    assert http("GET", "/login", session=True)[0] == 303
    assert json.loads(http("GET", "/api/auth/status", session=True)[1]) == {
        "authenticated": True, "username": "arena"}


def test_all_59_assets_exact_bytes_and_no_machine_access(http):
    assets = {
        "/assets/arena.css": "web/css/arena.css",
        "/assets/arena.js": "web/js/arena.js",
        "/assets/panel-icons.js": "web/js/panel-icons.js",
        "/assets/navigation.js": "web/js/navigation.js",
        "/assets/navigation.css": "web/css/navigation.css",
        "/assets/board-redesign.css": "web/css/board-redesign.css",
        "/assets/remote-workers.css": "web/css/remote-workers.css",
        "/assets/remote-workers.js": "web/js/remote-workers.js",
        "/assets/worker-credential-admin.js": "web/js/worker-credential-admin.js",
        "/assets/worker-commands.js": "web/js/worker-commands.js",
        "/assets/worker-limits.js": "web/js/worker-limits.js",
    }
    for style in ("cburnett", "merida", "shapes", "chessnut"):
        for color in "wb":
            for piece in "KQRBNP":
                path = f"pieces/{style}/{color}{piece}.svg"
                assets["/assets/" + path] = "web/" + path
    assert len(assets) == 59
    for url, path in assets.items():
        assert http("GET", url, machine=True)[0] == 401, url
        status, content, headers = http("GET", url, session=True)
        assert status == 200 and content == (ROOT / path).read_bytes(), url
        expected_type = ("image/svg+xml" if path.endswith(".svg") else
                         "text/css; charset=utf-8" if path.endswith(".css")
                         else "text/javascript; charset=utf-8")
        assert headers["Content-Type"] == expected_type
        assert headers["Content-Length"] == str(len(content))
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
    for path in ("/assets/", "/assets/unlisted.js", "/assets/../server.py", "/assets/%2e%2e/server.py"):
        assert http("GET", path, session=True)[0] == 404, path


def test_local_game_controls_keep_authoritative_state_and_lock(http, monkeypatch):
    # No actual model call, worker dispatch or autoplay thread in this test.
    for name in ("board", "moves", "timings", "illegal_moves", "running", "started_at",
                 "last_error", "last_move"):
        monkeypatch.setattr(server, name, getattr(server, name))
    calls = []

    class FakeThread:
        def __init__(self, *, target, daemon):
            assert target is server.autoplay_loop and daemon
        def start(self):
            assert server.lock._is_owned()
            calls.append("start")

    # Patch only when local run is called; the HTTP listener must retain
    # its real threading.Thread implementation.
    from types import SimpleNamespace
    monkeypatch.setattr(server, "threading", SimpleNamespace(Thread=FakeThread))
    monkeypatch.setattr(server, "state", lambda: {
        "running": server.running, "moves": list(server.moves)})
    assert http("POST", "/api/run", session=True)[0] == 200
    assert server.running and calls == ["start"]
    assert http("POST", "/api/stop", session=True)[0] == 200
    assert not server.running
    server.moves = ["e2e4"]
    server.timings = [0.1]
    server.illegal_moves = 3
    assert http("POST", "/api/reset", session=True)[0] == 200
    assert not server.running and server.moves == [] and server.timings == []
    assert server.illegal_moves == 0 and server.last_move is None


def test_tournament_control_uses_current_coordinator_state(http, monkeypatch):
    # Synthetic callbacks only; no real tournament or inference is started.
    import league
    monkeypatch.setattr(league, "DB", server.DB)
    server.db_init()
    starts = []
    monkeypatch.setattr(server, "start_tournament",
                        lambda tid: starts.append(tid) or {"status": "started"})
    event = threading.Event()
    monkeypatch.setattr(server, "tournament_stop_event", event)
    monkeypatch.setattr(server, "tournament_thread", None)
    status, body, _ = http("POST", "/api/tournaments/start", session=True,
                           payload={"tournament_id": 7})
    assert status == 201 and json.loads(body) == {"status": "started"}
    assert starts == [7]
    status, body, _ = http("POST", "/api/tournaments/stop", session=True)
    assert status == 201 and json.loads(body) == {"status": "not_running"}
    assert not event.is_set()

    class ActiveTournament:
        def is_alive(self):
            return True

    monkeypatch.setattr(server, "tournament_thread", ActiveTournament())
    status, body, _ = http("POST", "/api/tournaments/stop", session=True)
    assert status == 201 and json.loads(body) == {
        "status": "stop_requested", "checkpoint_required": True}
    assert event.is_set()


def test_stop_survives_a_restart_before_the_runner_has_ended(http, monkeypatch):
    import sqlite3
    import league

    monkeypatch.setattr(league, "DB", server.DB)
    server.db_init()
    with sqlite3.connect(league.DB) as db:
        tid = db.execute("INSERT INTO tournaments(name,format,status,created_at) "
                         "VALUES ('Phones','PURE_AI','running','2026-12-23T00:00:00Z')").lastrowid
    server.tournament_checkpoint.save(league.DB, tid, {"tournament_id": tid, "schema_version": 1})
    monkeypatch.setattr(server, "tournament_stop_event", threading.Event())
    monkeypatch.setattr(server, "tournament_thread",
                        type("Active", (), {"is_alive": lambda self: True})())
    assert http("POST", "/api/tournaments/stop", session=True)[0] == 201
    server.db_init()  # the restart
    with sqlite3.connect(league.DB) as db:
        assert db.execute("SELECT status FROM tournaments WHERE id=?", (tid,)).fetchone() == ("stopped",)
        assert db.execute("SELECT pending FROM tournament_auto_resume").fetchall() == [(0,)]


def test_start_waits_for_phones_only_when_asked(http, monkeypatch):
    import sqlite3
    import league
    import tournament_start_requests

    monkeypatch.setattr(league, "DB", server.DB)
    server.db_init()
    with sqlite3.connect(league.DB) as db:
        tid = db.execute("INSERT INTO tournaments(name,format,status,created_at) "
                         "VALUES ('Phones','PURE_AI','planned','2026-12-23T00:00:00Z')").lastrowid

    def start(_):
        raise server.TournamentPhonesNotReadyError("brak gotowego telefonu")

    monkeypatch.setattr(server, "start_tournament", start)
    monkeypatch.setattr(server, "tournament_thread", None)
    assert http("POST", "/api/tournaments/start", session=True, payload={"tournament_id": tid})[0] == 422
    assert tournament_start_requests.waiting_until(league.DB, tid) is None
    status, body, _ = http("POST", "/api/tournaments/start", session=True,
                           payload={"tournament_id": tid, "wait_for_phones": True})
    assert status == 201 and json.loads(body)["status"] == "waiting_for_phones"
    status, body, _ = http("GET", f"/api/tournaments/{tid}/preflight", session=True)
    assert status == 200 and json.loads(body)["start_waits_until"]
    status, body, _ = http("POST", "/api/tournaments/stop", session=True)
    assert json.loads(body) == {"status": "wait_cancelled"}
    assert tournament_start_requests.waiting_until(league.DB, tid) is None
