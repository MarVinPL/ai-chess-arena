"""Issue #308: authorized delivery of a preserved checkpoint, without resuming it."""
import hashlib
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from urllib import error, request

import chess
import pytest
import server
import tournament_checkpoint
import worker_backend
from assignment_admission_fixture import FIXTURE_SELECTOR
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_phone_sandbox import MODEL_SHA, SANDBOX_TOURNAMENT_ID
from remote_worker_rate_policy import WorkerRatePolicy
from remote_worker_resume_transport import (
    MAX_CHECKPOINT_BYTES, RESUME_TTL_SECONDS, ResumeBinding, ResumeCheckpointTransport,
    ResumeClockUnavailable, _boot_clock,
)
from remote_worker_stop_observer import observation_bytes
from remote_worker_tokens import WorkerTokenStore
from remote_worker_update_pause import WorkerUpdatePause
from test_remote_worker_phone_sandbox import NONCE, WORKER, auth, sandbox  # noqa: F401

ORIGIN = "https://arena.example"
CREDENTIAL = "4" * 32
BOOT = "01234567-89ab-cdef-0123-456789abcdef"
OTHER_BOOT = "11234567-89ab-cdef-0123-456789abcdef"
HOLD = "a" * 64
JOB = "resume_transport_123456"


class Boot:
    def __init__(self):
        self.boot_id, self.seconds = BOOT, 1000.0

    def __call__(self):
        return self.boot_id, self.seconds


class Paused:
    """One v4 game stopped for an update, its hold already released."""

    def __init__(self, path, token, post, completed=None):
        self.path, self.token = path, token
        who = auth(token)
        assert post("ready", {**who, "model_sha256": MODEL_SHA, "protocol_version": 4})[0] == 200
        board = chess.Board()
        board.push_uci("e2e4")
        self.predecessor = tournament_checkpoint.load(path, SANDBOX_TOURNAMENT_ID)
        self.predecessor.update(moves=[{"uci": "e2e4", "fen": board.fen()}], move_times=[0.1],
                                fen=board.fen(), side_to_move="black")
        saved = tournament_checkpoint.save(path, SANDBOX_TOURNAMENT_ID, self.predecessor)["sha256"]
        WorkerInferenceDelivery(path).assign_from_arena(WORKER, {
            "version": 4, "variant": "standard", "job_id": JOB, "fen": board.fen(),
            "model_sha256": MODEL_SHA, "legal_moves": sorted(m.uci() for m in board.legal_moves),
            "max_tokens": 32, "timeout_seconds": 600,
        }, stop_checkpoint=(SANDBOX_TOURNAMENT_ID, self.predecessor["pairing"]["id"], saved),
            admission=FIXTURE_SELECTOR)
        self.pause = WorkerUpdatePause(path)
        self.post, self.who = post, who
        self.signer = ec.generate_private_key(ec.SECP256R1())
        self.pause.pin_native_stop_observer(WORKER, self.signer.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))
        self.stop(completed=completed)
        self.raw = self.sql("SELECT checkpoint_json FROM worker_update_resume")[0][0].encode("utf-8")
        self.boot = Boot()
        self.transport = ResumeCheckpointTransport(path, boot_clock=self.boot)

    def sign(self, message):
        return self.signer.sign(message, ec.ECDSA(hashes.SHA256()))

    def between(self, step):
        """Hook after each durable step of stop(); failure tests inject restarts here."""

    def stop(self, *, instance="1" * 32, hold=HOLD, completed=None):
        """The genuine supervised STOP path; no test-only shortcut around the ACK."""
        self.lease = self.post("job-poll", self.who)[1]["job"]["lease_token"]
        lease_sha = hashlib.sha256(self.lease.encode()).hexdigest()
        assert self.post("native-stop-handoff", {**self.who, "job_id": JOB, "lease_token": self.lease})[0] == 200
        started = {"worker_id": WORKER, "job_id": JOB, "instance_id": instance, "lease_sha256": lease_sha}
        self.pause.register_native_stop_execution(started, self.sign(observation_bytes("started", started)))
        if completed:
            done = {**started, "uci": completed}
            self.pause.record_supervised_completion(done, self.sign(observation_bytes("completed", done)))
        self.request_id = self.pause.request(WORKER, JOB)
        self.between("requested")
        assert self.post("native-stop-report", {**self.who, "job_id": JOB, "request_id": self.request_id,
                                                "lease_token": self.lease})[0] == 200
        self.between("reported")
        if not completed:
            terminated = {**started, "request_id": self.request_id}
            self.pause.acknowledge_native_stop_from_arena(
                terminated, self.sign(observation_bytes("terminated", terminated)))
        self.between("acknowledged")
        self.sha, = self.sql("SELECT ack_checkpoint_sha256 FROM worker_update_pause_requests")[0]
        self.pause.finalize_supervised_update(
            WORKER, JOB, self.request_id, machine_token=self.token, origin=ORIGIN, lease_sha256=lease_sha,
            checkpoint_sha256=self.sha, release_operation_id="d" * 64, hold_token=hold)
        self.between("finalized")
        self.pause.jobs.release_update_hold(WORKER, hold)

    def binding(self, **changes):
        return ResumeBinding(**{
            "worker_id": WORKER, "job_id": JOB, "request_id": self.request_id,
            "checkpoint_sha256": self.sha, "origin": ORIGIN, "credential_generation": CREDENTIAL,
            **changes})

    def authorize(self, **changes):
        return self.transport.authorize(self.binding(**changes), machine_token=self.token)

    def read(self, generation, **changes):
        return self.transport.read_checkpoint(self.binding(**changes), generation, machine_token=self.token)

    def sql(self, statement, values=()):
        with sqlite3.connect(self.path) as db:
            return db.execute(statement, values).fetchall()

    def domain_state(self):
        """Everything except the reservation table must survive reads untouched."""
        with sqlite3.connect(self.path) as db:
            names = [row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                "AND name!='worker_resume_authorizations' ORDER BY name")]
            return {name: db.execute(f'SELECT * FROM "{name}"').fetchall() for name in names}


