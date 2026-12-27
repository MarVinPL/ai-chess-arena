"""Integration of a flag-gated Android gateway with the ordinary Arena Handler.

Every test uses loopback with a dynamic port, a temporary SQLite file, and
temporary Worker credentials; none uses the live Arena or its secret token.
"""
from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
import json
import os
from contextlib import closing
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from urllib import request, error

import chess
import pytest
import server
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_tokens import WorkerTokenStore

WORKER = "android_test_12345678"
NONCE = "0123456789abcdef0123456789abcdef"
SHA = "a" * 64


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    path = tmp_path / "arena.sqlite3"
    seed_assignment_admission(path, SHA)
    monkeypatch.setattr(server, "DB", path)
    from remote_worker_rate_policy import WorkerRatePolicy
    monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy())
    monkeypatch.setenv("ARENA_PHONE_INFERENCE_ENABLED", "0")
    monkeypatch.delenv("ARENA_PHONE_WORKER_API_ENABLED", raising=False)
    token = WorkerTokenStore(path).issue(WORKER, ttl_seconds=600)
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()

    def post(route, data, *, content_type="application/json", headers=None):
        req = request.Request(
            f"http://127.0.0.1:{http.server_port}/api/remote-workers/{route}",
            json.dumps(data).encode(),
            {"Content-Type": content_type, **(headers or {})}, method="POST"
        )
        try:
            with request.urlopen(req, timeout=4) as resp:
                return resp.status, json.load(resp)
        except error.HTTPError as exc:
            return exc.code, json.load(exc)
    try:
        yield path, token, post
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=4)


def credentials(token):
    return {"worker_id": WORKER, "token": token, "nonce": NONCE}


def test_disabled_by_default_never_uses_web_login(gateway):
    _, token, post = gateway
    for route in ("ready", "job-poll", "job-result", "board-view", "update-pause-poll", "model-source"):
        code, body = post(route, credentials(token))
        assert code == 503
        assert "login_url" not in body
    assert os.environ.get("ARENA_PHONE_INFERENCE_ENABLED") == "0"


def test_bad_machine_auth_and_nonce_never_leak_state(gateway, monkeypatch):
    _, token, post = gateway
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    for route in ("ready", "job-poll", "job-result", "board-view", "update-pause-poll", "model-source"):
        body = credentials("definitely-wrong-token-000000000000000000000000")
        if route == "ready":
            body["model_sha256"] = SHA
        elif route == "job-result":
            body["result"] = {"version": 1, "job_id": "game_test_12345678", "uci": "e2e4"}
        code, body = post(route, body)
        assert code == 401
        assert "worker_id" not in body and "nonce" not in body
    for request_body in (
        {**credentials(token), "nonce": "invalid"},
        {**credentials(token), "nonce": "A"*32},
        {**credentials(token), "unexpected": 1},
    ):
        code, body = post("job-poll", request_body)
        assert code == 400 and "nonce" not in body
    assert post("job-poll", credentials(token), content_type="text/plain")[0] == 415


def test_v2_job_ready_result_http_roundtrip_without_lease_completion(gateway, monkeypatch):
    path, token, post = gateway
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    auth = credentials(token)
    code, data = post("job-poll", auth)
    assert code == 200 and data["state"] == "none"
    assert data["source"] == "coordinator" and data["nonce"] == NONCE
    code, data = post("ready", {**auth, "model_sha256": SHA})
    assert code == 200 and data["state"] == "ready"
    code, data = post("update-pause-poll", auth)
    assert code == 200 and data["instruction"] == {"action": "none"}
    assert data["install_allowed"] is False
    code, data = post("board-view", auth)
    assert code == 200 and data["active"] is False and data["activity"] == {"state": "idle"}

    # Trusted in-process coordinator method, never an HTTP Worker endpoint.
    delivery = WorkerInferenceDelivery(path)
    job = {
        "version": 2, "job_id": "game_test_12345678",
        "fen": chess.STARTING_FEN, "model_sha256": SHA,
        "legal_moves": sorted(move.uci() for move in chess.Board().legal_moves),
        "max_tokens": 32, "timeout_seconds": 90,
    }
    delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    code, data = post("job-poll", auth)
    assert code == 200 and data["state"] == "assigned" and data["job"] == job
    for move in ("e2e5", "e9e4"):
        code, data = post("job-result", {
            **auth, "result": {"version": 1, "job_id": job["job_id"], "uci": move}
        })
        assert code == 409 and "nonce" not in data
    code, data = post("job-result", {
        **auth, "result": {"version": 1, "job_id": job["job_id"], "uci": "e2e4"}
    })
    assert code == 200 and data["state"] == "received_not_applied"
    code, data = post("job-poll", auth)
    assert code == 200 and data["state"] == "awaiting_arena" and "job" not in data
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?", (WORKER,)
        ).fetchone() == ("running", job["job_id"])
        assert db.execute(
            "SELECT name FROM sqlite_master WHERE name='tournament_checkpoints'"
        ).fetchone() is None


