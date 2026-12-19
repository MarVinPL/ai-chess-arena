"""Real HTTP gateway and atomic checkpoint in an isolated SQLite tournament."""
from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
import hashlib
import json
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from urllib import request, error

import chess
import pytest
import server
import tournament_checkpoint
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_phone_sandbox import (
    SandboxHandler, MODEL_SHA, arm_one_job, finalize_one_result,
    prepare_sandbox, SANDBOX_TOURNAMENT_ID,
)
from remote_worker_tokens import WorkerTokenStore
from test_remote_worker_job_binding import confirm_network_readiness

WORKER = "android_test_12345678"
NONCE = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    source = tmp_path / "production-reference.sqlite3"
    token = WorkerTokenStore(source).issue(WORKER, ttl_seconds=600)
    source_before = hashlib.sha256(source.read_bytes()).hexdigest()
    destination = tmp_path / "isolation" / "arena.sqlite3"
    prepare_sandbox(destination, source, WORKER)
    seed_assignment_admission(destination, MODEL_SHA)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_before
    assert WorkerTokenStore(destination).authenticate(WORKER, token)
    with sqlite3.connect(destination) as con:
        assert con.execute("SELECT COUNT(*) FROM worker_tokens").fetchone()[0] == 1
    monkeypatch.setattr(server, "DB", destination)
    from remote_worker_rate_policy import WorkerRatePolicy
    monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy())
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    monkeypatch.setenv("ARENA_PHONE_INFERENCE_ENABLED", "0")
    api = ThreadingHTTPServer(("127.0.0.1", 0), SandboxHandler)
    thread = threading.Thread(target=api.serve_forever, daemon=True)
    thread.start()

    def post(route, data):
        path = route if route.startswith("/") else f"/api/remote-workers/{route}"
        req = request.Request(
            f"http://127.0.0.1:{api.server_port}{path}",
            json.dumps(data).encode(),
            {"Content-Type": "application/json"}, method="POST"
        )
        try:
            with request.urlopen(req, timeout=4) as response:
                return response.status, json.load(response)
        except error.HTTPError as exc:
            try:
                return exc.code, json.load(exc)
            except ValueError:
                return exc.code, {}

    try:
        yield destination, token, post
    finally:
        api.shutdown()
        api.server_close()
        thread.join(timeout=4)


def auth(token):
    return {"worker_id": WORKER, "token": token, "nonce": NONCE}


def test_no_external_admin_or_public_data(sandbox):
    _, token, post = sandbox
    assert post("authenticate", {"worker_id": WORKER, "token": token}) == (
        200, {"authenticated": True, "worker_id": WORKER}
    )
    assert post("authenticate", {"worker_id": WORKER, "token": "not-a-real-token-00000000000"})[0] == 401
    status, reply = post("job-poll", auth("not-a-real-token-00000000000"))
    assert status == 401 and "nonce" not in reply
    assert post("admin-assign", auth(token))[0] == 404
    assert post("update-release", auth(token))[0] == 404
    assert post("tournaments/start", auth(token))[0] == 404
    assert post("job-poll", {**auth(token), "nonce": "bad"})[0] == 400


def test_real_http_job_result_and_transactional_checkpoint(sandbox):
    path, token, post = sandbox
    who = auth(token)
    assert post("job-poll", who)[1]["state"] == "none"
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    code, job_reply = post("job-poll", who)
    assert code == 200 and job_reply["state"] == "assigned"
    job = job_reply["job"]
    assert job["job_id"] == job_id and job["version"] == 2
    assert job["legal_moves"] == sorted(move.uci() for move in chess.Board().legal_moves)
    assert post("job-result", {**who, "result": {
        "version": 1, "job_id": job_id, "uci": "e2e5"
    }})[0] == 409
    code, accepted = post("job-result", {**who, "result": {
        "version": 1, "job_id": job_id, "uci": "e2e4"
    }})
    assert code == 200 and accepted["state"] == "received_not_applied"
    assert post("job-poll", who)[1]["state"] == "awaiting_arena"
    old = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    assert old["moves"] == [] and old["fen"] == chess.STARTING_FEN
    assert finalize_one_result(path, WORKER) == "e2e4"
    new = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    assert new["moves"][0]["uci"] == "e2e4"
    board = chess.Board()
    board.push_uci("e2e4")
    assert new["fen"] == board.fen()
    assert post("job-poll", who)[1]["state"] == "none"
    with pytest.raises(ValueError, match="No pending sandbox job"):
        finalize_one_result(path, WORKER)
    with pytest.raises(ValueError, match="already completed"):
        arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)


def test_failed_checkpoint_keeps_result_and_running_lease(sandbox):
    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    assert post("job-result", {**who, "result": {
        "version": 1, "job_id": job_id, "uci": "d2d4"
    }})[0] == 200
    delivery = WorkerInferenceDelivery(path)
    original = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    with pytest.raises(ValueError, match="does not extend"):
        delivery.finalize_arena_result(
            WORKER, job_id, "d2d4", tournament_id=SANDBOX_TOURNAMENT_ID,
            checkpoint={**original, "fen": chess.STARTING_FEN, "moves": []},
        )
    with sqlite3.connect(path) as con:
        assert con.execute(
            "SELECT state FROM worker_job_safety WHERE worker_id=?", (WORKER,)
        ).fetchone()[0] == "running"
        assert con.execute(
            "SELECT COUNT(*) FROM worker_inference_results WHERE worker_id=?", (WORKER,)
        ).fetchone()[0] == 1
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == original
    assert finalize_one_result(path, WORKER) == "d2d4"


def test_stop_request_fences_http_result_without_fake_ack_or_checkpoint(sandbox):
    """Issue #288: HTTP STOP delivery is NOT a worker STOP ACK."""
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    old_checkpoint = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)

    pause = WorkerUpdatePause(path)
    request_id = pause.request(WORKER, job_id)
    assert len(request_id) == 32

    # A malicious client with the wrong credential or nonce cannot read STOP.
    assert post("update-pause-poll", auth("not-a-real-token-00000000000"))[0] == 401
    assert post("update-pause-poll", {**who, "nonce": "invalid"})[0] == 400

    for _ in range(2):
        code, response = post("update-pause-poll", who)
        assert code == 200
        assert response["instruction"] == {
            "action": "stop_checkpoint",
            "job_id": job_id,
            "request_id": request_id,
        }
        assert response["install_allowed"] is False

    # Even a perfectly legal but late UCI is rejected after STOP was queued.
    assert post("job-poll", who)[1]["state"] == "blocked"
    status, reply = post("job-result", {**who, "result": {
        "version": 1, "job_id": job_id, "uci": "e2e4",
    }})
    assert status == 409 and "error" in reply
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[0] == 400
    with pytest.raises(ValueError):
        arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    with pytest.raises(ValueError):
        finalize_one_result(path, WORKER)

    # STOP request alone neither confirms stopping nor advances chess state.
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == old_checkpoint
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT job_id,phase,acknowledged_at FROM worker_update_pause_requests "
            "WHERE worker_id=?", (WORKER,)
        ).fetchone() == (job_id, "requested", None)
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,)
        ).fetchone() == ("running", job_id)
        assert db.execute(
            "SELECT COUNT(*) FROM worker_inference_results WHERE worker_id=?",
            (WORKER,)
        ).fetchone()[0] == 0


def test_android_v3_readiness_can_receive_classic_v2_job(sandbox):
    path, token, post = sandbox
    who = auth(token)
    request_payload = {**who, "model_sha256": MODEL_SHA, "protocol_version": 3}
    status, reply = post("ready", request_payload)
    assert status == 200
    assert reply == {"authenticated": True, "source": "coordinator",
                     "worker_id": WORKER, "nonce": NONCE, "state": "ready"}
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT protocol_version FROM worker_inference_capabilities WHERE worker_id=?", (WORKER,)).fetchone() == (3,)
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    status, reply = post("job-poll", who)
    assert status == 200 and reply["job"]["version"] == 2
    assert reply["job"]["job_id"] == job_id
    assert post("ready", request_payload)[1]["state"] == "blocked"
    assert post("job-result", {**who, "result": {"version": 1, "job_id": job_id, "uci": "e2e4"}})[0] == 200
    assert finalize_one_result(path, WORKER) == "e2e4"
    assert post("job-poll", who)[1]["state"] == "none"
    checkpoint = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    assert [move["uci"] for move in checkpoint["moves"]] == ["e2e4"]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT state,job_id FROM worker_job_safety WHERE worker_id=?", (WORKER,)).fetchone() == ("idle_confirmed", None)


@pytest.mark.parametrize("version", [None, True, 1, 5, "3"])
def test_sandbox_rejects_invalid_protocol_without_registering(sandbox, version):
    path, token, post = sandbox
    status, _ = post("ready", {**auth(token), "model_sha256": MODEL_SHA, "protocol_version": version})
    assert status == 400
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM worker_inference_capabilities").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM worker_job_safety").fetchone()[0] == 0


def test_power_loss_reconnect_never_recovers_running_job_from_ready(sandbox):
    """Issue #291: a phone reboot is not evidence that a previous lease stopped."""
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    checkpoint_before = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)

    # Simulate loss of the client's in-memory session and a durable STOP request
    # remaining in SQLite while the phone reconnects with its valid token.
    req_id = WorkerUpdatePause(path).request(WORKER, job_id)
    reopened = WorkerUpdatePause(path)
    assert reopened.pending(WORKER) == {
        "job_id": job_id, "request_id": req_id, "phase": "requested"
    }
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[0] == 400
    assert post("job-poll", who)[1]["state"] == "blocked"
    assert post("update-pause-poll", who)[1]["instruction"] == {
        "action": "stop_checkpoint", "job_id": job_id, "request_id": req_id
    }
    # Neither reboot nor reconnect can release the old lease or change chess.
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == ("running", job_id)
        assert db.execute(
            "SELECT phase,acknowledged_at FROM worker_update_pause_requests "
            "WHERE worker_id=?", (WORKER,),
        ).fetchone() == ("requested", None)
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == checkpoint_before


