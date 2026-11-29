import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

import league

from remote_worker_heartbeat import WorkerHeartbeatStore
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_resource_reservations import WorkerResourceReservations
from remote_worker_tokens import WorkerTokenStore
from test_remote_worker_job_binding import setup_game

W = 'worker_12345678'
ART = dict(model_id=1, version_id=2, decision_id=3, repo_id='test/model',
           revision='b'*40, source_path='model.gguf', sha256='a'*64,
           size_bytes=1234, license='mit', scope='worker')


@pytest.fixture
def env(tmp_path):
    path, bound, _, digest = setup_game(tmp_path)
    now = [100]
    clock = lambda: now[0]
    tokens = WorkerTokenStore(path, clock=clock)
    token = tokens.issue(W)
    delivery = WorkerInferenceDelivery(path, clock=clock)
    delivery.register_local_ready(W, ART['sha256'], 4, machine_token=token)
    WorkerHeartbeatStore(path, clock=clock).record(W, token)
    # Synthetic stand-in for #460: decision read from the same transaction.
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE fixture_admission (approved INTEGER)')
        db.execute('INSERT INTO fixture_admission VALUES (1)')
    def resolver(db, worker, purpose, artifact):
        return ART.copy() if db.execute('SELECT approved FROM fixture_admission').fetchone()[0] else None
    store = WorkerResourceReservations(path, clock=clock, resolve_admission=resolver)
    return path, bound, digest, now, tokens, token, delivery, store


def reserve(store, token, purpose='prepare_gguf'):
    return store.reserve(W, purpose, ART, machine_token=token, ttl_seconds=30)


@pytest.mark.parametrize('other', ['benchmark', 'apk', 'dispatch', 'bound', 'maintenance'])
def test_reservations_race(env, other):
    path, bound, digest, now, tokens, token, delivery, store = env
    barrier = Barrier(2)
    def attempt(fn):
        barrier.wait()
        try:
            fn()
            return True
        except ValueError:
            return False
    contenders = {
        'maintenance': lambda: store.jobs.reserve_model_maintenance(W),
        'benchmark': lambda: reserve(store, token, 'benchmark'),
        'apk': lambda: store.jobs.reserve_update(W, machine_token=token),
        'dispatch': lambda: store.jobs.assign(W, 'job_12345678', timeout_seconds=30),
        'bound': lambda: bound.assign_bound(W, 'job_12345678', tournament_id=1,
                    pairing_id=7, expected_sha256=digest, timeout_seconds=30),
    }
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(attempt, lambda: reserve(store, token))
        b = pool.submit(attempt, contenders[other])
        assert sorted([a.result(), b.result()]) == [False, True]


@pytest.mark.parametrize('purpose', ['prepare_gguf', 'benchmark'])
def test_expiry_restart_and_cleanup(env, purpose):
    path, bound, digest, now, tokens, token, delivery, store = env
    rid = reserve(store, token, purpose)
    assert store.validate(W, rid, purpose, ART, machine_token=token)
    assert store.jobs.state(W) == 'unknown'
    assert store.jobs.update_safety_snapshot(W) == ('unknown', None)
    assert delivery.poll_assigned_job(W) == {'state': 'blocked'}
    assert delivery.find_ready_worker(ART['sha256'], 4) is None
    with pytest.raises(ValueError):
        delivery.register_local_ready(W, ART['sha256'], 4, machine_token=token)
    now[0] += 31
    store.jobs.recover_after_restart()
    with pytest.raises(ValueError):
        store.validate(W, rid, purpose, ART, machine_token=token)
    with pytest.raises(ValueError):
        bound.confirm_idle_after_restart(W, operator_confirmed=True, worker_reconnected=True)
    with pytest.raises(ValueError):
        store.reconcile(W, rid, verify_cleanup=lambda *a: False)
    with pytest.raises(ValueError):
        reserve(store, token, 'benchmark')
    store.reconcile(W, rid, verify_cleanup=lambda db,w,r,p,a: (w,r,p,a)==(W,rid,purpose,ART))
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM worker_assignment_liveness').fetchone() == (0,)
        assert db.execute('SELECT count(*) FROM worker_resource_reservations').fetchone() == (0,)
    assert store.jobs.state(W) == 'unknown'
    with pytest.raises(ValueError):
        store.reconcile(W, rid, verify_cleanup=lambda *a: True)


