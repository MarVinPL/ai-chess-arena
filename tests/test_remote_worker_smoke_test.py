"""Tests for Issue #664: One-click FEN smoke test for Remote Workers."""
from __future__ import annotations

from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import threading
import time

import chess
import pytest

import remote_worker_smoke_test as smoke
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_tokens import WorkerTokenStore
import server

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://arena.example.test'
WORKER_ID = 'android_smoke_01'
MODEL_SHA = 'a' * 64
MATE_IN_1_FEN = '6k1/5ppp/8/8/8/8/5PPP/4R1K1 w - - 0 1'


def _setup_ready_worker(db_path, *, worker_id=WORKER_ID, model_sha=MODEL_SHA, now=1000.0, protocol_version=4):
    delivery = WorkerInferenceDelivery(db_path, clock=lambda: now)
    token = WorkerTokenStore(db_path, clock=lambda: now).issue(worker_id)
    assert delivery.register_local_ready(
        worker_id, model_sha, protocol_version=protocol_version, machine_token=token
    ) == 'ready'
    return delivery, token


@pytest.fixture
def http_env(tmp_path, monkeypatch):
    auth = server.arena_auth
    session_secret = auth._b64e(b'isolated-smoke-test-session-secret-664')
    monkeypatch.setenv('ARENA_AUTH_USERNAME', 'arena')
    monkeypatch.setenv('ARENA_AUTH_PASSWORD_HASH', auth.hash_password('smoke-fixture-password'))
    monkeypatch.setenv('ARENA_AUTH_SESSION_SECRET', session_secret)
    monkeypatch.setenv('ARENA_AUTH_ORIGIN', ORIGIN)
    monkeypatch.setenv('ARENA_PHONE_INFERENCE_ENABLED', '0')
    db_path = tmp_path / 'arena.sqlite3'
    monkeypatch.setattr(server, 'DB', db_path)
    cookie = auth.session_cookie(auth.create_session_token('arena')).split(';', 1)[0]
    listener = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()

    def call(payload=None, *, session=True, origin=ORIGIN, cookie_override=None, auth_header=None, raw_body=None):
        headers = {'Content-Type': 'application/json'}
        if origin is not None:
            headers['Origin'] = origin
        if cookie_override is not None:
            headers['Cookie'] = cookie_override
        elif session:
            headers['Cookie'] = cookie
        if auth_header is not None:
            headers['Authorization'] = auth_header
        body = raw_body if raw_body is not None else json.dumps(payload if payload is not None else {}).encode('utf-8')
        conn = HTTPConnection('127.0.0.1', listener.server_port, timeout=10)
        try:
            conn.request('POST', '/api/remote-workers/smoke-test', body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode('utf-8')), raw.decode('utf-8')
        finally:
            conn.close()

    try:
        yield db_path, call, session_secret
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=4)


# ---------------------------------------------------------------------------
# 1. Input validation (fail-closed, 400)
# ---------------------------------------------------------------------------

def test_validate_smoke_request_defaults_and_valid_custom_fen():
    w, fen, timeout = smoke.validate_smoke_request({'worker_id': WORKER_ID})
    assert w == WORKER_ID
    assert fen == chess.STARTING_FEN
    assert timeout == smoke.DEFAULT_TIMEOUT_S

    w2, fen2, timeout2 = smoke.validate_smoke_request({
        'worker_id': WORKER_ID,
        'fen': f'  {MATE_IN_1_FEN}  ',
        'timeout_s': 2.5,
    })
    assert w2 == WORKER_ID
    assert fen2 == MATE_IN_1_FEN
    assert timeout2 == 2.5