def test_stop_ack_must_not_be_inferred_from_reconnect_or_wrong_proof(sandbox):
    """Issue #291: no STOP ACK from merely receiving STOP or asserting ready."""
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    stop = WorkerUpdatePause(path)
    request_id = stop.request(WORKER, job_id)
    old = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    cases = [
        (False, False, request_id),
        (True, False, request_id),
        (False, True, request_id),
        (True, True, "0" * 32),
    ]
    for stopped, checkpoint_verified, received_id in cases:
        with pytest.raises(ValueError):
            stop.acknowledge(
                WORKER, job_id, received_id,
                worker_stopped=stopped,
                checkpoint_verified=checkpoint_verified,
            )
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT phase,acknowledged_at FROM worker_update_pause_requests "
            "WHERE worker_id=?", (WORKER,),
        ).fetchone() == ("requested", None)
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == ("running", job_id)
    assert post("job-result", {**who, "result": {
        "version": 1, "job_id": job_id, "uci": "e2e4"
    }})[0] == 409
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == old


def test_abrupt_power_loss_without_stop_does_not_reassign_or_recover(sandbox):
    """A reconnect to a running job is not a successful STOP/ACK handshake."""
    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    original = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)

    # Simulated process death: no STOP was requested or acknowledged.
    # Valid old credentials on reconnect must not steal the running lease.
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "blocked"
    code, job = post("job-poll", who)
    assert code == 200 and job["state"] == "assigned"
    assert job["job"]["job_id"] == job_id
    assert post("update-pause-poll", who)[1]["instruction"] == {"action": "none"}
    with pytest.raises(ValueError, match="idle"):
        arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)

    # There is no new checkpoint or false idle transition.
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == original
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,)
        ).fetchone() == ("running", job_id)
        assert db.execute(
            "SELECT COUNT(*) FROM worker_update_pause_requests WHERE worker_id=?",
            (WORKER,)
        ).fetchone()[0] == 0


def test_trusted_ack_does_not_release_execution_lease_or_allow_replay(sandbox):
    """ACK records a verified stop, but is NOT a new idle lease or move commit."""
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    before = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    pause = WorkerUpdatePause(path)
    request_id = pause.request(WORKER, job_id)

    # Only a trusted coordinator is allowed to call this method AFTER independent
    # validation. The worker HTTP API exposes no route for asserting this proof.
    pause.acknowledge(
        WORKER, job_id, request_id,
        worker_stopped=True, checkpoint_verified=True,
    )
    assert pause.poll_stop_instruction(WORKER) == {
        "action": "await_reconciliation"
    }
    assert post("update-pause-poll", who)[1]["instruction"] == {
        "action": "await_reconciliation"
    }
    with pytest.raises(ValueError, match="Stale pause"):
        pause.acknowledge(
            WORKER, job_id, request_id,
            worker_stopped=True, checkpoint_verified=True,
        )
    assert post("job-poll", who)[1]["state"] == "blocked"
    assert post("job-result", {**who, "result": {
        "version": 1, "job_id": job_id, "uci": "e2e4"
    }})[0] == 409
    with pytest.raises(ValueError):
        arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    with pytest.raises(ValueError):
        finalize_one_result(path, WORKER)

    with sqlite3.connect(path) as db:
        phase, ack_at = db.execute(
            "SELECT phase,acknowledged_at FROM worker_update_pause_requests "
            "WHERE worker_id=?", (WORKER,),
        ).fetchone()
        assert phase == "acknowledged" and ack_at is not None
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == ("running", job_id)
        assert db.execute(
            "SELECT COUNT(*) FROM worker_inference_results WHERE worker_id=?",
            (WORKER,),
        ).fetchone()[0] == 0
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == before


def test_stop_between_result_read_and_checkpoint_commit(sandbox, monkeypatch):
    """STOP arriving after runner's read must still prevent a chess commit."""
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    original_checkpoint = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    code, reply = post("job-result", {**who, "result": {
        "version": 1, "job_id": job_id, "uci": "e2e4",
    }})
    assert code == 200 and reply["state"] == "received_not_applied"

    result_read = threading.Event()
    continue_finalization = threading.Event()
    original_read = WorkerInferenceDelivery.read_arena_result

    def delayed_read(self, worker_id, selected_job):
        proposed = original_read(self, worker_id, selected_job)
        result_read.set()
        if not continue_finalization.wait(timeout=5):
            raise RuntimeError("Timed out waiting to test concurrent STOP")
        return proposed

    monkeypatch.setattr(WorkerInferenceDelivery, "read_arena_result", delayed_read)
    outcome = []

    def finalize_in_background():
        try:
            outcome.append(("success", finalize_one_result(path, WORKER)))
        except Exception as exc:
            outcome.append(("error", exc))

    runner = threading.Thread(target=finalize_in_background)
    runner.start()
    try:
        assert result_read.wait(timeout=5), "Runner never reached result read"
        request_id = WorkerUpdatePause(path).request(WORKER, job_id)
        assert request_id
    finally:
        continue_finalization.set()
        runner.join(timeout=5)

    assert not runner.is_alive(), "Runner remained blocked"
    assert len(outcome) == 1 and outcome[0][0] == "error"
    assert isinstance(outcome[0][1], ValueError)
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == original_checkpoint
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT phase,acknowledged_at FROM worker_update_pause_requests "
            "WHERE worker_id=?", (WORKER,),
        ).fetchone() == ("requested", None)
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == ("running", job_id)
        assert db.execute(
            "SELECT COUNT(*) FROM worker_inference_results WHERE worker_id=?",
            (WORKER,),
        ).fetchone()[0] == 1


def test_stop_fences_coordinator_read_even_for_result_received_before_stop(sandbox):
    """A previously stored legal UCI must not be handed to the runner after STOP."""
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    original = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    response_code, accepted = post("job-result", {**who, "result": {
        "version": 1, "job_id": job_id, "uci": "e2e4"
    }})
    assert response_code == 200 and accepted["state"] == "received_not_applied"
    delivery = WorkerInferenceDelivery(path)
    assert delivery.read_arena_result(WORKER, job_id) == "e2e4"

    # STOP wins over an uncommitted result, including coordinator-side reads.
    stop = WorkerUpdatePause(path)
    request_id = stop.request(WORKER, job_id)
    with pytest.raises(ValueError, match="fenced"):
        delivery.read_arena_result(WORKER, job_id)
    with pytest.raises(ValueError):
        finalize_one_result(path, WORKER)
    stop.acknowledge(WORKER, job_id, request_id,
                     worker_stopped=True, checkpoint_verified=True)
    with pytest.raises(ValueError, match="fenced"):
        delivery.read_arena_result(WORKER, job_id)
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == original
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == ("running", job_id)
        assert db.execute(
            "SELECT result_json FROM worker_inference_results WHERE worker_id=?",
            (WORKER,),
        ).fetchone() is not None  # still durable, but fenced from chess


def test_opt_in_fenced_job_rejects_stale_lease_and_protocol_downgrade(sandbox):
    """A new-generation assignment can never accept an old job's UCI receipt."""
    import secrets

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA, "protocol_version": 4})[1]["state"] == "ready"
    job_id = "fenced_" + secrets.token_hex(12)
    job = {
        "version": 4, "variant": "standard", "job_id": job_id, "fen": chess.STARTING_FEN,
        "model_sha256": MODEL_SHA,
        "legal_moves": sorted(move.uci() for move in chess.Board().legal_moves),
        "max_tokens": 32, "timeout_seconds": 600,
    }
    delivery = WorkerInferenceDelivery(path)
    assert delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR) == job_id
    code, poll = post("job-poll", who)
    assert code == 200
    assert {k:v for k,v in poll["job"].items() if k != "lease_token"} == job
    job = poll["job"]
    lease_token = job["lease_token"]
    original = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)

    def result(version, **fields):
        return post("job-result", {**who, "result": {
            "version": version, "job_id": job_id, "uci": "e2e4", **fields,
        }})[0]

    assert result(1) == 409  # No old-protocol bypass.
    assert result(2, lease_token="0" * 64) == 409
    assert result(2, lease_token=lease_token[:-1] + "g") == 409
    assert result(2, lease_token=lease_token) == 200
    assert result(2, lease_token=lease_token) == 200  # idempotent receipt
    assert delivery.read_arena_result(WORKER, job_id) == "e2e4"
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == original
    assert finalize_one_result(path, WORKER) == "e2e4"
    with pytest.raises(ValueError):
        delivery.submit_inference_result(WORKER, {
            "version": 2, "job_id": job_id, "uci": "e2e4",
            "lease_token": lease_token,
        })


