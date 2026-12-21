from contextlib import closing
from pathlib import Path
import sqlite3

from remote_worker_heartbeat import WorkerHeartbeatStore
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_metrics import WorkerMetrics
from remote_worker_registry import RECENT_JOBS_LIMIT, registry_snapshot
from remote_worker_tokens import WorkerTokenStore
from worker_telemetry import TelemetryReport, WorkerTelemetryStore


ROOT = Path(__file__).resolve().parents[1]


def test_registry_snapshot_details_exposes_model_readiness_and_recent_jobs(tmp_path):
    path = tmp_path / 'arena.sqlite3'
    now = 2000
    tokens = WorkerTokenStore(path, clock=lambda: now - 100)
    ready_tok = tokens.issue('worker_ready_01')
    busy_tok = tokens.issue('worker_busy_01')
    blocked_tok = tokens.issue('worker_blocked_01')

    WorkerHeartbeatStore(path, clock=lambda: now - 5).record('worker_ready_01', ready_tok)
    WorkerHeartbeatStore(path, clock=lambda: now - 10).record('worker_busy_01', busy_tok)
    WorkerHeartbeatStore(path, clock=lambda: now - 5).record('worker_blocked_01', blocked_tok)

    WorkerInferenceDelivery(path)
    metrics = WorkerMetrics(path, clock=lambda: now)
    for idx in range(RECENT_JOBS_LIMIT + 2):
        metrics.record(
            job_id=f'job_hist_{idx:04d}',
            worker_id='worker_ready_01',
            status='success' if idx % 2 == 0 else 'error',
            duration_ms=1000 + idx * 100,
            moves=idx + 1,
            cpu_ms=500,
            gpu_ms=0,
            finished_at=now - 100 + idx,
        )

    sha_known = 'b' * 64
    sha_unknown = 'c' * 64
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE league_models (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE)"
        )
        db.execute(
            "CREATE TABLE model_versions (id INTEGER PRIMARY KEY, model_id INTEGER NOT NULL, sha256 TEXT, filename TEXT)"
        )
        db.execute("INSERT INTO league_models VALUES (1, 'Qwen3-1.7B-Chess')")
        db.execute(
            "INSERT INTO model_versions VALUES (10, 1, ?, 'qwen3-1.7b-chess-q4_k_m.gguf')",
            (sha_known,),
        )
        db.executemany(
            'INSERT INTO worker_job_safety VALUES (?, ?, ?, ?, ?)',
            [
                ('worker_ready_01', None, 'idle_confirmed', None, now - 5),
                ('worker_busy_01', 'job_live_0001', 'running', now + 60, now - 2),
                ('worker_blocked_01', None, 'idle_confirmed', None, now - 5),
            ],
        )
        db.executemany(
            'INSERT INTO worker_inference_capabilities (worker_id,model_sha256,checked_at,protocol_version) VALUES (?, ?, ?, ?)',
            [
                ('worker_ready_01', sha_known, now - 4, 4),
                ('worker_busy_01', sha_unknown, now - 45, 4),
            ],
        )
        db.execute(
            "INSERT INTO worker_update_holds VALUES (?, ?, ?, ?)",
            ('worker_blocked_01', 'secret_hold_token_123', now - 10, now + 300),
        )
        db.execute(
            "INSERT INTO worker_model_maintenance_holds VALUES (?, ?, ?, ?)",
            ('worker_ready_01', 'expired_hold_token_456', now - 50, now - 1),
        )
        db.execute(
            "INSERT INTO worker_journal_init_fences VALUES (?, ?, ?, ?)",
            ('worker_blocked_01', 'secret_nonce_789', b'secret_digest', now - 10),
        )
        # WorkerInferenceDelivery already initializes the real J2 journal schema.
        db.execute(
            "INSERT INTO worker_result_journal (job_id, worker_id, result_json, state, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ('job_pending_1', 'worker_blocked_01', '{"job_id":"job_pending_1","uci":"e2e4","version":1}',
             'pending_application', now - 5),
        )

    telemetry = WorkerTelemetryStore(path, clock=lambda: now)
    telemetry.ensure_schema()
    epoch = telemetry.set_consent('worker_ready_01', ready_tok, enabled=True)['consent_epoch']
    telemetry.record(
        TelemetryReport(
            1, 'worker_ready_01', epoch, 'resources', 1, 'd' * 32, now * 1000,
            {
                'battery_percent': 82,
                'charging': True,
                'thermal_status': 2,
                'system_cpu_busy_percent': 34,
                'system_ram_available_bytes': 2 * 1024**3,
                'active': True,
            },
        ),
        ready_tok,
    )

    # Default call stays strictly backward-compatible (no extra detail keys).
    legacy = registry_snapshot(path, clock=lambda: now)
    assert 'readiness' not in legacy['workers'][0]
    assert 'recent_jobs' not in legacy['workers'][0]

    detailed = registry_snapshot(path, clock=lambda: now, include_details=True)
    workers = {w['worker_id']: w for w in detailed['workers']}

    ready = workers['worker_ready_01']
    assert ready['readiness'] == {'eligible': True, 'status': 'ready', 'reasons': []}
    assert ready['loaded_model'] == {
        'name': 'Qwen3-1.7B-Chess',
        'filename': 'qwen3-1.7b-chess-q4_k_m.gguf',
        'sha256': sha_known,
        'fresh': True,
        'observed_at': now - 4,
    }
    assert ready['active_job'] is None
    assert ready['tokens_per_second'] is None
    assert len(ready['recent_jobs']) == RECENT_JOBS_LIMIT
    assert ready['recent_jobs'][0]['job_id'] == f'job_hist_{RECENT_JOBS_LIMIT + 1:04d}'
    assert ready['telemetry_ref']['resources']['payload']['thermal_status'] == 2

    busy = workers['worker_busy_01']
    assert busy['readiness'] == {'eligible': False, 'status': 'busy', 'reasons': ['active_job']}
    assert busy['active_job'] == {'job_id': 'job_live_0001', 'deadline': now + 60}
    assert busy['assignment'] == {'job_id': 'job_live_0001'}
    assert busy['loaded_model'] == {
        'name': None,
        'filename': None,
        'sha256': sha_unknown,
        'fresh': False,
        'observed_at': now - 45,
    }
    assert busy['recent_jobs'] == []

    blocked = workers['worker_blocked_01']
    assert blocked['readiness']['eligible'] is False
    assert blocked['readiness']['status'] == 'not_ready'
    assert set(blocked['readiness']['reasons']) == {
        'journal_init_fenced', 'unapplied_result', 'update_hold',
    }

    serialized = str(detailed)
    for secret in (ready_tok, busy_tok, blocked_tok, 'secret_hold_token_123', 'secret_nonce_789', epoch):
        assert secret not in serialized


