"""#373: every public Worker route against one HTTP security matrix.

Real loopback HTTP through the production Handler, a temporary SQLite file and
synthetic credentials. Each route sends its own valid protocol envelope, so a
refusal is caused by the tested boundary and not by a malformed request.
Physical devices, TLS and the reverse proxy are outside this matrix.
"""
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import hashlib
import json
import sqlite3
import threading
import time
from types import SimpleNamespace

import chess
import pytest

from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
import remote_worker_update_events
import remote_worker_version_reports
import server
from remote_worker_commands import WorkerCommands
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_job_registry import WorkerJobRegistry
from remote_worker_preparation_proof import OBSERVATION
from remote_worker_phone_api import ROUTES as PHONE_ROUTES
from remote_worker_rate_policy import ROUTE_LIMITS, WorkerRatePolicy
from remote_worker_stop_observer_api import ROUTE as OBSERVER
from remote_worker_tokens import WorkerTokenStore
from remote_worker_update_pause import WorkerUpdatePause
import worker_backend
import worker_push
from worker_limit_proposals import WorkerLimitProposals
from worker_telemetry import WorkerTelemetryStore

PREFIX = "/api/remote-workers/"
WORKER, OTHER = "matrix_worker_373", "matrix_other_373"
NONCE = "0123456789abcdef" * 2
SHA = "a" * 64
JOB = "game_matrix_373_01"
LEASE = "7" * 64
HOLD = "b" * 64
RESUME = {"origin": "https://arena.invalid", "job_id": JOB, "request_id": "3" * 32,
          "checkpoint_sha256": SHA, "credential_generation": "9" * 32}
# No nonce in these two legacy envelopes.
WITHOUT_NONCE = {"authenticate", "job"}


def extra_fields(route):
    """Route-specific fields, beyond the credential, of a well-formed request."""
    now = int(time.time())
    return {
        "version-report": lambda: {"report": dict(
            schema_version=1, report_id="c" * 32, app_version="0.1.10", installed_version_code=None,
            selected_channel="latest", protocol_version=4, evidence_kind="declared", observed_at=now)},
        "update-event": lambda: {"event": dict(
            schema_version=1, event_id="d" * 32, operation_id="e" * 32, phase="download_started",
            previous_version_code=1010, target_version_code=1011, release_identity=None,
            channel="latest", outcome="pending", reason_code=None, evidence_kind="declared",
            observed_at=now)},
        "telemetry-consent": lambda: {"schema_version": 1, "action": "enable", "expected_epoch": None},
        "telemetry-report": lambda: {
            "schema_version": 1, "consent_epoch": "f" * 32, "stream_kind": "resources", "sequence": 1,
            "sample_id": "1" * 32, "observed_at_ms": now * 1000, "payload": {"battery_percent": 50}},
        "ready": lambda: {"model_sha256": SHA},
        "command-poll": lambda: {"allowed": True},
        "command-result": lambda: {"command_id": "6" * 32, "outcome": "done", "reason": None},
        "push-register": lambda: {"package_name": "pl.example.worker", "push_token": "p" * 40},
        "sleep-diary": lambda: {"entries": [{
            "at": now * 1000, "kind": "doze_on", "doze": True, "light": False, "screen": False, "power": False,
            "exempt": True, "saver": False, "battery": 50}]},
        "limit-result": lambda: {"proposal_id": "6" * 32, "outcome": "applied"},
        "job-result": lambda: {"result": {"version": 1, "job_id": JOB, "uci": "e2e4"}},
        "resource-validate": lambda: {"reservation_id": "2" * 64, "purpose": "prepare_gguf"},
        "resource-request": lambda: {"model_id": 1, "version_id": 1},
        "resource-complete": lambda: {"reservation_id": "2" * 64, "outcome": "prepared", "sha256": SHA,
                                      "size_bytes": 4096},
        "resource-challenge": lambda: {"model_id": 1, "version_id": 1, "origin": "https://arena.invalid"},
        "resource-prove": lambda: {"model_id": 1, "version_id": 1, "origin": "https://arena.invalid",
                                   "challenge_id": "9" * 64, "observation": dict(OBSERVATION)},
        "native-stop-handoff": lambda: {"job_id": JOB, "lease_token": LEASE},
        "native-stop-handoff-status": lambda: {"job_id": JOB, "lease_sha256": SHA},
        "native-stop-report": lambda: {"job_id": JOB, "request_id": "3" * 32, "lease_token": LEASE},
        "native-stop-recovery": lambda: {"job_id": JOB, "request_id": "3" * 32, "lease_token": LEASE},
        "journal-init-complete": lambda: {"pair_marker": "4" * 64, "origin": "https://arena.invalid"},
        "resume-authorize": lambda: RESUME,
        "resume-checkpoint": lambda: {**RESUME, "resume_generation_id": "8" * 64},
        "resume-acknowledge": lambda: {**RESUME, "resume_generation_id": "8" * 64, "instance_id": "9" * 32,
                                       "model_sha256": SHA, "signature": "ab" * 70},
        "update-reserve": lambda: {"hold_token": HOLD},
        "update-release": lambda: {"hold_token": HOLD},
        "update-hold-status": lambda: {"hold_token": HOLD},
    }.get(route, dict)()