def test_fenced_job_still_rejects_correct_capability_after_stop(sandbox):
    """A matching v4 lease capability never overrides the durable STOP gate."""
    import json
    import secrets
    from remote_worker_checkpoint_verifier import verify_chess_checkpoint
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA, "protocol_version": 4})[1]["state"] == "ready"
    job_id = "fenced_" + secrets.token_hex(12)
    job = {
        "version": 4, "variant": "standard", "job_id": job_id, "fen": chess.STARTING_FEN,
        "model_sha256": MODEL_SHA,
        "legal_moves": sorted(move.uci() for move in chess.Board().legal_moves),
        "max_tokens": 32, "timeout_seconds": 600,
    }
    delivery = WorkerInferenceDelivery(path)
    delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    job = post("job-poll", who)[1]["job"]
    original = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    request_id = WorkerUpdatePause(path).request(WORKER, job_id)
    assert post("job-result", {**who, "result": {
        "version": 2, "job_id": job_id, "uci": "e2e4",
        "lease_token": job["lease_token"],
    }})[0] == 409
    assert post("job-poll", who)[1]["state"] == "blocked"
    assert post("update-pause-poll", who)[1]["instruction"] == {
        "action": "stop_checkpoint", "job_id": job_id, "request_id": request_id,
        "lease_token_sha256": hashlib.sha256(
            job["lease_token"].encode("ascii")
        ).hexdigest(),
    }
    # Retrying STOP never reveals the bearer lease token.
    instruction = post("update-pause-poll", who)[1]["instruction"]
    assert instruction["lease_token_sha256"] != job["lease_token"]
    assert instruction["request_id"] == request_id
    lease_digest = instruction["lease_token_sha256"]

    checkpoint = {"schema_version": 1, "job_id": job_id,
                  "resume_mode": "restart", "payload": {}}
    digest = hashlib.sha256(json.dumps(
        checkpoint, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    pause = WorkerUpdatePause(path)
    with pytest.raises(ValueError, match="native STOP report"):
        pause.acknowledge(WORKER, job_id, request_id, worker_stopped=True,
                          checkpoint_verified=True, lease_token_sha256=lease_digest,
                          checkpoint_sha256=digest)
    assert pause.pending(WORKER)["phase"] == "requested"
    report = {**who, "job_id": job_id, "request_id": request_id, "lease_token": job["lease_token"]}
    for wrong in ({"request_id": "wrong"}, {"lease_token": lease_digest}):
        assert post("native-stop-report", {**report, **wrong})[0] == 409
    assert post("native-stop-report", {**report, "token": "invalid"})[0] == 401
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM worker_native_stop_reports").fetchone() == (0,)
        original_report = None
        for _ in range(2):
            status, reply = post("native-stop-report", report)
            assert status == 200 and reply["state"] == "stop_report_received"
            assert reply["install_allowed"] is False and "lease_token" not in reply
            stored = db.execute("SELECT * FROM worker_native_stop_reports").fetchone()
            assert stored[:4] == (WORKER, job_id, request_id, lease_digest)
            if original_report is not None:
                assert stored == original_report
            original_report = stored
    assert pause.pending(WORKER)["phase"] == "requested"
    for column, wrong, correct in (
        ("job_id", "job_wrong00", job_id),
        ("request_id", "f" * 32 if request_id != "f" * 32 else "e" * 32, request_id),
        ("lease_sha256", "0" * 64 if lease_digest != "0" * 64 else "1" * 64, lease_digest),
    ):
        with sqlite3.connect(path) as db:
            db.execute(f"UPDATE worker_native_stop_reports SET {column}=? WHERE worker_id=?",
                       (wrong, WORKER))
        with pytest.raises(ValueError, match="native STOP report"):
            pause.acknowledge(WORKER, job_id, request_id, worker_stopped=True,
                              checkpoint_verified=True, lease_token_sha256=lease_digest,
                          checkpoint_sha256=digest)
        assert pause.pending(WORKER)["phase"] == "requested"
        with sqlite3.connect(path) as db:
            db.execute(f"UPDATE worker_native_stop_reports SET {column}=? WHERE worker_id=?",
                       (correct, WORKER))
    for evidence in (None, "0" * 64, job["lease_token"]):
        with pytest.raises(ValueError, match="stale or missing lease"):
            pause.acknowledge(WORKER, job_id, request_id, worker_stopped=True,
                              checkpoint_verified=True, lease_token_sha256=evidence,
                              checkpoint_sha256=digest)
    with pytest.raises(ValueError, match="has not stopped"):
        pause.acknowledge(WORKER, job_id, request_id, worker_stopped=False,
                          checkpoint_verified=True, lease_token_sha256=lease_digest,
                          checkpoint_sha256=digest)
    assert post("update-pause-ack", {
        **who, "job_id": job_id, "request_id": request_id,
        "lease_token_sha256": lease_digest,
    })[0] == 404
    assert pause.pending(WORKER)["phase"] == "requested"
    with pytest.raises(ValueError, match="canonical checkpoint digest"):
        pause.acknowledge(WORKER, job_id, request_id, worker_stopped=True,
                          checkpoint_verified=True, lease_token_sha256=lease_digest)

    pause.acknowledge(WORKER, job_id, request_id, worker_stopped=True,
                      checkpoint_verified=True, lease_token_sha256=lease_digest,
                          checkpoint_sha256=digest)
    with sqlite3.connect(path) as db:
        before_retry = db.execute(
            "SELECT phase, acknowledged_at FROM worker_update_pause_requests WHERE worker_id=?",
            (WORKER,),
        ).fetchone()
        assert before_retry[0] == "acknowledged"
        retry = WorkerUpdatePause(path, clock=lambda: before_retry[1] + 1)
        retry.acknowledge(WORKER, job_id, request_id, worker_stopped=True,
                          checkpoint_verified=True, lease_token_sha256=lease_digest,
                          checkpoint_sha256=digest)
        assert db.execute(
            "SELECT phase, acknowledged_at FROM worker_update_pause_requests WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == before_retry
    assert post("update-pause-poll", who)[1]["instruction"] == {"action": "await_reconciliation"}
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == original

    params = dict(
        hold_token="a" * 64,
        checkpoint=checkpoint,
        worker_stopped_verified=True, checkpoint_verifier=verify_chess_checkpoint,
    )

    def assert_blocked(pattern):
        with pytest.raises(ValueError, match=pattern):
            WorkerUpdatePause(path).finalize_verified_pause(WORKER, job_id, request_id, **params)
        assert pause.pending(WORKER)["phase"] == "acknowledged"
        assert pause.read_resume_checkpoint(WORKER) is None
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
                              (WORKER,)).fetchone() == ("running", job_id)
            assert db.execute("SELECT count(*) FROM worker_update_holds").fetchone()[0] == 0

    with pytest.raises(ValueError, match="checkpoint digest differs"):
        pause.acknowledge(WORKER, job_id, request_id, worker_stopped=True,
                          checkpoint_verified=True, lease_token_sha256=lease_digest,
                          checkpoint_sha256="b" * 64)
    changed_checkpoint = dict(checkpoint, resume_mode="resume",
                              payload={"initial_fen": chess.STARTING_FEN,
                                       "moves_uci": [], "current_fen": chess.STARTING_FEN})
    assert verify_chess_checkpoint(changed_checkpoint)
    params["checkpoint"] = changed_checkpoint
    assert_blocked("does not match the v4 STOP acknowledgment")
    params["checkpoint"] = checkpoint

    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM worker_native_stop_reports WHERE worker_id=?", (WORKER,))
    assert_blocked("native STOP report")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO worker_native_stop_reports VALUES (?,?,?,?,?)", original_report)
        db.execute("UPDATE worker_native_stop_reports SET lease_sha256=? WHERE worker_id=?",
                   ("0" * 64 if lease_digest != "0" * 64 else "1" * 64, WORKER))
    assert_blocked("native STOP report")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE worker_native_stop_reports SET lease_sha256=? WHERE worker_id=?",
                   (lease_digest, WORKER))
        old_json = db.execute("SELECT job_json FROM worker_inference_assignments WHERE worker_id=?",
                              (WORKER,)).fetchone()[0]
        changed = dict(job, lease_token="f" * 64 if job["lease_token"] != "f" * 64 else "e" * 64)
        db.execute("UPDATE worker_inference_assignments SET job_json=? WHERE worker_id=?",
                   (json.dumps(changed), WORKER))
    assert_blocked("stale or missing lease")
    with sqlite3.connect(path) as db:
        legacy = dict(job, version=2)
        legacy.pop("lease_token")
        legacy.pop("variant")
        db.execute("UPDATE worker_inference_assignments SET job_json=? WHERE worker_id=?",
                   (json.dumps(legacy), WORKER))
    assert_blocked("stale or missing lease")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE worker_inference_assignments SET job_json=? WHERE worker_id=?",
                   (old_json, WORKER))
    final = WorkerUpdatePause(path).finalize_verified_pause(WORKER, job_id, request_id, **params)
    assert pause.read_resume_checkpoint(WORKER)["sha256"] == final["sha256"]
    assert pause.jobs.validate_update_hold(WORKER, params["hold_token"])
    pause.jobs.release_update_hold(WORKER, params["hold_token"])
    with pytest.raises(ValueError, match="fresh lease"):
        pause.reconcile_resume(
            WORKER, job_id, request_id, checkpoint_sha256=final["sha256"],
            timeout_seconds=60, worker_ready_verified=True,
            resume_accepted_verified=True, checkpoint_verifier=lambda _: True,
        )
    with pytest.raises(ValueError, match="Fenced pause"):
        pause.clear(WORKER, request_id)
    assert pause.read_resume_checkpoint(WORKER)["sha256"] == final["sha256"]
    assert pause.pending(WORKER)["phase"] == "acknowledged"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
                          (WORKER,)).fetchone() == ("unknown", None)
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == original


@pytest.mark.parametrize(("event", "expected"), [
    ("assignment", "f1170e12653b249b642b1feddeef4dd34cf773a80f994c54049df11bca1dbb91"),
    ("started", "9a46c1f099b1d0043e76f2717e427f8fc4f3f3a446d3c0dd79717d3367a579e6"),
    ("stop_claim", "d21590f88ca1ae73bbb4dfe99ee174847c892bc2186b415f5b0a37281b17b031"),
    ("poll", "30cf00c586e90a83871f9a46d3acbe6af134608c8d3963132c5b1d68e14cbe68"),
    ("terminated", "979cdd26ce1095e96ff184abd1be24e72affbfb40f7565dbe72c26d63095ecc5"),
    ("completed", "256730fd4eec5c2258f442085c2fee58c60bf2205ca8658f5a2d9fa765964efc"),
])
def test_stop_observer_wire_matches_android_vectors(event, expected):
    from remote_worker_stop_observer import observation_bytes

    evidence = {"worker_id": "worker_demo", "job_id": "job_demo_1",
                "lease_sha256": "a" * 64, "instance_id": "b" * 32}
    if event == "assignment":
        evidence = {key: evidence[key] for key in ("worker_id", "instance_id")}
    elif event == "terminated":
        evidence["request_id"] = "c" * 32
    elif event == "completed":
        evidence["uci"] = "e2e4"
    assert hashlib.sha256(observation_bytes(event, evidence)).hexdigest() == expected


