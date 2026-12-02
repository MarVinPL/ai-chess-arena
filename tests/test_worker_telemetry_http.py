"""Real isolated HTTP regression for #396; no live devices or inference."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import sqlite3
import threading
import time

import pytest

import server
import worker_telemetry_http as wire
from remote_worker_rate_policy import WorkerRatePolicy
from remote_worker_tokens import WorkerTokenStore
from worker_telemetry import WorkerTelemetryStore

WORKER = 'android_test_01'
OTHER = 'android_test_02'


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    path = tmp_path / 'arena.sqlite3'
    tokens = WorkerTokenStore(path)
    token = tokens.issue(WORKER)
    other = tokens.issue(OTHER)
    store = WorkerTelemetryStore(path)
    store.ensure_schema()
    monkeypatch.setattr(server, 'DB', path)
    monkeypatch.setattr(server, '_worker_rate_policy', WorkerRatePolicy())
    monkeypatch.setenv('ARENA_PHONE_WORKER_API_ENABLED', '0')
    monkeypatch.setenv('ARENA_PHONE_INFERENCE_ENABLED', '0')
    monkeypatch.setenv('ARENA_ANDROID_STOP_OBSERVER_API_ENABLED', '0')
    def no_session(self):
        raise AssertionError('machine route consulted browser session')
    monkeypatch.setattr(server.Handler, 'authenticated_user', no_session)
    http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    def call(route, fields=None, *, credential=token, worker=WORKER, raw=None,
             media='application/json', nonce='a'*32):
        data = dict(schema_version=1, worker_id=worker, token=credential, nonce=nonce)
        data.update(fields or {})
        body = json.dumps(data).encode() if raw is None else raw
        connection = HTTPConnection('127.0.0.1', http.server_port, timeout=5)
        try:
            connection.request('POST', route, body=body, headers={
                'Content-Type': media, 'Cookie': 'arena_session=not-machine-auth',
                'Origin': 'https://invalid.example'})
            resp = connection.getresponse()
            result = json.loads(resp.read())
            assert credential not in json.dumps(result) and 'token' not in result
            assert resp.getheader('Cache-Control') == 'no-store'
            return resp.status, result
        finally:
            connection.close()
    try:
        yield call, store, tokens, token, other
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=5)


def consent(call, action, **fields):
    return call(wire.CONSENT, {'action': action, **fields})


def report(epoch, sequence=1, **fields):
    return dict(consent_epoch=epoch, stream_kind='resources',
                sequence=sequence, sample_id=f'{sequence:032x}',
                observed_at_ms=int(time.time()*1000),
                payload={'battery_percent': 0, 'active': True}, **fields)


def test_cas_and_receipt_replay_with_new_nonce(endpoint):
    call, store, _, _, _ = endpoint
    status, read = consent(call, 'read')
    assert status == 200 and read['enabled'] is False and read['consent_epoch'] is None
    status, on = consent(call, 'enable', expected_epoch=None)
    assert status == 200 and on['enabled'] is True
    epoch = on['consent_epoch']
    assert consent(call, 'enable', expected_epoch=None)[0] == 409
    assert consent(call, 'enable', expected_epoch=epoch)[1] == on
    sample = report(epoch)
    status, ack = call(wire.REPORT, sample)
    assert status == 200
    assert set(ack) == {'schema_version','worker_id','nonce','consent_epoch',
                        'stream_kind','sequence','sample_id','received_at_ms'}
    assert ack['worker_id'] == WORKER and ack['sample_id'] == sample['sample_id']
    assert ack['sequence'] == sample['sequence'] and ack['consent_epoch'] == epoch
    code, retry = call(wire.REPORT, sample, nonce='b'*32)
    assert code == 200 and retry == {**ack, 'nonce': 'b'*32}
    assert call(wire.REPORT, {**sample,'payload':{'battery_percent':1}})[0] == 409
    assert store.aggregate_history(WORKER)[0]['counters']['battery_percent']['count'] == 1
    assert consent(call, 'disable', expected_epoch=None, purge=True)[0] == 409
    status, off = consent(call, 'disable', expected_epoch=epoch, purge=False)
    assert status == 200 and off['enabled'] is False and off['consent_epoch'] != epoch
    assert call(wire.REPORT, sample)[0] == 403
    assert consent(call, 'disable', expected_epoch=epoch, purge=True)[0] == 409
    assert consent(call, 'enable', expected_epoch=off['consent_epoch'])[0] == 200
    assert consent(call, 'disable', expected_epoch=off['consent_epoch'], purge=True)[0] == 409
    assert store.snapshot(WORKER)['enabled'] is True
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT count(*) FROM worker_telemetry_samples').fetchone() == (1,)


def test_strict_envelope_and_parser(endpoint):
    call, _, _, _, _ = endpoint
    for fields in ({'action':'disable','purge':False},
                   {'action':'disable','expected_epoch':None,'purge':1},
                   {'action':'enable','expected_epoch':'invalid'},
                   {'action':'read','extra':0},
                   {'action':'read','schema_version':True},
                   {'action':'read','nonce':'A'*32},
                   {'action':[]}, {'action':'read','token':None}):
        expected = 401 if fields.get('token','present') is None else 400
        assert call(wire.CONSENT, fields)[0] == expected, fields
    assert call(wire.CONSENT+'?extra=1', {'action':'read'})[0] == 400
    assert call(wire.CONSENT, raw=b'{"nonce":1,"nonce":2}')[0] == 400
    assert call(wire.CONSENT, raw=b'{"a":NaN}')[0] == 400
    assert call(wire.CONSENT, raw=b'{"a":'+b'['*17+b'0'+b']'*17+b'}')[0] == 400
    assert call(wire.CONSENT, raw=b' '*2049)[0] == 413
    assert call(wire.CONSENT, {'action':'read'}, media='text/plain')[0] == 415


def test_machine_auth_and_independent_identity_budgets(endpoint):
    call, _, _, _, other = endpoint
    for _ in range(13):
        assert call(wire.CONSENT, {'action':'read'}, credential=other)[0] == 401
    for _ in range(12):
        assert consent(call, 'read')[0] == 200
    assert consent(call, 'read')[0] == 429
    assert call(wire.CONSENT, {'action':'read'}, worker=OTHER, credential=other)[0] == 200
    # Separate budget; denied consent must not be interpreted as bad token.
    assert call(wire.REPORT, report('f'*32))[0] == 403


@pytest.mark.parametrize('operation', ['read','enable','disable','report'])
@pytest.mark.parametrize('mutation', ['rotate','revoke','expire'])
def test_transaction_reauth_after_initial_auth(endpoint, monkeypatch, operation, mutation):
    call, store, tokens, token, _ = endpoint
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    original = server.Handler._admit_worker_identity
    def mutate(self, path, worker):
        original(self, path, worker)
        if mutation == 'rotate':
            tokens.issue(WORKER)
        elif mutation == 'revoke':
            tokens.revoke(WORKER)
        else:
            with sqlite3.connect(store.path) as db:
                db.execute('UPDATE worker_tokens SET expires_at=0 WHERE worker_id=?', (WORKER,))
    monkeypatch.setattr(server.Handler, '_admit_worker_identity', mutate)
    route = wire.REPORT if operation == 'report' else wire.CONSENT
    fields = report(epoch) if operation == 'report' else {'action':operation}
    if operation in ('enable','disable'):
        fields['expected_epoch'] = epoch
    if operation == 'disable':
        fields['purge'] = True
    assert call(route, fields)[0] == 401
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT count(*) FROM worker_telemetry_samples').fetchone() == (0,)


def test_rotation_and_revocation_atomic_with_consent_fence(endpoint):
    call, store, tokens, token, other = endpoint
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    other_epoch = store.set_consent(OTHER, other, enabled=True)['consent_epoch']
    assert call(wire.REPORT, report(epoch))[0] == 200
    with sqlite3.connect(store.path) as db:
        db.execute("""CREATE TRIGGER reject_fence BEFORE UPDATE ON worker_telemetry_preferences
                    BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
    for action in (tokens.issue,tokens.revoke):
        with pytest.raises(sqlite3.IntegrityError):
            action(WORKER)
        assert tokens.authenticate(WORKER,token)
        assert store.consent(WORKER,token)['consent_epoch'] == epoch
    with sqlite3.connect(store.path) as db:
        db.execute('DROP TRIGGER reject_fence')
    replacement = tokens.issue(WORKER)
    assert call(wire.REPORT, report(epoch), credential=replacement)[0] == 403
    assert call(wire.CONSENT, {'action':'read'})[0] == 401
    off = store.consent(WORKER,replacement)
    assert not off['enabled'] and off['consent_epoch'] != epoch
    assert store.consent(OTHER,other)['consent_epoch'] == other_epoch
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT count(*) FROM worker_telemetry_samples').fetchone() == (1,)
        assert db.execute('SELECT count(*) FROM worker_telemetry_receipts WHERE worker_id=?',(WORKER,)).fetchone() == (0,)
    fresh = store.set_consent(WORKER,replacement,enabled=True,expected_epoch=off['consent_epoch'])
    tokens.revoke(WORKER)
    with sqlite3.connect(store.path) as db:
        row = db.execute('SELECT enabled,epoch FROM worker_telemetry_preferences WHERE worker_id=?',(WORKER,)).fetchone()
        assert row[0] == 0 and row[1] != fresh['consent_epoch']
    assert call(wire.CONSENT,{'action':'read'},credential=replacement)[0] == 401