def test_remote_workers_panel_contract_and_rendering_hooks():
    html = (ROOT / 'remote_workers.html').read_text(encoding='utf-8')
    js = (ROOT / 'web/js/remote-workers.js').read_text(encoding='utf-8')
    css = (ROOT / 'web/css/remote-workers.css').read_text(encoding='utf-8')
    read_api = (ROOT / 'web_panel_read_api.py').read_text(encoding='utf-8')

    assert 'registry_snapshot(DB, include_details=True)' in read_api

    for dom_id in ('worker-registry', 'registry-state', 'refresh-workers', 'worker-summary', 'state', 'rows'):
        assert f'id="{dom_id}"' in html

    # Preserve E2E tab order: worker-back then refresh-workers with no focusable control between them.
    back_idx = html.index('class="worker-back"')
    refresh_idx = html.index('<button id="refresh-workers"')
    between = html[back_idx:refresh_idx]
    assert '<button' not in between
    assert '<input' not in between
    assert '<select' not in between

    # Verify JS exposes telemetry card KPIs, readiness details, thermal status, and recent job history.
    for marker in (
        'Załadowany model',
        'Prędkość (tok/s)',
        'Bateria',
        'Temperatura / termika',
        'Ostatnie zadania',
        'Gotowość (szczegóły)',
        'thermalLabels',
        'deriveReadiness',
        'buildKpis',
        'buildRecentJobs',
    ):
        assert marker in js

    # Ensure recent job rows do not create nested <li> items that would break E2E listitem count.
    assert "document.createElement('li')" in js
    assert js.count("document.createElement('li')") == 1

    for selector in (
        '.worker-kpis',
        '.worker-badge--ready',
        '.worker-badge--busy',
        '.worker-badge--not-ready',
        '.worker-recent-jobs',
        '.worker-summary',
    ):
        assert selector in css