def test_hold_blocks_ready_and_poll(gateway, monkeypatch):
    path, token, post = gateway
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    auth = credentials(token)
    assert post("ready", {**auth, "model_sha256": SHA})[1]["state"] == "ready"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO worker_update_holds VALUES (?,?,?,?)",
                   (WORKER, "b" * 64, 1000.0, 1300.0))
    assert post("job-poll", auth)[1]["state"] == "blocked"
    # Active update hold fails closed; readiness cannot override it.
    assert post("ready", {**auth, "model_sha256": SHA})[0] == 400
    assert post("update-pause-poll", auth)[1]["instruction"] == {"action": "none"}


def test_gateway_never_exposes_assignment_completion_or_installer():
    from remote_worker_phone_api import ROUTES
    assert not any(route.endswith(s) for route in ROUTES for s in (
        "/assign", "/complete", "/update-release", "/ack", "/update-reserve"
    ))


def test_elimination_assignment_requires_explicit_v3_readiness(gateway, monkeypatch):
    from elimination_chess import EliminationBoard
    monkeypatch.setenv('ARENA_PHONE_WORKER_API_ENABLED', '1')
    path, token, post = gateway
    auth = credentials(token)
    board = EliminationBoard('4k3/8/8/8/8/8/4R3/4K3 w - - 0 1')
    job = dict(version=3, variant='elimination', job_id='game_variant_12345678',
               fen=board.fen(), model_sha256=SHA, max_tokens=32, timeout_seconds=90,
               legal_moves=sorted(m.uci() for m in board.legal_moves))
    delivery = WorkerInferenceDelivery(path)
    assert post('ready', {**auth, 'model_sha256': SHA})[0] == 200
    assert delivery.find_ready_worker(SHA, 3) is None
    with pytest.raises(ValueError, match='protocol'):
        delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    for invalid in (True, 5, '3', None):
        assert post('ready', {**auth, 'model_sha256': SHA, 'protocol_version': invalid})[0] == 400
    assert post('ready', {**auth, 'model_sha256': SHA, 'protocol_version': 3})[0] == 200
    assert delivery.find_ready_worker(SHA, 3) == WORKER
    delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    code, body = post('job-poll', auth)
    assert code == 200 and body['job'] == job
    assert {'e2e7', 'e2e8'} <= set(body['job']['legal_moves'])
    code, body = post('job-result', {**auth, 'result': {'version': 1, 'job_id': job['job_id'], 'uci': 'e2e7'}})
    assert code == 200 and body['state'] == 'received_not_applied'

def test_model_source_auth_assignment_and_rate_limit(gateway, monkeypatch):
    path, token, post = gateway
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    auth = credentials(token)
    assert post("model-source", {**auth, "sha256": SHA})[0] == 400
    assert post("model-source", auth)[0] == 409
    delivery = WorkerInferenceDelivery(path)
    delivery.register_local_ready(WORKER, SHA, 4, machine_token=token)
    job = dict(version=4, job_id="game_test_12345678", fen=chess.STARTING_FEN,
               model_sha256=SHA, legal_moves=sorted(m.uci() for m in chess.Board().legal_moves),
               variant="standard", max_tokens=32, timeout_seconds=90)
    delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    # Real synthetic admission evidence from the same resolver and DB.
    approved = dict(model_id=1, version_id=1, decision_id=1, sha256=SHA, size_bytes=4096,
                    source_url="https://huggingface.co/fixture/assignment/resolve/"+"1"*40+"/model.gguf")
    code, body = post("model-source", auth)
    assert code == 200 and body["model"] == approved
    assert body["nonce"] == NONCE and body["state"] == "approved_metadata_only"
    assert "lease_token" not in body
    for _ in range(10):
        assert post("model-source", auth)[0] == 200
    assert post("model-source", auth)[0] == 429

def test_model_source_rechecks_credential_after_gateway_authentication(gateway, monkeypatch):
    _, token, post = gateway
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    authenticate = WorkerTokenStore.authenticate

    def revoke_after_authentication(store, worker_id, candidate):
        authenticated = authenticate(store, worker_id, candidate)
        if authenticated:
            store.revoke(worker_id)
        return authenticated

    monkeypatch.setattr(WorkerTokenStore, "authenticate", revoke_after_authentication)
    code, body = post("model-source", credentials(token))
    assert code == 401
    assert "model" not in body


