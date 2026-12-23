"""Read-only projection of the registered Workers for the web panel."""
from contextlib import closing
from pathlib import Path
import math
import sqlite3
import time

from remote_worker_heartbeat import HEARTBEAT_MAX_AGE_SECONDS
from worker_telemetry import WorkerTelemetryStore

# This display threshold does not participate in scheduling or authorization.
OFFLINE_AFTER_SECONDS = 300
RECENT_JOBS_LIMIT = 5


def _presence(observed_at, now):
    if observed_at is None or not math.isfinite(observed_at) or observed_at > now:
        return 'unknown'
    age = now - observed_at
    if age <= HEARTBEAT_MAX_AGE_SECONDS:
        return 'online'
    if age <= OFFLINE_AFTER_SECONDS:
        return 'stale'
    return 'offline'


def _last_signal(now, *observations):
    """Newest authenticated phone contact; unusable or future times are ignored.

    Phones that play report through ready and command-poll, not the heartbeat.
    """
    return max((at for at in observations
                if at is not None and math.isfinite(at) and at <= now), default=None)


def _readiness(
    *,
    credential_status,
    presence,
    durable_state,
    active_job,
    fenced,
    unapplied_result,
    update_hold,
    maintenance_hold,
    resource_reserved,
):
    """Observational readiness projection for the web panel (not scheduling auth)."""
    reasons = []
    if credential_status == 'revoked':
        reasons.append('credential_revoked')
    elif credential_status == 'expired':
        reasons.append('credential_expired')
    if presence == 'stale':
        reasons.append('heartbeat_stale')
    elif presence == 'offline':
        reasons.append('heartbeat_offline')
    elif presence != 'online':
        reasons.append('heartbeat_missing')
    if active_job:
        reasons.append('active_job')
    elif durable_state != 'idle_confirmed':
        reasons.append('not_idle')
    if fenced:
        reasons.append('journal_init_fenced')
    if unapplied_result:
        reasons.append('unapplied_result')
    if update_hold:
        reasons.append('update_hold')
    if maintenance_hold:
        reasons.append('model_maintenance_hold')
    if resource_reserved:
        reasons.append('resource_reserved')
    eligible = not reasons
    if eligible:
        status = 'ready'
    elif active_job:
        status = 'busy'
    else:
        status = 'not_ready'
    return {
        'eligible': eligible,
        'status': status,
        'reasons': reasons,
    }


def _load_model_catalog(db, tables):
    if not {'model_versions', 'league_models'} <= tables:
        return {}
    version_cols = {row[1] for row in db.execute('PRAGMA table_info(model_versions)')}
    model_cols = {row[1] for row in db.execute('PRAGMA table_info(league_models)')}
    if not {'sha256', 'model_id'} <= version_cols or not {'id', 'name'} <= model_cols:
        return {}
    filename_expr = 'v.filename' if 'filename' in version_cols else 'NULL'
    catalog = {}
    for sha256, name, filename in db.execute(
        f'''SELECT v.sha256, m.name, {filename_expr}
            FROM model_versions v
            JOIN league_models m ON m.id = v.model_id
            WHERE v.sha256 IS NOT NULL'''
    ):
        if sha256 and sha256 not in catalog:
            catalog[sha256] = {'name': name, 'filename': filename}
    return catalog


def _load_recent_jobs(db, tables, limit=RECENT_JOBS_LIMIT):
    if 'worker_task_metrics' not in tables:
        return {}
    recent = {}
    for row in db.execute(
        '''SELECT worker_id, job_id, status, duration_ms, moves, cpu_ms, gpu_ms, finished_at
           FROM worker_task_metrics
           ORDER BY finished_at DESC, rowid DESC'''
    ):
        worker_id = row['worker_id']
        jobs = recent.setdefault(worker_id, [])
        if len(jobs) < limit:
            jobs.append({
                'job_id': row['job_id'],
                'status': row['status'],
                'duration_ms': row['duration_ms'],
                'moves': row['moves'],
                'cpu_ms': row['cpu_ms'],
                'gpu_ms': row['gpu_ms'],
                'finished_at': row['finished_at'],
            })
    return recent


