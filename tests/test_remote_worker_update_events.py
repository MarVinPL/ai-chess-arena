"""#375: WorkerUpdateEvent history — idempotency, transitions, isolation, retention."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from remote_worker_tokens import WorkerTokenStore
from remote_worker_update_events import (
    EVENT_MAX_AGE, EVENT_RETENTION, OPERATION_STALE_AFTER, UpdateEventConflict,
    initialize_update_events, record_update_event, update_history, validate_event,
)

OPERATION = 'a' * 32
RELEASE = 'c' * 64
START = EVENT_RETENTION + EVENT_MAX_AGE


def event(phase, now, *, event_id=None, operation_id=OPERATION, **fields):
    outcome = {'confirmed_after_restart': 'succeeded', 'failed': 'failed',
               'cancelled': 'cancelled'}.get(phase, 'pending')
    reason = {'failed': 'checksum_mismatch', 'cancelled': 'user_cancelled'}.get(phase)
    base = {
        'schema_version': 1, 'event_id': event_id or f'{abs(hash(phase)) % 16**32:032x}',
        'operation_id': operation_id, 'phase': phase, 'previous_version_code': 1003,
        'target_version_code': 1004, 'release_identity': None, 'channel': 'latest',
        'outcome': outcome, 'reason_code': reason,
        'evidence_kind': 'package_manager' if phase == 'confirmed_after_restart' else 'declared',
        'observed_at': now,
    }
    base.update(fields)
    return base


class Arena:
    def __init__(self, path):
        self.path, self.now = path, START
        initialize_update_events(path, clock=self.clock)
        self.tokens = WorkerTokenStore(path, clock=self.clock)

    def clock(self):
        return self.now

    def issue(self, worker):
        return self.tokens.issue(worker, ttl_seconds=EVENT_RETENTION)

    def record(self, worker, token, payload):
        return record_update_event(self.path, worker, token, payload,
                                   admit_identity=lambda: None, clock=self.clock)

    def history(self, **kwargs):
        return update_history(self.path, clock=self.clock, **kwargs)


@pytest.fixture
def arena(tmp_path):
    return Arena(tmp_path / 'arena.sqlite3')


def ids(n):
    return f'{n:032x}'


def test_full_operation_succeeds_only_after_restart_confirmation(arena):
    token = arena.issue('worker_upd01')
    phases = ('download_started', 'downloaded', 'verified', 'awaiting_consent', 'install_submitted')
    for n, phase in enumerate(phases, 1):
        extra = {'release_identity': RELEASE} if n >= 3 else {}
        assert arena.record('worker_upd01', token, event(phase, arena.now, event_id=ids(n), **extra)) \
            == ('accepted', arena.now)
        arena.now += 10
    operation = arena.history()['workers'][0]['operations'][0]
    # Submitted to the installer is not success.
    assert operation['state'] == 'in_progress' and operation['last_phase'] == 'install_submitted'
    assert operation['release_identity'] == RELEASE and not operation['gap']
    arena.record('worker_upd01', token, event('confirmed_after_restart', arena.now, event_id=ids(9),
                                              release_identity=RELEASE))
    operation = arena.history()['workers'][0]['operations'][0]
    assert operation['state'] == 'succeeded' and not operation['gap']
    assert [e['phase'] for e in operation['events']][-1] == 'confirmed_after_restart'
    with pytest.raises(UpdateEventConflict):  # finished operations stay finished
        arena.record('worker_upd01', token, event('failed', arena.now, event_id=ids(10)))


def test_failed_and_cancelled_are_not_success(arena):
    token = arena.issue('worker_upd02')
    arena.record('worker_upd02', token, event('download_started', arena.now, event_id=ids(1)))
    arena.record('worker_upd02', token, event('failed', arena.now, event_id=ids(2)))
    arena.record('worker_upd02', token, event('awaiting_consent', arena.now, event_id=ids(3),
                                              operation_id='b' * 32))
    arena.record('worker_upd02', token, event('cancelled', arena.now, event_id=ids(4),
                                              operation_id='b' * 32, reason_code='consent_declined'))
    states = {op['operation_id']: (op['state'], op['reason_code'], op['gap'])
              for op in arena.history()['workers'][0]['operations']}
    assert states == {OPERATION: ('failed', 'checksum_mismatch', False),
                      'b' * 32: ('cancelled', 'consent_declined', False)}


def test_replay_is_idempotent_and_never_refreshes_state(arena):
    token = arena.issue('worker_upd03')
    first = event('download_started', arena.now, event_id=ids(1))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(f.result() for f in [pool.submit(arena.record, 'worker_upd03', token, first)
                                              for _ in range(2)])
    assert results == [('accepted', START), ('duplicate', START)]
    arena.now += 50
    arena.record('worker_upd03', token, event('downloaded', arena.now, event_id=ids(2)))
    arena.now += 50
    assert arena.record('worker_upd03', token, first) == ('duplicate', START)
    assert arena.history()['workers'][0]['operations'][0]['last_phase'] == 'downloaded'
    with pytest.raises(UpdateEventConflict):
        arena.record('worker_upd03', token, dict(first, channel='pre-release'))


def test_transitions_must_advance_and_keep_identity(arena):
    token = arena.issue('worker_upd04')
    arena.record('worker_upd04', token, event('verified', arena.now, event_id=ids(1),
                                              release_identity=RELEASE))
    for bad in (
        event('downloaded', arena.now, event_id=ids(2)),                       # backwards
        event('verified', arena.now, event_id=ids(3), release_identity=RELEASE),  # repeat
        event('install_submitted', arena.now - 1, event_id=ids(4), release_identity=RELEASE),
        event('install_submitted', arena.now, event_id=ids(5), release_identity='d' * 64),
        event('install_submitted', arena.now, event_id=ids(6), target_version_code=1005,
              release_identity=RELEASE),
        event('install_submitted', arena.now, event_id=ids(7), channel='pre-release',
              release_identity=RELEASE),
    ):
        with pytest.raises(UpdateEventConflict):
            arena.record('worker_upd04', token, bad)
    # Skipping ahead is allowed but reported as a gap until confirmed.
    arena.record('worker_upd04', token, event('confirmed_after_restart', arena.now, event_id=ids(8),
                                              release_identity=RELEASE))
    operation = arena.history()['workers'][0]['operations'][0]
    assert operation['state'] == 'succeeded' and operation['gap'] is True


@pytest.mark.parametrize('change', [
    {'phase': 'installed'},
    {'outcome': 'succeeded'},
    {'reason_code': 'download_error'},
    {'event_id': 'A' * 32},
    {'operation_id': ids(1)},
    {'target_version_code': 1003},
    {'target_version_code': 0},
    {'previous_version_code': True},
    {'release_identity': 'z' * 64},
    {'channel': 'Latest'},
    {'evidence_kind': 'attested'},
    {'schema_version': 2},
    {'observed_at': 1.5},
    {'token': 'x'},
])
def test_invalid_events_are_rejected(change):
    payload = event('downloaded', START, event_id=ids(1))
    payload.update(change)
    with pytest.raises(ValueError):
        validate_event(payload)


def test_terminal_contract_validation():
    with pytest.raises(ValueError):
        validate_event(event('failed', START, reason_code=None))
    with pytest.raises(ValueError):
        validate_event(event('cancelled', START, reason_code='checksum_mismatch'))
    with pytest.raises(ValueError):
        validate_event(event('confirmed_after_restart', START, evidence_kind='declared'))
    with pytest.raises(ValueError):
        validate_event(event('confirmed_after_restart', START, target_version_code=None,
                             previous_version_code=None))
    validate_event(event('failed', START, target_version_code=None, previous_version_code=None,
                         reason_code='unknown'))


def test_authentication_isolation_and_revocation(arena):
    first, second = arena.issue('worker_upd05'), arena.issue('worker_upd06')
    arena.record('worker_upd05', first, event('download_started', arena.now, event_id=ids(1)))
    with pytest.raises(PermissionError):
        arena.record('worker_upd05', second, event('downloaded', arena.now, event_id=ids(2)))
    with pytest.raises(UpdateEventConflict):  # another Worker cannot continue the operation
        arena.record('worker_upd06', second, event('downloaded', arena.now, event_id=ids(2)))
    with pytest.raises(UpdateEventConflict):  # nor reuse the event ID
        arena.record('worker_upd06', second, event('download_started', arena.now, event_id=ids(1),
                                                   operation_id='e' * 32))
    arena.tokens.revoke('worker_upd05')
    with pytest.raises(PermissionError):
        arena.record('worker_upd05', first, event('downloaded', arena.now, event_id=ids(2)))
    workers = arena.history()['workers']
    assert [w['worker_id'] for w in workers] == ['worker_upd05']


def test_time_window_staleness_and_retention(arena):
    token = arena.issue('worker_upd07')
    with pytest.raises(UpdateEventConflict):
        arena.record('worker_upd07', token, event('download_started', arena.now - EVENT_MAX_AGE,
                                                  event_id=ids(1)))
    with pytest.raises(UpdateEventConflict):
        arena.record('worker_upd07', token, event('download_started', arena.now + 301, event_id=ids(1)))
    # Reported late after a restart, within the window.
    arena.record('worker_upd07', token, event('download_started', arena.now - EVENT_MAX_AGE + 1,
                                              event_id=ids(1)))
    arena.now += OPERATION_STALE_AFTER
    assert arena.history()['workers'][0]['operations'][0]['state'] == 'unknown'
    arena.now += EVENT_RETENTION
    assert arena.history()['workers'] == []
    initialize_update_events(arena.path, clock=arena.clock)
    with sqlite3.connect(arena.path) as db:
        assert db.execute('SELECT COUNT(*) FROM worker_update_events').fetchone() == (0,)


def test_history_limits_operations_per_worker_newest_first(arena):
    token = arena.issue('worker_upd08')
    for n in range(5):
        arena.record('worker_upd08', token, event('download_started', arena.now + n,
                                                  event_id=ids(100 + n), operation_id=ids(200 + n)))
    operations = arena.history(per_worker=3)['workers'][0]['operations']
    assert [op['operation_id'] for op in operations] == [ids(204), ids(203), ids(202)]


def test_history_never_exposes_tokens(arena):
    token = arena.issue('worker_upd09')
    arena.record('worker_upd09', token, event('download_started', arena.now, event_id=ids(1)))
    assert token not in repr(arena.history())
