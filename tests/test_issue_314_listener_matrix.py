"""Remaining #314 listener inventory and isolated HTTP boundary checks."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import threading

import android_release_feed
import server
from remote_worker_http_ingest import create_loopback_server
from remote_worker_phone_api import ROUTES
from remote_worker_phone_sandbox import SandboxHandler
from remote_worker_rate_policy import WorkerRatePolicy
from remote_worker_stop_observer_api import ROUTE as OBSERVER
from test_issue_314_web_panel_backend import GET_PATTERNS, POST_PATTERNS, concrete
from test_issue_314_worker_backend import EXPECTED

LOOPBACK = (
    "/internal/remote-worker/result",
    "/internal/remote-worker/job",
    "/internal/remote-worker/inference-job",
    "/internal/remote-worker/heartbeat",
)
SANDBOX_POST = ROUTES | {"/api/remote-workers/authenticate", OBSERVER}


@contextmanager
def listener(http):
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        def call(method, path, payload=None):
            conn = HTTPConnection("127.0.0.1", http.server_port, timeout=4)
            try:
                body = json.dumps(payload if payload is not None else {}).encode() if method == "POST" else None
                conn.request(method, path, body=body,
                             headers={"Content-Type": "application/json",
                                      "Cookie": "arena_session=not-a-session"})
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()
        yield call
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=4)


def test_matrix_listener_counts():
    assert len(GET_PATTERNS) == 43
    assert len(POST_PATTERNS) == 36
    assert len(EXPECTED) == 25
    assert len(LOOPBACK) == 4
    assert len(SANDBOX_POST) == 15
    assert SANDBOX_POST < EXPECTED
    assert 43 + 36 + 25 + 1 + 4 + 15 + 1 == 125


def test_loopback_four_routes_and_no_panel_or_machine_routes(tmp_path):
    http = create_loopback_server(tmp_path / "loopback.sqlite3")
    assert http.server_address[0] == "127.0.0.1"
    with listener(http) as call:
        for path in LOOPBACK:
            assert call("POST", path)[0] == 401, path
            # Query strings do not silently create an internal operation.
            assert call("POST", path + "?unexpected=1")[0] == 404, path
        for path in sorted(EXPECTED | set(POST_PATTERNS)):
            assert call("POST", path)[0] == 404, path


def test_sandbox_exact_subset_and_no_other_panel_or_internal_routes(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DB", tmp_path / "sandbox.sqlite3")
    monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy())
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")
    monkeypatch.setenv("ARENA_PHONE_INFERENCE_ENABLED", "0")

    def unexpected_session(self):
        raise AssertionError("sandbox consulted browser session")

    monkeypatch.setattr(server.Handler, "authenticated_user", unexpected_session)
    with listener(ThreadingHTTPServer(("127.0.0.1", 0), SandboxHandler)) as call:
        code, body = call("GET", "/health")
        assert code == 200 and json.loads(body) == {"sandbox": True, "status": "ok"}
        for path in sorted(SANDBOX_POST):
            assert call("POST", path)[0] == 400, path
        for path in sorted((EXPECTED - SANDBOX_POST) | set(POST_PATTERNS) | set(LOOPBACK)):
            assert call("POST", path)[0] == 404, path
        for path in GET_PATTERNS:
            assert call("GET", concrete(path))[0] == 404, path
        assert call("GET", android_release_feed.ROUTE)[0] == 404


def test_public_composition_root_does_not_expose_internal_listener(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DB", tmp_path / "public.sqlite3")
    monkeypatch.setattr(server.Handler, "authenticated_user", lambda self: None)
    with listener(ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)) as call:
        for path in LOOPBACK:
            assert call("POST", path)[0] == 401, path
        # Even a valid panel session and accepted Origin cannot reach loopback.
        monkeypatch.setattr(server.Handler, "authenticated_user", lambda self: "arena")
        monkeypatch.setattr(server.arena_auth, "origin_allowed", lambda origin: True)
        for path in LOOPBACK:
            assert call("POST", path)[0] == 404, path