def registry_snapshot(path, *, clock=time.time, include_details=False):
    uri = Path(path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        now = clock()
        workers = []
        telemetry_tables = {'worker_telemetry_preferences', 'worker_telemetry_profiles', 'worker_telemetry_samples'}
        telemetry = WorkerTelemetryStore(path, clock=lambda: now) if telemetry_tables <= tables else None
        if 'worker_tokens' not in tables:
            return {'observed_at': now, 'workers': workers}

        credentials = db.execute('SELECT worker_id, expires_at, revoked_at FROM worker_tokens ORDER BY worker_id')
        heartbeats = {}
        if 'worker_heartbeats' in tables:
            heartbeats = dict(db.execute('SELECT worker_id, observed_at FROM worker_heartbeats'))
        safety = {}
        if 'worker_job_safety' in tables:
            safety = {worker: (state, job, deadline) for worker, state, job, deadline in db.execute(
                'SELECT worker_id, state, job_id, deadline FROM worker_job_safety'
            )}
        capabilities = {}
        if 'worker_inference_capabilities' in tables:
            capabilities = {worker: (model, checked_at) for worker, model, checked_at in db.execute(
                'SELECT worker_id, model_sha256, checked_at FROM worker_inference_capabilities'
            )}

        command_polls = {}
        if 'worker_remote_control' in tables:
            command_polls = dict(db.execute('SELECT worker_id, seen_at FROM worker_remote_control'))

        fenced_workers = set()
        unapplied_workers = set()
        update_hold_workers = set()
        maintenance_hold_workers = set()
        reserved_workers = set()
        model_catalog = {}
        recent_jobs_by_worker = {}
        if include_details:
            if 'worker_journal_init_fences' in tables:
                fenced_workers = {
                    row[0] for row in db.execute('SELECT worker_id FROM worker_journal_init_fences')
                }
            if 'worker_result_journal' in tables:
                unapplied_workers = {
                    row[0] for row in db.execute(
                        "SELECT DISTINCT worker_id FROM worker_result_journal WHERE state='pending_application'"
                    )
                }
            if 'worker_update_holds' in tables:
                update_hold_workers = {
                    row[0] for row in db.execute(
                        'SELECT worker_id FROM worker_update_holds WHERE expires_at > ?', (now,)
                    )
                }
            if 'worker_model_maintenance_holds' in tables:
                maintenance_hold_workers = {
                    row[0] for row in db.execute(
                        'SELECT worker_id FROM worker_model_maintenance_holds WHERE expires_at > ?', (now,)
                    )
                }
            if 'worker_resource_reservations' in tables:
                reserved_workers = {
                    row[0] for row in db.execute('SELECT worker_id FROM worker_resource_reservations')
                }
            model_catalog = _load_model_catalog(db, tables)
            recent_jobs_by_worker = _load_recent_jobs(db, tables)

        for worker_id, expires_at, revoked_at in credentials:
            heartbeat = heartbeats.get(worker_id)
            state, job_id, deadline = safety.get(worker_id, ('unknown', None, None))
            active_job = state == 'running' and job_id and deadline is not None and now < deadline
            credential_status = 'revoked' if revoked_at is not None else (
                'active' if expires_at > now else 'expired'
            )
            last_signal = _last_signal(
                now, heartbeat, capabilities.get(worker_id, (None, None))[1], command_polls.get(worker_id),
            )
            presence = _presence(last_signal, now)
            durable_state = 'unknown' if state == 'running' and not active_job else state
            capability = None
            if worker_id in capabilities:
                model, checked_at = capabilities[worker_id]
                if math.isfinite(checked_at):
                    capability = {
                        'reported_model_sha256': model,
                        'observed_at': checked_at,
                        'fresh': 0 <= now - checked_at <= HEARTBEAT_MAX_AGE_SECONDS,
                    }
            telemetry_ref = telemetry.snapshot_in_transaction(db, worker_id) if telemetry else None
            entry = {
                'worker_id': worker_id,
                'credential_status': credential_status,
                'presence': presence,
                'last_signal_at': last_signal,
                'heartbeat_at': heartbeat if heartbeat is not None and math.isfinite(heartbeat) else None,
                'durable_state': durable_state,
                'assignment': {'job_id': job_id} if active_job else None,
                'capability': capability,
                'telemetry_ref': telemetry_ref,
                'version_ref': None,
            }
            if include_details:
                loaded_model = None
                if capability is not None:
                    sha = capability['reported_model_sha256']
                    meta = model_catalog.get(sha, {})
                    loaded_model = {
                        'name': meta.get('name'),
                        'filename': meta.get('filename'),
                        'sha256': sha,
                        'fresh': capability['fresh'],
                        'observed_at': capability['observed_at'],
                    }
                samples = (telemetry_ref or {}).get('resources', {}) or {}
                payload = samples.get('payload') if isinstance(samples, dict) else None
                raw_tps = None
                if isinstance(payload, dict):
                    candidate = payload.get('tokens_per_second', payload.get('tok_per_sec'))
                    if isinstance(candidate, (int, float)) and not isinstance(candidate, bool) and math.isfinite(candidate):
                        raw_tps = float(candidate)
                entry.update({
                    'loaded_model': loaded_model,
                    'readiness': _readiness(
                        credential_status=credential_status,
                        presence=presence,
                        durable_state=durable_state,
                        active_job=bool(active_job),
                        fenced=worker_id in fenced_workers,
                        unapplied_result=worker_id in unapplied_workers,
                        update_hold=worker_id in update_hold_workers,
                        maintenance_hold=worker_id in maintenance_hold_workers,
                        resource_reserved=worker_id in reserved_workers,
                    ),
                    'active_job': {'job_id': job_id, 'deadline': deadline} if active_job else None,
                    'recent_jobs': recent_jobs_by_worker.get(worker_id, []),
                    'tokens_per_second': raw_tps,
                })
            workers.append(entry)
    return {'observed_at': now, 'workers': workers}