def _exercise_interrupted_update_http(path, token, monkeypatch, pause, job_id,
                                      request_id, lease_sha, checkpoint_sha, predecessor):
    """Actual existing Worker HTTP boundary, isolated DB, real signed STOP."""
    import worker_backend
    from remote_worker_rate_policy import WorkerRatePolicy
    monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy())
    monkeypatch.setenv("ARENA_AUTH_ORIGIN", "https://arena.example")
    origin = "https://arena.example"
    hold = "c" * 64
    operation = {
        "job_id": job_id, "request_id": request_id, "lease_sha256": lease_sha,
        "checkpoint_sha256": checkpoint_sha, "release_operation_id": "d" * 64,
        "hold_token": hold,
    }
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()

    def update(route, mode, *, nonce=NONCE, **changes):
        data = {**auth(token), "nonce": nonce, "origin": origin, "mode": mode}
        if mode != "interrupted-offer":
            data.update(operation)
        data.update(changes)
        req = request.Request(
            f"http://127.0.0.1:{http.server_port}/api/remote-workers/{route}",
            json.dumps(data).encode(), {"Content-Type": "application/json",
                                       "X-Forwarded-Host": "untrusted.example"}, method="POST",
        )
        try:
            with request.urlopen(req, timeout=4) as response:
                return response.status, json.load(response)
        except error.HTTPError as exc:
            return exc.code, json.load(exc)

    try:
        # Production flag remains false; test only enables it in this process.
        assert worker_backend.INTERRUPTED_UPDATE_ENABLED is False
        assert update("update-resume-status", "interrupted-offer")[0] == 503
        assert update("update-reserve", "interrupted-reserve")[0] == 503
        monkeypatch.setattr(worker_backend, "INTERRUPTED_UPDATE_ENABLED", True)
        with monkeypatch.context() as disabled:
            disabled.delenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED")
            assert update("update-resume-status", "interrupted-offer")[0] == 503
        assert update("update-resume-status", "interrupted-offer", origin="https://untrusted.example")[0] == 400
        assert update("update-resume-status", "interrupted-offer", token="bad")[0] == 401
        assert update("update-resume-status", "interrupted-offer", nonce="bad")[0] == 400
        assert update("update-resume-status", "interrupted-offer", extra=True)[0] == 400
        code, offer = update("update-resume-status", "interrupted-offer")
        stop = {k: operation[k] for k in ("job_id", "request_id", "lease_sha256", "checkpoint_sha256")}
        assert (code, offer) == (200, {
            "authenticated": True, "source": "coordinator", "nonce": NONCE,
            "worker_id": WORKER, "origin": origin, "state": "stop_verified",
            "stop": stop, "install_allowed": False, "resume_available": False,
        })
        assert pause.read_resume_checkpoint(WORKER) is None
        assert not pause.jobs.validate_update_hold(WORKER, hold)
        # A check-only request can never create the missing receipt.
        assert update("update-reserve", "interrupted-check")[0] == 409
        assert update("update-reserve", "interrupted-reserve", checkpoint_sha256="0"*64)[0] == 409
        # Expire after HTTP auth but before the domain transaction.
        original_admit = server.Handler._admit_worker_identity
        with sqlite3.connect(path) as db:
            expires = db.execute("SELECT expires_at FROM worker_tokens WHERE worker_id=?", (WORKER,)).fetchone()[0]
        def expire_after_admission(handler, route, worker_id):
            original_admit(handler, route, worker_id)
            with sqlite3.connect(path) as db:
                db.execute("UPDATE worker_tokens SET expires_at=1 WHERE worker_id=?", (WORKER,))
        with monkeypatch.context() as race:
            race.setattr(server.Handler, "_admit_worker_identity", expire_after_admission)
            assert update("update-reserve", "interrupted-reserve")[0] == 401
        with sqlite3.connect(path) as db:
            db.execute("UPDATE worker_tokens SET expires_at=? WHERE worker_id=?", (expires, WORKER))
            assert db.execute("SELECT COUNT(*) FROM worker_interrupted_update_receipts").fetchone() == (0,)
        code, reply = update("update-reserve", "interrupted-reserve")
        assert code == 200 and set(reply) == {"authenticated", "source", "nonce", "receipt"}
        receipt = reply["receipt"]
        assert receipt == {**stop, "worker_id": WORKER, "origin": origin,
            "release_operation_id": operation["release_operation_id"],
            "hold_sha256": hashlib.sha256(hold.encode()).hexdigest(),
            "created_at_unix_ms": receipt["created_at_unix_ms"],
            "expires_at_unix_ms": receipt["expires_at_unix_ms"],
            "state": "reserved", "install_allowed": False, "resume_available": False}
        assert 299999 <= receipt["expires_at_unix_ms"] - receipt["created_at_unix_ms"] <= 300001
        assert token not in repr(reply) and hold not in repr(reply) and "payload" not in repr(reply)
        assert update("update-reserve", "interrupted-check", nonce="a"*32) == (200, reply | {"nonce":"a"*32})
        assert update("update-reserve", "interrupted-reserve", nonce="b"*32) == (200, reply | {"nonce":"b"*32})
        assert update("update-reserve", "interrupted-check", release_operation_id="e"*64)[0] == 409
        assert update("update-resume-status", "interrupted-offer")[0] == 409
        with pytest.raises(ValueError):
            pause.jobs.assign(WORKER, "another_job_123456", timeout_seconds=30)
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(*) FROM worker_update_holds").fetchone() == (1,)
            assert db.execute("SELECT COUNT(*) FROM worker_interrupted_update_receipts").fetchone() == (1,)
            assert db.execute("SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                              (WORKER,)).fetchone() == ("unknown", None, None)
        assert pause.read_resume_checkpoint(WORKER)["sha256"] == checkpoint_sha
        # Historical state cannot authorize another stage/commit.
        pause.jobs.release_update_hold(WORKER, hold, machine_token=token)
        assert update("update-reserve", "interrupted-check", nonce="c"*32) == (
            200, reply | {"nonce":"c"*32, "receipt":receipt | {"state":"released"}},
        )
        assert not pause.jobs.validate_update_hold(WORKER, hold)
        with pytest.raises(ValueError):
            pause.jobs.assign(WORKER, "another_job_123456", timeout_seconds=30)
        assert pause.read_resume_checkpoint(WORKER)["sha256"] == checkpoint_sha
        assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == predecessor
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=4)


