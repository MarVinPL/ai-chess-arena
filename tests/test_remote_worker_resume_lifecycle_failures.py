"""Issue #310: failures across the whole update-and-resume lifecycle.

Single-step refusals live in the #308/#309 tests. Here the steps run together
over the real HTTP handler while replies, connections and processes are lost.
The coordinator side only: the phone and its supervisor are simulated, so this
is not evidence of a physical Android update.
"""
import hashlib
import json
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from http.client import IncompleteRead
from pathlib import Path

import chess
import pytest
import tournament_checkpoint
import worker_backend
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_job_registry import WorkerJobRegistry
from remote_worker_phone_sandbox import MODEL_SHA, SANDBOX_TOURNAMENT_ID
from remote_worker_resume_transport import ResumeCheckpointTransport, _boot_clock
from remote_worker_stop_observer import resume_observation_bytes
from remote_worker_tokens import WorkerTokenStore
from test_remote_worker_phone_sandbox import NONCE, WORKER, auth, sandbox  # noqa: F401
from test_remote_worker_resume_ack import (
    INSTANCE, acknowledge, evidence, poll, prepare, result, send,
)
from test_remote_worker_resume_transport import (  # noqa: F401
    CREDENTIAL, HOLD, JOB, ORIGIN, Paused, http, paused,
)

ROOT = Path(__file__).resolve().parents[1]
OTHER = "android_other_12345"


def restart(game):
    """What server.py does on boot, before it accepts Worker traffic."""
    WorkerJobRegistry(game.path).recover_after_restart()


def safety(game):
    return game.sql("SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?", (WORKER,))


def reserve(http):  # noqa: F811
    code, _, body = http("resume-authorize")
    assert code == 200
    return json.loads(body)["resume_generation_id"]


def assert_paused(game):
    """The only safe resting state: nothing runs and the checkpoint is intact."""
    assert safety(game) == [("unknown", None, None)]
    assert "job" not in poll(game)
    assert game.sql("SELECT checkpoint_json FROM worker_update_resume") == [(game.raw.decode(),)]
    assert game.sql("SELECT * FROM worker_resume_receipts") == []


def finalize(game, uci):
    """Arena applies the move of the resumed job, as the tournament runner does."""
    before = tournament_checkpoint.load(game.path, SANDBOX_TOURNAMENT_ID)
    board = chess.Board(before["fen"])
    color = "white" if board.turn else "black"
    board.push_uci(uci)
    record = {"uci": uci, "ply": len(before["moves"]) + 1, "color": color,
              "fen": board.fen(), "seconds": 0.1}
    WorkerInferenceDelivery(game.path).finalize_arena_result(
        WORKER, JOB, uci, tournament_id=SANDBOX_TOURNAMENT_ID, checkpoint={
            **before, "moves": [*before["moves"], record], "move_times": [*before["move_times"], 0.1],
            "fen": board.fen(), "side_to_move": "white" if board.turn else "black"})


def moves(game):
    return [move["uci"] for move in tournament_checkpoint.load(game.path, SANDBOX_TOURNAMENT_ID)["moves"]]


def test_every_lost_reply_and_restart_still_gives_exactly_one_move(http, paused):  # noqa: F811
    prepare(paused)
    restart(paused)
    paused.generation = reserve(http)
    assert_paused(paused)
    restart(paused)
    assert reserve(http) == paused.generation  # Lost authorize reply.
    for _ in range(2):  # Lost download.
        code, _, body = http("resume-checkpoint", resume_generation_id=paused.generation)
        assert (code, body) == (200, paused.raw)
        restart(paused)
    assert_paused(paused)

    first = send(paused, http)
    assert first[0] == 200 and send(paused, http) == first  # Lost ACK reply.
    lease = poll(paused)["job"]["lease_token"]
    assert result(paused, lease=lease)[0] == 200
    result(paused, lease=lease)  # Lost result reply; the outcome is checked below.
    finalize(paused, "e7e5")
    assert moves(paused) == ["e2e4", "e7e5"]

    # Late replays after the move was applied change neither the game nor the Worker.
    before = paused.domain_state()
    assert send(paused, http) == first
    assert http("resume-authorize")[0] == 409
    assert http("resume-checkpoint", resume_generation_id=paused.generation)[0] == 409
    assert result(paused, lease=lease)[0] != 200
    assert result(paused, lease=paused.lease)[0] != 200
    with pytest.raises(ValueError):
        finalize(paused, "d2d4")
    assert paused.domain_state() == before
    assert "job" not in poll(paused)