@pytest.mark.parametrize('payload', [
    [],
    'not-a-dict',
    {},
    {'worker_id': ''},
    {'worker_id': 'short'},
    {'worker_id': '../escape_worker'},
    {'worker_id': WORKER_ID, 'extra': 1},
    {'worker_id': WORKER_ID, 'fen': ''},
    {'worker_id': WORKER_ID, 'fen': '   '},
    {'worker_id': WORKER_ID, 'fen': 123},
    {'worker_id': WORKER_ID, 'fen': 'not a valid fen'},
    {'worker_id': WORKER_ID, 'fen': 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1\n'},
    {'worker_id': WORKER_ID, 'fen': 'a' * 121},
    # Missing white king -> invalid board
    {'worker_id': WORKER_ID, 'fen': '4k3/8/8/8/8/8/8/8 w - - 0 1'},
    # Checkmate (Fool's mate) -> terminal, no legal moves
    {'worker_id': WORKER_ID, 'fen': 'rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3'},
    # Stalemate -> terminal, no legal moves
    {'worker_id': WORKER_ID, 'fen': '7k/5Q2/6K1/8/8/8/8/8 b - - 0 1'},
    # Insufficient material (K vs K) -> terminal
    {'worker_id': WORKER_ID, 'fen': '4k3/8/8/8/8/8/8/4K3 w - - 0 1'},
    # Invalid timeout_s values
    {'worker_id': WORKER_ID, 'timeout_s': True},
    {'worker_id': WORKER_ID, 'timeout_s': False},
    {'worker_id': WORKER_ID, 'timeout_s': '5'},
    {'worker_id': WORKER_ID, 'timeout_s': 0.1},
    {'worker_id': WORKER_ID, 'timeout_s': 15.1},
    {'worker_id': WORKER_ID, 'timeout_s': float('nan')},
    {'worker_id': WORKER_ID, 'timeout_s': float('inf')},
])
def test_validate_smoke_request_rejects_invalid_inputs(payload):
    with pytest.raises(smoke.SmokeTestValidationError):
        smoke.validate_smoke_request(payload)


def test_http_smoke_test_rejects_bad_json_and_oversized_body(http_env):
    _, call, _ = http_env
    status, data, _ = call(raw_body=b'{not-json')
    assert status == 400 and data['ok'] is False

    status, data, _ = call(raw_body=b' ' * (smoke.MAX_REQUEST_BYTES + 1))
    assert status == 400 and data['ok'] is False

    status, data, _ = call({'worker_id': WORKER_ID, 'fen': 'bad fen'})
    assert status == 400 and data['ok'] is False and data['status'] == 'invalid_request'


# ---------------------------------------------------------------------------
# 2. HTTP session & CSRF/Origin gates (401 / 403)
# ---------------------------------------------------------------------------

def test_http_smoke_test_requires_web_session_and_same_origin(http_env):
    db_path, call, _ = http_env
    _, token = _setup_ready_worker(db_path, now=time.time())
    payload = {'worker_id': WORKER_ID, 'fen': chess.STARTING_FEN, 'timeout_s': 1.0}

    # No session -> 401
    status, _, _ = call(payload, session=False)
    assert status == 401

    # Machine token / worker cookie alone -> 401
    status, _, _ = call(payload, session=False, auth_header='Bearer ' + token)
    assert status == 401
    status, _, _ = call(payload, session=False, cookie_override=f'worker_token={token}')
    assert status == 401

    # Valid session but wrong or missing Origin -> 403
    status, _, _ = call(payload, session=True, origin='https://attacker.example')
    assert status == 403
    status, _, _ = call(payload, session=True, origin=None)
    assert status == 403


# ---------------------------------------------------------------------------
# 3. Fail-closed 409 for offline / busy / hold / paused / fenced / unready
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('blocker', [
    'unknown_worker',
    'revoked_token',
    'expired_token',
    'no_capability',
    'offline_stale_capability',
    'busy_running_job',
    'unknown_safety_state',
    'update_hold',
    'model_maintenance_hold',
    'update_pause',
    'update_resume',
    'journal_init_fence',
    'resource_reservation',
    'unapplied_result',
])
def test_http_smoke_test_fails_closed_409_for_blocked_or_unready_workers(http_env, blocker):
    db_path, call, session_secret = http_env
    now = time.time()
    hold_secret = 'hold_secret_token_' + '9' * 46
    fence_nonce = 'f' * 32
    machine_token = None

    if blocker == 'unknown_worker':
        WorkerInferenceDelivery(db_path)
    elif blocker == 'no_capability':
        WorkerInferenceDelivery(db_path)
        machine_token = WorkerTokenStore(db_path, clock=lambda: now).issue(WORKER_ID)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute(
                "INSERT INTO worker_job_safety VALUES (?, NULL, 'idle_confirmed', NULL, ?)",
                (WORKER_ID, now),
            )
    else:
        delivery, machine_token = _setup_ready_worker(db_path, now=now)
        with closing(sqlite3.connect(db_path)) as db, db:
            if blocker == 'revoked_token':
                WorkerTokenStore(db_path, clock=lambda: now).revoke(WORKER_ID)
            elif blocker == 'expired_token':
                db.execute('UPDATE worker_tokens SET expires_at=? WHERE worker_id=?', (now - 10, WORKER_ID))
            elif blocker == 'offline_stale_capability':
                db.execute(
                    'UPDATE worker_inference_capabilities SET checked_at=? WHERE worker_id=?',
                    (now - 60, WORKER_ID),
                )
            elif blocker == 'busy_running_job':
                from assignment_admission_fixture import seed_assignment_admission, FIXTURE_SELECTOR
                seed_assignment_admission(db_path, MODEL_SHA)
                delivery.assign_from_arena(WORKER_ID, {
                    'version': 2,
                    'job_id': 'game_active_0001',
                    'fen': chess.STARTING_FEN,
                    'legal_moves': sorted(m.uci() for m in chess.Board().legal_moves),
                    'model_sha256': MODEL_SHA,
                    'max_tokens': 16,
                    'timeout_seconds': 60,
                }, admission=FIXTURE_SELECTOR)
            elif blocker == 'unknown_safety_state':
                db.execute("UPDATE worker_job_safety SET state='unknown' WHERE worker_id=?", (WORKER_ID,))
            elif blocker == 'update_hold':
                db.execute(
                    'INSERT INTO worker_update_holds VALUES (?,?,?,?)',
                    (WORKER_ID, hold_secret, now - 5, now + 300),
                )
            elif blocker == 'model_maintenance_hold':
                db.execute(
                    'INSERT INTO worker_model_maintenance_holds VALUES (?,?,?,?)',
                    (WORKER_ID, hold_secret, now - 5, now + 300),
                )
            elif blocker == 'update_pause':
                db.execute(
                    "INSERT INTO worker_update_pause_requests VALUES (?,?,?,?,?,NULL)",
                    (WORKER_ID, 'game_paused_001', 'p' * 32, 'requested', now - 2),
                )
            elif blocker == 'update_resume':
                db.execute(
                    'INSERT INTO worker_update_resume VALUES (?,?,?,?,?,?)',
                    (WORKER_ID, 'game_resume_001', 'r' * 32, '{}', '0' * 64, now - 2),
                )
            elif blocker == 'journal_init_fence':
                db.execute(
                    'INSERT INTO worker_journal_init_fences VALUES (?,?,?,?)',
                    (WORKER_ID, fence_nonce, b'secret_digest', now - 2),
                )
            elif blocker == 'resource_reservation':
                db.execute(
                    "INSERT INTO worker_resource_reservations VALUES (?,?,'benchmark',?,'{}',?,?)",
                    (WORKER_ID, 'res_12345678', b'token_digest', now - 2, now + 120),
                )
            elif blocker == 'unapplied_result':
                db.execute(
                    "INSERT INTO worker_result_journal (job_id,worker_id,result_json,state,created_at,admission_history_json) VALUES (?, ?, ?, ?, ?, ?)",
                    ('job_pending_01', WORKER_ID, '{}', 'pending_application', now, None),
                )

    with closing(sqlite3.connect(db_path)) as db:
        before = list(db.iterdump())
    status, data, raw = call({'worker_id': WORKER_ID, 'fen': chess.STARTING_FEN, 'timeout_s': 1.0})
    with closing(sqlite3.connect(db_path)) as db:
        assert list(db.iterdump()) == before
    assert status == 409, (blocker, status, data)
    assert data['ok'] is False
    assert data['legal'] is False
    assert data['uci'] is None
    assert data['status'] == 'unavailable'
    assert isinstance(data['error'], str) and data['error']
    # Never leak any secret material
    for secret in (machine_token, hold_secret, fence_nonce, session_secret):
        if secret:
            assert secret not in raw

    # Verify busy job was NOT disturbed
    if blocker == 'busy_running_job':
        with closing(sqlite3.connect(db_path)) as db:
            row = db.execute(
                'SELECT job_id FROM worker_inference_assignments WHERE worker_id=?', (WORKER_ID,)
            ).fetchone()
            assert row == ('game_active_0001',)


# ---------------------------------------------------------------------------
# 4. Legal UCI move roundtrip + latency + cleanup
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('fen,uci', [
    (chess.STARTING_FEN, 'e2e4'),
    (MATE_IN_1_FEN, 'e1e8'),
])
@pytest.mark.skip(reason="Executable smoke SECURITY HOLD #638; historical scenario retained")
def test_http_smoke_test_returns_legal_move_latency_and_cleans_up(http_env, fen, uci):
    db_path, call, session_secret = http_env
    _, token = _setup_ready_worker(db_path, now=time.time())
    stop = threading.Event()
    observed_jobs = []

    def fake_worker():
        delivery = WorkerInferenceDelivery(db_path)
        while not stop.is_set():
            polled = delivery.poll_authenticated_assignment(WORKER_ID, machine_token=token)
            if polled['state'] == 'assigned':
                job = polled['job']
                observed_jobs.append(job)
                delivery.submit_authenticated_inference_result(
                    WORKER_ID,
                    {'version': 1, 'job_id': job['job_id'], 'uci': uci},
                    machine_token=token,
                )
                return
            time.sleep(0.02)

    worker_thread = threading.Thread(target=fake_worker, daemon=True)
    worker_thread.start()
    try:
        status, data, raw = call({'worker_id': WORKER_ID, 'fen': fen, 'timeout_s': 3.0})
    finally:
        stop.set()
        worker_thread.join(timeout=2)

    assert status == 200, data
    assert data['ok'] is True
    assert data['worker_id'] == WORKER_ID
    assert data['fen'] == fen
    assert data['uci'] == uci
    assert data['legal'] is True
    assert isinstance(data['latency_ms'], int) and data['latency_ms'] >= 0
    assert data['model_sha256'] == MODEL_SHA
    assert data['status'] == 'ok'
    assert data['error'] is None
    assert token not in raw
    assert session_secret not in raw
    assert len(observed_jobs) == 1
    assert observed_jobs[0]['job_id'].startswith('smoke_')

    # Assignment & result rows must be cleaned up and worker returned to idle_confirmed
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute('SELECT count(*) FROM worker_inference_assignments').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM worker_inference_results').fetchone()[0] == 0
        assert db.execute(
            'SELECT state, job_id, deadline FROM worker_job_safety WHERE worker_id=?',
            (WORKER_ID,),
        ).fetchone() == ('idle_confirmed', None, None)


# ---------------------------------------------------------------------------
# 5. Illegal UCI move detection (legal=False) + cleanup
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason="Executable smoke SECURITY HOLD #638; historical scenario retained")
def test_smoke_test_marks_illegal_uci_from_receipt_as_illegal_and_cleans_up(tmp_path):
    db_path = tmp_path / 'arena.sqlite3'
    now = [1000.0]
    delivery, _ = _setup_ready_worker(db_path, now=now[0])
    delivery = WorkerInferenceDelivery(db_path, clock=lambda: now[0])

    inserted = [False]

    def fake_sleep(dt):
        now[0] += dt
        if not inserted[0]:
            inserted[0] = True
            with closing(sqlite3.connect(db_path)) as db, db:
                row = db.execute(
                    'SELECT job_id FROM worker_inference_assignments WHERE worker_id=?',
                    (WORKER_ID,),
                ).fetchone()
                assert row is not None
                bad_receipt = json.dumps({'version': 1, 'job_id': row[0], 'uci': 'e2e5'})
                db.execute(
                    'INSERT INTO worker_inference_results VALUES (?,?,?,?)',
                    (WORKER_ID, row[0], bad_receipt, now[0]),
                )

    result = smoke.run_fen_smoke_test(
        db_path,
        worker_id=WORKER_ID,
        fen=chess.STARTING_FEN,
        timeout_s=2.0,
        clock=lambda: now[0],
        sleep=fake_sleep,
        poll_interval_s=0.1,
        delivery=delivery,
    )
    assert result['ok'] is False
    assert result['legal'] is False
    assert result['uci'] == 'e2e5'
    assert result['status'] == 'illegal_move'
    assert result['latency_ms'] == 100
    assert result['model_sha256'] == MODEL_SHA
    assert result['error']

    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute('SELECT count(*) FROM worker_inference_assignments').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM worker_inference_results').fetchone()[0] == 0
        assert db.execute(
            'SELECT state, job_id, deadline FROM worker_job_safety WHERE worker_id=?',
            (WORKER_ID,),
        ).fetchone() == ('idle_confirmed', None, None)