@pytest.mark.parametrize("proof_first", [False, True])
@pytest.mark.parametrize("finalizer", ["legacy", "b1", "b2"])
def test_authoritative_arena_history_is_bound_to_trusted_native_stop(sandbox, monkeypatch, proof_first, finalizer):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from remote_worker_stop_observer import observation_bytes
    from remote_worker_stop_observer_api import ROUTE
    from remote_worker_checkpoint_verifier import verify_chess_checkpoint
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA, "protocol_version": 4})[0] == 200
    job_id = "native_arena_stop_123456"
    board = chess.Board()
    board.push_uci("e2e4")
    predecessor = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    predecessor.update(moves=[{"uci": "e2e4", "fen": board.fen()}], move_times=[0.1],
                       fen=board.fen(), side_to_move="black")
    saved_sha = tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, predecessor)["sha256"]
    job = {
        "version": 4, "variant": "standard", "job_id": job_id, "fen": board.fen(),
        "model_sha256": MODEL_SHA,
        "legal_moves": sorted(move.uci() for move in board.legal_moves),
        "max_tokens": 32, "timeout_seconds": 600,
    }
    delivery = WorkerInferenceDelivery(path)
    binding = (SANDBOX_TOURNAMENT_ID, predecessor["pairing"]["id"], saved_sha)
    with pytest.raises(ValueError, match="does not match"):
        delivery.assign_from_arena(WORKER, job, stop_checkpoint=(binding[0], binding[1] + 1, saved_sha), admission=FIXTURE_SELECTOR)
    changed = dict(predecessor, moves=[{"uci": "e2e5", "fen": board.fen()}])
    changed_sha = tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, changed)["sha256"]
    with pytest.raises(ValueError, match="invalid move history"):
        delivery.assign_from_arena(WORKER, job, stop_checkpoint=(binding[0], binding[1], changed_sha), admission=FIXTURE_SELECTOR)
    assert post("job-poll", who)[1]["state"] != "assigned"
    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, predecessor)
    delivery.assign_from_arena(WORKER, job, stop_checkpoint=binding, admission=FIXTURE_SELECTOR)
    assigned = post("job-poll", who)[1]["job"]
    assert {key: value for key, value in assigned.items() if key != "lease_token"} == job
    lease_token = assigned["lease_token"]
    pause = WorkerUpdatePause(path)
    signer = ec.generate_private_key(ec.SECP256R1())
    other_signer = ec.generate_private_key(ec.SECP256R1())

    def pin(key):
        return key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
        )

    def sign(event, evidence, *, key=signer):
        return key.sign(observation_bytes(event, evidence), ec.ECDSA(hashes.SHA256()))

    started = {
        "worker_id": WORKER, "job_id": job_id, "instance_id": "1" * 32,
        "lease_sha256": hashlib.sha256(lease_token.encode("ascii")).hexdigest(),
    }
    def envelope(event, evidence, *, key=signer):
        return {"event": event, "evidence": evidence, "signature": sign(event, evidence, key=key).hex()}

    start_signature = sign("started", started)
    monkeypatch.delenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", raising=False)
    assert post(ROUTE, envelope("started", started))[0] == 503
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")
    assert post(ROUTE, who)[0] == 400
    assert post(ROUTE, envelope("started", started))[0] == 401
    with pytest.raises(ValueError, match="No pinned STOP supervisor"):
        pause.register_native_stop_execution(started, start_signature)
    pause.pin_native_stop_observer(WORKER, pin(signer))
    pause.pin_native_stop_observer(WORKER, pin(signer))
    with pytest.raises(ValueError, match="already pinned"):
        pause.pin_native_stop_observer(WORKER, pin(other_signer))
    with pytest.raises(ValueError, match="signature mismatch"):
        pause.register_native_stop_execution(started, sign("started", started, key=other_signer))
    wrong_lease = dict(started, lease_sha256="0" * 64)
    with pytest.raises(ValueError, match="no matching Arena lease"):
        pause.register_native_stop_execution(wrong_lease, sign("started", wrong_lease))

    lookup = {name: started[name] for name in ("worker_id", "instance_id")}
    query = envelope("assignment", lookup)
    waiting = (200, {"state": "waiting", "instance_id": lookup["instance_id"]})
    assert post(ROUTE, query) == waiting
    assert post(ROUTE, envelope("started", started))[0] == 409
    offer = {**who, "job_id": job_id, "lease_token": lease_token}
    assert post("native-stop-handoff", {**offer, "token": "invalid"})[0] == 401
    assert post("native-stop-handoff", {**offer, "lease_token": "0" * 64})[0] == 409
    assert post(ROUTE, query) == waiting
    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, changed)
    assert post("native-stop-handoff", offer)[0] == 409
    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, predecessor)
    offered = post("native-stop-handoff", offer)
    assert offered == (200, {"state": "handoff_offered", "job_id": job_id,
                             "lease_sha256": started["lease_sha256"], "authenticated": True,
                             "source": "coordinator", "worker_id": WORKER, "nonce": NONCE})
    assert post("native-stop-handoff", offer) == offered
    expected_assignment = {"state": "assigned", "instance_id": lookup["instance_id"],
                           "job_id": job_id, "model_sha256": MODEL_SHA,
                           "lease_sha256": started["lease_sha256"],
                           "workload": {key: job[key] for key in (
                               "version", "variant", "fen", "legal_moves", "max_tokens", "timeout_seconds",
                           )}}
    assert post(ROUTE, query) == (200, expected_assignment)
    assert lease_token not in repr(expected_assignment)
    assert token not in repr(expected_assignment)
    assert expected_assignment["workload"]["fen"] == board.fen()
    assert post(ROUTE, envelope("assignment", lookup, key=other_signer))[0] == 401
    assert post("job-result", {**who, "result": {
        "version": 2, "job_id": job_id, "uci": "e7e5", "lease_token": lease_token,
    }})[0] == 409
    assert post(ROUTE, envelope("poll", started))[0] == 409
    assert post(ROUTE, envelope("started", started, key=other_signer))[0] == 401
    with monkeypatch.context() as disabled_worker_api:
        disabled_worker_api.setenv("ARENA_PHONE_WORKER_API_ENABLED", "0")
        assert post(ROUTE, envelope("started", started)) == (200, {"state": "registered"})
    pause.register_native_stop_execution(started, sign("started", started))
    assert post(ROUTE, envelope("poll", started)) == (200, {"state": "waiting"})
    assert post(ROUTE, {"event": "poll", "evidence": started, "signature": start_signature.hex()})[0] == 401
    replacement = dict(started, instance_id="2" * 32)
    replacement_lookup = dict(lookup, instance_id="2" * 32)
    assert post(ROUTE, envelope("assignment", replacement_lookup))[0] == 409
    assert post(ROUTE, query) == (200, expected_assignment)
    with pytest.raises(ValueError, match="cannot replace"):
        pause.register_native_stop_execution(replacement, sign("started", replacement))

    request_id = pause.request(WORKER, job_id)
    terminated = dict(started, request_id=request_id)
    assert post("native-stop-handoff", offer)[0] == 409
    assert post(ROUTE, query) == waiting
    assert post(ROUTE, envelope("poll", started)) == (200, {"state": "stop_requested", "request_id": request_id})
    assert post(ROUTE, envelope("poll", replacement))[0] == 409
    assert post(ROUTE, envelope("started", started)) == (200, {"state": "registered"})
    with pytest.raises(ValueError, match="cannot register after STOP"):
        pause.register_native_stop_execution(replacement, sign("started", replacement))
    stop_signature = sign("terminated", terminated)
    stop_envelope = {"event": "terminated", "evidence": terminated, "signature": stop_signature.hex()}
    report = {**who, "job_id": job_id, "request_id": request_id, "lease_token": lease_token}
    no_proof = {"state": "no_supervised_stop_proof", "authenticated": True,
                "source": "coordinator", "worker_id": WORKER, "nonce": NONCE}
    assert post("native-stop-proof-poll", who) == (200, no_proof)
    assert post("native-stop-proof-poll", {**who, "token": "invalid"})[0] == 401
    if proof_first:
        assert post(ROUTE, stop_envelope) == (202, {"state": "proof_received"})
        assert post(ROUTE, stop_envelope) == (202, {"state": "proof_received"})
    else:
        assert post("native-stop-report", report)[0] == 200
        assert post("native-stop-proof-poll", who) == (200, no_proof)
    assert pause.pending(WORKER)["phase"] == "requested"
    assert pause.read_resume_checkpoint(WORKER) is None
    expected_checkpoint = {
        "schema_version": 1, "job_id": job_id, "resume_mode": "resume",
        "payload": {"initial_fen": chess.STARTING_FEN, "moves_uci": ["e2e4"],
                    "current_fen": board.fen()},
    }
    digest = hashlib.sha256(json.dumps(expected_checkpoint, sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    with pytest.raises(ValueError, match="Arena-bound STOP requires coordinator checkpoint verification"):
        pause.acknowledge(WORKER, job_id, request_id, worker_stopped=True,
                          checkpoint_verified=True, checkpoint_sha256=digest,
                          lease_token_sha256=started["lease_sha256"])
    assert pause.pending(WORKER)["phase"] == "requested"
    b1 = dict(machine_token=token, origin="https://arena.example", lease_sha256=started["lease_sha256"],
              checkpoint_sha256=digest, release_operation_id="d"*64, hold_token="c"*64)
    with pytest.raises(ValueError, match="Exact supervised STOP ACK required"):
        pause.finalize_supervised_update(WORKER, job_id, request_id, **b1)
    assert pause.read_resume_checkpoint(WORKER) is None
    with pytest.raises(ValueError, match="Exact supervised STOP ACK required"):
        pause.read_interrupted_update_offer(WORKER, machine_token=token)

    for changes in ({"lease_sha256": "0" * 64}, {"instance_id": replacement["instance_id"]},
                    {"job_id": "wrong_job_id"}, {"request_id": "2" * 32}):
        bad = terminated | changes
        with pytest.raises(ValueError, match="no matching execution|Stale pause acknowledgment"):
            pause.acknowledge_native_stop_from_arena(bad, sign("terminated", bad))
    with pytest.raises(ValueError, match="signature mismatch"):
        pause.acknowledge_native_stop_from_arena(terminated, sign("terminated", terminated, key=other_signer))
    with pytest.raises(ValueError, match="signature mismatch"):
        pause.acknowledge_native_stop_from_arena(terminated, start_signature)

    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, changed)
    if proof_first:
        assert post("native-stop-proof-poll", who)[0] == 409
    with pytest.raises(ValueError, match="predecessor changed"):
        pause.acknowledge_native_stop_from_arena(terminated, stop_signature)
    assert pause.pending(WORKER)["phase"] == "requested"
    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, predecessor)

    def simulate_failure_after_evidence_write(db, *_):
        assert db.execute("SELECT request_id FROM worker_native_stop_executions").fetchone() == (request_id,)
        raise RuntimeError("interruption before ACK")

    with monkeypatch.context() as patch:
        patch.setattr(pause, "_acknowledge_in_transaction", simulate_failure_after_evidence_write)
        with pytest.raises(RuntimeError, match="interruption before ACK"):
            if proof_first:
                pause.record_native_stop(WORKER, job_id, request_id, lease_token, token)
            else:
                pause.acknowledge_native_stop_from_arena(terminated, stop_signature)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT request_id,terminated_signature FROM worker_native_stop_executions").fetchone() == (None, None)
        assert db.execute("SELECT COUNT(*) FROM worker_native_stop_receipts").fetchone() == (int(not proof_first),)
        assert db.execute("SELECT COUNT(*) FROM worker_native_stop_pending_proofs").fetchone() == (int(proof_first),)
    assert pause.pending(WORKER)["phase"] == "requested"

    assert post(ROUTE, envelope("terminated", terminated, key=other_signer))[0] == 401
    expected_ack = (200, {"state": "acknowledged", "checkpoint_sha256": digest})
    if proof_first:
        assert post("native-stop-proof-poll", who) == (200, {
            **no_proof, "state": "supervised_stop_verified", "job_id": job_id,
            "request_id": request_id, "lease_token": lease_token,
            "lease_sha256": started["lease_sha256"], "checkpoint_sha256": digest,
        })
        assert post("native-stop-report", report)[0] == 200
        assert pause.pending(WORKER)["phase"] == "acknowledged"
        assert post("native-stop-proof-poll", who) == (200, no_proof)
    assert post(ROUTE, stop_envelope) == expected_ack
    handoff_status = {**who, "job_id": job_id, "lease_sha256": started["lease_sha256"]}
    termination_status = (200, {"authenticated": True, "source": "coordinator", "nonce": NONCE,
        "worker_id": WORKER, "job_id": job_id, "lease_sha256": started["lease_sha256"],
        "state": "handoff_terminated", "evidence_event": "terminated"})
    assert post("native-stop-handoff-status", handoff_status) == termination_status
    assert post(ROUTE, stop_envelope) == expected_ack
    assert post(ROUTE, envelope("poll", started))[0] == 409
    assert WorkerUpdatePause(path).acknowledge_native_stop_from_arena(
        terminated, sign("terminated", terminated),
    ) == digest
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT request_id,checkpoint_sha256,terminated_signature FROM worker_native_stop_executions"
        ).fetchone() == (request_id, digest, stop_signature)
    assert pause.pending(WORKER)["phase"] == "acknowledged"
    assert pause.read_resume_checkpoint(WORKER) is None
    assert post("job-result", {**who, "result": {
        "version": 2, "job_id": job_id, "uci": "e7e5", "lease_token": lease_token,
    }})[0] == 409
    if finalizer == "b2":
        _exercise_interrupted_update_http(path, token, monkeypatch, pause, job_id,
                                          request_id, started["lease_sha256"], digest, predecessor)
        return
    finalize_args = {
        "hold_token": "c" * 64, "checkpoint": expected_checkpoint,
        "worker_stopped_verified": True, "checkpoint_verifier": verify_chess_checkpoint,
    }
    def finalize():
        if finalizer == "b1":
            return pause.finalize_supervised_update(WORKER, job_id, request_id, **b1)
        return pause.finalize_verified_pause(WORKER, job_id, request_id, **finalize_args)
    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, dict(predecessor, annotation="changed"))
    with pytest.raises(ValueError, match="predecessor changed"):
        finalize()
    assert pause.read_resume_checkpoint(WORKER) is None
    assert not pause.jobs.validate_update_hold(WORKER, "c" * 64)
    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, predecessor)
    if finalizer == "b1":
        # The durable ACK alone cannot replace independently signed evidence.
        with sqlite3.connect(path) as db:
            db.execute("UPDATE worker_native_stop_executions SET terminated_signature=?", (b"invalid!",))
        with pytest.raises(ValueError):
            finalize()
        with sqlite3.connect(path) as db:
            db.execute("UPDATE worker_native_stop_executions SET terminated_signature=?", (stop_signature,))
        for key, invalid in (("lease_sha256", "9"*64), ("checkpoint_sha256", "8"*64)):
            with pytest.raises(ValueError):
                pause.finalize_supervised_update(WORKER, job_id, request_id, **(b1 | {key: invalid}))
        with pytest.raises(PermissionError):
            pause.finalize_supervised_update(WORKER, job_id, request_id, **(b1 | {"machine_token": "bad"}))
        # Abort after all shared finalization writes but before receipt COMMIT.
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TRIGGER abort_b1_receipt BEFORE INSERT ON worker_interrupted_update_receipts
                          BEGIN SELECT RAISE(ABORT, 'synthetic receipt failure'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="synthetic receipt failure"):
            finalize()
        assert pause.read_resume_checkpoint(WORKER) is None
        assert not pause.jobs.validate_update_hold(WORKER, "c"*64)
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT state FROM worker_job_safety WHERE worker_id=?", (WORKER,)).fetchone() == ("running",)
            assert db.execute("SELECT COUNT(*) FROM worker_interrupted_update_receipts").fetchone() == (0,)
            db.execute("DROP TRIGGER abort_b1_receipt")
    if finalizer == "b1":
        from concurrent.futures import ThreadPoolExecutor
        rendezvous = threading.Barrier(2)
        def racing_finalize():
            contender = WorkerUpdatePause(path)
            rendezvous.wait(timeout=5)
            return contender.finalize_supervised_update(WORKER, job_id, request_id, **b1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = [pool.submit(racing_finalize) for _ in range(2)]
            final = first.result(timeout=15)
            assert second.result(timeout=15) == final
    else:
        final = finalize()
    if finalizer == "b1":
        assert final["state"] == "reserved" and final["install_allowed"] is False
        assert final["resume_available"] is False
        assert final["checkpoint_sha256"] == digest
        assert final["expires_at"] - final["created_at"] == 300
        assert token not in repr(final) and b1["hold_token"] not in repr(final)
        assert WorkerUpdatePause(path).finalize_supervised_update(WORKER, job_id, request_id, **b1) == final
        for key, invalid in (("origin", "https://other.example"), ("release_operation_id", "e"*64),
                             ("hold_token", "f"*64), ("checkpoint_sha256", "8"*64)):
            with pytest.raises(ValueError, match="identity differs"):
                pause.finalize_supervised_update(WORKER, job_id, request_id, **(b1 | {key: invalid}))
        with sqlite3.connect(path) as db:
            db.execute("UPDATE worker_update_resume SET checkpoint_sha256=?", ("0"*64,))
        with pytest.raises(ValueError, match="Corrupted durable resume checkpoint"):
            finalize()
        with sqlite3.connect(path) as db:
            db.execute("UPDATE worker_update_resume SET checkpoint_sha256=?", (digest,))
        tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, dict(predecessor, annotation="changed after finalization"))
        with pytest.raises(ValueError, match="predecessor changed"):
            finalize()
        tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, predecessor)
        expired = WorkerUpdatePause(path, clock=lambda: final["expires_at"])
        assert expired.finalize_supervised_update(WORKER, job_id, request_id, **b1) == (final | {"state": "expired"})
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(*) FROM worker_update_holds").fetchone() == (1,)
            assert db.execute("SELECT COUNT(*) FROM worker_interrupted_update_receipts").fetchone() == (1,)
        # Historical receipt is not a new reservation and does not restore idle.
        pause.jobs.release_update_hold(WORKER, b1["hold_token"], machine_token=token)
        assert WorkerUpdatePause(path).finalize_supervised_update(WORKER, job_id, request_id, **b1) == (final | {"state": "released"})
        assert not pause.jobs.validate_update_hold(WORKER, b1["hold_token"])
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(*) FROM worker_idle_update_recovery").fetchone() == (0,)
        new_token = WorkerTokenStore(path).issue(WORKER)
        with pytest.raises(PermissionError):
            pause.finalize_supervised_update(WORKER, job_id, request_id, **b1)
        assert pause.finalize_supervised_update(WORKER, job_id, request_id, **(b1 | {"machine_token": new_token})) == (final | {"state": "released"})
    else:
        assert pause.jobs.validate_update_hold(WORKER, "c" * 64)
    assert pause.read_resume_checkpoint(WORKER)["sha256"] == digest
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == predecessor
    if finalizer == "legacy":
        assert post("native-stop-handoff-status", handoff_status) == termination_status
    assert post(ROUTE, stop_envelope) == expected_ack
    wrong_request = dict(terminated, request_id="2" * 32)
    with pytest.raises(ValueError, match="request differs"):
        pause.acknowledge_native_stop_from_arena(wrong_request, sign("terminated", wrong_request))



