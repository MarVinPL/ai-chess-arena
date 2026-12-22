"""#869 E1: engine_id in readiness and job protocol v5 (no silent engine fallback)."""
from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
import json
import sqlite3

import chess
import pytest

from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_protocol import ProtocolError, job_engine, validate_job, validate_result
from remote_worker_tokens import WorkerTokenStore
from test_remote_worker_job_binding import setup_game


WORKER = 'worker_12345678'
JOB = 'job_12345678'
MODEL = 'a' * 64
LEGAL = sorted(move.uci() for move in chess.Board().legal_moves)
V4 = {'version': 4, 'job_id': JOB, 'fen': chess.STARTING_FEN, 'model_sha256': MODEL,
      'timeout_seconds': 60, 'max_tokens': 16, 'variant': 'standard', 'legal_moves': LEGAL}


def ready(tmp_path, protocol, engine=None):
    path, _, _, _ = setup_game(tmp_path)
    seed_assignment_admission(path, MODEL)
    delivery = WorkerInferenceDelivery(path, clock=lambda: 100)
    token = WorkerTokenStore(path, clock=delivery.clock).issue(WORKER)
    assert delivery.register_local_ready(
        WORKER, MODEL, protocol, machine_token=token, engine_id=engine) == 'ready'
    return path, delivery


def test_v5_job_requires_known_engine_and_keeps_v4_fencing():
    job = validate_job({**V4, 'version': 5, 'engine_id': 'nord', 'lease_token': 'b' * 64})
    assert job_engine(job) == 'nord'
    assert job_engine(validate_job({**V4, 'lease_token': 'b' * 64})) == 'llama.cpp'
    for bad in ({**V4, 'version': 5, 'lease_token': 'b' * 64},
                {**V4, 'version': 5, 'engine_id': 'vllm', 'lease_token': 'b' * 64},
                {**V4, 'engine_id': 'nord', 'lease_token': 'b' * 64}):
        with pytest.raises(ProtocolError):
            validate_job(bad)
    with pytest.raises(ProtocolError):
        validate_result({'version': 1, 'job_id': JOB, 'uci': 'e2e4'}, job, chess.Board())
    assert validate_result({'version': 2, 'job_id': JOB, 'uci': 'e2e4', 'lease_token': 'b' * 64},
                           job, chess.Board()) == chess.Move.from_uci('e2e4')


@pytest.mark.parametrize('protocol,engine', [(5, None), (5, 'vllm'), (4, 'nord'), (4, 'llama.cpp')])
def test_readiness_engine_only_with_v5(tmp_path, protocol, engine):
    path, _, _, _ = setup_game(tmp_path)
    delivery = WorkerInferenceDelivery(path, clock=lambda: 100)
    token = WorkerTokenStore(path, clock=delivery.clock).issue(WORKER)
    with pytest.raises(ValueError):
        delivery.register_local_ready(WORKER, MODEL, protocol, machine_token=token, engine_id=engine)


def test_nord_phone_gets_only_nord_jobs(tmp_path):
    _, delivery = ready(tmp_path, 5, 'nord')
    assert delivery.find_ready_worker(MODEL, 5, 'nord') == WORKER
    # A llama.cpp request (any protocol) never lands on a nord phone.
    for protocol in (2, 3, 4, 5):
        assert delivery.find_ready_worker(MODEL, protocol) is None
    with pytest.raises(ValueError):
        delivery.assign_from_arena(WORKER, V4, admission=FIXTURE_SELECTOR)
    with pytest.raises(ValueError):
        delivery.assign_from_arena(WORKER, {**V4, 'version': 5, 'engine_id': 'llama.cpp'},
                                   admission=FIXTURE_SELECTOR)
    assert delivery.assign_from_arena(WORKER, {**V4, 'version': 5, 'engine_id': 'nord'},
                                      admission=FIXTURE_SELECTOR) == JOB
    job = delivery.poll_assigned_job(WORKER)['job']
    assert (job['version'], job['engine_id']) == (5, 'nord') and len(job['lease_token']) == 64


@pytest.mark.parametrize('protocol', [2, 3, 4])
def test_old_worker_never_gets_nord_or_v5(tmp_path, protocol):
    path, delivery = ready(tmp_path, protocol)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT engine_id FROM worker_inference_capabilities').fetchone() == (None,)
    assert delivery.find_ready_worker(MODEL, 5, 'nord') is None
    assert delivery.find_ready_worker(MODEL, 5) is None
    with pytest.raises(ValueError):
        delivery.find_ready_worker(MODEL, 4, 'nord')
    with pytest.raises(ValueError):
        delivery.assign_from_arena(WORKER, {**V4, 'version': 5, 'engine_id': 'nord'},
                                   admission=FIXTURE_SELECTOR)
    if protocol == 4:
        assert delivery.assign_from_arena(WORKER, V4, admission=FIXTURE_SELECTOR) == JOB


def test_v5_llama_phone_still_serves_v4_llama_jobs(tmp_path):
    _, delivery = ready(tmp_path, 5, 'llama.cpp')
    assert delivery.find_ready_worker(MODEL, 4) == WORKER
    assert delivery.find_ready_worker(MODEL, 5, 'nord') is None
    assert delivery.assign_from_arena(WORKER, V4, admission=FIXTURE_SELECTOR) == JOB


def test_v5_result_is_fenced_like_v4(tmp_path):
    path, delivery = ready(tmp_path, 5, 'nord')
    delivery.assign_from_arena(WORKER, {**V4, 'version': 5, 'engine_id': 'nord'},
                               admission=FIXTURE_SELECTOR)
    lease = delivery.poll_assigned_job(WORKER)['job']['lease_token']
    with pytest.raises(ValueError):
        delivery.submit_inference_result(WORKER, {'version': 1, 'job_id': JOB, 'uci': 'e2e4'})
    delivery.submit_inference_result(
        WORKER, {'version': 2, 'job_id': JOB, 'uci': 'e2e4', 'lease_token': lease})
    with sqlite3.connect(path) as db:
        receipt = json.loads(db.execute('SELECT result_json FROM worker_inference_results').fetchone()[0])
    assert receipt == {'version': 2, 'job_id': JOB, 'uci': 'e2e4', 'lease_token': lease}
