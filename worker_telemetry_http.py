"""Authenticated telemetry v1 wire adapter; no job or browser-session effects."""
from contextlib import closing
import re
import sqlite3

from remote_worker_tokens import WorkerTokenStore
from worker_telemetry import (
    TelemetryConflict, TelemetryConsentDenied, TelemetryReport, WorkerTelemetryStore,
)

CONSENT = '/api/remote-workers/telemetry-consent'
REPORT = '/api/remote-workers/telemetry-report'
COMMON = {'schema_version', 'worker_id', 'token', 'nonce'}
CONSENT_FIELDS = {
    'read': set(),
    'enable': {'expected_epoch'},
    'disable': {'expected_epoch', 'purge'},
}
REPORT_FIELDS = {'consent_epoch', 'stream_kind', 'sequence', 'sample_id', 'observed_at_ms', 'payload'}


def request_identity(path, data):
    if not isinstance(data, dict) or type(data.get('schema_version')) is not int or data['schema_version'] != 1:
        raise ValueError('Unsupported telemetry schema')
    nonce = data.get('nonce')
    if not isinstance(nonce, str) or not re.fullmatch(r'[a-f0-9]{32}', nonce):
        raise ValueError('Invalid telemetry nonce')
    if path == CONSENT:
        action = data.get('action')
        if not isinstance(action, str) or action not in CONSENT_FIELDS:
            raise ValueError('Invalid telemetry consent action')
        expected = COMMON | {'action'} | CONSENT_FIELDS[action]
    elif path == REPORT:
        expected = COMMON | REPORT_FIELDS
    else:
        raise ValueError('Invalid telemetry route')
    if data.keys() != expected:
        raise ValueError('Invalid telemetry envelope')
    return data['worker_id'], data['token']


def handle(path, data, db_path, *, admit_identity):
    worker_id, token = request_identity(path, data)
    # No schema initialization in request handlers. Authentication before the
    # per-identity budget; every store operation reauthenticates in its own
    # transaction so credential changes between these checks cannot authorize.
    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token):
            raise PermissionError('Worker token rejected')
    admit_identity(worker_id)
    store = WorkerTelemetryStore(db_path)
    context = {'schema_version': 1, 'worker_id': worker_id, 'nonce': data['nonce']}
    if path == CONSENT:
        action = data['action']
        if action == 'read':
            consent = store.consent(worker_id, token)
        else:
            consent = store.set_consent(worker_id, token, enabled=action == 'enable',
                                        expected_epoch=data['expected_epoch'],
                                        purge=data.get('purge', False))
        return {**context, **consent}
    report = TelemetryReport(schema_version=1, worker_id=worker_id,
                             **{field: data[field] for field in REPORT_FIELDS})
    result = store.record(report, token)
    return {**context, 'consent_epoch': report.consent_epoch, 'stream_kind': report.stream_kind,
            'sequence': report.sequence, **result}