def test_machine_authentication_has_one_route_and_no_browser_session_fallback(gateway, monkeypatch):
    from pathlib import Path
    source = Path(server.__file__).read_text()
    dispatch = source.split("    def do_POST(self):", 1)[1]
    auth_route = "if path == '/api/remote-workers/authenticate':"
    router = Path(server.__file__).with_name("worker_backend.py").read_text()
    delegation = "if dispatch_worker_post(self, path, DB, live_lock, live_status):"
    assert router.count(auth_route) == 1 and dispatch.count(auth_route) == 0
    assert dispatch.count(delegation) == 1
    assert dispatch.index(delegation) < dispatch.index("dispatch_panel_post(")
    panel = Path(server.__file__).with_name("web_panel_backend.py").read_text()
    assert "if path == '/api/auth/login':" in panel
    _, token, post = gateway
    # Even a successfully authenticated browser session must not authorize
    # machine-only routes. The machine token remains independently mandatory.
    monkeypatch.setattr(server.Handler, "authenticated_user", lambda self: "admin")
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    browser = {"Cookie": "arena_session=admin"}
    code, body = post("authenticate", {"worker_id": WORKER, "token": "wrong-token-" + "x"*40}, headers=browser)
    assert code == 401 and body == {"authenticated": False}
    code, body = post("authenticate", {"worker_id": WORKER, "token": token}, headers=browser)
    assert code == 200 and body == {"authenticated": True, "worker_id": WORKER}
    code, body = post("model-source", credentials("wrong-token-" + "x"*40), headers=browser)
    assert code == 401 and "model" not in body and "nonce" not in body
    code, body = post("model-source", credentials(token), headers=browser)
    assert code == 409 and "model" not in body


def test_resource_routes_authentication_and_readonly_contract(gateway, monkeypatch):
    path, token, post = gateway
    auth = credentials(token)
    assert post("resource-poll", auth)[0] == 503
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    assert post("resource-poll", credentials("invalid-token-" + "0"*40))[0] == 401
    code, body = post("resource-poll", auth)
    assert code == 200
    assert body == {"authenticated": True, "source": "coordinator",
                    "worker_id": WORKER, "nonce": NONCE, "state": "no_reservation"}
    assert post("resource-validate", {**auth, "reservation_id": "a"*64,
                                      "purpose": "prepare_gguf"})[0] == 409
    assert post("resource-poll", {**auth, "joined": True, "cleanup": True})[0] == 400
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT count(*) FROM worker_resource_reservations").fetchone() == (0,)

@pytest.mark.parametrize("route", ["job-poll", "job-result"])
@pytest.mark.parametrize("change", ["revoke", "rotate", "expire"])
@pytest.mark.parametrize("already_received", [False, True])
def test_assignment_routes_recheck_credential_after_gateway_auth(
    gateway, monkeypatch, route, change, already_received,
):
    path, token, post = gateway
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    delivery = WorkerInferenceDelivery(path)
    delivery.register_local_ready(WORKER, SHA, 4, machine_token=token)
    job = dict(version=4, variant="standard", job_id="game_auth_12345678",
               fen=chess.STARTING_FEN, model_sha256=SHA, max_tokens=32,
               legal_moves=sorted(m.uci() for m in chess.Board().legal_moves),
               timeout_seconds=90)
    delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    assigned = delivery.poll_assigned_job(WORKER)["job"]
    result = dict(version=2, job_id=job["job_id"], uci="e2e4",
                  lease_token=assigned["lease_token"])
    auth = credentials(token)
    if already_received:
        assert post("job-result", {**auth, "result": result})[1]["state"] == "received_not_applied"
    def snapshot():
        with closing(sqlite3.connect(path)) as db:
            return tuple(db.execute("SELECT * FROM " + table + " ORDER BY 1").fetchall()
                         for table in ("worker_inference_assignments", "worker_inference_results",
                                       "worker_job_safety"))
    before = snapshot()
    authenticate = WorkerTokenStore.authenticate
    def invalidate_after_auth(store, worker_id, candidate):
        accepted = authenticate(store, worker_id, candidate)
        if accepted:
            if change == "revoke":
                store.revoke(worker_id)
            elif change == "rotate":
                store.issue(worker_id, ttl_seconds=600)
            else:
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE worker_tokens SET expires_at=0 WHERE worker_id=?", (worker_id,))
        return accepted
    monkeypatch.setattr(WorkerTokenStore, "authenticate", invalidate_after_auth)
    request_body = {**auth, "result": result} if route == "job-result" else auth
    code, body = post(route, request_body)
    assert code == 401 and set(body) == {"error"}
    assert snapshot() == before


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_authenticated_assignment_and_idempotent_receipt(gateway, monkeypatch, version):
    path, token, post = gateway
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    delivery = WorkerInferenceDelivery(path)
    delivery.register_local_ready(WORKER, SHA, 4, machine_token=token)
    job = dict(version=version, job_id="game_auth_12345678",
               fen=chess.STARTING_FEN, model_sha256=SHA, max_tokens=32, timeout_seconds=90)
    if version >= 2:
        job["legal_moves"] = sorted(m.uci() for m in chess.Board().legal_moves)
    if version >= 3:
        job["variant"] = "standard"
    delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    auth = credentials(token)
    code, data = post("job-poll", auth)
    assert code == 200 and data["state"] == "assigned"
    result = dict(version=1, job_id=job["job_id"], uci="e2e4")
    if version == 4:
        result.update(version=2, lease_token=data["job"]["lease_token"])
    assert post("job-result", {**auth, "result": result})[1]["state"] == "received_not_applied"
    assert post("job-result", {**auth, "result": result})[1]["state"] == "already_received"
    assert post("job-poll", auth)[1]["state"] == "awaiting_arena"
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM worker_inference_results").fetchone() == (1,)
        assert db.execute("SELECT state FROM worker_job_safety WHERE worker_id=?", (WORKER,)).fetchone() == ("running",)


