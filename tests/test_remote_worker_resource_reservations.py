import json
from contextlib import closing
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
    with closing(sqlite3.connect(path)) as db, db:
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
        store.reconcile(W, rid)
    with pytest.raises(ValueError):
        reserve(store, token, 'benchmark')
    store.record_verified_cleanup(W, rid, observe_cleanup=trusted_observation)
    store = WorkerResourceReservations(path, clock=store.clock)
    store.reconcile(W, rid)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT count(*) FROM worker_assignment_liveness').fetchone() == (0,)
        assert db.execute('SELECT count(*) FROM worker_resource_reservations').fetchone() == (0,)
    assert store.jobs.state(W) == 'unknown'
    with pytest.raises(ValueError):
        store.reconcile(W, rid)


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
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('UPDATE fixture_admission SET approved=0')
    elif change == 'artifact':
        artifact['size_bytes'] += 1
    else:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('INSERT INTO worker_model_maintenance_holds VALUES (?,?,?,?)',
                       (W, 'd' * 64, now[0], now[0] + 30))
    with pytest.raises((ValueError, PermissionError)):
        store.validate(W, rid, 'prepare_gguf', artifact, machine_token=token)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (rid,)


def test_missing_resolver_and_inconsistent_cleanup(env):
    path, bound, digest, now, tokens, token, delivery, store = env
    with pytest.raises(ValueError, match='resolver unavailable'):
        reserve(WorkerResourceReservations(path, clock=store.clock, resolve_admission=None), token)
    rid = reserve(store, token)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE worker_job_safety SET state='running',job_id='job_12345678',deadline=200")
    with pytest.raises(ValueError):
        store.reconcile(W, rid)
    with closing(sqlite3.connect(path)) as db, db:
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
    with closing(sqlite3.connect(path)) as db, db:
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
    expected = dict(state='resource_reserved', reservation_id=reservation,
                    purpose='prepare_gguf', artifact=artifact,
                    checked_at_unix_ms=100000, expires_at_unix_ms=400000)
    assert store.transport_snapshot(W, machine_token=token) == expected
    assert store.transport_snapshot(W, machine_token=token, reservation_id=reservation,
                                    purpose='prepare_gguf') == expected
    with pytest.raises(ValueError):
        store.transport_snapshot(W, machine_token=token, reservation_id='e'*64,
                                 purpose='prepare_gguf')

    with closing(sqlite3.connect(path)) as db, db:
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
    with pytest.raises(ValueError):
        store.transport_snapshot(W, machine_token=token, reservation_id=reservation,
                                 purpose='prepare_gguf')
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (reservation,)


def trusted_observation(db, binding):
    # Test double ONLY; production must use an independent observer.
    return dict(observation_id='f'*64, binding=binding, joined=True,
                partial_absent=True, terminal_fenced=True)


@pytest.mark.parametrize('bad', ['boolean', 'wrong_worker', 'wrong_artifact', 'unjoined', 'partial', 'unfenced'])
def test_cleanup_observer_denials_preserve_hold(env, bad):
    path, _, _, _, _, token, _, store = env
    rid = reserve(store, token)
    def observer(db, binding):
        value = trusted_observation(db, binding)
        if bad == 'boolean':
            return True
        if bad == 'wrong_worker':
            binding['worker_id'] = 'worker_wrong'
        if bad == 'wrong_artifact':
            binding['artifact']['sha256'] = 'd'*64
        if bad == 'unjoined':
            value['joined'] = False
        if bad == 'partial':
            value['partial_absent'] = False
        if bad == 'unfenced':
            value['terminal_fenced'] = False
        return value
    with pytest.raises(ValueError):
        store.record_verified_cleanup(W, rid, observe_cleanup=observer)
    with pytest.raises(ValueError):
        store.reconcile(W, rid)
    assert store.validate(W, rid, 'prepare_gguf', ART, machine_token=token)