def envelope(route, token, *, worker=WORKER):
    payload = {"worker_id": worker, "token": token, **extra_fields(route)}
    if route not in WITHOUT_NONCE:
        payload["nonce"] = NONCE
    return payload


@pytest.fixture
def arena(tmp_path, monkeypatch):
    path = tmp_path / "arena.sqlite3"
    seed_assignment_admission(path, SHA)
    tokens = WorkerTokenStore(path)
    token, other = tokens.issue(WORKER), tokens.issue(OTHER)
    # The same schemas that Arena prepares at startup, before the first request.
    WorkerTelemetryStore(path).ensure_schema()
    remote_worker_version_reports.initialize_version_reports(path)
    remote_worker_update_events.initialize_update_events(path)
    WorkerJobRegistry(path)
    WorkerUpdatePause(path)
    with closing(sqlite3.connect(path)) as db, db:
        for column in ("draft_filename", "draft_source_path", "draft_sha256", "draft_size_bytes",
                       "draft_download_url"):
            db.execute(f"ALTER TABLE model_versions ADD COLUMN {column}")
    # A confirmed idle Worker, so that accepted requests can really change state.
    WorkerInferenceDelivery(path).register_local_ready(WORKER, SHA, 4, machine_token=token)
    monkeypatch.setattr(server, "DB", path)
    monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy(clock=lambda: 0))
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")
    monkeypatch.setenv("ARENA_PHONE_INFERENCE_ENABLED", "0")
    monkeypatch.setenv("ARENA_WORKER_REMOTE_COMMANDS", "1")
    monkeypatch.setattr(worker_push, "client_config", lambda package: {"project_id": "arena-test"})
    # Switched off in production (#308); the matrix checks the boundary behind the switch.
    monkeypatch.setattr(worker_backend, "RESUME_CHECKPOINT_TRANSPORT_ENABLED", True)
    monkeypatch.setenv("ARENA_AUTH_ORIGIN", "https://arena.invalid")

    def no_session(self):
        raise AssertionError("machine route consulted browser session")

    monkeypatch.setattr(server.Handler, "authenticated_user", no_session)
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def raw(path, body, headers):
        with closing(HTTPConnection("127.0.0.1", http.server_port, timeout=5)) as conn:
            conn.putrequest("POST", path, skip_host=True)
            for name, value in (("Host", "arena.invalid"), ("Cookie", "arena_session=not-machine-auth"), *headers):
                conn.putheader(name, value)
            conn.endheaders(body)
            response = conn.getresponse()
            reply = json.loads(response.read())
            text = json.dumps(reply)
            assert token not in text and other not in text, "credential leaked"
            assert LEASE not in text, "lease leaked"
            assert "login_url" not in reply
            assert response.getheader("Cache-Control") == "no-store"
            return response.status, reply

    def call(route, payload, headers=()):
        body = json.dumps(payload).encode()
        return raw(PREFIX + route, body, (("Content-Type", "application/json"),
                                          ("Content-Length", str(len(body))), *headers))

    def rows():
        """Every stored row; lazily created empty tables are not an effect."""
        with closing(sqlite3.connect(path)) as db:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            stored = {n: db.execute(f'SELECT * FROM "{n}"').fetchall() for n in names}
            return {n: sorted(map(repr, r)) for n, r in stored.items() if r}

    def prepare(route):
        """Bring the Worker to the state in which this route accepts a request."""
        payload = envelope(route, token)

        def before(earlier, **fields):
            status, reply = call(earlier, {**envelope(earlier, token), **fields})
            assert status == 200, (earlier, reply)
            return reply

        if route in ("job-poll", "job-result", "model-source"):
            WorkerInferenceDelivery(path).assign_from_arena(WORKER, dict(
                version=2, job_id=JOB, fen=chess.STARTING_FEN, model_sha256=SHA, max_tokens=32,
                timeout_seconds=90, legal_moves=sorted(m.uci() for m in chess.Board().legal_moves),
            ), admission=FIXTURE_SELECTOR)
        elif route in ("resource-validate", "resource-complete"):
            before("resource-request")
            with closing(sqlite3.connect(path)) as db:
                payload["reservation_id"] = db.execute(
                    "SELECT reservation_id FROM worker_resource_reservations").fetchone()[0]
        elif route in ("resource-challenge", "resource-prove"):
            WorkerJobRegistry(path).invalidate(WORKER)
            if route == "resource-prove":
                payload["challenge_id"] = before("resource-challenge")["challenge_id"]
        elif route == "command-result":
            before("command-poll")
            WorkerCommands(path).send(WORKER, "start", actor="matrix")
            payload["command_id"] = before("command-poll")["command_id"]
        elif route in ("limit-poll", "limit-result"):
            payload_id = WorkerLimitProposals(path).propose(
                WORKER, {"max_threads": {"state": "configured", "value": 4}}, actor="matrix")["proposal_id"]
            if route == "limit-result":
                payload["proposal_id"] = payload_id
        elif route == "push-register":
            before("command-poll")
        elif route == "sleep-diary":
            before("telemetry-consent")
        elif route == "telemetry-report":
            payload["consent_epoch"] = before("telemetry-consent")["consent_epoch"]
        elif route == "journal-init-complete":
            before("journal-init-acquire")
            payload["pair_marker"] = hashlib.sha256(b"\0".join(
                (payload["origin"].encode(), WORKER.encode(), hashlib.sha256(token.encode()).digest(),
                 NONCE.encode()))).hexdigest()
        elif route in ("update-release", "update-hold-status"):
            before("update-reserve")
        # The preparation above must not consume the budget of the tested request.
        monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy(clock=lambda: 0))
        return payload

    try:
        yield SimpleNamespace(path=path, tokens=tokens, token=token, other=other, prepare=prepare,
                              call=call, raw=raw, rows=rows)
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=5)