@pytest.mark.parametrize('change', ['revoke', 'rotation', 'admission', 'artifact', 'maintenance'])
def test_revalidation_denies_without_release(env, change):
    path, bound, digest, now, tokens, token, delivery, store = env
    rid = reserve(store, token)
    artifact = ART.copy()
    if change == 'revoke':
        tokens.revoke(W)
    elif change == 'rotation':
        token = tokens.issue(W)
    elif change == 'admission':
        with sqlite3.connect(path) as db:
            db.execute('UPDATE fixture_admission SET approved=0')
    elif change == 'artifact':
        artifact['size_bytes'] += 1
    else:
        with sqlite3.connect(path) as db:
            db.execute('INSERT INTO worker_model_maintenance_holds VALUES (?,?,?,?)',
                       (W, 'd' * 64, now[0], now[0] + 30))
    with pytest.raises((ValueError, PermissionError)):
        store.validate(W, rid, 'prepare_gguf', artifact, machine_token=token)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (rid,)


def test_missing_resolver_and_inconsistent_cleanup(env):
    path, bound, digest, now, tokens, token, delivery, store = env
    with pytest.raises(ValueError, match='resolver unavailable'):
        reserve(WorkerResourceReservations(path, clock=store.clock, resolve_admission=None), token)
    rid = reserve(store, token)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE worker_job_safety SET state='running',job_id='job_12345678',deadline=200")
    with pytest.raises(ValueError):
        store.reconcile(W, rid, verify_cleanup=lambda *a: True)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (rid,)
        assert db.execute('SELECT state,job_id FROM worker_job_safety').fetchone() == ('running','job_12345678')


@pytest.mark.parametrize('invalidate', ['revoke', 'decision_changed', 'source_changed'])
def test_default_resolver_rechecks_authoritative_admission(tmp_path, monkeypatch, invalidate):
    path = tmp_path / 'arena.sqlite'
    monkeypatch.setattr(league, 'DB', path)
    league.init()
    clock = lambda: 100
    tokens = WorkerTokenStore(path, clock=clock)
    token = tokens.issue(W)
    delivery = WorkerInferenceDelivery(path, clock=clock)
    assert delivery.register_local_ready(W, ART['sha256'], 4, machine_token=token) == 'ready'
    WorkerHeartbeatStore(path, clock=clock).record(W, token)
    artifact = {**ART, 'scope': 'PURE_AI'}
    model = (artifact['model_id'], artifact['repo_id'], artifact['revision'])
    source = f"https://huggingface.co/{artifact['repo_id']}"
    metadata = {key: artifact[key] for key in ('repo_id', 'revision', 'source_path')}
    metadata['download_url'] = f"{source}/resolve/{artifact['revision']}/{artifact['source_path']}"
    snapshot = json.dumps({
        **{key: artifact[key] for key in ('model_id', 'repo_id', 'revision', 'license')},
        'status': 'eligible', 'admission_scope': [artifact['scope']],
        'artifact_pin': {key: artifact[key] for key in ('version_id', 'source_path', 'sha256', 'size_bytes')},
    })
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO league_models(id,name,created_at) VALUES(1,'Reserved model','test')")
        db.execute("""INSERT INTO model_versions(id,model_id,version_key,sha256,size_bytes,source,
            license,license_verified,metadata_json,created_at) VALUES (2,1,'q4',?,?,?,'mit',1,?,'test')""",
            (artifact['sha256'], artifact['size_bytes'], source, json.dumps(metadata)))
        db.execute("""INSERT INTO model_admission_decisions
            (model_id,status,actor,decided_at,repo_id,revision,snapshot_json)
            VALUES (?,'admitted','arena','test',?,?,?)""", (*model, snapshot))
        db.execute("""INSERT INTO model_admission_history
            (id,model_id,event,actor,occurred_at,repo_id,revision,snapshot_json)
            VALUES (3,?,'admitted','arena','test',?,?,?)""", (*model, snapshot))
    store = WorkerResourceReservations(path, clock=clock)
    with pytest.raises(ValueError, match='Admission changed'):
        store.reserve(W, 'prepare_gguf', {**artifact, 'decision_id': 1}, machine_token=token)
    reservation = store.reserve(W, 'prepare_gguf', artifact, machine_token=token)
    assert store.validate(W, reservation, 'prepare_gguf', artifact, machine_token=token)
    with sqlite3.connect(path) as db:
        if invalidate == 'revoke':
            db.execute("UPDATE model_admission_decisions SET status='revoked' WHERE model_id=1")
        elif invalidate == 'decision_changed':
            db.execute("""INSERT INTO model_admission_history
                (id,model_id,event,actor,occurred_at,repo_id,revision,snapshot_json)
                VALUES (4,?,'admitted','arena','test',?,?,?)""", (*model, snapshot))
        else:
            db.execute("UPDATE model_versions SET sha256=? WHERE id=2", ('c' * 64,))
    with pytest.raises(ValueError):
        store.validate(W, reservation, 'prepare_gguf', artifact, machine_token=token)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (reservation,)
