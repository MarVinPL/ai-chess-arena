"""Issue #691 stage B (CREATE only): data-level invariants of administrative token creation."""
import sqlite3
import threading

import pytest

import remote_worker_tokens as rwt
from remote_worker_tokens import WorkerCredentialRefused, WorkerTokenStore

WORKER = 'worker_12345678'
OP = 'a' * 32
ACTOR = 'arena'


def store(tmp_path, now=None):
    now = now or [1000]
    return WorkerTokenStore(tmp_path / 'w.db', clock=lambda: now[0]), now


def receipts(tmp_path):
    with sqlite3.connect(tmp_path / 'w.db') as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='worker_credential_operations'").fetchone():
            return 0
        return db.execute('SELECT COUNT(*) FROM worker_credential_operations').fetchone()[0]


def reason(call):
    with pytest.raises(WorkerCredentialRefused) as caught:
        call()
    return caught.value.reason_code


def test_create_returns_token_once_and_authenticates(tmp_path):
    s, _ = store(tmp_path)
    receipt = s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)
    assert receipt.token and not receipt.replayed and receipt.expires_at == 4600
    assert s.authenticate(WORKER, receipt.token)
    with sqlite3.connect(tmp_path / 'w.db') as db:
        dump = repr(db.execute('SELECT * FROM worker_credential_operations').fetchall())
        assert receipt.token not in dump and 'digest' not in dump
    assert receipt.token not in repr(s.read_operation(OP))


def test_input_validation_is_closed(tmp_path):
    s, _ = store(tmp_path)
    for kwargs in ({'ttl_seconds': True}, {'ttl_seconds': 59}, {'ttl_seconds': 90 * 86400 + 1},
                   {'operation_id': 'A' * 32}, {'operation_id': 'a' * 31}, {'actor': ''}, {'actor': 'x y'}):
        base = {'ttl_seconds': 3600, 'operation_id': OP, 'actor': ACTOR, **kwargs}
        assert reason(lambda: s.create_new(WORKER, **base)) == 'invalid'
    with pytest.raises(rwt.WorkerTokenError):
        s.create_new('../bad', ttl_seconds=3600, operation_id=OP, actor=ACTOR)


@pytest.mark.parametrize('state', ['active', 'expired', 'revoked'])
def test_existing_token_row_is_never_overwritten(tmp_path, state):
    s, now = store(tmp_path)
    old = s.issue(WORKER, ttl_seconds=60)
    if state == 'expired':
        now[0] += 120
    if state == 'revoked':
        s.revoke(WORKER)
    assert reason(lambda: s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)) == 'identity_exists'
    assert receipts(tmp_path) == 0
    if state == 'active':
        assert s.authenticate(WORKER, old)


@pytest.mark.parametrize('table', ['worker_job_safety', 'worker_heartbeats', 'some_future_table'])
def test_orphaned_history_in_any_worker_table_blocks_create(tmp_path, table):
    s, _ = store(tmp_path)
    with sqlite3.connect(tmp_path / 'w.db') as db:
        db.execute(f'CREATE TABLE IF NOT EXISTS {table} (worker_id TEXT, note TEXT)')
        db.execute(f'INSERT INTO {table} VALUES (?, ?)', (WORKER, 'x'))
    assert reason(lambda: s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)) == 'identity_exists'
    other = s.create_new('worker_87654321', ttl_seconds=3600, operation_id='b' * 32, actor=ACTOR)
    assert other.token


def test_missing_token_table_fails_closed(tmp_path):
    s, _ = store(tmp_path)
    with sqlite3.connect(tmp_path / 'w.db') as db:
        db.execute('DROP TABLE worker_tokens')
    assert reason(lambda: s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)) == 'identity_exists'


