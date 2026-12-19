"""Atomic coordinator model maintenance fence is not GGUF deletion permission."""
from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
import sqlite3
import hashlib
import hmac
import json
from remote_worker_cleanup_observer import TrustedCleanupObserver

import pytest

from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_tokens import WorkerTokenStore
from remote_worker_heartbeat import WorkerHeartbeatStore

WORKER = "android_1234567890abcdef"
SHA = "a" * 64


def setup(tmp_path):
    path = tmp_path / "arena.sqlite"
    seed_assignment_admission(path, SHA)
    delivery = WorkerInferenceDelivery(path, clock=lambda: 1000.0)
    credential = WorkerTokenStore(path, clock=delivery.clock).issue(WORKER)
    assert delivery.register_local_ready(WORKER, SHA, machine_token=credential) == "ready"
    WorkerHeartbeatStore(path, clock=delivery.clock).record(WORKER, credential)
    return path, delivery, credential


def signed_cleanup(jobs, token, *, created=1000, expires=1300, changes=None):
    observer = TrustedCleanupObserver("observer_1234", WORKER, b"k"*32)
    binding = dict(worker_id=WORKER, purpose="model_maintenance",
                   reservation_id=hashlib.sha256(token.encode("ascii")).hexdigest(),
                   created_at=float(created), expires_at=float(expires))
    evidence = dict(observer_id=observer.observer_id, observation_id="b"*64,
                    observed_at_ms=int(jobs.clock()*1000), binding=binding,
                    joined=True, partial_absent=True, terminal_fenced=True,
                    observation_digest="c"*64)
    evidence.update(changes or {})
    signature = hmac.new(observer.key, b"arena-resource-cleanup-v1\x00" +
                         json.dumps(evidence, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
                         hashlib.sha256).hexdigest()
    return dict(observer=observer, envelope=dict(evidence=evidence, signature=signature))


def test_maintenance_hold_fences_assignments_and_readiness(tmp_path):
    path, d, credential = setup(tmp_path)
    token = d.jobs.reserve_model_maintenance(WORKER)
    assert len(token) == 64
    assert d.find_ready_worker(SHA) is None
    assert d.poll_assigned_job(WORKER) == {"state": "blocked"}
    assert d.jobs.update_safety_snapshot(WORKER)[0] == "unknown"
    with pytest.raises(ValueError):
        d.register_local_ready(WORKER, SHA, machine_token=credential)
    with pytest.raises(ValueError):
        d.jobs.reserve_model_maintenance(WORKER)
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT count(*) FROM worker_model_maintenance_holds"
        ).fetchone()[0] == 1


def test_maintenance_release_requires_original_token_and_reconciliation(tmp_path):
    path, d, _ = setup(tmp_path)
    token = d.jobs.reserve_model_maintenance(WORKER)
    with pytest.raises(ValueError):
        d.jobs.release_model_maintenance(WORKER, "f" * 64)
    assert d.find_ready_worker(SHA) is None
    d.jobs.release_model_maintenance(WORKER, token, **signed_cleanup(d.jobs, token))
    assert d.jobs.update_safety_snapshot(WORKER)[0] == "unknown"
    assert d.find_ready_worker(SHA) is None
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT state FROM worker_job_safety WHERE worker_id=?", (WORKER,)
        ).fetchone()[0] == "unknown"
    with pytest.raises(ValueError):
        d.jobs.release_model_maintenance(WORKER, token, **signed_cleanup(d.jobs, token))


def test_active_running_or_stale_lease_cannot_be_reserved(tmp_path):
    path, d, _ = setup(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE worker_job_safety SET state='running', job_id=?, deadline=? "
            "WHERE worker_id=?", ("game_12345678", 1100, WORKER)
        )
    with pytest.raises(ValueError):
        d.jobs.reserve_model_maintenance(WORKER)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE worker_job_safety SET state='idle_confirmed', job_id=NULL, "
            "deadline=NULL,updated_at=? WHERE worker_id=?", (960, WORKER)
        )
    with pytest.raises(ValueError):
        d.jobs.reserve_model_maintenance(WORKER)


def test_stop_ack_and_update_holds_block_cache_maintenance(tmp_path):
    path, d, _ = setup(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO worker_update_pause_requests VALUES (?,?,?,?,?,?)",
            (WORKER, "game_12345678", "b" * 32, "acknowledged", 990, 995)
        )
    with pytest.raises(ValueError):
        d.jobs.reserve_model_maintenance(WORKER)
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM worker_update_pause_requests")
        db.execute("INSERT INTO worker_update_holds VALUES (?,?,?,?)",
                   (WORKER, "c" * 64, 900, 950))
    with pytest.raises(ValueError):
        d.jobs.reserve_model_maintenance(WORKER)


def test_expired_maintenance_hold_is_still_durable_block(tmp_path):
    path, d, _ = setup(tmp_path)
    token = d.jobs.reserve_model_maintenance(WORKER, ttl_seconds=30)
    late = WorkerInferenceDelivery(path, clock=lambda: 2000.0)
    assert late.find_ready_worker(SHA) is None
    with pytest.raises(ValueError):
        late.jobs.reserve_model_maintenance(WORKER)
    late.jobs.release_model_maintenance(WORKER, token, **signed_cleanup(late.jobs, token, expires=1030))
    assert late.jobs.update_safety_snapshot(WORKER)[0] == "unknown"


def test_atomic_maintenance_reservation_loses_to_unresolved_assignment(tmp_path):
    path, d, _ = setup(tmp_path)
    # Simulate a racing coordinator already committing an assignment.
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO worker_inference_assignments (worker_id,job_id,job_json,created_at) VALUES (?,?,?,?)",
            (WORKER, "game_12345678", "{}", 1000)
        )
    with pytest.raises(ValueError, match="inference assignment remains unresolved"):
        d.jobs.reserve_model_maintenance(WORKER)


