from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sqlite3

import pytest

from remote_worker_tokens import WorkerTokenStore
from worker_telemetry import TelemetryReport, WorkerTelemetryStore


WORKER = 'android_test_01'
OTHER = 'android_test_02'


@pytest.fixture
def setup_store(tmp_path):
    now = [1_780_000_000.0]
    clock = lambda: now[0]
    path = tmp_path / 'arena.sqlite3'
    tokens = WorkerTokenStore(path, clock=clock)
    token = tokens.issue(WORKER)
    store = WorkerTelemetryStore(path, clock=clock, raw_hours=1, aggregate_days=1,
                                 raw_limit=2, receipt_limit=2)
    store.ensure_schema()
    return store, tokens, token, now


def resources(epoch, sequence, now, payload=None, worker=WORKER):
    if payload is None:
        payload = {'battery_percent': 0, 'charging': False, 'system_ram_available_bytes': None, 'active': True}
    return TelemetryReport(1, worker, epoch, 'resources', sequence, f'{sequence:032x}',
                           int(now * 1000), payload)


def test_migration_is_repeatable_and_rolls_back_on_failure(tmp_path):
    path = tmp_path / 'migration.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE worker_sample_retention (id)')
    store = WorkerTelemetryStore(path)
    with pytest.raises(sqlite3.OperationalError):
        store.ensure_schema()
    with sqlite3.connect(path) as db:
        names = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        assert names == [('worker_sample_retention',)]
        db.execute('DROP TABLE worker_sample_retention')
    store.ensure_schema()
    store.ensure_schema()
    assert store.snapshot(WORKER) == {'enabled': False, 'profile': None, 'resources': None}


def test_worker_isolation_consent_and_purge_leave_other_tables_alone(setup_store):
    store, tokens, token, now = setup_store
    other_token = tokens.issue(OTHER)
    assert store.consent(WORKER, token) == {'enabled': False, 'consent_epoch': None}
    with pytest.raises(PermissionError):
        store.record(resources('a' * 32, 1, now[0]), token)
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    assert store.set_consent(WORKER, token, enabled=True, expected_epoch=epoch)['consent_epoch'] == epoch
    with pytest.raises(PermissionError):
        store.record(resources(epoch, 1, now[0]), other_token)
    store.record(resources(epoch, 1, now[0]), token)
    other_epoch = store.set_consent(OTHER, other_token, enabled=True)['consent_epoch']
    store.record(resources(other_epoch, 1, now[0], worker=OTHER), other_token)
    with sqlite3.connect(store.path) as db:
        db.execute("CREATE TABLE unrelated_history(id)")
        db.execute("INSERT INTO unrelated_history VALUES (1)")

    off = store.set_consent(WORKER, token, enabled=False, expected_epoch=epoch, purge=True)
    assert not store.snapshot(WORKER)['enabled']
    assert store.aggregate_history(WORKER) == []
    with pytest.raises(PermissionError):
        store.record(resources(epoch, 2, now[0]), token)
    with pytest.raises(ValueError, match='consent has changed'):
        store.set_consent(WORKER, token, enabled=True)
    new_epoch = store.set_consent(WORKER, token, enabled=True,
                                  expected_epoch=off['consent_epoch'])['consent_epoch']
    assert new_epoch != epoch and store.snapshot(WORKER)['resources'] is None
    assert store.snapshot(OTHER)['resources']['sequence'] == 1
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT id FROM unrelated_history').fetchone() == (1,)
        assert db.execute('SELECT worker_id FROM worker_telemetry_samples').fetchall() == [(OTHER,)]


def test_idempotence_does_not_refresh_sample_and_auth_is_always_current(setup_store):
    store, tokens, token, now = setup_store
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    sample = resources(epoch, 1, now[0])
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: store.record(sample, token), range(4)))
    assert all(receipt == receipts[0] for receipt in receipts)
    reopened = WorkerTelemetryStore(store.path, clock=lambda: now[0])
    now[0] += 16
    assert reopened.record(sample, token) == receipts[0]
    snapshot = reopened.snapshot(WORKER)['resources']
    assert snapshot['payload']['battery_percent'] == 0 and not snapshot['fresh']
    assert reopened.aggregate_history(WORKER)[0]['counters'] == {
        'battery_percent': {'count': 1, 'min': 0, 'max': 0, 'sum': 0}
    }
    with pytest.raises(ValueError, match='Conflicting'):
        reopened.record(replace(sample, payload={'battery_percent': 1}), token)
    new_token = tokens.issue(WORKER)
    with pytest.raises(PermissionError):
        reopened.record(sample, token)
    with pytest.raises(PermissionError, match='consent'):
        reopened.record(sample, new_token)
    off = reopened.consent(WORKER, new_token)
    assert off['enabled'] is False and off['consent_epoch'] != epoch
    fresh = reopened.set_consent(WORKER, new_token, enabled=True,
                                expected_epoch=off['consent_epoch'])['consent_epoch']
    assert fresh != epoch
    with pytest.raises(PermissionError):
        reopened.record(sample, new_token)
    reopened.record(resources(fresh, 1, now[0]), new_token)
    tokens.revoke(WORKER)
    with pytest.raises(PermissionError):
        reopened.record(sample, new_token)


