"""The same durable blockers and credential generation apply across entry points."""
from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
import sqlite3

import chess
import pytest

from remote_worker_authenticated_ingest import AuthenticatedResultIngest
from remote_worker_heartbeat import WorkerHeartbeatStore
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_job_delivery import AuthenticatedJobDelivery
from remote_worker_job_registry import WorkerJobRegistry
from remote_worker_tokens import WorkerTokenStore
from test_remote_worker_job_binding import setup_game


WORKER = 'worker_12345678'
JOB = 'job_12345678'
MODEL = 'a' * 64
PHONE_JOB = {'version': 1, 'job_id': JOB, 'fen': chess.STARTING_FEN,
             'model_sha256': MODEL, 'timeout_seconds': 60, 'max_tokens': 16}


@pytest.mark.parametrize('entry', ['durable', 'registry', 'bound', 'phone'])
@pytest.mark.parametrize('blocker', ['rotation', 'revocation', 'expiry', 'stale',
                                    'bad_idle_shape', 'pending_application'])
def test_network_assignment_fails_without_writing_a_partial_job(tmp_path, entry, blocker):
    path, bound, _, digest = setup_game(tmp_path)
    seed_assignment_admission(path, MODEL)
    now = [100]
    clock = lambda: now[0]
    bound.clock = clock
    registry = WorkerJobRegistry(path, clock=clock)
    delivery = WorkerInferenceDelivery(path, clock=clock)
    tokens = WorkerTokenStore(path, clock=clock)
    token = tokens.issue(WORKER, ttl_seconds=60)
    assert delivery.register_local_ready(WORKER, MODEL, machine_token=token) == 'ready'
    WorkerHeartbeatStore(path, clock=clock).record(WORKER, token)
    if blocker == 'rotation':
        new_token = tokens.issue(WORKER, ttl_seconds=60)
        assert new_token != token
        with pytest.raises(PermissionError):
            delivery.register_local_ready(WORKER, MODEL, machine_token=token)
    elif blocker == 'revocation':
        tokens.revoke(WORKER)
    elif blocker == 'expiry':
        now[0] = 160
    elif blocker == 'stale':
        now[0] = 131
    elif blocker == 'bad_idle_shape':
        with sqlite3.connect(path) as db:
            db.execute('UPDATE worker_job_safety SET deadline=? WHERE worker_id=?', (900, WORKER))
    else:
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO worker_result_journal(job_id,worker_id,result_json,state,created_at) VALUES (?,?,?,'pending_application',?)",
                       ('job_previous', WORKER, '{}', now[0]))

    with pytest.raises(ValueError):
        if entry == 'durable':
            registry.assign(WORKER, JOB, timeout_seconds=60)
        elif entry == 'registry':
            registry.record_assignment(WORKER, JOB, deadline=now[0] + 60)
        elif entry == 'bound':
            bound.assign_bound(WORKER, JOB, tournament_id=1, pairing_id=7,
                               expected_sha256=digest, timeout_seconds=60)
        else:
            assert delivery.find_ready_worker(MODEL, 1) is None
            delivery.assign_from_arena(WORKER, PHONE_JOB, admission=FIXTURE_SELECTOR)

    with sqlite3.connect(path) as db:
        assert db.execute('SELECT state,job_id FROM worker_job_safety').fetchall() == [
            ('idle_confirmed', None),
        ]
        for table in ('remote_job_binding', 'remote_job_network_admissions',
                      'worker_inference_assignments'):
            assert db.execute(f'SELECT COUNT(*) FROM {table}').fetchone() == (0,)


def test_offline_binding_does_not_become_network_visible_after_issuance(tmp_path):
    path, bound, _, digest = setup_game(tmp_path)
    seed_assignment_admission(path, MODEL)
    bound.assign_bound(WORKER, JOB, tournament_id=1, pairing_id=7,
                       expected_sha256=digest, timeout_seconds=60)
    token = WorkerTokenStore(path, clock=bound.clock).issue(WORKER)
    assert AuthenticatedJobDelivery(path, clock=bound.clock).retrieve(WORKER, token) is None
    with pytest.raises(ValueError, match='not admitted'):
        AuthenticatedResultIngest(path, clock=bound.clock).accept(
            WORKER, token, {'version': 1, 'job_id': JOB, 'uci': 'e2e4'},
        )
    assert bound.state(WORKER) == 'running'


def test_current_android_readiness_refreshes_after_rotation_without_heartbeat(tmp_path):
    path, _, _, _ = setup_game(tmp_path)
    seed_assignment_admission(path, MODEL)
    delivery = WorkerInferenceDelivery(path, clock=lambda: 100)
    tokens = WorkerTokenStore(path, clock=delivery.clock)
    token = tokens.issue(WORKER)
    assert delivery.register_local_ready(WORKER, MODEL, 4, machine_token=token) == 'ready'
    token = tokens.issue(WORKER)
    assert delivery.find_ready_worker(MODEL, 4) is None
    assert delivery.register_local_ready(WORKER, MODEL, 4, machine_token=token) == 'ready'
    job = {**PHONE_JOB, 'version': 4, 'variant': 'standard',
           'legal_moves': sorted(move.uci() for move in chess.Board().legal_moves)}
    assert delivery.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR) == JOB
    assert delivery.poll_assigned_job(WORKER)['job']['version'] == 4
    tokens.revoke(WORKER)
    assert delivery.jobs.state(WORKER) == 'running'
