"""Wire shape for the authenticated Android telemetry endpoints."""
import re

from worker_telemetry import TelemetryReport


CONSENT = '/api/remote-workers/telemetry-consent'
REPORT = '/api/remote-workers/telemetry-report'
ROUTES = {CONSENT, REPORT}

COMMON = {'schema_version', 'worker_id', 'token', 'nonce'}
CONSENT_FIELDS = {
    'read': set(),
    'enable': {'expected_epoch'},
    'disable': {'purge'},
}
REPORT_FIELDS = {'consent_epoch', 'stream_kind', 'sequence', 'sample_id', 'observed_at_ms', 'payload'}


def request_identity(path, data):
    if type(data.get('schema_version')) is not int or data['schema_version'] != 1:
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


def reply(path, data, store):
    worker_id, token = data['worker_id'], data['token']
    context = {'schema_version': 1, 'worker_id': worker_id, 'nonce': data['nonce']}
    if path == CONSENT:
        action = data['action']
        if action == 'read':
            consent = store.consent(worker_id, token)
        elif action == 'enable':
            consent = store.set_consent(worker_id, token, enabled=True, expected_epoch=data['expected_epoch'])
        else:
            consent = store.set_consent(worker_id, token, enabled=False, purge=data['purge'])
        return {**context, **consent}

    report = TelemetryReport(schema_version=1, worker_id=worker_id,
                             **{field: data[field] for field in REPORT_FIELDS})
    result = store.record(report, token)
    return {**context, 'consent_epoch': report.consent_epoch, 'stream_kind': report.stream_kind,
            'sequence': report.sequence, **result}
