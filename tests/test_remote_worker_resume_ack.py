"""Issue #309: signed Resume ACK activates exactly one fresh lease."""
import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
import worker_backend
from cryptography.hazmat.primitives.asymmetric import ec
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_phone_sandbox import MODEL_SHA
from remote_worker_resume_ack import ResumeAcknowledgement
from remote_worker_resume_transport import RESUME_TTL_SECONDS, ResumeCheckpointTransport
from remote_worker_stop_observer import observation_bytes, resume_observation_bytes
from remote_worker_tokens import WorkerTokenStore
from test_remote_worker_phone_sandbox import WORKER, sandbox  # noqa: F401
from test_remote_worker_resume_transport import (  # noqa: F401
    BOOT, JOB, ORIGIN, OTHER_BOOT, Paused, http, paused,
)

INSTANCE = "2" * 32


def prepare(game):
    """Install the ACK service on the same database and boot clock."""
    game.ack = ResumeAcknowledgement(game.path, boot_clock=game.boot)
    return game


@pytest.fixture
def ready(paused):  # noqa: F811
    prepare(paused)
    paused.generation = paused.authorize()["resume_generation_id"]
    return paused


def evidence(game, **changes):
    return {"worker_id": WORKER, "job_id": JOB, "request_id": game.request_id,
            "checkpoint_sha256": game.sha, "instance_id": INSTANCE, "model_sha256": MODEL_SHA,
            "resume_generation_id": game.generation, **changes}


def acknowledge(game, *, signature=None, token=None, instance=INSTANCE, model=MODEL_SHA,
                generation=None, **binding):
    generation = generation or game.generation
    if signature is None:
        signature = game.sign(resume_observation_bytes(evidence(
            game, instance_id=instance, model_sha256=model, resume_generation_id=generation)))
    return game.ack.acknowledge(game.binding(**binding), generation, instance_id=instance,
                                model_sha256=model, signature=signature,
                                machine_token=token or game.token)


def poll(game):
    return game.post("job-poll", game.who)[1]


def assert_refused(game, call, error=ValueError):
    before = game.domain_state()
    with pytest.raises(error):
        call()
    assert game.domain_state() == before
    assert "job" not in poll(game)


def test_ack_activates_only_the_reserved_lease(ready):
    assert "job" not in poll(ready)
    before = json.loads(ready.sql("SELECT job_json FROM worker_inference_assignments")[0][0])
    assert acknowledge(ready) == {"state": "resume_acknowledged",
                                  "resume_generation_id": ready.generation}
    job = poll(ready)["job"]
    assert job["lease_token"] != ready.lease
    assert hashlib.sha256(job["lease_token"].encode()).hexdigest() == ready.generation
    # The same position and task: only the lease is new.
    assert {**job, "lease_token": None} == {**before, "lease_token": None}
    state, job_id, deadline, updated = ready.sql(
        "SELECT state,job_id,deadline,updated_at FROM worker_job_safety")[0]
    assert (state, job_id) == ("running", JOB) and deadline == updated + job["timeout_seconds"]
    for table in ("worker_update_resume", "worker_update_pause_requests", "worker_resume_authorizations"):
        assert ready.sql(f"SELECT * FROM {table}") == []


def test_lost_reply_retry_returns_the_receipt_and_writes_nothing(ready):
    first = acknowledge(ready)
    before = ready.domain_state()
    # A process restart, a host reboot and an elapsed reservation do not matter.
    ready.boot.boot_id, ready.boot.seconds = OTHER_BOOT, 5.0
    prepare(ready)
    assert acknowledge(ready) == first
    assert ready.domain_state() == before
    for changes in ({"instance": "3" * 32}, {"model": "0" * 64}, {"credential_generation": "5" * 32},
                    {"origin": "https://other.example"}):
        with pytest.raises(ValueError):
            acknowledge(ready, **changes)
    with pytest.raises(ValueError):
        ready.authorize()
    assert ready.domain_state() == before


def test_concurrent_acks_create_one_generation(ready):
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: acknowledge(ready), range(16)))
    assert all(reply == replies[0] for reply in replies)
    assert ready.sql("SELECT COUNT(*) FROM worker_resume_receipts") == [(1,)]
    assert poll(ready)["state"] == "assigned"


