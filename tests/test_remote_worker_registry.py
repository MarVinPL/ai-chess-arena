from contextlib import closing
import sqlite3

from remote_worker_heartbeat import WorkerHeartbeatStore
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_registry import registry_snapshot
from remote_worker_tokens import WorkerTokenStore


def test_registry_works_before_optional_worker_tables_exist(tmp_path):
    path = tmp_path / 'arena.sqlite3'
    with closing(sqlite3.connect(path)):
        pass
    assert registry_snapshot(path, clock=lambda: 1000)['workers'] == []
    tokens = WorkerTokenStore(path, clock=lambda: 1000)
    tokens.issue('worker_no_jobs')

    worker, = registry_snapshot(path, clock=lambda: 1000)['workers']
    assert worker == {
        'worker_id': 'worker_no_jobs', 'credential_status': 'active',
        'presence': 'unknown', 'heartbeat_at': None, 'durable_state': 'unknown',
        'assignment': None, 'capability': None, 'telemetry_ref': None, 'version_ref': None,
    }
    with closing(sqlite3.connect(path)) as db:
        assert set(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()) == {
            ('worker_tokens',), ('worker_assignment_liveness',),
        }


def test_registry_reports_current_snapshot_without_credentials_or_expired_job(tmp_path):
    path = tmp_path / 'arena.sqlite3'
    tokens = WorkerTokenStore(path, clock=lambda: 400)
    now = 1000
    online_token = tokens.issue('worker_online')
    stale_token = tokens.issue('worker_stale')
    offline_token = tokens.issue('worker_offline', ttl_seconds=600)
    future_token = tokens.issue('worker_future')
    for worker, token, at in (
        ('worker_online', online_token, now - 30),
        ('worker_stale', stale_token, now - 31),
        ('worker_offline', offline_token, now - 301),
        ('worker_future', future_token, now + 5),
    ):
        WorkerHeartbeatStore(path, clock=lambda: at).record(worker, token)
    tokens.revoke('worker_stale')

    WorkerInferenceDelivery(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany('INSERT INTO worker_job_safety VALUES (?, ?, ?, ?, ?)', [
            ('worker_online', 'current_job', 'running', now + 1, now - 1),
            ('worker_stale', 'expired_job', 'running', now, now - 1),
        ])
        db.execute('INSERT INTO worker_inference_capabilities (worker_id,model_sha256,checked_at,protocol_version) VALUES (?, ?, ?, ?)',
                   ('worker_stale', 'a' * 64, now - 31, 3))

    snapshot = registry_snapshot(path, clock=lambda: now)
    assert snapshot['observed_at'] == now
    workers = {worker['worker_id']: worker for worker in snapshot['workers']}
    assert [(workers[name]['presence'], workers[name]['credential_status']) for name in (
        'worker_online', 'worker_stale', 'worker_offline', 'worker_future',
    )] == [('online', 'active'), ('stale', 'revoked'), ('offline', 'expired'), ('unknown', 'active')]
    assert workers['worker_online']['assignment'] == {'job_id': 'current_job'}
    assert workers['worker_stale']['assignment'] is None
    assert workers['worker_stale']['durable_state'] == 'unknown'
    assert workers['worker_stale']['capability'] == {
        'reported_model_sha256': 'a' * 64, 'observed_at': now - 31, 'fresh': False,
    }
    assert online_token not in str(snapshot)
    assert 'token_digest' not in str(snapshot)
    assert 'expired_job' not in str(snapshot)


def test_registry_reads_telemetry_consent_and_freshness_separately_from_presence(tmp_path):
    from worker_telemetry import TelemetryReport, WorkerTelemetryStore

    path = tmp_path / 'arena.sqlite3'
    worker = 'android_registry_01'
    now = 1000
    token = WorkerTokenStore(path, clock=lambda: now).issue(worker)
    store = WorkerTelemetryStore(path, clock=lambda: now)
    store.ensure_schema()
    row, = registry_snapshot(path, clock=lambda: now)['workers']
    assert row['telemetry_ref'] == {'enabled': False, 'profile': None, 'resources': None}

    epoch = store.set_consent(worker, token, enabled=True)['consent_epoch']
    store.record(TelemetryReport(
        1, worker, epoch, 'resources', 1, 'a' * 32, now * 1000,
        {'battery_percent': 0, 'system_cpu_busy_percent': None, 'active': True},
    ), token)

    first, = registry_snapshot(path, clock=lambda: now + 10)['workers']
    later, = registry_snapshot(path, clock=lambda: now + 16)['workers']
    assert first['presence'] == later['presence'] == 'unknown'
    assert first['durable_state'] == later['durable_state'] == 'unknown'
    assert first['telemetry_ref']['resources']['fresh'] is True
    assert later['telemetry_ref']['resources']['fresh'] is False
    assert later['telemetry_ref']['resources']['payload']['battery_percent'] == 0
    assert token not in str(later)
    assert epoch not in str(later)

    store.set_consent(worker, token, enabled=False, expected_epoch=epoch)
    disabled, = registry_snapshot(path, clock=lambda: now + 16)['workers']
    assert not disabled['telemetry_ref']['enabled']
    assert disabled['telemetry_ref']['resources'] is None