@pytest.mark.parametrize("condition", ["legacy", "revoked", "new_decision", "ambiguous"])
def test_model_source_preserves_assignment_identity(gateway, monkeypatch, condition):
    path, token, post = gateway
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    auth = credentials(token)
    delivery = WorkerInferenceDelivery(path)
    assert delivery.register_local_ready(WORKER, SHA, machine_token=token) == "ready"
    job = dict(version=1, job_id="game_v3_source_638", fen=chess.STARTING_FEN,
               model_sha256=SHA, max_tokens=16, timeout_seconds=90)
    delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    assert post("model-source", auth)[0] == 200
    with sqlite3.connect(path) as db:
        statements = {
            "legacy": "UPDATE worker_inference_assignments SET admission_json=NULL",
            "revoked": "UPDATE model_admission_decisions SET status='revoked'",
            "new_decision": """INSERT INTO model_admission_history
                SELECT 2,model_id,event,repo_id,revision,snapshot_json
                FROM model_admission_history WHERE id=1""",
            "ambiguous": """INSERT INTO model_versions
                SELECT 2,model_id,license,license_verified,filename,sha256,size_bytes,source,metadata_json
                FROM model_versions WHERE id=1""",
        }
        db.execute(statements[condition])
        before = db.execute("SELECT * FROM worker_inference_assignments").fetchall()
    code, body = post("model-source", auth)
    assert code == 409 and "model" not in body
    if condition != "ambiguous":
        code, body = post("job-poll", auth)
        assert code == 200 and body["state"] == "blocked" and "job" not in body
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM worker_inference_assignments").fetchall() == before
    assert delivery.jobs.state(WORKER) == "running"


def test_preparation_routes_contract(gateway, monkeypatch):
    path, token, post = gateway
    auth = credentials(token)
    assert post("resource-models", auth)[0] == 503
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    assert post("resource-models", credentials("invalid-token-" + "0"*40))[0] == 401
    code, body = post("resource-models", auth)
    assert code == 200 and body["state"] == "models" and isinstance(body["models"], list)
    assert body["max_size_bytes"] == 16 * 1024**3
    assert post("resource-request", {**auth, "model_id": 1})[0] == 400
    assert post("resource-request", {**auth, "model_id": "1", "version_id": 1})[0] == 409
    assert post("resource-complete", {**auth, "reservation_id": "a"*64, "outcome": "prepared",
                                      "sha256": SHA, "size_bytes": 10})[0] == 409
    assert post("resource-complete", {**auth, "reservation_id": "a"*64, "outcome": "prepared"})[0] == 400
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT count(*) FROM worker_resource_reservations").fetchone() == (0,)


def test_long_download_keeps_its_preparation_reservation(gateway, monkeypatch, tmp_path):
    """A download sends only resource-validate, for longer than the heartbeat window."""
    from tests.test_worker_preparation_requests import ART, seed_admitted
    post = gateway[2]
    import league
    path = tmp_path / "preparation.sqlite3"
    monkeypatch.setattr(league, "DB", path)
    monkeypatch.setattr(server, "DB", path)
    league.init()
    token = WorkerTokenStore(path).issue(WORKER, ttl_seconds=600)
    auth = credentials(token)
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    artifact = dict(ART, model_id=41, version_id=42, decision_id=43, sha256="d" * 64,
                    repo_id="test/long-download")
    seed_admitted(path, artifact, name="Long download")
    code, hold = post("resource-request", {**auth, "model_id": 41, "version_id": 42})
    assert code == 200, hold
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE worker_heartbeats SET observed_at=observed_at-90")
    code, body = post("resource-validate", {**auth, "reservation_id": hold["reservation_id"],
                                            "purpose": "prepare_gguf"})
    assert code == 200 and body["state"] == "resource_reserved", body