def test_maintenance_fence_prevents_real_inference_assignment(tmp_path):
    import chess
    path, d, _ = setup(tmp_path)
    token = d.jobs.reserve_model_maintenance(WORKER)
    job = {
        "version": 1, "job_id": "game_12345678",
        "fen": chess.STARTING_FEN, "model_sha256": SHA,
        "max_tokens": 32, "timeout_seconds": 100,
    }
    with pytest.raises(ValueError, match="maintenance"):
        d.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT count(*) FROM worker_inference_assignments"
        ).fetchone()[0] == 0
    d.jobs.release_model_maintenance(WORKER, token, **signed_cleanup(d.jobs, token))
    # Explicit release is not idle evidence: re-assignment still fails.
    with pytest.raises(ValueError):
        d.assign_from_arena(WORKER, job, admission=FIXTURE_SELECTOR)

def test_cleanup_missing_or_untrusted_preserves_hold(tmp_path):
    path,d,_ = setup(tmp_path)
    token=d.jobs.reserve_model_maintenance(WORKER)
    for verifier in (None, lambda *args: False, lambda *args: 1):
        with pytest.raises(ValueError,match='cleanup not verified'):
            d.jobs.release_model_maintenance(WORKER,token,observer=verifier)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT hold_token FROM worker_model_maintenance_holds').fetchone()==(token,)
    d.jobs.release_model_maintenance(WORKER,token,**signed_cleanup(d.jobs, token))
    with sqlite3.connect(path) as db:
        for table in ('worker_assignment_liveness','worker_heartbeats','worker_inference_capabilities'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone()==(0,)

@pytest.mark.parametrize('kind',['revoked','expired','rotated','stale_heartbeat','pending_application','recovery'])
def test_maintenance_shared_gate(tmp_path,kind):
    path,d,credential=setup(tmp_path)
    with sqlite3.connect(path) as db:
        if kind=='revoked':
            db.execute('UPDATE worker_tokens SET revoked_at=999')
        elif kind=='expired':
            db.execute('UPDATE worker_tokens SET expires_at=999')
        elif kind=='rotated':
            db.execute("UPDATE worker_tokens SET token_digest=?", (b'x'*32,))
        elif kind=='stale_heartbeat':
            db.execute('UPDATE worker_heartbeats SET observed_at=960')
        elif kind=='pending_application':
            db.execute("INSERT INTO worker_result_journal(job_id,worker_id,result_json,state,created_at) VALUES (?, ?, ?, 'pending_application', ?)",
                       ('maintenance_pending_fixture', WORKER, '{}', 999))
        else:
            db.execute('INSERT INTO worker_idle_update_recovery VALUES (?,?)',(WORKER,999))
    with pytest.raises(ValueError):
        d.jobs.reserve_model_maintenance(WORKER)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM worker_model_maintenance_holds').fetchone()==(0,)

def test_concurrent_cleanup_only_one_release(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    path,d,_=setup(tmp_path)
    token=d.jobs.reserve_model_maintenance(WORKER)
    barrier=Barrier(2)
    def release():
        barrier.wait(timeout=5)
        try:
            d.jobs.release_model_maintenance(WORKER,token,**signed_cleanup(d.jobs, token))
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(2) as pool:
        a,b=pool.submit(release),pool.submit(release)
        assert sorted([a.result(timeout=10),b.result(timeout=10)])==[False,True]

@pytest.mark.parametrize("changes", [
    {"joined":False}, {"partial_absent":False}, {"terminal_fenced":False},
    {"observed_at_ms":999000}, {"binding":{}}, {"observer_id":"wrong_observer"},
])
def test_maintenance_rejects_signed_incomplete_or_wrong_observation(tmp_path, changes):
    path,d,_ = setup(tmp_path)
    token=d.jobs.reserve_model_maintenance(WORKER)
    with pytest.raises(ValueError):
        d.jobs.release_model_maintenance(WORKER, token, **signed_cleanup(d.jobs,token,changes=changes))
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT hold_token FROM worker_model_maintenance_holds").fetchone()==(token,)

def test_maintenance_cleanup_cannot_clear_conflicting_recovery(tmp_path):
    path,d,_ = setup(tmp_path)
    token=d.jobs.reserve_model_maintenance(WORKER)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO worker_idle_update_recovery VALUES (?,?)",(WORKER,1000))
    with pytest.raises(ValueError,match="conflicting state"):
        d.jobs.release_model_maintenance(WORKER,token,**signed_cleanup(d.jobs,token))
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT hold_token FROM worker_model_maintenance_holds").fetchone()==(token,)

def test_maintenance_observation_id_cannot_be_reused_for_another_hold(tmp_path):
    path,d,credential=setup(tmp_path)
    token=d.jobs.reserve_model_maintenance(WORKER)
    d.jobs.release_model_maintenance(WORKER,token,**signed_cleanup(d.jobs,token))
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT purpose,consumed_at FROM worker_resource_cleanup_evidence").fetchone()==("model_maintenance",1000)
        # Synthetic coordinator reconfirmation, not a bypass in production.
        db.execute("UPDATE worker_job_safety SET state='idle_confirmed',updated_at=1000 WHERE worker_id=?",(WORKER,))
    WorkerHeartbeatStore(path,clock=d.clock).record(WORKER,credential)
    next_token=d.jobs.reserve_model_maintenance(WORKER)
    with pytest.raises(ValueError,match="already consumed"):
        d.jobs.release_model_maintenance(WORKER,next_token,**signed_cleanup(d.jobs,next_token))
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT hold_token FROM worker_model_maintenance_holds").fetchone()==(next_token,)