@pytest.mark.parametrize("stop_phase", [
    "before_register", "before_receipt", "stop2_first", "stop_only_corrupt",
    "after_receipt", "apply", "corrupt_completion", "corrupt_pending",
])
def test_supervised_result_requires_exact_observer_and_preserves_stop_fence(sandbox, monkeypatch, stop_phase):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from remote_worker_stop_observer import observation_bytes
    from remote_worker_stop_observer_api import ROUTE
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")
    assert post("ready", {**who, "model_sha256": MODEL_SHA, "protocol_version": 4})[0] == 200
    previous = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    digest = tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, previous)["sha256"]
    board = chess.Board(previous["fen"])
    job = {
        "version": 4, "variant": "standard", "job_id": "supervised_result_123456",
        "fen": board.fen(), "model_sha256": MODEL_SHA,
        "legal_moves": sorted(move.uci() for move in board.legal_moves),
        "max_tokens": 16, "timeout_seconds": 600,
    }
    delivery = WorkerInferenceDelivery(path)
    delivery.assign_from_arena(WORKER, job, stop_checkpoint=(
        SANDBOX_TOURNAMENT_ID, previous["pairing"]["id"], digest,
    ), admission=FIXTURE_SELECTOR)
    assigned = post("job-poll", who)[1]["job"]
    lease = assigned["lease_token"]
    pause = WorkerUpdatePause(path)
    signer = ec.generate_private_key(ec.SECP256R1())
    wrong_signer = ec.generate_private_key(ec.SECP256R1())
    pause.pin_native_stop_observer(WORKER, signer.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    ))
    identity = {"worker_id": WORKER, "job_id": job["job_id"], "instance_id": "3" * 32,
                "lease_sha256": hashlib.sha256(lease.encode("ascii")).hexdigest()}
    completed = {**identity, "uci": "e2e4"}

    def send(event, evidence, *, key=signer):
        signature = key.sign(observation_bytes(event, evidence), ec.ECDSA(hashes.SHA256()))
        return post(ROUTE, {"event": event, "evidence": evidence, "signature": signature.hex()})

    status = {**who, "job_id": job["job_id"], "lease_sha256": identity["lease_sha256"]}
    pending_status = {"authenticated": True, "source": "coordinator", "nonce": NONCE,
                      "worker_id": WORKER, "job_id": job["job_id"],
                      "lease_sha256": identity["lease_sha256"], "state": "handoff_pending"}
    terminal_status = dict(pending_status, state="handoff_terminated", evidence_event="completed")
    assert post("native-stop-handoff-status", status) == (200, pending_status)
    assert post("native-stop-handoff-status", dict(status, token="invalid"))[0] == 401
    assert post("native-stop-handoff-status", dict(status, lease_token=lease))[0] == 400
    assert post("native-stop-handoff", {**who, "job_id": job["job_id"], "lease_token": lease})[0] == 200
    assert send("completed", completed)[0] == 409
    assert send("stop_claim", identity)[0] == 409
    if stop_phase == "before_register":
        request_id = pause.request(WORKER, job["job_id"])
        assert send("started", identity)[0] == 409
        assert send("stop_claim", identity, key=wrong_signer)[0] == 401
        assert send("stop_claim", {**identity, "lease_sha256": "0"*64})[0] == 409
        assert send("stop_claim", identity)[0] == 200
        assert send("stop_claim", identity)[0] == 200
        assert send("stop_claim", {**identity, "instance_id": "4"*32})[0] == 409
        assert send("poll", identity)[1]["request_id"] == request_id
        assert send("terminated", {**identity, "request_id": request_id})[0] == 202
        assert post("native-stop-handoff-status", status)[1]["state"] == "handoff_registered"
        assert post("native-stop-proof-poll", who)[1]["state"] == "supervised_stop_verified"
        report = {**who, "job_id": job["job_id"], "request_id": request_id, "lease_token": lease}
        assert post("native-stop-report", report)[0] == 200
        assert pause.pending(WORKER)["phase"] == "acknowledged"
        assert post("native-stop-handoff-status", status) == (200, dict(terminal_status, evidence_event="terminated"))
        assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == previous
        return
    assert send("started", identity)[0] == 200
    assert post("native-stop-handoff-status", status) == (200, dict(pending_status, state="handoff_registered"))
    assert send("completed", completed, key=wrong_signer)[0] == 401
    assert send("completed", {**completed, "instance_id": "4" * 32})[0] == 409
    assert send("completed", {**completed, "lease_sha256": "0" * 64})[0] == 409
    assert send("completed", {**completed, "uci": "e2e5"})[0] == 409
    assert post("job-result", {**who, "result": {
        "version": 2, "job_id": job["job_id"], "uci": "e2e4", "lease_token": lease,
    }})[0] == 409
    changed = dict(previous, annotation="changed after assignment")
    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, changed)
    assert send("completed", completed)[0] == 409
    tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, previous)
    if stop_phase in ("before_receipt", "stop2_first", "stop_only_corrupt"):
        # Simulate the companion's fsynced journal before STOP, then restart.
        # Replay the exact original signed envelope, not a newly invented proof.
        envelope = {"event": "completed", "evidence": completed,
                    "signature": signer.sign(observation_bytes("completed", completed),
                                             ec.ECDSA(hashes.SHA256())).hex()}
        journal = path.parent / "completed-proof.json"
        journal.write_text(json.dumps(envelope))
        request_id = pause.request(WORKER, job["job_id"])
        pause = WorkerUpdatePause(path)
        assert pause.request(WORKER, job["job_id"]) == request_id
        report = {**who, "job_id": job["job_id"], "request_id": request_id, "lease_token": lease}
        if stop_phase == "stop2_first":
            assert post("native-stop-report", report)[0] == 200
        assert pause.pending(WORKER)["phase"] == "requested"
        assert send("completed", completed, key=wrong_signer)[0] == 401
        assert send("completed", {**completed, "instance_id": "4"*32})[0] == 409
        assert send("completed", {**completed, "lease_sha256": "0"*64})[0] == 409
        assert send("completed", {**completed, "uci": "e2e5"})[0] == 409
        tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, changed)
        assert post(ROUTE, json.loads(journal.read_text()))[0] == 409
        tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, previous)
        code, reply = post(ROUTE, json.loads(journal.read_text()))
        assert code == 200
        assert reply == {"state": "stop_proof_recorded", "job_id": job["job_id"],
                         "lease_sha256": identity["lease_sha256"], "request_id": request_id,
                         "checkpoint_sha256": reply["checkpoint_sha256"]}
        assert len(reply["checkpoint_sha256"]) == 64
        pause = WorkerUpdatePause(path)
        assert post(ROUTE, json.loads(journal.read_text())) == (200, reply)
        assert send("completed", {**completed, "uci": "d2d4"})[0] == 409
        assert post("job-result", {**who, "result": {
            "version": 2, "job_id": job["job_id"], "uci": "e2e4", "lease_token": lease,
        }})[0] == 409
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(*) FROM worker_inference_results").fetchone() == (0,)
            assert db.execute("SELECT uci,signature,stop_only_request_id FROM worker_native_stop_completed_results"
                              ).fetchone() == ("e2e4", bytes.fromhex(envelope["signature"]), request_id)
        if stop_phase != "stop2_first":
            assert pause.pending(WORKER)["phase"] == "requested"
            assert post("native-stop-handoff-status", status)[1]["state"] == "handoff_registered"
            proof = post("native-stop-proof-poll", who)
            assert proof[0] == 200 and proof[1]["state"] == "supervised_stop_verified"
            assert proof[1]["checkpoint_sha256"] == reply["checkpoint_sha256"]
            if stop_phase == "stop_only_corrupt":
                with sqlite3.connect(path) as db:
                    db.execute("UPDATE worker_native_stop_completed_results SET signature=?", (b"invalid!",))
                assert post("native-stop-proof-poll", who)[0] == 409
                assert post(ROUTE, json.loads(journal.read_text()))[0] == 409
                assert post("native-stop-report", report)[0] == 200
                assert pause.pending(WORKER)["phase"] == "requested"
                return
            assert post("native-stop-report", report)[0] == 200
        assert post("native-stop-report", report)[0] == 200
        assert pause.pending(WORKER)["phase"] == "acknowledged"
        assert post(ROUTE, json.loads(journal.read_text())) == (200, reply)
        assert post("native-stop-handoff-status", status) == (200, terminal_status)
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(*) FROM worker_inference_results").fetchone() == (0,)
            assert db.execute("SELECT COUNT(*) FROM worker_native_stop_pending_proofs").fetchone() == (0,)
            assert db.execute("SELECT termination_evidence_event,request_id FROM worker_native_stop_executions"
                              ).fetchone() == ("completed", request_id)
        assert pause.read_resume_checkpoint(WORKER) is None
        assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == previous
        from remote_worker_checkpoint_verifier import verify_chess_checkpoint
        with sqlite3.connect(path) as db:
            db.execute("BEGIN")
            checkpoint = pause._bound_arena_checkpoint(db, WORKER, job["job_id"])
        args = dict(hold_token="c"*64, checkpoint=checkpoint, worker_stopped_verified=True,
                    checkpoint_verifier=verify_chess_checkpoint)
        tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, changed)
        with pytest.raises(ValueError, match="predecessor changed"):
            pause.finalize_verified_pause(WORKER, job["job_id"], request_id, **args)
        assert pause.read_resume_checkpoint(WORKER) is None
        tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, previous)
        b1 = dict(machine_token=token, origin="https://arena.example", lease_sha256=identity["lease_sha256"],
                  checkpoint_sha256=reply["checkpoint_sha256"], release_operation_id="d"*64, hold_token="c"*64)
        assert pause.read_interrupted_update_offer(WORKER, machine_token=token) == {
            "job_id": job["job_id"], "request_id": request_id,
            "lease_sha256": b1["lease_sha256"], "checkpoint_sha256": b1["checkpoint_sha256"],
        }
        final = pause.finalize_supervised_update(WORKER, job["job_id"], request_id, **b1)
        assert final["checkpoint_sha256"] == reply["checkpoint_sha256"]
        assert final["state"] == "reserved" and final["install_allowed"] is False
        assert WorkerUpdatePause(path).finalize_supervised_update(WORKER, job["job_id"], request_id, **b1) == final
        assert post(ROUTE, json.loads(journal.read_text())) == (200, reply)
        assert post("native-stop-handoff-status", status) == (200, terminal_status)
        assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == previous
        WorkerTokenStore(path).revoke(WORKER)
        assert post(ROUTE, json.loads(journal.read_text()))[0] == 409
        return
    else:
        assert send("completed", completed) == (200, {"state": "received_not_applied", "job_id": job["job_id"]})
        assert send("completed", completed) == (200, {"state": "already_received", "job_id": job["job_id"]})
        assert post("native-stop-handoff-status", status) == (200, terminal_status)
        for key, invalid in (("job_id", "wrong_job_id"), ("lease_sha256", "0" * 64)):
            code, reply = post("native-stop-handoff-status", {**status, key: invalid})
            assert code == 200 and reply["state"] == "handoff_pending"
        assert send("completed", {**completed, "uci": "d2d4"})[0] == 409
        assert delivery.read_arena_result(WORKER, job["job_id"]) == "e2e4"
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT uci FROM worker_native_stop_completed_results").fetchone() == ("e2e4",)
            assert db.execute("SELECT state FROM worker_job_safety WHERE worker_id=?", (WORKER,)).fetchone() == ("running",)
        assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == previous
        if stop_phase == "apply":
            assert finalize_one_result(path, WORKER) == "e2e4"
            assert send("completed", completed)[0] == 409
            # Cleanup proof remains exact and authenticated after Arena applies
            # the result and deletes the live assignment.
            assert post("native-stop-handoff-status", status) == (200, terminal_status)
            return
        if stop_phase == "corrupt_completion":
            with sqlite3.connect(path) as db:
                db.execute("UPDATE worker_native_stop_completed_results SET signature=?", (b"invalid!",))
            assert post("native-stop-handoff-status", status)[0] == 409
        request_id = pause.request(WORKER, job["job_id"])
        replay_code, replay = send("completed", completed)
        if stop_phase == "corrupt_completion":
            assert replay_code == 409
        else:
            assert replay_code == 200 and replay["state"] == "stop_proof_recorded"
            assert replay["request_id"] == request_id
        with pytest.raises(ValueError, match="fenced"):
            delivery.read_arena_result(WORKER, job["job_id"])
        # The supervisor may already be gone. A durable, valid planned-exit
        # signature is independently sufficient termination evidence, but
        # cannot fabricate the request-specific Worker receipt.
        assert pause.pending(WORKER)["phase"] == "requested"
        proof = post("native-stop-proof-poll", who)
        assert proof[0] == 200
        if stop_phase == "corrupt_completion":
            assert proof[1]["state"] == "no_supervised_stop_proof"
        else:
            assert proof[1]["state"] == "supervised_stop_verified"
            assert proof[1]["request_id"] == request_id
            assert proof[1]["lease_sha256"] == identity["lease_sha256"]
            with sqlite3.connect(path) as db:
                assert db.execute("SELECT evidence_event FROM worker_native_stop_pending_proofs").fetchone() == ("completed",)
        if stop_phase == "corrupt_pending":
            with sqlite3.connect(path) as db:
                db.execute("UPDATE worker_native_stop_pending_proofs SET signature=?", (b"invalid!",))
            assert post("native-stop-proof-poll", who)[0] == 409
        # Reconstruct the coordinator after committing the request; no live
        # supervisor process or new execution is required for this recovery.
        pause = WorkerUpdatePause(path)
        assert pause.request(WORKER, job["job_id"]) == request_id
        report = {**who, "job_id": job["job_id"], "request_id": request_id, "lease_token": lease}
        assert post("native-stop-report", report)[0] == 200
        assert post("native-stop-report", report)[0] == 200
        if stop_phase == "after_receipt":
            assert pause.pending(WORKER)["phase"] == "acknowledged"
            with sqlite3.connect(path) as db:
                assert db.execute(
                    "SELECT termination_evidence_event,request_id FROM worker_native_stop_executions"
                ).fetchone() == ("completed", request_id)
                assert db.execute("SELECT COUNT(*) FROM worker_native_stop_pending_proofs").fetchone() == (0,)
            assert pause.read_resume_checkpoint(WORKER) is None
            assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == previous
            with sqlite3.connect(path) as db:
                checkpoint_sha = db.execute("SELECT checkpoint_sha256 FROM worker_native_stop_executions").fetchone()[0]
            b1 = dict(machine_token=token, origin="https://arena.example", lease_sha256=identity["lease_sha256"],
                      checkpoint_sha256=checkpoint_sha, release_operation_id="d"*64, hold_token="c"*64)
            assert pause.read_interrupted_update_offer(WORKER, machine_token=token) == {
                "job_id": job["job_id"], "request_id": request_id,
                "lease_sha256": b1["lease_sha256"], "checkpoint_sha256": b1["checkpoint_sha256"],
            }
            final = pause.finalize_supervised_update(WORKER, job["job_id"], request_id, **b1)
            assert final["state"] == "reserved" and final["resume_available"] is False
            assert WorkerUpdatePause(path).finalize_supervised_update(WORKER, job["job_id"], request_id, **b1) == final
            return
    # No valid evidence means no ACK, even after an ordinary Worker receipt.
    assert pause.pending(WORKER)["phase"] == "requested"
    assert pause.read_resume_checkpoint(WORKER) is None
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == previous


