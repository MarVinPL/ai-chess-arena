"""#853: one-time consent for the first GGUF download of an UNKNOWN phone."""
import json
import sqlite3
import threading
from contextlib import closing

import pytest

import remote_worker_tokens
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_job_binding import BoundWorkerResults
from remote_worker_jobs import DurableWorkerJobs, RECONCILIATION_CONFLICT_TABLES
from remote_worker_preparation_proof import CHALLENGE_TTL_SECONDS, OBSERVATION, WorkerPreparationProof
from remote_worker_tokens import WorkerTokenStore
from remote_worker_update_pause import WorkerUpdatePause
from tests.test_worker_preparation_requests import ART, W, env, rows, seed_admitted  # noqa: F401

ORIGIN = 'https://arena.example'


@pytest.fixture
def unknown(env):  # noqa: F811
    path, now, token, requests = env
    WorkerUpdatePause(path, clock=requests.clock)
    BoundWorkerResults(path, clock=requests.clock)
    WorkerInferenceDelivery(path, clock=requests.clock)
    DurableWorkerJobs(path, clock=requests.clock).invalidate(W)
    return path, now, token, WorkerPreparationProof(path, clock=requests.clock)


def write(path, sql, *args):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql, args)


def challenge(proof, token, model=(1, 2), origin=ORIGIN):
    return proof.challenge(W, *model, origin=origin, machine_token=token)['challenge_id']


def prove(proof, token, challenge_id, *, model=(1, 2), origin=ORIGIN, observation=OBSERVATION):
    return proof.prove(W, challenge_id, *model, dict(observation), origin=origin, machine_token=token)


def safety(path):
    return rows(path, 'SELECT state,job_id,deadline FROM worker_job_safety')


def assert_no_hold(path):
    assert rows(path, 'SELECT count(*) FROM worker_resource_reservations') == [(0,)]


def test_unknown_phone_downloads_once_and_stays_unknown(unknown):
    path, now, token, proof = unknown
    with pytest.raises(ValueError, match='not confirmed idle'):
        proof.request(W, 1, 2, machine_token=token)
    used = challenge(proof, token)
    hold = prove(proof, token, used)
    rid = hold['reservation_id']
    assert hold['state'] == 'resource_reserved' and hold['artifact'] == ART
    assert hold['expires_at_unix_ms'] - hold['checked_at_unix_ms'] == 900_000
    # The normal APK contract of the hold works without the idle promotion.
    now[0] += 90
    proof.reservations.keep_alive(W, machine_token=token, reservation_id=rid, purpose='prepare_gguf')
    assert proof.reservations.validate(W, rid, 'prepare_gguf', ART, machine_token=token)
    assert proof.request(W, 1, 2, machine_token=token)['reservation_id'] == rid  # app killed, resumed
    with pytest.raises(ValueError):
        prove(proof, token, used)
    assert safety(path) == [('unknown', None, None)]
    assert proof.complete(W, rid, 'prepared', ART['sha256'], ART['size_bytes'], machine_token=token)
    assert safety(path) == [('unknown', None, None)]
    assert_no_hold(path)
    # Neither inference, an update, nor a second hold follows from it.
    delivery = WorkerInferenceDelivery(path, clock=proof.clock)
    assert delivery.register_local_ready(W, ART['sha256'], 4, machine_token=token) == 'blocked'
    assert DurableWorkerJobs(path, clock=proof.clock).update_safety_snapshot(W)[0] == 'unknown'
    with pytest.raises(ValueError):
        prove(proof, token, used)
    with pytest.raises(ValueError):
        proof.request(W, 1, 2, machine_token=token)


@pytest.mark.parametrize('field', sorted(OBSERVATION))
@pytest.mark.parametrize('value', [False, None, 'true', 'missing'])
def test_phone_must_confirm_every_local_check(unknown, field, value):
    path, now, token, proof = unknown
    used = challenge(proof, token)
    observation = dict(OBSERVATION, **{field: value})
    if value == 'missing':
        del observation[field]
    with pytest.raises(ValueError, match='local quiescence'):
        prove(proof, token, used, observation=observation)
    assert_no_hold(path)
    assert prove(proof, token, used)  # a refusal does not consume the challenge