@pytest.mark.skip(reason="Executable smoke SECURITY HOLD #638; historical scenario retained")
def test_smoke_test_rejects_illegal_uci_even_if_read_arena_result_returns_it(tmp_path, monkeypatch):
    db_path = tmp_path / 'arena.sqlite3'
    now = [1000.0]
    _setup_ready_worker(db_path, now=now[0])
    delivery = WorkerInferenceDelivery(db_path, clock=lambda: now[0])
    monkeypatch.setattr(delivery, 'read_arena_result', lambda w, j: 'e2e5')

    result = smoke.run_fen_smoke_test(
        db_path,
        worker_id=WORKER_ID,
        fen=chess.STARTING_FEN,
        timeout_s=1.0,
        clock=lambda: now[0],
        sleep=lambda dt: None,
        delivery=delivery,
    )
    assert result['ok'] is False
    assert result['legal'] is False
    assert result['uci'] == 'e2e5'
    assert result['status'] == 'illegal_move'


# ---------------------------------------------------------------------------
# 6. Timeout + assignment cleanup & concurrent barrier preservation
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason="Executable smoke SECURITY HOLD #638; historical scenario retained")
def test_smoke_test_timeout_cleans_up_assignment_and_allows_retry(tmp_path):
    db_path = tmp_path / 'arena.sqlite3'
    now = [1000.0]
    _setup_ready_worker(db_path, now=now[0])
    delivery = WorkerInferenceDelivery(db_path, clock=lambda: now[0])

    def advance(dt):
        now[0] += dt

    result = smoke.run_fen_smoke_test(
        db_path,
        worker_id=WORKER_ID,
        fen=chess.STARTING_FEN,
        timeout_s=0.5,
        clock=lambda: now[0],
        sleep=advance,
        poll_interval_s=0.1,
        delivery=delivery,
    )
    assert result['ok'] is False
    assert result['legal'] is False
    assert result['uci'] is None
    assert result['status'] == 'timeout'
    assert result['latency_ms'] == 500
    assert result['model_sha256'] == MODEL_SHA
    assert 'limit czasu' in result['error'].lower()

    # No dangling assignment and worker is cleanly idle_confirmed again
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute('SELECT count(*) FROM worker_inference_assignments').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM worker_inference_results').fetchone()[0] == 0
        assert db.execute(
            'SELECT state, job_id, deadline FROM worker_job_safety WHERE worker_id=?',
            (WORKER_ID,),
        ).fetchone() == ('idle_confirmed', None, None)