def test_stop_poll_works_before_inference_schema_exists(sandbox, tmp_path, monkeypatch):
    from remote_worker_jobs import DurableWorkerJobs
    from remote_worker_update_pause import WorkerUpdatePause

    _, _, post = sandbox
    legacy_db = tmp_path / "legacy.sqlite3"
    token = WorkerTokenStore(legacy_db).issue(WORKER, ttl_seconds=600)
    monkeypatch.setattr(server, "DB", legacy_db)
    who = auth(token)
    code, reply = post("update-pause-poll", who)
    assert code == 200
    assert reply["instruction"] == {"action": "none"}

    job_id = "legacy_job_123456"
    DurableWorkerJobs(legacy_db)
    confirm_network_readiness(legacy_db, WORKER, token)
    DurableWorkerJobs(legacy_db).assign(WORKER, job_id, timeout_seconds=60)
    pause = WorkerUpdatePause(legacy_db)
    request_id = pause.request(WORKER, job_id)
    code, reply = post("update-pause-poll", who)
    assert code == 200
    assert reply["instruction"] == {
        "action": "stop_checkpoint", "job_id": job_id, "request_id": request_id,
    }
    assert reply["install_allowed"] is False
    assert pause.pending(WORKER)["phase"] == "requested"
    with sqlite3.connect(legacy_db) as db:
        assert db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name = 'worker_inference_assignments'"
        ).fetchone() is None