@pytest.fixture
def paused(sandbox, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")
    return Paused(*sandbox)


def test_delivers_exact_bytes_and_changes_no_job_state(paused):
    before = paused.domain_state()
    reserved = paused.authorize()
    assert set(reserved) == {"resume_generation_id", "expires_in_ms", "checkpoint_size"}
    assert reserved["expires_in_ms"] == RESUME_TTL_SECONDS * 1000
    assert reserved["checkpoint_size"] == len(paused.raw)
    for _ in range(3):  # A repeated download never consumes the checkpoint.
        assert paused.read(reserved["resume_generation_id"]) == paused.raw
    assert paused.domain_state() == before
    assert paused.sql("SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                      (WORKER,)) == [("unknown", None, None)]
    assert paused.pause.resume_status(WORKER)["resume_available"] is False


def test_public_generation_is_only_a_digest_of_a_fresh_fence(paused):
    generation = paused.authorize()["resume_generation_id"]
    fence, = paused.sql("SELECT fence_token FROM worker_resume_authorizations")[0]
    assert generation == hashlib.sha256(fence.encode()).hexdigest() != fence
    assert fence != paused.lease
    with pytest.raises(ValueError):
        paused.read(fence)
    with pytest.raises(ValueError):
        paused.read(hashlib.sha256(paused.lease.encode()).hexdigest())


def test_retry_keeps_generation_without_extending_it(paused):
    first = paused.authorize()
    paused.boot.seconds += 200
    again = paused.authorize()
    assert again["resume_generation_id"] == first["resume_generation_id"]
    assert again["expires_in_ms"] == 100_000
    paused.boot.seconds += 100
    with pytest.raises(ValueError, match="expired"):
        paused.read(first["resume_generation_id"])
    fresh = paused.authorize()["resume_generation_id"]
    assert fresh != first["resume_generation_id"]
    with pytest.raises(ValueError, match="expired or replaced"):
        paused.read(first["resume_generation_id"])
    assert paused.read(fresh) == paused.raw


def test_wall_clock_changes_and_restarts_cannot_extend_a_reservation(paused):
    generation = paused.authorize()["resume_generation_id"]
    # Coordinator process restart on the same boot: still valid.
    paused.transport = ResumeCheckpointTransport(paused.path, boot_clock=paused.boot)
    assert paused.read(generation) == paused.raw
    # A wall clock moved back 150 s does not matter once 300 s really elapsed.
    now = time.time()
    paused.transport = ResumeCheckpointTransport(
        paused.path, clock=lambda: now - 150, boot_clock=paused.boot)
    paused.boot.seconds += 300
    with pytest.raises(ValueError, match="expired"):
        paused.read(generation)
    # A host reboot ends it even if the new uptime looks "in range".
    generation = paused.authorize()["resume_generation_id"]
    paused.boot.boot_id = OTHER_BOOT
    with pytest.raises(ValueError, match="expired"):
        paused.read(generation)
    paused.boot.boot_id = BOOT
    paused.boot.seconds -= 1  # Impossible monotonic step back.
    with pytest.raises(ValueError, match="expired"):
        paused.read(generation)


@pytest.mark.parametrize("reading", [("", 1.0), (BOOT, float("nan")), (BOOT, -1.0), (None, 1.0)])
def test_untrusted_boot_clock_reserves_nothing(paused, reading):
    paused.transport.boot_clock = lambda: reading
    with pytest.raises(ResumeClockUnavailable):
        paused.authorize()
    assert paused.sql("SELECT * FROM worker_resume_authorizations") == []


def test_system_boot_clock_is_usable_on_the_supported_host():
    boot_id, seconds = _boot_clock()
    assert len(boot_id) == 36 and seconds > 0
    assert _boot_clock()[1] >= seconds


@pytest.mark.parametrize("changes", [
    {"worker_id": "android_other_12345"}, {"job_id": "resume_other_123456"},
    {"request_id": "f" * 32}, {"checkpoint_sha256": "0" * 64},
])
def test_other_identity_is_refused(paused, changes):
    generation = paused.authorize()["resume_generation_id"]
    for call in (lambda: paused.authorize(**changes), lambda: paused.read(generation, **changes)):
        with pytest.raises((ValueError, PermissionError)):
            call()


@pytest.mark.parametrize("changes", [
    {"origin": "https://other.example"}, {"credential_generation": "5" * 32},
])
def test_changed_origin_or_local_credential_needs_a_new_generation(paused, changes):
    generation = paused.authorize()["resume_generation_id"]
    with pytest.raises(ValueError, match="expired or replaced"):
        paused.read(generation, **changes)
    replaced = paused.authorize(**changes)["resume_generation_id"]
    assert replaced != generation
    with pytest.raises(ValueError, match="expired or replaced"):
        paused.read(generation)


@pytest.mark.parametrize("token", [None, "", "wrong-token-that-is-long-enough", "ż" * 30])
def test_missing_or_wrong_credential_is_refused(paused, token):
    with pytest.raises(PermissionError):
        paused.transport.authorize(paused.binding(), machine_token=token)
    generation = paused.authorize()["resume_generation_id"]
    with pytest.raises(PermissionError):
        paused.transport.read_checkpoint(paused.binding(), generation, machine_token=token)


def test_expired_revoked_or_rotated_credential_ends_access(paused):
    generation = paused.authorize()["resume_generation_id"]
    expires, = paused.sql("SELECT expires_at FROM worker_tokens WHERE worker_id=?", (WORKER,))[0]
    paused.sql("UPDATE worker_tokens SET expires_at=1")
    with pytest.raises(PermissionError):
        paused.read(generation)
    paused.sql("UPDATE worker_tokens SET expires_at=?", (expires,))
    store = WorkerTokenStore(paused.path)
    store.revoke(WORKER)
    with pytest.raises(PermissionError):
        paused.read(generation)
    paused.token = store.issue(WORKER, ttl_seconds=600)
    with pytest.raises(ValueError, match="expired or replaced"):
        paused.read(generation)  # The new token does not inherit the reservation.
    assert paused.read(paused.authorize()["resume_generation_id"]) == paused.raw


@pytest.mark.parametrize("statement", [
    "INSERT INTO worker_update_holds (worker_id,hold_token,created_at,expires_at) VALUES ('{w}','{h}',1,2)",
    "UPDATE worker_update_resume SET checkpoint_json=checkpoint_json||' '",
    "DELETE FROM worker_update_resume",
    "UPDATE worker_update_pause_requests SET phase='requested'",
    "UPDATE worker_update_pause_requests SET stop_lease_sha256='{h}'",
    "UPDATE worker_update_pause_requests SET stop_lease_sha256=NULL",
    "UPDATE worker_update_pause_requests SET ack_checkpoint_sha256='{h}'",
    "DELETE FROM worker_update_pause_requests",
    "UPDATE worker_job_safety SET state='idle_confirmed'",
    "UPDATE worker_job_safety SET state='running',job_id='other_job_123456',deadline=99999999999",
    "DELETE FROM worker_inference_assignments",
])
def test_changed_hold_checkpoint_stop_or_assignment_blocks_delivery(paused, statement):
    generation = paused.authorize()["resume_generation_id"]
    paused.sql(statement.format(w=WORKER, h="b" * 64))
    with pytest.raises(ValueError):
        paused.read(generation)
    with pytest.raises(ValueError):
        paused.authorize()


def test_advanced_arena_game_blocks_the_old_checkpoint(paused):
    generation = paused.authorize()["resume_generation_id"]
    board = chess.Board(paused.predecessor["fen"])
    board.push_uci("e7e5")
    changed = dict(paused.predecessor, side_to_move="white", fen=board.fen(), move_times=[0.1, 0.1],
                   moves=[*paused.predecessor["moves"], {"uci": "e7e5", "fen": board.fen()}])
    tournament_checkpoint.save(paused.path, SANDBOX_TOURNAMENT_ID, changed)
    with pytest.raises(ValueError):
        paused.read(generation)


def test_oversized_checkpoint_is_refused(paused):
    raw = json.dumps({"schema_version": 1, "job_id": JOB, "resume_mode": "restart",
                      "payload": {"pad": "x" * MAX_CHECKPOINT_BYTES}})
    digest = hashlib.sha256(raw.encode()).hexdigest()
    paused.sql("UPDATE worker_update_resume SET checkpoint_json=?,checkpoint_sha256=?", (raw, digest))
    with pytest.raises(ValueError, match="safe limit"):
        paused.authorize(checkpoint_sha256=digest)


def test_concurrent_reservations_share_one_generation_and_block_assignment(paused):
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: paused.authorize()["resume_generation_id"], range(16)))
    assert len(set(replies)) == 1
    assert paused.sql("SELECT COUNT(*) FROM worker_resume_authorizations") == [(1,)]
    with pytest.raises(ValueError):
        paused.pause.jobs.assign(WORKER, "another_job_123456", timeout_seconds=30)