@pytest.mark.skip(reason="Executable smoke SECURITY HOLD #638; historical scenario retained")
def test_smoke_test_concurrent_update_hold_fences_and_never_restores_idle(tmp_path):
    db_path = tmp_path / 'arena.sqlite3'
    now = [1000.0]
    _setup_ready_worker(db_path, now=now[0])
    delivery = WorkerInferenceDelivery(db_path, clock=lambda: now[0])
    hold_token = 'h' * 64
    held = [False]

    def insert_hold_on_sleep(dt):
        now[0] += dt
        if not held[0]:
            held[0] = True
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute(
                    'INSERT INTO worker_update_holds VALUES (?,?,?,?)',
                    (WORKER_ID, hold_token, now[0], now[0] + 300),
                )

    result = smoke.run_fen_smoke_test(
        db_path,
        worker_id=WORKER_ID,
        fen=chess.STARTING_FEN,
        timeout_s=1.0,
        clock=lambda: now[0],
        sleep=insert_hold_on_sleep,
        poll_interval_s=0.1,
        delivery=delivery,
    )
    assert result['ok'] is False
    assert result['status'] == 'fenced'
    assert hold_token not in json.dumps(result)
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute('SELECT count(*) FROM worker_inference_assignments').fetchone()[0] == 0
        # Must NOT bypass update hold by setting idle_confirmed!
        assert db.execute(
            'SELECT state, job_id, deadline FROM worker_job_safety WHERE worker_id=?',
            (WORKER_ID,),
        ).fetchone() == ('unknown', None, None)