def test_db_failure_has_no_success_ack(endpoint):
    call, store, tokens, token, _ = endpoint
    epoch = store.set_consent(WORKER,token,enabled=True)['consent_epoch']
    with sqlite3.connect(store.path) as db:
        db.execute("""CREATE TRIGGER reject_sample BEFORE INSERT ON worker_telemetry_receipts
                    BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
    sample = report(epoch)
    assert call(wire.REPORT,sample)[0] == 503
    assert store.snapshot(WORKER)['resources'] is None
    with sqlite3.connect(store.path) as db:
        db.execute('DROP TRIGGER reject_sample')
    assert call(wire.REPORT,sample)[0] == 200


def test_concurrent_report_and_disable_serialized(endpoint):
    call, store, tokens, token, _ = endpoint
    epoch = store.set_consent(WORKER,token,enabled=True)['consent_epoch']
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(call,wire.REPORT,report(epoch))
        b = pool.submit(consent,call,'disable',expected_epoch=epoch,purge=True)
        assert a.result()[0] in (200,403)
        assert b.result()[0] == 200
    assert call(wire.REPORT,report(epoch,2))[0] == 403
    with sqlite3.connect(store.path) as db:
        for table in ('worker_telemetry_samples','worker_telemetry_aggregates',
                      'worker_telemetry_receipts','worker_telemetry_cursors'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (0,)


def test_stale_report_and_strict_payload(endpoint):
    call, store, _, token, _ = endpoint
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    sample = report(epoch)
    for mutation in ({'sequence': True}, {'sequence': 0},
                     {'stream_kind': 'private'}, {'sample_id': 'invalid'},
                     {'observed_at_ms': int(time.time()*1000) - 25*3600*1000},
                     {'payload': {'private_id': 'synthetic'}},
                     {'payload': {'battery_percent': True}},
                     {'payload': {'swap_total_bytes': 1, 'swap_free_bytes': 2}}):
        assert call(wire.REPORT, {**sample, **mutation})[0] == 400
    assert call(wire.REPORT, sample)[0] == 200
    # Retention can remove the receipt without removing the replay cursor.
    with sqlite3.connect(store.path) as db:
        db.execute('DELETE FROM worker_telemetry_receipts')
    assert call(wire.REPORT, sample)[0] == 409
    assert store.aggregate_history(WORKER)[0]['counters']['battery_percent']['count'] == 1


def test_disable_is_idempotent_only_at_current_epoch(endpoint):
    call, store, _, token, _ = endpoint
    epoch = store.set_consent(WORKER, token, enabled=True)['consent_epoch']
    code, off = consent(call, 'disable', expected_epoch=epoch, purge=False)
    assert code == 200
    assert consent(call, 'disable', expected_epoch=off['consent_epoch'], purge=False) == (200, off)
    assert consent(call, 'disable', expected_epoch=epoch, purge=False)[0] == 409
    assert consent(call, 'read') == (200, off)