def test_sealed_cleanup_is_single_use_and_transactional(env):
    path, _, _, now, _, token, _, store = env
    rid = reserve(store, token)
    store.record_verified_cleanup(W, rid, observe_cleanup=trusted_observation)
    with pytest.raises(ValueError, match='sealed'):
        store.validate(W, rid, 'prepare_gguf', ART, machine_token=token)
    with pytest.raises(ValueError, match='sealed'):
        store.transport_snapshot(W, machine_token=token)
    with pytest.raises(ValueError):
        store.record_verified_cleanup(W, rid, observe_cleanup=trusted_observation)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER fail_release BEFORE DELETE ON worker_resource_reservations
                      BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        store.reconcile(W, rid)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT consumed_at FROM worker_resource_cleanup_evidence').fetchone() == (None,)
        assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (rid,)
        db.execute('DROP TRIGGER fail_release')
    def consume():
        try:
            store.reconcile(W, rid)
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: consume(), range(2))) == [False, True]
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT consumed_at FROM worker_resource_cleanup_evidence').fetchone() == (now[0],)
        assert db.execute('SELECT count(*) FROM worker_resource_reservations').fetchone() == (0,)


def signed_observation(binding, *, key, observed_ms, observer_id='observer_1234'):
    import hashlib
    import hmac
    evidence = dict(trusted_observation(None, binding), observer_id=observer_id,
                    observed_at_ms=observed_ms, observation_digest='b'*64)
    encoded = json.dumps(evidence, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return dict(evidence=evidence, signature=hmac.new(
        key, b'arena-resource-cleanup-v1\x00' + encoded, hashlib.sha256,
    ).hexdigest())


@pytest.mark.parametrize('bad', [
    None, 'wrong_key', 'tampered', 'wrong_worker', 'wrong_reservation',
    'wrong_artifact', 'stale', 'future', 'wrong_observer', 'unfenced',
])
def test_independent_signed_cleanup_observer(env, bad):
    import copy
    import hashlib
    from remote_worker_cleanup_observer import TrustedCleanupObserver
    path, _, _, now, _, token, _, store = env
    rid = reserve(store, token)
    with closing(sqlite3.connect(path)) as db, db:
        created, expires = db.execute(
            'SELECT created_at,expires_at FROM worker_resource_reservations WHERE reservation_id=?',
            (rid,),
        ).fetchone()
    binding = dict(worker_id=W, reservation_id=rid, purpose='prepare_gguf',
                   artifact=copy.deepcopy(ART), created_at=created, expires_at=expires)
    key = b'k'*32
    observer = TrustedCleanupObserver('observer_1234', W, key)
    assert repr(key) not in repr(observer)
    now[0] += 61  # terminal cleanup is allowed after expiration, not by expiration alone
    observed_ms = now[0]*1000
    if bad == 'wrong_worker':
        binding['worker_id'] = 'worker_wrong'
    if bad == 'wrong_reservation':
        binding['reservation_id'] = 'c'*64
    if bad == 'wrong_artifact':
        binding['artifact']['sha256'] = 'd'*64
    if bad == 'stale':
        observed_ms -= 61_000
    if bad == 'future':
        observed_ms += 1
    envelope = signed_observation(
        binding, key=hashlib.sha256(token.encode()).digest() if bad == 'wrong_key' else key,
        observed_ms=observed_ms, observer_id='observer_wrong' if bad == 'wrong_observer' else 'observer_1234',
    )
    if bad == 'tampered':
        envelope['evidence']['observation_digest'] = 'e'*64
    if bad == 'unfenced':
        envelope['evidence']['terminal_fenced'] = False
        import hmac
        encoded = json.dumps(envelope['evidence'], sort_keys=True, separators=(',', ':')).encode()
        envelope['signature'] = hmac.new(key, b'arena-resource-cleanup-v1\x00'+encoded, hashlib.sha256).hexdigest()
    if bad is not None:
        with pytest.raises(ValueError):
            observer.record(store, W, rid, envelope)
        with pytest.raises(ValueError):
            store.reconcile(W, rid)
        with closing(sqlite3.connect(path)) as db, db:
            assert db.execute('SELECT count(*) FROM worker_resource_cleanup_evidence').fetchone() == (0,)
            assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (rid,)
        return
    observer.record(store, W, rid, envelope)
    with pytest.raises(ValueError):
        observer.record(store, W, rid, envelope)
    store = WorkerResourceReservations(path, clock=store.clock)
    store.reconcile(W, rid)
    with pytest.raises(ValueError):
        observer.record(store, W, rid, envelope)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT consumed_at FROM worker_resource_cleanup_evidence').fetchone() == (now[0],)
        assert db.execute('SELECT count(*) FROM worker_resource_reservations').fetchone() == (0,)


def _insert_conflict(path, table):
    """Fixture-only raw row for a contradictory state (#639 S04)."""
    with closing(sqlite3.connect(path)) as db, db:
        columns = db.execute(f'PRAGMA table_info({table})').fetchall()
        if not columns:
            db.execute(f'CREATE TABLE {table} (worker_id TEXT, state TEXT)')
            columns = db.execute(f'PRAGMA table_info({table})').fetchall()
        values = {}
        for _, name, kind, notnull, default, _pk in columns:
            if name == 'worker_id':
                values[name] = W
            elif name == 'state' and table == 'worker_result_journal':
                values[name] = 'pending_application'
            elif notnull and default is None:
                kind = (kind or '').upper()
                values[name] = (b'\x01' * 32 if 'BLOB' in kind else
                                1 if 'INT' in kind or 'REAL' in kind else 'f' * 64)
        names = ','.join(values)
        db.execute(f'PRAGMA ignore_check_constraints=ON')
        db.execute(f'INSERT INTO {table} ({names}) VALUES ({",".join("?" * len(values))})',
                   tuple(values.values()))


@pytest.mark.parametrize('table', [
    'worker_update_holds', 'worker_update_pause_requests', 'worker_update_resume',
    'worker_idle_update_recovery', 'worker_inference_assignments',
    'worker_journal_init_fences', 'worker_model_maintenance_holds', 'worker_result_journal',
])
def test_reconcile_refuses_conflicting_state_without_consuming(env, table):
    path, _, _, _, _, token, _, store = env
    rid = reserve(store, token)
    store.record_verified_cleanup(W, rid, observe_cleanup=trusted_observation)
    with closing(sqlite3.connect(path)) as db:
        before_state = db.execute('SELECT state FROM worker_job_safety WHERE worker_id=?', (W,)).fetchone()
    _insert_conflict(path, table)
    with pytest.raises(ValueError, match='unapplied result' if table == 'worker_result_journal'
                       else 'conflicting state'):
        store.reconcile(W, rid)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT consumed_at FROM worker_resource_cleanup_evidence').fetchone() == (None,)
        assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (rid,)
        assert db.execute('SELECT state FROM worker_job_safety WHERE worker_id=?', (W,)).fetchone() == before_state
        assert db.execute(f'SELECT count(*) FROM {table} WHERE worker_id=?', (W,)).fetchone() == (1,)
    # Removing the conflict (outside reconciliation) lets the same sealed proof be used once.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f'DELETE FROM {table} WHERE worker_id=?', (W,))
    WorkerResourceReservations(path, clock=store.clock).reconcile(W, rid)
    with pytest.raises(ValueError):
        store.reconcile(W, rid)


def test_reconcile_requires_exact_delete_and_rolls_back(env):
    path, _, _, now, _, token, _, store = env
    rid = reserve(store, token)
    store.record_verified_cleanup(W, rid, observe_cleanup=trusted_observation)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER skip_release BEFORE DELETE ON worker_resource_reservations
                      BEGIN SELECT RAISE(IGNORE); END""")
    with pytest.raises(ValueError, match='Reservation changed'):
        store.reconcile(W, rid)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT consumed_at FROM worker_resource_cleanup_evidence').fetchone() == (None,)
        assert db.execute('SELECT reservation_id FROM worker_resource_reservations').fetchone() == (rid,)
        assert db.execute('SELECT count(*) FROM worker_heartbeats WHERE worker_id=?', (W,)).fetchone() == (1,)
        db.execute('DROP TRIGGER skip_release')
    store.reconcile(W, rid)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT consumed_at FROM worker_resource_cleanup_evidence').fetchone() == (now[0],)


def test_reconciliation_conflict_owner_is_explicit(env):
    from remote_worker_jobs import RECONCILIATION_CONFLICT_TABLES, reconciliation_conflict
    path, _, _, _, _, token, _, store = env
    reserve(store, token)
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(ValueError):
            reconciliation_conflict(db, W, own='worker_jobs')
        assert reconciliation_conflict(db, W, own='worker_resource_reservations') is None
        assert reconciliation_conflict(db, W, own='worker_model_maintenance_holds') == 'worker_resource_reservations'
    assert 'worker_resource_reservations' in RECONCILIATION_CONFLICT_TABLES