# ---------------------------------------------------------------------------
# 7. Frontend JS/CSS contract & Node.js unit tests (XSS-safe, >=44px targets)
# ---------------------------------------------------------------------------

def test_remote_workers_smoke_test_js_and_css_contracts():
    js = (ROOT / 'web/js/remote-workers.js').read_text(encoding='utf-8')
    css = (ROOT / 'web/css/remote-workers.css').read_text(encoding='utf-8')

    # Never use innerHTML; preserve single <li> per worker card
    assert 'innerHTML' not in js
    assert js.count("document.createElement('li')") == 1
    assert '/api/remote-workers/smoke-test' in js
    assert 'Smoke test FEN' in js

    for selector in (
        '.worker-smoke-test',
        '.worker-smoke-controls',
        '.worker-smoke-preset',
        '.worker-smoke-btn',
        '.worker-smoke-fen',
        '.worker-smoke-result',
        '.worker-smoke-badge--legal',
        '.worker-smoke-badge--illegal',
        '.worker-smoke-badge--error',
    ):
        assert selector in css
    assert css.count('min-height: 44px;') >= 3


def test_remote_workers_smoke_test_js_logic_in_node():
    script = r"""
const assert = require('node:assert/strict');
const api = require('./web/js/remote-workers.js');

// Presets & FEN resolution
assert.ok(Array.isArray(api.SMOKE_TEST_PRESETS) && api.SMOKE_TEST_PRESETS.length >= 3);
assert.equal(
  api.resolveSmokeTestFen('start'),
  'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'
);
assert.equal(
  api.resolveSmokeTestFen('mate_in_1'),
  '6k1/5ppp/8/8/8/8/5PPP/4R1K1 w - - 0 1'
);
assert.equal(api.resolveSmokeTestFen('custom', '  8/8/8/8/8/8/8/8 w - - 0 1  '), '8/8/8/8/8/8/8/8 w - - 0 1');
assert.equal(api.resolveSmokeTestFen('custom', '   '), '');

// Normalization across HTTP statuses
const legalRes = api.normalizeSmokeTestResult({
  ok: true, legal: true, uci: 'e2e4', latency_ms: 142.4, status: 'ok', error: null,
}, 200);
assert.equal(legalRes.ok, true);
assert.equal(legalRes.badgeKind, 'legal');
assert.equal(legalRes.badgeLabel, 'Legalny');
assert.equal(legalRes.latencyMs, 142);

const illegalRes = api.normalizeSmokeTestResult({
  ok: false, legal: false, uci: 'e2e5', latency_ms: 88, status: 'illegal_move',
  error: 'Nielegalny ruch',
}, 200);
assert.equal(illegalRes.ok, false);
assert.equal(illegalRes.badgeKind, 'illegal');
assert.equal(illegalRes.badgeLabel, 'Nielegalny');
assert.equal(illegalRes.uci, 'e2e5');

const conflictRes = api.normalizeSmokeTestResult({
  ok: false, legal: false, uci: null, latency_ms: 0, status: 'unavailable',
  error: 'Worker jest obecnie zajęty.',
}, 409);
assert.equal(conflictRes.badgeKind, 'error');
assert.equal(conflictRes.badgeLabel, 'Błąd');
assert.equal(conflictRes.error, 'Worker jest obecnie zajęty.');

const unauthRes = api.normalizeSmokeTestResult({}, 401);
assert.equal(unauthRes.status, 'unauthorized');
assert.match(unauthRes.error, /Sesja wygasła/);

const csrfRes = api.normalizeSmokeTestResult({}, 403);
assert.equal(csrfRes.status, 'forbidden');

// Minimal fake DOM to test XSS-safe rendering and click handler
function makeEl(tag) {
  const listeners = new Map();
  const el = {
    tagName: tag.toUpperCase(),
    className: '',
    dataset: {},
    attributes: {},
    children: [],
    textContent: '',
    value: '',
    hidden: false,
    disabled: false,
    setAttribute(k, v) { this.attributes[k] = String(v); },
    removeAttribute(k) { delete this.attributes[k]; },
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = [...nodes]; },
    addEventListener(type, fn) { listeners.set(type, fn); },
    dispatch(type) { const fn = listeners.get(type); return fn ? fn() : undefined; },
  };
  return el;
}
const fakeDoc = { createElement: makeEl };

(async () => {
  api.resetSmokeState();
  const requests = [];
  const xssError = '<img src=x onerror=alert(1)>';
  const fakeFetch = async (url, opts) => {
    requests.push({ url, opts });
    return {
      status: 200,
      json: async () => ({
        ok: false, legal: false, uci: '<b>e2e5</b>', latency_ms: 95,
        status: 'illegal_move', error: xssError,
      }),
    };
  };

  const section = api.buildSmokeTest({ worker_id: 'android_node_01' }, { fetchImpl: fakeFetch, doc: fakeDoc });
  const controls = section.children[1];
  const presetSelect = controls.children[0];
  presetSelect.value = 'mate_in_1';
  const runBtn = controls.children[1];
  const resultBox = section.children[3];

  await runBtn.dispatch('click');
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/remote-workers/smoke-test');
  assert.equal(requests[0].opts.method, 'POST');
  assert.equal(requests[0].opts.credentials, 'same-origin');
  const sent = JSON.parse(requests[0].opts.body);
  assert.equal(sent.worker_id, 'android_node_01');
  assert.equal(sent.fen, '6k1/5ppp/8/8/8/8/5PPP/4R1K1 w - - 0 1');

  assert.equal(runBtn.disabled, false);
  assert.equal(resultBox.hidden, false);
  const row = resultBox.children[0];
  const errP = resultBox.children[1];
  assert.equal(row.children[0].textContent, 'Nielegalny');
  assert.equal(row.children[1].textContent, 'Ruch: <b>e2e5</b>');
  assert.equal(row.children[2].textContent, 'Opóźnienie: 95 ms');
  // XSS payload stayed pure textContent
  assert.equal(errP.textContent, xssError);

  // Network error fallback
  const netErr = await api.runSmokeTestRequest('android_node_01', 'fen', async () => { throw new Error('boom'); });
  assert.equal(netErr.status, 'network_error');
  assert.equal(netErr.badgeKind, 'error');
  console.log('NODE_SMOKE_OK');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ['node', '-e', script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert 'NODE_SMOKE_OK' in proc.stdout


def test_security_hold_before_delivery_or_database_creation(tmp_path, monkeypatch):
    path = tmp_path / 'absent.sqlite'
    def forbidden(*args, **kwargs):
        pytest.fail('Execution boundary reached')
    monkeypatch.setattr(smoke, 'WorkerInferenceDelivery', forbidden)
    with pytest.raises(smoke.SmokeTestConflictError, match='SECURITY HOLD'):
        smoke.run_fen_smoke_test(path, worker_id=WORKER_ID)
    assert not path.exists()

def test_security_hold_preserves_ready_database(http_env):
    path, call, _ = http_env
    _setup_ready_worker(path, now=time.time())
    with closing(sqlite3.connect(path)) as db:
        before = list(db.iterdump())
    status, data, _ = call({'worker_id': WORKER_ID})
    assert status == 409 and data['status'] == 'unavailable'
    assert 'SECURITY HOLD' in data['error']
    with closing(sqlite3.connect(path)) as db:
        assert list(db.iterdump()) == before