# route -> (status of a valid request, does it store anything). The 409 routes
# need a bound v4 STOP checkpoint; their accepted path is covered by
# test_remote_worker_phone_sandbox.py, test_remote_worker_resume_transport.py and
# test_remote_worker_resume_ack.py.
# Here 409 proves that authentication passed.
ACCEPTED = {
    "authenticate": (200, False), "board-view": (200, False),
    "command-poll": (200, True), "command-result": (200, True), "job": (200, False),
    "limit-poll": (200, True), "limit-result": (200, True),
    "job-poll": (200, False), "job-result": (200, True), "journal-init-acquire": (200, True),
    "journal-init-complete": (200, True), "model-source": (200, False),
    "native-stop-handoff": (409, False), "native-stop-handoff-status": (200, False),
    "native-stop-proof-poll": (200, False), "native-stop-recovery": (409, False),
    "native-stop-report": (409, False), "push-register": (200, True), "ready": (200, True), "resource-complete": (200, True),
    "resource-challenge": (200, True), "resource-prove": (200, True),
    "resource-models": (200, False), "resource-poll": (200, False), "resource-request": (200, True),
    "resource-validate": (200, True), "resume-authorize": (409, False),
    "resume-acknowledge": (409, False),
    "resume-checkpoint": (409, False), "sleep-diary": (200, True), "telemetry-consent": (200, True), "telemetry-report": (200, True),
    "update-event": (200, True), "update-hold-status": (200, False),
    "update-journal-evidence": (200, False), "update-pause-poll": (200, False),
    "update-release": (200, True), "update-reserve": (200, True), "update-resume-status": (200, False),
    "update-safety": (200, False), "version-report": (200, True),
}
every_route = pytest.mark.parametrize("route", sorted(ACCEPTED))