def test_interrupted_download_is_detected_and_repeated(http, paused, monkeypatch):  # noqa: F811
    prepare(paused)
    generation = reserve(http)
    original = worker_backend._send_resume_checkpoint

    def broken(self, body, *args):
        class HalfThenLost:
            def write(_, data):
                if data == body:
                    real.write(data[:len(data) // 2])
                    real.flush()
                    raise ConnectionResetError("network lost")
                return real.write(data)

            def __getattr__(_, name):
                return getattr(real, name)
        real, self.wfile, self.close_connection = self.wfile, HalfThenLost(), True
        try:
            original(self, body, *args)
        except ConnectionResetError:
            pass  # The phone only sees a connection closed in the middle of the body.
        finally:
            self.wfile = real

    with monkeypatch.context() as patch:
        patch.setattr(worker_backend, "_send_resume_checkpoint", broken)
        with pytest.raises(IncompleteRead) as lost:
            http("resume-checkpoint", resume_generation_id=generation)
    # The declared size and SHA-256 both expose the partial file.
    assert len(lost.value.partial) + lost.value.expected == len(paused.raw)
    assert hashlib.sha256(lost.value.partial).hexdigest() != paused.sha
    assert_paused(paused)
    assert reserve(http) == generation
    code, headers, body = http("resume-checkpoint", resume_generation_id=generation)
    assert (code, body) == (200, paused.raw)
    assert headers["X-Arena-Checkpoint-SHA256"] == hashlib.sha256(body).hexdigest()


def test_ack_cut_off_in_transit_activates_nothing(http, paused):  # noqa: F811
    prepare(paused).generation = reserve(http)
    body = json.dumps({
        **auth(paused.token), "nonce": NONCE, "origin": ORIGIN, "credential_generation": CREDENTIAL,
        **evidence(paused), "signature": paused.sign(resume_observation_bytes(evidence(paused))).hex(),
    }).encode()
    with socket.create_connection(("127.0.0.1", http.port), timeout=4) as sock:
        sock.sendall(b"POST /api/remote-workers/resume-acknowledge HTTP/1.1\r\nHost: arena\r\n"
                     b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body)
                     + body[:-20])
        sock.shutdown(socket.SHUT_WR)
        assert b" 200 " not in sock.recv(4096).split(b"\r\n", 1)[0]
    assert_paused(paused)
    assert send(paused, http)[0] == 200


CRASH = """
import json, os, sys
from remote_worker_resume_ack import ResumeAcknowledgement
from remote_worker_resume_transport import ResumeBinding
case = json.load(sys.stdin)
ack = ResumeAcknowledgement(case["path"])
if case["before_commit"]:
    # Called after the last write, still inside the open transaction.
    ResumeAcknowledgement._reply = staticmethod(lambda _: os._exit(42))
ack.acknowledge(ResumeBinding(**case["binding"]), case["generation"], instance_id=case["instance"],
                model_sha256=case["model"], signature=bytes.fromhex(case["signature"]),
                machine_token=case["token"])
os._exit(43)
"""


@pytest.mark.parametrize("before_commit", [True, False])
def test_coordinator_process_killed_around_the_ack_commit(paused, before_commit):  # noqa: F811
    paused.boot = paused.transport.boot_clock = _boot_clock  # Shared with the child process.
    prepare(paused).generation = paused.authorize()["resume_generation_id"]
    child = subprocess.run([sys.executable, "-c", CRASH], cwd=ROOT, text=True, timeout=30, input=json.dumps({
        "path": str(paused.path), "before_commit": before_commit, "binding": asdict(paused.binding()),
        "generation": paused.generation, "instance": INSTANCE, "model": MODEL_SHA, "token": paused.token,
        "signature": paused.sign(resume_observation_bytes(evidence(paused))).hex()}))
    assert child.returncode == (42 if before_commit else 43)
    if before_commit:
        assert_paused(paused)
    else:
        assert safety(paused)[0][:2] == ("running", JOB)
    assert acknowledge(paused)["resume_generation_id"] == paused.generation
    assert paused.sql("SELECT COUNT(*) FROM worker_resume_receipts") == [(1,)]
    assert hashlib.sha256(poll(paused)["job"]["lease_token"].encode()).hexdigest() == paused.generation


def test_coordinator_restart_after_activation_does_not_run_the_job_twice(http, paused):  # noqa: F811
    prepare(paused).generation = reserve(http)
    first = send(paused, http)
    lease = poll(paused)["job"]["lease_token"]
    restart(paused)
    before = paused.domain_state()
    # The receipt is history: repeating it must not bring the lease back to life.
    assert send(paused, http) == first
    assert "job" not in poll(paused)
    assert result(paused, lease=lease)[0] != 200
    assert http("resume-authorize")[0] == 409
    assert paused.domain_state() == before
    assert safety(paused) == [("unknown", None, None)] and moves(paused) == ["e2e4"]


@pytest.mark.parametrize("step", ["requested", "reported"])
def test_restart_before_the_stop_ack_leaves_nothing_to_resume(sandbox, monkeypatch, step):  # noqa: F811
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")

    class Stopped(Exception):
        pass

    class Interrupted(Paused):
        def between(self, name):
            if name == step:
                restart(self)
                raise Stopped

        def __init__(self, *args):
            with pytest.raises(Stopped):
                super().__init__(*args)

    game = Interrupted(*sandbox)
    transport = ResumeCheckpointTransport(game.path)
    assert safety(game) == [("unknown", None, None)]
    assert "job" not in poll(game)
    assert game.sql("SELECT * FROM worker_update_resume") == []
    game.sha = "0" * 64
    with pytest.raises(ValueError, match="mismatch"):
        transport.authorize(game.binding(), machine_token=game.token)
    with pytest.raises(ValueError):
        transport.jobs.assign(WORKER, "another_job_123456", timeout_seconds=30)
    assert moves(game) == ["e2e4"]


def test_cancelled_install_keeps_the_checkpoint_until_the_hold_is_released(sandbox, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")
    seen = []

    class Installing(Paused):
        def between(self, name):
            if name != "finalized":
                return
            transport = ResumeCheckpointTransport(self.path)
            for expires in (None, 1):  # A live hold, then one whose TTL ran out.
                if expires:
                    self.sql("UPDATE worker_update_holds SET expires_at=?", (expires,))
                restart(self)
                with pytest.raises(ValueError):
                    transport.authorize(self.binding(), machine_token=self.token)
                assert "job" not in poll(self)
                with pytest.raises(ValueError):
                    transport.jobs.assign(WORKER, "another_job_123456", timeout_seconds=30)
                assert self.sql("SELECT hold_token FROM worker_update_holds") == [(HOLD,)]
                seen.append(expires)

    game = Installing(*sandbox)
    assert seen == [None, 1]
    assert_paused(prepare(game))
    # After the hold is settled the same installed version resumes the same game.
    game.generation = game.authorize()["resume_generation_id"]
    assert acknowledge(game)["state"] == "resume_acknowledged"
    assert result(game)[0] == 200
    finalize(game, "e7e5")
    assert moves(game) == ["e2e4", "e7e5"]


def test_first_ack_replayed_during_a_second_stop_changes_nothing(paused):  # noqa: F811
    prepare(paused).generation = paused.authorize()["resume_generation_id"]
    old = {"binding": paused.binding(), "generation": paused.generation,
           "signature": paused.sign(resume_observation_bytes(evidence(paused)))}
    acknowledge(paused)
    first_lease = poll(paused)["job"]["lease_token"]
    paused.stop(instance="6" * 32, hold="c" * 64)
    before = paused.domain_state()

    def replay():
        return paused.ack.acknowledge(old["binding"], old["generation"], instance_id=INSTANCE,
                                      model_sha256=MODEL_SHA, signature=old["signature"],
                                      machine_token=paused.token)
    assert replay()["resume_generation_id"] == old["generation"]
    assert paused.domain_state() == before and "job" not in poll(paused)
    paused.generation = paused.authorize()["resume_generation_id"]
    assert acknowledge(paused, instance="7" * 32)["resume_generation_id"] == paused.generation
    lease = poll(paused)["job"]["lease_token"]
    replay()
    assert poll(paused)["job"]["lease_token"] == lease
    for dead in (paused.lease, first_lease):
        assert result(paused, lease=dead)[0] != 200
    assert result(paused, lease=lease)[0] == 200


def test_another_worker_cannot_take_over_the_paused_game(http, paused):  # noqa: F811
    prepare(paused).generation = reserve(http)
    token = WorkerTokenStore(paused.path).issue(OTHER, ttl_seconds=600)
    signer = ec.generate_private_key(ec.SECP256R1())
    paused.pause.pin_native_stop_observer(OTHER, signer.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))
    before = paused.domain_state()
    # A valid token and supervisor of its own, but the game of the first Worker.
    other = {"worker_id": OTHER, "token": token}
    assert http("resume-authorize", **other)[0] == 409
    assert http("resume-checkpoint", resume_generation_id=paused.generation, **other)[0] == 409
    owner, paused.signer = paused.signer, signer
    signature = paused.sign(resume_observation_bytes(evidence(paused, worker_id=OTHER))).hex()
    assert send(paused, http, signature=signature, **other)[0] == 409
    assert send(paused, http)[0] == 409  # The owner's token with a foreign supervisor.
    paused.signer = owner
    assert paused.domain_state() == before
    assert_paused(paused)
    assert send(paused, http)[0] == 200


def test_new_assignment_racing_with_the_ack_never_replaces_the_game(paused):  # noqa: F811
    prepare(paused).generation = paused.authorize()["resume_generation_id"]

    def assign(number):
        try:
            paused.pause.jobs.assign(WORKER, f"racing_job_{number:08d}", timeout_seconds=30)
        except ValueError:
            return "refused"
        return "assigned"

    with ThreadPoolExecutor(8) as pool:
        tries = [pool.submit(assign, number) for number in range(12)]
        acks = [pool.submit(acknowledge, paused) for _ in range(4)]
        assert {attempt.result() for attempt in tries} == {"refused"}
        assert {ack.result()["resume_generation_id"] for ack in acks} == {paused.generation}
    assert safety(paused)[0][:2] == ("running", JOB)
    assert paused.sql("SELECT job_id FROM worker_inference_assignments") == [(JOB,)]