def test_only_the_pinned_supervisor_can_prove_native_acceptance(ready):
    stranger = ec.generate_private_key(ec.SECP256R1())
    message = resume_observation_bytes(evidence(ready))
    good, ready.signer = ready.signer, stranger
    assert_refused(ready, lambda: acknowledge(ready))
    ready.signer = good
    # A signed STOP event of the same supervisor is not a resume.
    started = {"worker_id": WORKER, "job_id": JOB, "instance_id": INSTANCE, "lease_sha256": ready.generation}
    assert_refused(ready, lambda: acknowledge(
        ready, signature=ready.sign(observation_bytes("started", started))))
    for field, value in (("instance_id", "3" * 32), ("model_sha256", "0" * 64),
                         ("checkpoint_sha256", "0" * 64), ("resume_generation_id", "0" * 64),
                         ("request_id", "0" * 32), ("job_id", "resume_other_123456")):
        other = ready.sign(resume_observation_bytes(evidence(ready, **{field: value})))
        assert_refused(ready, lambda: acknowledge(ready, signature=other))
    assert_refused(ready, lambda: acknowledge(ready, signature=message[:70]))


@pytest.mark.parametrize("changes", [
    {"model": "0" * 64}, {"instance": "1" * 32}, {"generation": "0" * 64},
    {"origin": "https://other.example"}, {"credential_generation": "5" * 32},
])
def test_correctly_signed_but_wrong_identity_is_refused(ready, changes):
    assert_refused(ready, lambda: acknowledge(ready, **changes))


def test_expired_rebooted_or_replaced_reservation_is_refused(ready):
    ready.boot.seconds += RESUME_TTL_SECONDS
    assert_refused(ready, lambda: acknowledge(ready))
    old, ready.generation = ready.generation, ready.authorize()["resume_generation_id"]
    assert_refused(ready, lambda: acknowledge(ready, generation=old))
    ready.boot.boot_id = OTHER_BOOT
    assert_refused(ready, lambda: acknowledge(ready))
    ready.boot.boot_id = BOOT
    assert acknowledge(ready)["state"] == "resume_acknowledged"


def test_revoked_or_replaced_credential_is_refused(ready):
    store = WorkerTokenStore(ready.path)
    store.revoke(WORKER)
    before = ready.domain_state()
    with pytest.raises(PermissionError):
        acknowledge(ready)
    fresh = store.issue(WORKER, ttl_seconds=600)
    with pytest.raises(ValueError, match="expired or replaced"):
        acknowledge(ready, token=fresh)
    after = ready.domain_state()
    assert {k: v for k, v in after.items() if not k.startswith("worker_token")} == {
        k: v for k, v in before.items() if not k.startswith("worker_token")}


@pytest.mark.parametrize("statement", [
    "INSERT INTO worker_update_holds (worker_id,hold_token,created_at,expires_at) VALUES ('{w}','{h}',1,2)",
    "UPDATE worker_update_resume SET checkpoint_json=checkpoint_json||' '",
    "UPDATE worker_update_pause_requests SET phase='requested'",
    "UPDATE worker_job_safety SET state='idle_confirmed'",
    "UPDATE worker_inference_assignments SET admission_json=NULL",
    "INSERT INTO worker_idle_update_recovery (worker_id,released_at) VALUES ('{w}',1)",
    "INSERT INTO worker_result_journal (job_id,worker_id,result_json,state,created_at) "
    "VALUES ('another_job_123456','{w}','{{}}','pending_application',1)",
    "INSERT INTO worker_inference_results VALUES ('{w}','{j}','{{}}',1)",
])
def test_changed_state_blocks_activation(ready, statement):
    ready.sql(statement.format(w=WORKER, h="b" * 64, j=JOB))
    assert_refused(ready, lambda: acknowledge(ready))


@pytest.mark.parametrize("trigger", [
    "BEFORE INSERT ON worker_resume_receipts", "BEFORE UPDATE ON worker_inference_assignments",
    "BEFORE UPDATE ON worker_job_safety", "BEFORE DELETE ON worker_update_resume",
    "BEFORE DELETE ON worker_update_pause_requests", "BEFORE DELETE ON worker_resume_authorizations",
])
def test_failure_at_any_write_rolls_everything_back(ready, trigger):
    ready.sql(f"CREATE TRIGGER fail_resume {trigger} BEGIN SELECT RAISE(ABORT,'disk'); END")
    assert_refused(ready, lambda: acknowledge(ready), sqlite3.Error)
    ready.sql("DROP TRIGGER fail_resume")
    assert acknowledge(ready)["state"] == "resume_acknowledged"
    assert poll(ready)["state"] == "assigned"


def result(game, uci="e7e5", lease=None):
    lease = lease or poll(game)["job"]["lease_token"]
    return game.post("job-result", {**game.who, "result": {
        "version": 2, "job_id": JOB, "lease_token": lease, "uci": uci}})