def test_failed_reservation_keeps_the_previous_generation(paused):
    generation = paused.authorize()["resume_generation_id"]
    paused.boot.seconds += RESUME_TTL_SECONDS
    paused.sql("CREATE TRIGGER fail_reserve BEFORE INSERT ON worker_resume_authorizations "
               "BEGIN SELECT RAISE(ABORT,'disk'); END")
    with pytest.raises(sqlite3.Error):
        paused.authorize()
    fence, = paused.sql("SELECT fence_token FROM worker_resume_authorizations")[0]
    assert hashlib.sha256(fence.encode()).hexdigest() == generation


@pytest.fixture
def http(paused, monkeypatch):
    monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy())
    monkeypatch.setenv("ARENA_AUTH_ORIGIN", ORIGIN)
    monkeypatch.setattr(worker_backend, "RESUME_CHECKPOINT_TRANSPORT_ENABLED", True)
    api = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=api.serve_forever, args=(0.02,), daemon=True)
    thread.start()

    def send(route, drop=(), **changes):
        data = {**auth(paused.token), "nonce": NONCE, "origin": ORIGIN, "job_id": JOB,
                "request_id": paused.request_id, "checkpoint_sha256": paused.sha,
                "credential_generation": CREDENTIAL, **changes}
        for name in drop:
            del data[name]
        req = request.Request(
            f"http://127.0.0.1:{api.server_port}/api/remote-workers/{route}", json.dumps(data).encode(),
            {"Content-Type": "application/json", "X-Forwarded-Host": "untrusted.example"}, method="POST")
        try:
            with request.urlopen(req, timeout=4) as reply:
                return reply.status, reply.headers, reply.read()
        except error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()
    send.port = api.server_port
    try:
        yield send
    finally:
        api.shutdown()
        api.server_close()
        thread.join(timeout=4)