def assert_refused(arena, before, answer, expected):
    status, reply = answer
    assert status == expected, reply
    assert "nonce" not in reply and "worker_id" not in reply
    assert reply.get("authenticated", False) is False
    assert arena.rows() == before


def test_matrix_lists_every_public_worker_route():
    machine = {route.rsplit("/", 1)[1] for route in PHONE_ROUTES}
    assert machine < set(ACCEPTED)
    assert set(ACCEPTED) | {OBSERVER.rsplit("/", 1)[1]} == set(ROUTE_LIMITS)


@every_route
def test_valid_request_is_accepted(arena, route):
    payload = arena.prepare(route)
    before = arena.rows()
    status, reply = arena.call(route, payload)
    expected, stores = ACCEPTED[route]
    assert status == expected, reply
    assert (arena.rows() != before) is stores
    if status == 200 and "nonce" in reply:
        assert reply["nonce"] == NONCE


@every_route
@pytest.mark.parametrize("case", ["wrong", "other_worker", "rotated", "revoked", "expired"])
def test_invalid_credential_has_no_effect(arena, route, case):
    payload = arena.prepare(route)
    if case == "wrong":
        payload["token"] = "x" * 43
    elif case == "other_worker":
        payload["token"] = arena.other
    elif case == "rotated":
        arena.tokens.rotate(WORKER, ttl_seconds=600, operation_id="5" * 32, actor="matrix")
    elif case == "revoked":
        arena.tokens.revoke(WORKER)
    else:
        with closing(sqlite3.connect(arena.path)) as db, db:
            db.execute("UPDATE worker_tokens SET expires_at=1 WHERE worker_id=?", (WORKER,))
    before = arena.rows()
    assert_refused(arena, before, arena.call(route, payload), 401)
    # A refused credential must not spend the real Worker's budget.
    assert WORKER not in server._worker_rate_policy.identity[route].events


@every_route
def test_revocation_before_authentication_has_no_effect(arena, route, monkeypatch):
    payload = arena.prepare(route)
    read = server.Handler._read_worker_request
    state = {}

    def read_then_revoke(handler, path):
        result = read(handler, path)
        arena.tokens.revoke(WORKER)
        state["before"] = arena.rows()
        return result

    monkeypatch.setattr(server.Handler, "_read_worker_request", read_then_revoke)
    answer = arena.call(route, payload)
    assert_refused(arena, state["before"], answer, 401)


# These routes check the credential again in the transaction that stores or
# discloses Worker data. The remaining storing routes authenticate only inside
# it. authenticate, board-view, update-pause-poll and update-safety are read-only
# and answer for the moment of their single check.
CHECKED_TWICE = ("command-poll", "command-result", "job", "job-poll", "job-result", "limit-poll", "limit-result", "model-source", "push-register", "ready", "resource-complete",
                 "resource-challenge", "resource-models", "resource-poll", "resource-prove", "resource-request",
                 "resource-validate", "sleep-diary",
                 "resume-authorize", "resume-checkpoint", "resume-acknowledge", "telemetry-consent",
                 "telemetry-report", "update-hold-status", "update-release", "update-reserve",
                 "update-resume-status")


@pytest.mark.parametrize("route", CHECKED_TWICE)
def test_revocation_after_first_check_stops_the_transaction(arena, route, monkeypatch):
    payload = arena.prepare(route)
    admit = server.Handler._admit_worker_identity
    state = {}

    def admit_then_revoke(handler, path, worker_id):
        admit(handler, path, worker_id)
        arena.tokens.revoke(WORKER)
        state["before"] = arena.rows()

    monkeypatch.setattr(server.Handler, "_admit_worker_identity", admit_then_revoke)
    answer = arena.call(route, payload)
    assert_refused(arena, state["before"], answer, 401)


@every_route
def test_identity_budget_refuses_without_effect(arena, route):
    payload = arena.prepare(route)
    policy = server._worker_rate_policy
    for _ in range(ROUTE_LIMITS[route]):
        assert policy.admit_authenticated(route, WORKER)
    before = arena.rows()
    assert_refused(arena, before, arena.call(route, payload), 429)
    # The budget belongs to one identity: another Worker is not locked out.
    assert arena.call(route, envelope(route, arena.other, worker=OTHER))[0] not in (401, 429)


