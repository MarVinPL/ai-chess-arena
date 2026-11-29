from itertools import count
import json
from http.server import ThreadingHTTPServer
import threading
import time
import urllib.error
import urllib.request

import pytest

from remote_worker_rate_policy import WorkerRatePolicy
from remote_worker_tokens import WorkerTokenStore
import server
from worker_telemetry import WorkerTelemetryStore


WORKER = 'android_http_01'
OTHER = 'android_http_02'


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    path = tmp_path / 'arena.sqlite3'
    monkeypatch.setattr(server, 'DB', path)
    monkeypatch.setattr(server, '_worker_rate_policy', WorkerRatePolicy())
    tokens = WorkerTokenStore(path)
    token = tokens.issue(WORKER)
    other_token = tokens.issue(OTHER)
    store = WorkerTelemetryStore(path)
    store.ensure_schema()
    http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    sequence = count(1)

    def request(route, fields=None, *, credentials=token, worker_id=WORKER,
                headers=None, raw=None, method='POST'):
        nonce = f'{next(sequence):032x}'
        payload = {}
        if credentials is not None:
            payload = {'schema_version': 1, 'worker_id': worker_id, 'nonce': nonce, 'token': credentials}
        payload.update(fields or {})
        request = urllib.request.Request(
            f'http://127.0.0.1:{http.server_port}/api/remote-workers/telemetry-{route}',
            data=(raw if raw is not None else json.dumps(payload).encode()) if method == 'POST' else None,
            headers={'Content-Type': 'application/json', **(headers or {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=4) as response:
                result = json.load(response)
                assert result['nonce'] == nonce
                assert result['worker_id'] == worker_id
                return response.status, result
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    try:
        yield request, token, other_token, store, tokens
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=5)


def sample(epoch, **fields):
    return {
        'consent_epoch': epoch, 'stream_kind': 'resources',
        'sequence': 1, 'sample_id': 'a' * 32,
        'observed_at_ms': int(time.time() * 1000),
        'payload': {'battery_percent': 0, 'charging': False, 'active': False},
        **fields,
    }


def test_http_consent_idempotency_and_worker_isolation(endpoint):
    request, token, other_token, store, _ = endpoint
    status, before = request('consent', {'action': 'read'})
    assert status == 200 and not before['enabled'] and before['consent_epoch'] is None
    assert request('report', sample('1' * 32))[0] == 403
    status, enabled = request('consent', {'action': 'enable', 'expected_epoch': None})
    assert status == 200 and enabled['enabled']
    report = sample(enabled['consent_epoch'])
    status, first = request('report', report)
    assert status == 200 and first['sequence'] == 1 and first['sample_id'] == report['sample_id']
    assert 'token' not in first and 'payload' not in first and token not in json.dumps(first)
    status, retry = request('report', report)
    assert status == 200 and retry['received_at_ms'] == first['received_at_ms']
    assert first['nonce'] != retry['nonce']
    assert request('report', {**report, 'payload': {'battery_percent': 10}})[0] == 409
    assert request('report', report, credentials=other_token)[0] == 401
    assert request('report', report, credentials=other_token, worker_id=OTHER)[0] == 403
    assert store.snapshot(OTHER)['resources'] is None
    status, off = request('consent', {'action': 'disable', 'purge': True})
    assert status == 200 and not off['enabled']
    assert request('report', report)[0] == 403
    assert request('consent', {'action': 'enable', 'expected_epoch': None})[0] == 409
    status, again = request('consent', {'action': 'enable', 'expected_epoch': off['consent_epoch']})
    assert status == 200 and again['consent_epoch'] != enabled['consent_epoch']
    assert store.snapshot(WORKER)['resources'] is None


def test_http_requires_strict_json_valid_token_and_exact_route(endpoint):
    request, _, _, _, _ = endpoint
    assert request('consent', {'action': 'read'}, credentials='wrong-token')[0] == 401
    assert request('consent', {'action': 'read'}, credentials=None,
                   headers={'Cookie': 'arena_session=something'})[0] == 400
    assert request('consent', {'action': 'read', 'nonce': 'wrong'})[0] == 400
    assert request('consent', {'action': 'read', 'schema_version': True})[0] == 400
    assert request('consent?extra=true', {'action': 'read'})[0] == 400
    assert request('consent', raw=b'{"nonce":1,"nonce":2}')[0] == 400
    assert request('report', raw=b'{' + b' ' * 2048)[0] == 413
    assert request('consent', {'action': 'read'}, method='GET')[0] in (401, 404)


def test_rechecks_token_after_initial_http_auth_before_write(endpoint, monkeypatch):
    request, _, _, store, tokens = endpoint
    original = server.Handler._admit_worker_identity

    def revoke_after_admission(self, route, worker_id):
        original(self, route, worker_id)
        tokens.revoke(worker_id)

    monkeypatch.setattr(server.Handler, '_admit_worker_identity', revoke_after_admission)
    assert request('consent', {'action': 'enable', 'expected_epoch': None})[0] == 401
    assert not store.snapshot(WORKER)['enabled']
