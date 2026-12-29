"""Route inventory and real HTTP isolation at the reconstructed boundary."""
import ast
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib import error, request

import pytest
import server
import worker_backend
from remote_worker_phone_api import ROUTES
from remote_worker_rate_policy import ROUTE_LIMITS, WorkerRatePolicy
from remote_worker_stop_observer_api import ROUTE as OBSERVER

# Issues #308/#309: off in code, so they answer 503 before parsing anything.
RESUME_OFF = {"/api/remote-workers/resume-authorize", "/api/remote-workers/resume-checkpoint",
              "/api/remote-workers/resume-acknowledge"}
EXPECTED = {"/api/remote-workers/" + suffix for suffix in (
    "authenticate", "version-report", "job", "job-poll", "ready", "job-result",
    "update-pause-poll", "native-stop-handoff", "native-stop-handoff-status",
    "native-stop-proof-poll", "native-stop-report", "native-stop-recovery",
    "board-view", "model-source", "resource-poll", "resource-validate",
    "resource-models", "resource-request", "resource-complete", "resource-challenge", "resource-prove",
    "journal-init-acquire", "journal-init-complete", "update-journal-evidence",
    "update-safety", "update-resume-status", "update-reserve", "update-release",
    "update-hold-status", "telemetry-consent", "telemetry-report", "update-event",
    "resume-authorize", "resume-checkpoint", "resume-acknowledge", "command-poll", "command-result", "push-register",
    "sleep-diary", "limit-poll", "limit-result",
)} | {OBSERVER}


def test_exact_route_inventory_matches_authoritative_rate_policy():
    function = next(n for n in ast.parse(Path(worker_backend.__file__).read_text()).body
                    if isinstance(n, ast.FunctionDef) and n.name == "dispatch_worker_post")
    routes = []
    for node in function.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        assert isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
        assert test.left.id == "path"
        comparator = test.comparators[0]
        if isinstance(comparator, ast.Constant):
            routes.append(comparator.value)
        elif isinstance(comparator, ast.Tuple):
            routes.extend(ast.literal_eval(comparator))
        elif comparator.id == "ROUTES":
            routes.extend(ROUTES)
        else:
            assert comparator.id == "STOP_OBSERVER_ROUTE"
            routes.append(OBSERVER)
    assert len(routes) == len(set(routes)) == 42
    assert set(routes) == EXPECTED
    assert {route.rsplit("/", 1)[1] for route in routes} == set(ROUTE_LIMITS)


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DB", tmp_path / "arena.sqlite3")
    monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy())
    monkeypatch.setenv("ARENA_PHONE_INFERENCE_ENABLED", "0")

    def unexpected_session(self):
        pytest.fail("A known machine/observer route consulted browser session")
    monkeypatch.setattr(server.Handler, "authenticated_user", unexpected_session)
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()

    def post(path):
        req = request.Request(
            f"http://127.0.0.1:{http.server_port}{path}", b"{}",
            {"Content-Type": "application/json", "Cookie": "arena_session=not-machine-auth",
             "Origin": "https://invalid.example"}, method="POST",
        )
        try:
            with request.urlopen(req, timeout=4) as response:
                return response.status, json.load(response)
        except error.HTTPError as exc:
            body = exc.read()
            if exc.headers.get_content_type() == "application/json":
                return exc.code, json.loads(body)
            return exc.code, body
    try:
        yield post
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=4)


def test_all_27_routes_fail_closed_before_www_when_enabled(endpoint, monkeypatch):
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")
    for route in sorted(EXPECTED):
        code, reply = endpoint(route)
        expected = (503 if route in RESUME_OFF
                    else 401 if route == "/api/remote-workers/job" else 400)
        assert code == expected, (route, code, reply)
        assert "login_url" not in reply
        code, reply = endpoint(route + "?unexpected=1")
        assert code == (503 if route in RESUME_OFF else 400), (route, code, reply)
        assert "login_url" not in reply


def test_all_27_routes_preserve_independent_default_off_gates(endpoint, monkeypatch):
    monkeypatch.delenv("ARENA_PHONE_WORKER_API_ENABLED", raising=False)
    monkeypatch.delenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", raising=False)
    for route in sorted(EXPECTED):
        code, reply = endpoint(route)
        expected = (503 if route in ROUTES or route == OBSERVER or route in RESUME_OFF
                    else 401 if route == "/api/remote-workers/job" else 400)
        assert code == expected, (route, code, reply)
        assert "login_url" not in reply


def test_non_machine_routes_remain_with_composition_root():
    for path in ("/api/auth/login", "/api/auth/logout", "/api/tournaments",
                 "/api/remote-workers/metrics", "/api/remote-workers/registry",
                 "/api/remote-workers/versions", "/api/remote-workers/unknown",
                 "/api/android-worker/release-candidates/v1", "/"):
        # Router must not touch the request, DB, or state of an unowned route.
        assert worker_backend.dispatch_worker_post(None, path, None, None, None) is False


def test_unknown_worker_post_keeps_existing_rejection_contract(endpoint, monkeypatch):
    # This stage does not change legacy errors for unrecognized POST paths.
    # Known machine routes never consult the browser session (tests above).
    path = "/api/remote-workers/not-a-route"
    monkeypatch.setattr(server.Handler, "authenticated_user", lambda self: None)
    assert endpoint(path)[0] == 401
    monkeypatch.setattr(server.Handler, "authenticated_user", lambda self: "admin")
    monkeypatch.setattr(server.arena_auth, "origin_allowed", lambda origin: False)
    assert endpoint(path)[0] == 403
    monkeypatch.setattr(server.arena_auth, "origin_allowed", lambda origin: True)
    assert endpoint(path)[0] == 404