@every_route
def test_peer_budget_refuses_before_parsing(arena, route, monkeypatch):
    payload = arena.prepare(route)
    for _ in range(10 * ROUTE_LIMITS[route]):
        assert server._worker_rate_policy.route_peer[route].allow("127.0.0.1")

    def unexpected(*args, **kwargs):
        raise AssertionError("request parsed above the peer budget")

    monkeypatch.setattr(server, "read_worker_json", unexpected)
    before = arena.rows()
    # A forwarded address must not open a fresh budget.
    assert_refused(arena, before, arena.call(route, payload, [("X-Forwarded-For", "192.0.2.1")]), 429)


@every_route
def test_malformed_http_is_refused_without_effect(arena, route):
    payload = arena.prepare(route)
    body = json.dumps(payload).encode()
    json_type = ("Content-Type", "application/json")
    length = ("Content-Length", str(len(body)))
    repeated = body[:-1] + b',"token":"x"}'
    nested = json.dumps({**payload, "extra": json.loads("[" * 17 + "]" * 17)}).encode()
    oversized = body + b" " * (2049 - len(body))
    before = arena.rows()
    for name, data, headers, expected in (
        ("content type", body, [("Content-Type", "text/plain"), length], 415),
        ("no length", b"", [json_type], 400),
        ("two lengths", body, [json_type, length, length], 400),
        ("transfer encoding", body, [json_type, length, ("Transfer-Encoding", "chunked")], 400),
        ("too large", oversized, [json_type, ("Content-Length", "2049")], 413),
        ("repeated key", repeated, [json_type, ("Content-Length", str(len(repeated)))], 400),
        ("nesting", nested, [json_type, ("Content-Length", str(len(nested)))], 400),
        ("array", b"[]", [json_type, ("Content-Length", "2")], 400),
    ):
        answer = arena.raw(PREFIX + route, data, headers)
        assert answer[0] == expected, (name, answer)
        assert_refused(arena, before, answer, expected)
    assert_refused(arena, before, arena.raw(PREFIX + route + "?x=1", body, [json_type, length]), 400)


@every_route
def test_unexpected_fields_and_nonce_are_refused_without_effect(arena, route):
    payload = arena.prepare(route)
    before = arena.rows()
    refused = 401 if route == "job" else 400
    assert_refused(arena, before, arena.call(route, {**payload, "unexpected": 1}), refused)
    if route in WITHOUT_NONCE:
        return
    malformed = 409 if route in ("update-reserve", "update-release", "update-hold-status") else 400
    for nonce in ("short", NONCE.upper(), 1, None):
        assert_refused(arena, before, arena.call(route, {**payload, "nonce": nonce}), malformed)


def test_stop_observer_accepts_only_the_pinned_supervisor(arena):
    ec = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ec")
    from cryptography.hazmat.primitives import hashes, serialization
    from remote_worker_stop_observer import observation_bytes

    route = OBSERVER.rsplit("/", 1)[1]
    pinned, stranger = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    WorkerUpdatePause(arena.path).pin_native_stop_observer(WORKER, pinned.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))

    def observe(worker, key, **extra):
        evidence = {"worker_id": worker, "instance_id": "6" * 32}
        signature = key.sign(observation_bytes("assignment", evidence), ec.ECDSA(hashes.SHA256()))
        body = json.dumps({"event": "assignment", "evidence": evidence,
                           "signature": signature.hex(), **extra}).encode()
        return arena.raw(OBSERVER, body, [("Content-Type", "application/json"),
                                          ("Content-Length", str(len(body)))])

    before = arena.rows()
    assert observe(WORKER, pinned) == (200, {"state": "waiting", "instance_id": "6" * 32})
    assert_refused(arena, before, observe(WORKER, stranger), 401)
    assert_refused(arena, before, observe(OTHER, pinned), 401)
    # A Worker credential is not an observer credential.
    assert_refused(arena, before, observe(WORKER, stranger, token=arena.token), 400)
    policy = server._worker_rate_policy
    assert len(policy.identity[route].events[WORKER]) == 1
    while policy.admit_authenticated(route, WORKER):
        pass
    assert_refused(arena, before, observe(WORKER, pinned), 429)