def test_challenge_expires_and_only_the_newest_counts(unknown):
    path, now, token, proof = unknown
    first = challenge(proof, token)
    second = challenge(proof, token)
    with pytest.raises(ValueError, match='superseded'):
        prove(proof, token, first)
    now[0] += CHALLENGE_TTL_SECONDS
    with pytest.raises(ValueError, match='expired'):
        prove(proof, token, second)
    with pytest.raises(ValueError):
        prove(proof, token, 'f' * 64)
    assert_no_hold(path)


@pytest.mark.parametrize('change', ['restart', 'rotate', 'revoke', 'origin', 'model', 'admission', 'safety'])
def test_changed_binding_refuses(unknown, change, monkeypatch):
    path, now, token, proof = unknown
    seed_admitted(path, dict(ART, model_id=5, version_id=6, decision_id=7, sha256='c' * 64), name='Other')
    used = challenge(proof, token)
    options, error = {}, ValueError
    if change == 'restart':
        monkeypatch.setattr(remote_worker_tokens, '_REVISION_KEY', b'n' * 32)
    elif change == 'rotate':
        token = WorkerTokenStore(path, clock=proof.clock).issue(W)
    elif change == 'revoke':
        WorkerTokenStore(path, clock=proof.clock).revoke(W)
        error = PermissionError
    elif change == 'origin':
        options['origin'] = 'https://other.example'
    elif change == 'model':
        options['model'] = (5, 6)
    elif change == 'admission':
        write(path, "UPDATE model_admission_decisions SET status='revoked'")
    else:
        now[0] += 1
        DurableWorkerJobs(path, clock=proof.clock).invalidate(W)
    with pytest.raises(error):
        prove(proof, token, used, **options)
    assert_no_hold(path)
    assert rows(path, 'SELECT consumed_at,reservation_id FROM worker_preparation_challenges') == [(None, None)]


HEX = 'd' * 64
BLOCKERS = {
    'running': ("UPDATE worker_job_safety SET state='running',job_id='job_12345678',deadline=500",),
    'idle': ("UPDATE worker_job_safety SET state='idle_confirmed'",),
    'worker_update_holds': ('INSERT INTO worker_update_holds VALUES (?,?,100,400)', W, HEX),
    'worker_update_pause_requests': (
        "INSERT INTO worker_update_pause_requests(worker_id,job_id,request_id,phase,created_at) "
        "VALUES (?,'job_12345678','r','requested',100)", W),
    'worker_update_resume': ("INSERT INTO worker_update_resume VALUES (?,'job_12345678','r','{}','x',100)", W),
    'worker_idle_update_recovery': ('INSERT INTO worker_idle_update_recovery VALUES (?,100)', W),
    'worker_inference_assignments': None,
    'worker_journal_init_fences': ("INSERT INTO worker_journal_init_fences VALUES (?,'n',x'00',100)", W),
    'worker_resource_reservations': (
        "INSERT INTO worker_resource_reservations VALUES (?,?,'prepare_gguf',x'00','{}',1,2)", W, HEX),
    'worker_model_maintenance_holds': ('INSERT INTO worker_model_maintenance_holds VALUES (?,?,1,2)', W, HEX),
    'pending_result': ("INSERT INTO worker_result_journal(job_id,worker_id,result_json,state,created_at) "
                       "VALUES ('job_12345678',?,'{}','pending_application',100)", W),
    'lost_bound_job': ("INSERT INTO remote_job_binding VALUES ('job_12345678',?,1,1,'x','fen')", W),
    'open_handoff': ("INSERT INTO worker_native_stop_handoffs VALUES (?,'job_12345678',?)", W, HEX),
    'running_execution': (
        "INSERT INTO worker_native_stop_executions(lease_sha256,worker_id,job_id,instance_id,started_signature) "
        "VALUES (?,?,'job_12345678','i',x'00')", HEX, W),
}


def block(path, name):
    if BLOCKERS[name] is not None:
        return write(path, *BLOCKERS[name])
    with closing(sqlite3.connect(path)) as db, db:
        columns = {r[1]: r[2] for r in db.execute(f'PRAGMA table_info({name})') if r[3] or r[5]}
        values = {c: 1 if t.upper() in ('REAL', 'INTEGER') else 'x' for c, t in columns.items()}
        values['worker_id'] = W
        db.execute(f"INSERT INTO {name}({','.join(values)}) VALUES ({','.join('?' * len(values))})",
                   list(values.values()))