def test_replay_returns_receipt_without_second_secret_or_mutation(tmp_path):
    s, now = store(tmp_path)
    first = s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)
    now[0] += 10
    again = s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)
    assert again.replayed and again.token is None
    assert (again.expires_at, again.credential_revision) == (first.expires_at, first.credential_revision)
    assert s.authenticate(WORKER, first.token)
    # a fresh store object (simulated restart of the caller) still replays historically
    again2 = WorkerTokenStore(tmp_path / 'w.db', clock=lambda: now[0]).create_new(
        WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)
    assert again2.replayed and again2.token is None


@pytest.mark.parametrize('change', [{'actor': 'other'}, {'ttl_seconds': 7200}])
def test_same_operation_id_with_other_parameters_conflicts(tmp_path, change):
    s, _ = store(tmp_path)
    s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)
    args = {'ttl_seconds': 3600, 'operation_id': OP, 'actor': ACTOR, **change}
    assert reason(lambda: s.create_new(WORKER, **args)) == 'operation_conflict'
    assert reason(lambda: s.create_new('worker_87654321', ttl_seconds=3600, operation_id=OP, actor=ACTOR)) \
        == 'operation_conflict'


def test_receipt_and_token_commit_atomically(tmp_path, monkeypatch):
    s, _ = store(tmp_path)
    import worker_telemetry

    def boom(db, worker_id):
        raise RuntimeError('simulated failure after token insert')
    monkeypatch.setattr(worker_telemetry, 'invalidate_consent_in_transaction', boom)
    with pytest.raises(RuntimeError):
        s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)
    with sqlite3.connect(tmp_path / 'w.db') as db:
        assert db.execute('SELECT COUNT(*) FROM worker_tokens').fetchone()[0] == 0
    assert receipts(tmp_path) == 0


def test_receipt_capacity_denies_without_mutation(tmp_path, monkeypatch):
    s, _ = store(tmp_path)
    monkeypatch.setattr(rwt, 'MAX_OPERATION_RECEIPTS', 1)
    s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)
    assert reason(lambda: s.create_new('worker_87654321', ttl_seconds=3600, operation_id='b' * 32,
                                       actor=ACTOR)) == 'unavailable'
    with sqlite3.connect(tmp_path / 'w.db') as db:
        assert db.execute("SELECT COUNT(*) FROM worker_tokens WHERE worker_id='worker_87654321'").fetchone()[0] == 0
    # replay of an existing operation still works at capacity
    assert s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR).replayed


def test_concurrent_creates_for_one_identity_yield_one_token(tmp_path):
    s, _ = store(tmp_path)
    outcomes = []

    def run(op):
        try:
            outcomes.append(s.create_new(WORKER, ttl_seconds=3600, operation_id=op, actor=ACTOR).token)
        except WorkerCredentialRefused as exc:
            outcomes.append(exc.reason_code)
    threads = [threading.Thread(target=run, args=(f'{i:032x}',)) for i in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(1 for o in outcomes if o not in ('identity_exists',)) == 1
    assert outcomes.count('identity_exists') == 5


def test_revision_is_opaque_changes_with_credential_and_with_process_key(tmp_path, monkeypatch):
    s, _ = store(tmp_path)
    receipt = s.create_new(WORKER, ttl_seconds=3600, operation_id=OP, actor=ACTOR)
    with sqlite3.connect(tmp_path / 'w.db') as db:
        digest = db.execute('SELECT token_digest FROM worker_tokens').fetchone()[0]
        assert WorkerTokenStore.credential_revision(db, WORKER) == receipt.credential_revision
        assert digest.hex() not in receipt.credential_revision
        assert WorkerTokenStore.credential_revision(db, 'worker_87654321') is None
    s.issue(WORKER, ttl_seconds=3600)
    with sqlite3.connect(tmp_path / 'w.db') as db:
        assert WorkerTokenStore.credential_revision(db, WORKER) != receipt.credential_revision
    monkeypatch.setattr(rwt, '_REVISION_KEY', b'k' * 32)
    with sqlite3.connect(tmp_path / 'w.db') as db:
        assert WorkerTokenStore.credential_revision(db, WORKER) != receipt.credential_revision
