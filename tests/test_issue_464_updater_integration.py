"""#464: Android updater end to end against the real coordinator HTTP routes.

A simulated phone follows the native order: journal the hold token, reserve,
report progress, install, release, reconcile. The coordinator runs on loopback
with a temporary database and can be restarted between any two steps. Lost
replies are modelled by ignoring an answer the server already committed.
Nothing here installs an APK; physical acceptance stays in #473.
"""
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
import json
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest

import server
from remote_worker_job_registry import WorkerJobRegistry
from remote_worker_rate_policy import WorkerRatePolicy
from remote_worker_tokens import WorkerTokenStore
from remote_worker_update_events import initialize_update_events, update_history
from remote_worker_update_pause import WorkerUpdatePause

WORKER = "android_1234567890abcdef"
OTHER = "android_fedcba0987654321"
MODEL = "a" * 64
RELEASE = "c" * 64
PROGRESS = ("download_started", "downloaded", "verified", "awaiting_consent", "install_submitted")


class Coordinator:
    def __init__(self, db, monkeypatch):
        self.db, self.monkeypatch, self.http = db, monkeypatch, None
        self.start()

    def start(self):
        self.monkeypatch.setattr(server, "_worker_rate_policy", WorkerRatePolicy())
        initialize_update_events(self.db)
        self.jobs = WorkerJobRegistry(self.db)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(
            target=self.http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def stop(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(timeout=5)

    def restart(self):
        self.stop()
        self.start()

    def post(self, route, payload):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.http.server_port}/api/remote-workers/{route}",
            data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def sql(self, statement, values=()):
        with sqlite3.connect(self.db) as db:
            return db.execute(statement, values).fetchall()

    def set_idle(self, worker=WORKER, age=0):
        self.sql("INSERT OR REPLACE INTO worker_job_safety VALUES (?,NULL,'idle_confirmed',NULL,?)",
                 (worker, time.time() - age))


class Phone:
    """Holds only what the native journals keep across a process restart."""

    def __init__(self, arena, worker=WORKER, channel="latest"):
        self.arena, self.worker, self.channel = arena, worker, channel
        self.token = WorkerTokenStore(arena.db).issue(worker, ttl_seconds=3600)
        self.operation = secrets.token_hex(16)
        self.hold = None

    def call(self, route, **fields):
        nonce = secrets.token_hex(16)
        status, body = self.arena.post(route, {
            "worker_id": self.worker, "token": self.token, "nonce": nonce, **fields})
        if status == 200:
            assert (body["authenticated"], body["source"], body["worker_id"], body["nonce"]) == (
                True, "coordinator", self.worker, nonce)
            assert body.get("install_allowed", False) is False
        assert self.token not in json.dumps(body)
        return status, body

    def reserve(self):
        self.hold = secrets.token_hex(32)
        return self.call("update-reserve", hold_token=self.hold)

    def release(self):
        status, body = self.call("update-release", hold_token=self.hold)
        assert self.hold not in json.dumps(body)
        return status, body

    def hold_status(self):
        status, body = self.call("update-hold-status", hold_token=self.hold)
        return body["state"] if status == 200 else status

    def report(self, phase, *, reason=None, **changed):
        outcome = {"confirmed_after_restart": "succeeded", "failed": "failed",
                   "cancelled": "cancelled"}.get(phase, "pending")
        event = {
            "schema_version": 1, "event_id": secrets.token_hex(16), "operation_id": self.operation,
            "phase": phase, "previous_version_code": 1003, "target_version_code": 1004,
            "release_identity": RELEASE, "channel": self.channel, "outcome": outcome,
            "reason_code": reason, "observed_at": int(time.time()),
            "evidence_kind": "package_manager" if phase == "confirmed_after_restart" else "declared",
            **changed,
        }
        return self.call("update-event", event=event)

    def ready(self):
        status, body = self.call("ready", model_sha256=MODEL)
        return body["state"] if status == 200 else status


@pytest.fixture
def arena(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_PHONE_WORKER_API_ENABLED", "1")
    db = tmp_path / "arena.sqlite3"
    monkeypatch.setattr(server, "DB", db)
    coordinator = Coordinator(db, monkeypatch)
    yield coordinator
    coordinator.stop()


def assert_assignment_blocked(arena, worker=WORKER):
    with pytest.raises(ValueError):
        arena.jobs.assign(worker, "job_12345678", timeout_seconds=30)


@pytest.mark.parametrize("channel", ["latest", "pre-release"])
def test_update_survives_restarts_and_lost_replies_in_both_channels(arena, channel):
    phone = Phone(arena, channel=channel)
    arena.set_idle()
    for phase in PROGRESS[:3]:
        assert phone.report(phase)[0] == 200
    assert phone.reserve()[0] == 200  # reply lost: the phone only knows its journal
    arena.restart()
    assert phone.hold_status() == "active"
    assert_assignment_blocked(arena)

    for phase in PROGRESS[3:]:
        assert phone.report(phase)[0] == 200
    arena.restart()  # the phone meanwhile runs the new version
    first = phone.release()[1]["released_at_unix_ms"]  # reply lost as well
    arena.restart()
    status, again = phone.release()
    assert status == 200 and again["released_at_unix_ms"] == first and again["state"] == "unknown"
    assert phone.report("confirmed_after_restart", channel=channel)[0] == 200

    # Releasing is not idle: only the one-time on-phone readiness restores work.
    assert_assignment_blocked(arena)
    assert phone.ready() == "ready"
    assert arena.jobs.state(WORKER) == "idle_confirmed"
    operation, = update_history(arena.db)["workers"][0]["operations"]
    assert (operation["state"], operation["channel"], operation["gap"]) == ("succeeded", channel, False)


def test_reports_never_acknowledge_release_or_unblock(arena):
    phone = Phone(arena)
    arena.set_idle()
    assert phone.reserve()[0] == 200
    for phase in (*PROGRESS, "confirmed_after_restart"):
        assert phone.report(phase)[0] == 200
    assert update_history(arena.db)["workers"][0]["operations"][0]["state"] == "succeeded"
    assert phone.hold_status() == "active"
    assert phone.ready() != "ready"
    assert_assignment_blocked(arena)


def test_unavailable_reporting_does_not_block_reconciliation(arena):
    phone = Phone(arena)
    arena.set_idle()
    assert phone.reserve()[0] == 200
    arena.sql("DROP TABLE worker_update_events")
    assert phone.report("install_submitted")[0] == 503
    assert phone.release()[0] == 200
    assert phone.ready() == "ready"


@pytest.mark.parametrize("cause", ["refused", "never_delivered"])
def test_reservation_that_never_existed_can_be_reconciled(arena, cause):
    """The hold is journaled before the request, so the phone must get out."""
    phone = Phone(arena)
    if cause == "refused":  # idle proof went stale while the APK was verified
        arena.set_idle(age=31)
        assert phone.reserve()[0] == 409
    else:
        arena.set_idle()
        phone.hold = secrets.token_hex(32)
    before = arena.sql("SELECT * FROM worker_job_safety")
    assert phone.hold_status() == "absent"

    status, released = phone.release()
    assert status == 200 and released["released"] is True
    # Nothing was reserved, so nothing about the Worker may change.
    assert arena.sql("SELECT * FROM worker_job_safety") == before
    assert arena.sql("SELECT * FROM worker_idle_update_recovery") == []

    # A delayed copy of the original request can no longer create the hold.
    arena.set_idle()
    arena.restart()
    assert phone.call("update-reserve", hold_token=phone.hold)[0] == 409
    assert arena.sql("SELECT * FROM worker_update_holds") == []
    assert phone.release()[1]["released_at_unix_ms"] == released["released_at_unix_ms"]
    assert phone.reserve()[0] == 200  # and the next attempt starts clean


def test_never_reserved_token_does_not_disturb_another_reservation(arena):
    phone = Phone(arena)
    arena.set_idle()
    assert phone.reserve()[0] == 200
    active = phone.hold
    assert phone.reserve()[0] == 409
    assert phone.release()[0] == 409
    assert arena.jobs.validate_update_hold(WORKER, active)
    assert arena.sql("SELECT * FROM worker_update_release_receipts") == []


def test_concurrent_reservations_leave_exactly_one_hold(arena):
    phones = [Phone(arena), Phone(arena, OTHER)]
    for phone in phones:
        arena.set_idle(phone.worker)
    attempts = [(phone, secrets.token_hex(32)) for phone in phones for _ in range(4)]
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(
            lambda item: item[0].call("update-reserve", hold_token=item[1])[0], attempts))
    for phone in phones:
        won = [hold for (owner, hold), code in zip(attempts, codes) if owner is phone and code == 200]
        assert arena.sql("SELECT hold_token FROM worker_update_holds WHERE worker_id=?",
                         (phone.worker,)) == [(won[0],)] and len(won) == 1


@pytest.mark.parametrize("change", ["revoke", "expire"])
def test_lost_credential_keeps_hold_until_a_current_token_releases_it(arena, change):
    phone = Phone(arena)
    arena.set_idle()
    assert phone.reserve()[0] == 200
    if change == "revoke":
        WorkerTokenStore(arena.db).revoke(WORKER)
    else:
        arena.sql("UPDATE worker_tokens SET expires_at=?", (int(time.time()) - 1,))
    assert phone.hold_status() == 401 and phone.release()[0] == 401
    assert phone.report("install_submitted")[0] == 401
    assert arena.jobs.validate_update_hold(WORKER, phone.hold)
    phone.token = WorkerTokenStore(arena.db).issue(WORKER, ttl_seconds=3600)
    assert phone.release()[0] == 200


def test_other_worker_cannot_see_or_release_the_hold(arena):
    phone, other = Phone(arena), Phone(arena, OTHER)
    arena.set_idle()
    assert phone.reserve()[0] == 200
    other.hold, other.operation = phone.hold, phone.operation
    assert phone.report("download_started")[0] == 200
    assert other.hold_status() == "absent"
    # Retires the token for OTHER only.
    assert other.release()[0] == 200
    assert other.report("downloaded")[0] == 409
    assert phone.hold_status() == "active"


def test_channel_change_needs_a_new_operation_and_keeps_the_hold(arena):
    phone = Phone(arena)
    arena.set_idle()
    assert phone.report("download_started")[0] == 200
    assert phone.reserve()[0] == 200
    phone.channel = "pre-release"
    assert phone.report("downloaded")[0] == 409
    assert phone.hold_status() == "active"
    phone.operation = secrets.token_hex(16)
    assert phone.report("download_started")[0] == 200
    channels = {op["channel"] for op in update_history(arena.db)["workers"][0]["operations"]}
    assert channels == {"latest", "pre-release"}


@pytest.mark.parametrize("phase,reason", [
    ("cancelled", "consent_declined"), ("failed", "signature_mismatch")])
def test_cancelled_or_wrongly_signed_update_returns_to_work_without_success(arena, phase, reason):
    phone = Phone(arena)
    arena.set_idle()
    assert phone.reserve()[0] == 200
    assert phone.report("install_submitted")[0] == 200
    assert phone.report(phase, reason=reason)[0] == 200
    assert phone.report("confirmed_after_restart")[0] == 409
    assert phone.hold_status() == "active"  # the report did not release it
    assert phone.release()[0] == 200
    assert phone.ready() == "ready"
    assert update_history(arena.db)["workers"][0]["operations"][0]["state"] == phase


def test_failed_release_write_rolls_back_completely(arena):
    phone = Phone(arena)
    arena.set_idle()
    assert phone.reserve()[0] == 200
    arena.sql("""CREATE TRIGGER fail_receipt BEFORE INSERT ON worker_update_release_receipts
                 BEGIN SELECT RAISE(ABORT, 'disk'); END""")
    assert phone.release()[0] == 500
    assert phone.hold_status() == "active"
    assert arena.jobs.state(WORKER) == "idle_confirmed"
    assert arena.sql("SELECT * FROM worker_idle_update_recovery") == []
    arena.sql("DROP TRIGGER fail_receipt")
    assert phone.release()[0] == 200


def interrupt_game(arena, hold):
    job, now = "job_12345678", time.time()
    arena.sql("INSERT OR REPLACE INTO worker_job_safety VALUES (?,?,'running',?,?)",
              (WORKER, job, now + 60, now))
    pause = WorkerUpdatePause(arena.db)
    request = pause.request(WORKER, job)
    pause.acknowledge(WORKER, job, request, worker_stopped=True, checkpoint_verified=True)
    checkpoint = {"schema_version": 1, "job_id": job, "resume_mode": "restart", "payload": {}}

    def finalize():
        return pause.finalize_verified_pause(
            WORKER, job, request, hold_token=hold, checkpoint=checkpoint,
            worker_stopped_verified=True, checkpoint_verifier=lambda value: value == checkpoint)
    return pause, checkpoint, finalize


def test_interrupted_game_keeps_checkpoint_through_the_whole_update(arena):
    phone = Phone(arena)
    phone.hold = secrets.token_hex(32)
    pause, checkpoint, finalize = interrupt_game(arena, phone.hold)
    finalize()
    arena.restart()
    assert phone.hold_status() == "active"
    assert phone.report("install_submitted")[0] == 200
    assert phone.release()[0] == 200
    arena.restart()
    # Neither the release nor the success report resumes or discards the game.
    assert phone.report("confirmed_after_restart")[0] == 200
    assert phone.ready() != "ready"
    assert arena.sql("SELECT * FROM worker_idle_update_recovery") == []
    assert phone.call("update-resume-status")[1]["resume_available"] is False
    assert pause.read_resume_checkpoint(WORKER)["checkpoint"] == checkpoint
    assert_assignment_blocked(arena)


def test_retired_token_cannot_finalize_a_paused_game(arena):
    phone = Phone(arena)
    phone.hold = secrets.token_hex(32)
    _, _, finalize = interrupt_game(arena, phone.hold)
    assert phone.release()[0] == 200
    assert arena.jobs.state(WORKER) == "running"
    with pytest.raises(ValueError, match="already released"):
        finalize()
    assert arena.sql("SELECT * FROM worker_update_holds") == []