def test_coordinator_stop_retry_reuses_request_without_faking_ack(sandbox):
    """Lost STOP response can be retried without minting a new STOP generation."""
    from remote_worker_update_pause import WorkerUpdatePause

    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[1]["state"] == "ready"
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    first = WorkerUpdatePause(path).request(WORKER, job_id)
    # Independent coordinator instance simulates a restart after losing reply.
    retry = WorkerUpdatePause(path)
    assert retry.request(WORKER, job_id) == first
    assert retry.request(WORKER, job_id) == first
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM worker_update_pause_requests WHERE worker_id=?",
            (WORKER,),
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT phase,acknowledged_at FROM worker_update_pause_requests "
            "WHERE worker_id=?", (WORKER,),
        ).fetchone() == ("requested", None)
        assert db.execute(
            "SELECT state,job_id FROM worker_job_safety WHERE worker_id=?",
            (WORKER,),
        ).fetchone() == ("running", job_id)
    for _ in range(2):
        assert post("update-pause-poll", who)[1]["instruction"] == {
            "action": "stop_checkpoint", "job_id": job_id, "request_id": first,
        }
    with pytest.raises(ValueError):
        retry.request(WORKER, "another_job_123456")
    retry.acknowledge(WORKER, job_id, first,
                      worker_stopped=True, checkpoint_verified=True)
    with pytest.raises(ValueError, match="another state"):
        retry.request(WORKER, job_id)
    assert post("job-poll", who)[1]["state"] == "blocked"

def test_native_stop_recovery_read_only(sandbox):
    from concurrent.futures import ThreadPoolExecutor
    from remote_worker_update_pause import WorkerUpdatePause
    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA, "protocol_version": 4})[0] == 200
    job_id = "recovery_" + "1" * 24
    WorkerInferenceDelivery(path).assign_from_arena(WORKER, {
        "version": 4, "variant": "standard", "job_id": job_id, "fen": chess.STARTING_FEN,
        "model_sha256": MODEL_SHA, "legal_moves": sorted(m.uci() for m in chess.Board().legal_moves),
        "max_tokens": 32, "timeout_seconds": 600,
    }, admission=FIXTURE_SELECTOR)
    job = post("job-poll", who)[1]["job"]
    pause = WorkerUpdatePause(path)
    report = dict(who, job_id=job_id, request_id=pause.request(WORKER, job_id),
                  lease_token=job["lease_token"])
    def snapshot():
        with sqlite3.connect(path) as db:
            return tuple(db.iterdump())
    before = snapshot()
    route = "native-stop-recovery"
    expected = dict(authenticated=True, source="coordinator", worker_id=WORKER, nonce=NONCE,
                    state="stop_recovery_validated", job_id=job_id, request_id=report["request_id"],
                    install_allowed=False, dispatch_allowed=False)
    assert post(route, report) == (200, expected)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: post(route, report), range(4))) == [(200, expected)] * 4
    for wrong in (dict(job_id="wrong_job"), dict(request_id="f"*32), dict(lease_token="0"*64)):
        assert post(route, dict(report, **wrong))[0] == 409
    assert post(route, dict(report, token="invalid"))[0] == 401
    assert post(route, dict(report, worker_id="other_worker"))[0] == 401
    assert snapshot() == before
    args = (path, WORKER, job_id, report["request_id"], report["lease_token"], token)
    with pytest.raises(PermissionError):
        WorkerUpdatePause.validate_native_stop(*args, clock=lambda: pause.clock()+601)
    assert snapshot() == before
    receipt = dict(expected, state="stop_report_received",
                   lease_sha256=hashlib.sha256(report["lease_token"].encode()).hexdigest())
    # Inject a write failure: neither the live evidence nor the receipt may survive.
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TRIGGER fail_receipt BEFORE INSERT ON worker_native_stop_receipts
                   BEGIN SELECT RAISE(ABORT, 'test failure'); END""")
    failed = snapshot()
    assert post("native-stop-report", report)[0] == 500
    assert snapshot() == failed
    with sqlite3.connect(path) as db:
        db.execute("DROP TRIGGER fail_receipt")
    # Concurrent identical reports all get the same committed evidence.
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: post("native-stop-report", report), range(4))) == [(200, receipt)] * 4
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM worker_native_stop_receipts").fetchone() == (1,)
        assert db.execute("SELECT phase FROM worker_update_pause_requests").fetchone() == ("requested",)
    WorkerUpdatePause(path)
    after = snapshot()
    assert post(route, report) == (200, receipt)
    assert post("native-stop-report", dict(report, nonce="b"*32)) == (200, dict(receipt, nonce="b"*32))
    assert snapshot() == after
    # An authenticated different worker cannot claim another worker's receipt.
    other = "android_other_12345678"
    other_token = WorkerTokenStore(path).issue(other)
    for endpoint in (route, "native-stop-report"):
        assert post(endpoint, dict(report, worker_id=other, token=other_token))[0] == 409
        assert post(endpoint, dict(report, token="invalid"))[0] == 401
    pause.acknowledge(WORKER, job_id, report["request_id"], worker_stopped=True,
                      checkpoint_verified=True, lease_token_sha256=receipt["lease_sha256"],
                      checkpoint_sha256="a" * 64)
    acknowledged = snapshot()
    assert post("native-stop-report", report) == (200, receipt)
    assert post(route, report) == (200, receipt)
    assert snapshot() == acknowledged
    old_report = dict(report)
    # Change the authoritative generation, not merely the submitted token.
    with sqlite3.connect(path) as db:
        raw = db.execute("SELECT job_json FROM worker_inference_assignments WHERE worker_id=?", (WORKER,)).fetchone()[0]
        changed = dict(json.loads(raw), lease_token="e"*64)
        db.execute("UPDATE worker_inference_assignments SET job_json=? WHERE worker_id=?", (json.dumps(changed), WORKER))
    changed_snapshot = snapshot()
    assert post(route, report) == (200, receipt)
    assert post(route, dict(report, lease_token="e"*64))[0] == 409
    assert snapshot() == changed_snapshot
    with sqlite3.connect(path) as db:
        db.execute("UPDATE worker_inference_assignments SET job_json=? WHERE worker_id=?", (raw, WORKER))
        db.execute("DELETE FROM worker_update_pause_requests WHERE worker_id=?", (WORKER,))
    missing = snapshot()
    assert post(route, report) == (200, receipt)
    assert post("native-stop-report", report) == (200, receipt)
    assert snapshot() == missing
    # Restore a valid STOP request so expiry is independently exercised.
    report["request_id"] = pause.request(WORKER, job_id)
    assert post(route, report)[0] == 200
    # Retain the earlier generation after a new report replaces the live row.
    second = post("native-stop-report", report)
    assert second[0] == 200
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM worker_native_stop_receipts").fetchone() == (2,)
        db.execute("DELETE FROM worker_update_pause_requests WHERE worker_id=?", (WORKER,))
    report["request_id"] = pause.request(WORKER, job_id)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE worker_job_safety SET deadline=0 WHERE worker_id=?", (WORKER,))
    expired = snapshot()
    assert post(route, report)[0] == 409
    assert post("native-stop-report", report)[0] == 409
    assert post(route, old_report) == (200, receipt)
    assert post("native-stop-report", old_report) == (200, receipt)
    assert snapshot() == expired

def test_native_stop_recovery_missing_database_never_creates_it(tmp_path):
    from remote_worker_update_pause import WorkerUpdatePause
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(sqlite3.OperationalError):
        WorkerUpdatePause.validate_native_stop(path, WORKER, "job_12345678", "a"*32, "b"*64, "x"*32)
    assert not path.exists()


def test_sandbox_v3_admission_is_local_and_explicit(tmp_path):
    source = tmp_path / "synthetic-reference.sqlite"
    token = WorkerTokenStore(source).issue(WORKER, ttl_seconds=600)
    seed_assignment_admission(source, MODEL_SHA)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    destination = tmp_path / "isolated" / "arena.sqlite"
    prepare_sandbox(destination, source, WORKER)
    with sqlite3.connect(destination) as db:
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='model_admission_decisions'").fetchone() is None
    assert WorkerTokenStore(destination).authenticate(WORKER, token)
    delivery = WorkerInferenceDelivery(destination)
    assert delivery.register_local_ready(WORKER, MODEL_SHA, machine_token=token) == "ready"
    with pytest.raises(ValueError):
        arm_one_job(destination, WORKER, admission=FIXTURE_SELECTOR)
    assert delivery.jobs.state(WORKER) == "idle_confirmed"
    seed_assignment_admission(destination, MODEL_SHA)
    # The legacy CLI shape carries no selector: do not infer one.
    with pytest.raises(ValueError):
        arm_one_job(destination, WORKER)
    assert delivery.jobs.state(WORKER) == "idle_confirmed"
    job_id = arm_one_job(destination, WORKER, admission=FIXTURE_SELECTOR)
    reopened = WorkerInferenceDelivery(destination)
    assert reopened.poll_assigned_job(WORKER)["job"]["job_id"] == job_id
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_sandbox_v3_revocation_preserves_checkpoint_and_stop(sandbox):
    from remote_worker_update_pause import WorkerUpdatePause
    path, token, post = sandbox
    who = auth(token)
    assert post("ready", {**who, "model_sha256": MODEL_SHA})[0] == 200
    job_id = arm_one_job(path, WORKER, admission=FIXTURE_SELECTOR)
    before = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE model_admission_decisions SET status='revoked'")
    assert post("job-poll", who)[1]["state"] == "blocked"
    assert post("model-source", who)[0] in (404, 409)  # Sandbox route availability is unchanged.
    pause = WorkerUpdatePause(path)
    request = pause.request(WORKER, job_id)
    instruction = pause.poll_stop_instruction(WORKER)
    assert instruction["action"] == "stop_checkpoint" and instruction["request_id"] == request
    assert WorkerInferenceDelivery(path).jobs.state(WORKER) == "running"
    assert tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID) == before