def test_old_lease_stays_dead_and_the_fresh_one_finishes_the_move(ready):
    acknowledge(ready)
    assert result(ready, lease=ready.lease)[0] != 200
    assert ready.sql("SELECT * FROM worker_inference_results") == []
    assert result(ready)[0] == 200
    assert WorkerInferenceDelivery(ready.path).read_arena_result(WORKER, JOB) == "e7e5"


def test_resumed_job_can_be_stopped_and_resumed_again(ready):
    first = ready.generation
    acknowledge(ready)
    ready.stop(instance="6" * 32, hold="c" * 64)
    # The old proof cannot answer the second STOP.
    ready.generation = ready.authorize()["resume_generation_id"]
    assert ready.generation != first
    assert_refused(ready, lambda: acknowledge(ready))  # Instance of the first resume.
    assert acknowledge(ready, instance="7" * 32)["resume_generation_id"] == ready.generation
    assert ready.sql("SELECT COUNT(*) FROM worker_resume_receipts") == [(2,)]
    assert result(ready)[0] == 200


def test_move_finished_before_stop_is_computed_again_once(sandbox, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ARENA_ANDROID_STOP_OBSERVER_API_ENABLED", "1")
    game = prepare(Paused(*sandbox, completed="d7d5"))
    assert len(game.sql("SELECT * FROM worker_inference_results")) == 1
    game.generation = game.authorize()["resume_generation_id"]
    acknowledge(game)
    # The signed copy survives; the unapplied receipt no longer blocks the job.
    assert game.sql("SELECT uci FROM worker_native_stop_completed_results") == [("d7d5",)]
    assert game.sql("SELECT * FROM worker_inference_results") == []
    assert result(game)[0] == 200
    assert WorkerInferenceDelivery(game.path).read_arena_result(WORKER, JOB) == "e7e5"


def test_older_code_after_rollback_sees_an_ordinary_running_job(ready):
    acknowledge(ready)
    ready.sql("DROP TABLE worker_resume_receipts")
    assert ResumeCheckpointTransport(ready.path).pause.resume_status(WORKER)["state"] == "no_checkpoint"
    assert poll(ready)["state"] == "assigned"


def send(game, http, **changes):  # noqa: F811
    fields = {"resume_generation_id": game.generation, "instance_id": INSTANCE, "model_sha256": MODEL_SHA,
              "signature": game.sign(resume_observation_bytes(evidence(game))).hex(), **changes}
    code, _, body = http("resume-acknowledge", **fields)
    return code, json.loads(body)


@pytest.fixture
def web(http, paused):  # noqa: F811
    # The HTTP adapter uses the real boot clock, so reserve through it as well.
    prepare(paused).generation = json.loads(http("resume-authorize")[2])["resume_generation_id"]
    return http


def test_http_ack_is_bound_idempotent_and_hides_the_lease(web, paused):  # noqa: F811
    code, reply = send(paused, web)
    assert code == 200
    assert reply["state"] == "resume_acknowledged" and reply["resume_available"] is False
    assert reply["resume_generation_id"] == paused.generation and reply["origin"] == ORIGIN
    assert send(paused, web) == (200, reply)
    assert poll(paused)["job"]["lease_token"] not in json.dumps(reply)


@pytest.mark.parametrize(("changes", "code"), [
    ({"signature": "ab" * 70}, 409), ({"token": "wrong-token-that-is-long-enough"}, 401),
    ({"signature": "zz" * 70}, 400), ({"signature": "a" * 141}, 400), ({"signature": "ab" * 73}, 400),
    ({"signature": "ab" * 70 + "\n"}, 400), ({"instance_id": "x"}, 400), ({"model_sha256": 1}, 400),
    ({"extra": "1"}, 400), ({"drop": ("signature",)}, 400), ({"origin": "https://other.example"}, 400),
])
def test_http_refusals_change_nothing(web, paused, changes, code):  # noqa: F811
    before = paused.domain_state()
    status, reply = send(paused, web, **changes)
    assert (status, set(reply)) == (code, {"error"})
    assert paused.domain_state() == before


def test_http_conflict_and_code_gate(web, paused, monkeypatch):  # noqa: F811
    paused.sql("UPDATE worker_job_safety SET state='idle_confirmed'")
    assert send(paused, web)[0] == 409
    monkeypatch.setattr(worker_backend, "RESUME_CHECKPOINT_TRANSPORT_ENABLED", False)
    assert send(paused, web)[0] == 503