def test_retention_discards_payload_and_receipts_but_preserves_replay_cursor(setup_store):
    store, _, token, now = setup_store
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    first = resources(epoch, 1, now[0])
    store.record(first, token)
    for sequence in (2, 3):
        store.record(resources(epoch, sequence, now[0]), token)
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT sequence FROM worker_telemetry_samples ORDER BY sequence').fetchall() == [(2,), (3,)]
    with pytest.raises(ValueError, match='replay outside'):
        store.record(first, token)
    assert store.aggregate_history(WORKER)[0]['counters']['battery_percent']['count'] == 3
    now[0] += 3601
    store.cleanup()
    assert store.snapshot(WORKER)['resources'] is None
    assert store.aggregate_history(WORKER)
    with pytest.raises(ValueError, match='replay outside'):
        store.record(resources(epoch, 3, now[0]), token)
    now[0] += 86401
    store.cleanup()
    assert store.aggregate_history(WORKER) == []
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT high_water FROM worker_telemetry_cursors').fetchone() == (3,)


def test_profile_is_separate_and_report_only_accepts_public_fields(setup_store):
    store, _, token, now = setup_store
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    sample = resources(epoch, 1, now[0])
    profile = replace(sample, stream_kind='profile', payload={
        'declared': {'manufacturer': 'Example', 'android_api': 35, 'vulkan_advertised': False},
        'detected': {'kernel_memory_total_bytes': None, 'cpu_features': ['neon']},
    })
    store.record(profile, token)
    store.record(sample, token)
    assert store.snapshot(WORKER)['profile']['payload'] == profile.payload
    for payload in ({'token': 'private'}, {'battery_percent': False},
                    {'system_cpu_busy_percent': float('nan')},
                    {'swap_free_bytes': 10, 'swap_total_bytes': 1}):
        with pytest.raises(ValueError):
            store.record(replace(sample, sequence=2, payload=payload), token)
    with pytest.raises(ValueError):
        store.record(replace(profile, payload={'declared': {'serial': 'private'}, 'detected': {}}), token)
    with pytest.raises(ValueError, match='time window'):
        store.record(resources(epoch, 2, now[0] + 301), token)


def test_battery_temperature_is_stored_and_aggregated_in_celsius(setup_store):
    store, _, token, now = setup_store
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    # A phone left in the cold reports a valid reading below zero.
    for sequence, value in enumerate((36.5, None, -4.0), 1):
        store.record(replace(resources(epoch, sequence, now[0]),
                             payload={'battery_temperature_c': value}), token)
    assert store.snapshot(WORKER)['resources']['payload'] == {'battery_temperature_c': -4.0}
    assert store.aggregate_history(WORKER)[0]['counters'] == {
        'battery_temperature_c': {'count': 2, 'min': -4.0, 'max': 36.5, 'sum': 32.5}
    }
    for value in (True, '36', float('nan'), float('inf'), -40.1, 120.1):
        with pytest.raises(ValueError, match='temperature'):
            store.record(replace(resources(epoch, 4, now[0]),
                                 payload={'battery_temperature_c': value}), token)


def test_thermal_headroom_is_stored_above_the_throttling_threshold(setup_store):
    store, _, token, now = setup_store
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    # 1.0 is the threshold itself; Android reports more on an overheated phone.
    for sequence, value in enumerate((0, 1.25), 1):
        store.record(replace(resources(epoch, sequence, now[0]),
                             payload={'thermal_headroom': value}), token)
    assert store.snapshot(WORKER)['resources']['payload'] == {'thermal_headroom': 1.25}
    assert store.aggregate_history(WORKER)[0]['counters']['thermal_headroom']['max'] == 1.25
    for value in (True, '1', float('nan'), float('inf'), -0.1, 10.1):
        with pytest.raises(ValueError):
            store.record(replace(resources(epoch, 3, now[0]),
                                 payload={'thermal_headroom': value}), token)


def test_report_rolls_back_when_aggregate_write_fails(setup_store):
    store, _, token, now = setup_store
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    sample = resources(epoch, 1, now[0])
    with sqlite3.connect(store.path) as db:
        db.execute("""CREATE TRIGGER reject_aggregate BEFORE INSERT ON worker_telemetry_aggregates
            BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        store.record(sample, token)
    assert store.snapshot(WORKER)['resources'] is None
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT COUNT(*) FROM worker_telemetry_receipts').fetchone() == (0,)
        assert db.execute('SELECT COUNT(*) FROM worker_telemetry_cursors').fetchone() == (0,)
        db.execute('DROP TRIGGER reject_aggregate')
    assert store.record(sample, token)['sample_id'] == sample.sample_id