def test_blockers_cover_every_reconciliation_table():
    assert set(RECONCILIATION_CONFLICT_TABLES) <= set(BLOCKERS)


@pytest.mark.parametrize('name', BLOCKERS)
def test_every_blocker_refuses_before_and_after_the_challenge(unknown, name):
    path, now, token, proof = unknown
    used = challenge(proof, token)
    block(path, name)
    before = rows(path, 'SELECT * FROM worker_resource_reservations')
    with pytest.raises(ValueError):
        challenge(proof, token)
    with pytest.raises(ValueError):
        prove(proof, token, used)
    assert rows(path, 'SELECT * FROM worker_resource_reservations') == before
    assert rows(path, 'SELECT consumed_at FROM worker_preparation_challenges') == [(None,)]


def test_finished_work_does_not_block(unknown):
    path, now, token, proof = unknown
    block(path, 'lost_bound_job')
    write(path, "INSERT INTO worker_result_journal(job_id,worker_id,result_json,state,created_at) "
                "VALUES ('job_12345678',?,'{}','applied',100)", W)
    block(path, 'open_handoff')
    block(path, 'running_execution')
    write(path, "UPDATE worker_native_stop_executions SET request_id='r',checkpoint_sha256='c',"
                "terminated_signature=x'00',termination_evidence_event='terminated'")
    assert prove(proof, token, challenge(proof, token))


def test_expired_own_hold_is_closed_and_replaced(unknown):
    path, now, token, proof = unknown
    old = prove(proof, token, challenge(proof, token))['reservation_id']
    with pytest.raises(ValueError):
        challenge(proof, token)  # still valid: resumed through resource-request
    now[0] += 900
    new = prove(proof, token, challenge(proof, token))['reservation_id']
    assert rows(path, 'SELECT reservation_id,outcome FROM worker_resource_worker_reports') == [(old, 'failed')]
    assert rows(path, 'SELECT reservation_id FROM worker_resource_reservations') == [(new,)]


def test_unknown_hold_without_a_consumed_challenge_stays_invalid(unknown):
    path, now, token, proof = unknown
    write(path, "UPDATE worker_job_safety SET state='idle_confirmed'")
    rid = proof.request(W, 1, 2, machine_token=token)['reservation_id']
    DurableWorkerJobs(path, clock=proof.clock).invalidate(W)
    with pytest.raises(ValueError):
        proof.reservations.validate(W, rid, 'prepare_gguf', ART, machine_token=token)


def test_parallel_proofs_create_one_hold(unknown):
    path, now, token, proof = unknown
    used = challenge(proof, token)
    barrier, results = threading.Barrier(4), []

    def run():
        barrier.wait()
        try:
            results.append(prove(proof, token, used)['reservation_id'])
        except ValueError:
            results.append(None)

    threads = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == 4 and results.count(None) == 3
    assert rows(path, 'SELECT count(*) FROM worker_resource_reservations') == [(1,)]


def test_failed_write_rolls_everything_back(unknown):
    path, now, token, proof = unknown
    used = challenge(proof, token)
    write(path, "CREATE TRIGGER fail_heartbeat BEFORE INSERT ON worker_heartbeats "
                "BEGIN SELECT RAISE(ABORT,'disk'); END")
    with pytest.raises(sqlite3.Error):
        prove(proof, token, used)
    assert_no_hold(path)
    write(path, 'DROP TRIGGER fail_heartbeat')
    assert prove(proof, token, used)


def test_idle_phone_keeps_the_ordinary_path(env):  # noqa: F811
    path, now, token, requests = env
    proof = WorkerPreparationProof(path, clock=requests.clock)
    with pytest.raises(ValueError, match='not applicable'):
        challenge(proof, token)
    assert requests.request(W, 1, 2, machine_token=token)['state'] == 'resource_reserved'
    assert json.loads(rows(path, 'SELECT admission_json FROM worker_resource_reservations')[0][0]) == ART