def test_http_routes_are_off_by_default(http, paused, monkeypatch):
    monkeypatch.undo()
    assert worker_backend.RESUME_CHECKPOINT_TRANSPORT_ENABLED is False
    monkeypatch.setattr(server, "DB", paused.path)
    monkeypatch.setenv("ARENA_AUTH_ORIGIN", ORIGIN)
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    for route in ("resume-authorize", "resume-checkpoint"):
        assert http(route)[0] == 503
    monkeypatch.setattr(worker_backend, "RESUME_CHECKPOINT_TRANSPORT_ENABLED", True)
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "0")
    assert http("resume-authorize")[0] == 503


def test_http_delivers_bound_metadata_and_original_bytes(http, paused):
    code, _, body = http("resume-authorize")
    reply = json.loads(body)
    generation = reply["resume_generation_id"]
    assert code == 200 and 0 < reply.pop("expires_in_ms") <= 300_000
    assert reply == {
        "authenticated": True, "source": "coordinator", "nonce": NONCE, "worker_id": WORKER,
        "origin": ORIGIN, "job_id": JOB, "request_id": paused.request_id,
        "checkpoint_sha256": paused.sha, "credential_generation": CREDENTIAL,
        "state": "resume_reserved", "resume_available": False,
        "resume_generation_id": generation, "checkpoint_size": len(paused.raw)}
    other_nonce = "f" * 32
    code, headers, body = http("resume-checkpoint", resume_generation_id=generation, nonce=other_nonce)
    assert code == 200 and body == paused.raw
    expected = {
        "Content-Type": "application/octet-stream", "Content-Length": str(len(paused.raw)),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "X-Arena-Worker-ID": WORKER, "X-Arena-Job-ID": JOB, "X-Arena-Request-ID": paused.request_id,
        "X-Arena-Origin": ORIGIN, "X-Arena-Nonce": other_nonce, "X-Arena-Resume-Generation": generation,
        "X-Arena-Credential-Generation": CREDENTIAL, "X-Arena-Checkpoint-Schema": "1",
        "X-Arena-Checkpoint-SHA256": paused.sha}
    for name, value in expected.items():
        assert headers.get_all(name) == [value], name
    fence, = paused.sql("SELECT fence_token FROM worker_resume_authorizations")[0]
    for secret in (fence, paused.token, paused.lease):
        assert secret not in str(headers) and secret not in body.decode()


@pytest.mark.parametrize(("changes", "code"), [
    ({"token": "wrong-token-that-is-long-enough"}, 401), ({"worker_id": "android_other_12345"}, 401),
    ({"origin": "https://other.example"}, 400), ({"nonce": "bad"}, 400), ({"nonce": NONCE + "\n"}, 400),
    ({"request_id": 7}, 400), ({"job_id": "x\r\nX-Evil: 1"}, 400), ({"extra": "1"}, 400),
    ({"drop": ("credential_generation",)}, 400),
    ({"job_id": "resume_other_123456"}, 409), ({"checkpoint_sha256": "0" * 64}, 409),
    ({"resume_generation_id": "0" * 64}, 409), ({"resume_generation_id": "../../etc"}, 400),
])
def test_http_refusals_reveal_nothing(http, paused, changes, code):
    generation = json.loads(http("resume-authorize")[2])["resume_generation_id"]
    fields = {"resume_generation_id": generation, **changes}
    status, headers, body = http("resume-checkpoint", **fields)
    assert status == code
    assert not [name for name in headers if name.lower().startswith("x-arena")]
    assert set(json.loads(body)) == {"error"}
    assert NONCE.encode() not in body and paused.raw not in body


def test_http_missing_origin_configuration_and_rate_limit_fail_closed(http, monkeypatch):
    monkeypatch.delenv("ARENA_AUTH_ORIGIN")
    assert http("resume-authorize")[0] == 400
    monkeypatch.setenv("ARENA_AUTH_ORIGIN", ORIGIN)
    generation = json.loads(http("resume-authorize")[2])["resume_generation_id"]
    codes = [http("resume-checkpoint", resume_generation_id=generation)[0] for _ in range(7)]
    assert codes == [200] * 6 + [429]


def test_http_credential_revoked_after_admission_is_refused(http, paused, monkeypatch):
    original = server.Handler._admit_worker_identity

    def revoke(handler, path, worker_id):
        original(handler, path, worker_id)
        WorkerTokenStore(paused.path).revoke(WORKER)
    monkeypatch.setattr(server.Handler, "_admit_worker_identity", revoke)
    assert http("resume-authorize")[0] == 401
    assert paused.sql("SELECT COUNT(*) FROM worker_resume_authorizations") == [(0,)]
