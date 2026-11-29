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


def _presence(observed_at, now):
    if observed_at is None or not math.isfinite(observed_at) or observed_at > now:
        return 'unknown'
    age = now - observed_at
    if age <= HEARTBEAT_MAX_AGE_SECONDS:
        return 'online'
    if age <= OFFLINE_AFTER_SECONDS:
        return 'stale'
    return 'offline'


def registry_snapshot(path, *, clock=time.time):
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

        for worker_id, expires_at, revoked_at in credentials:
            heartbeat = heartbeats.get(worker_id)
            state, job_id, deadline = safety.get(worker_id, ('unknown', None, None))
            active_job = state == 'running' and job_id and deadline is not None and now < deadline
            capability = None
            if worker_id in capabilities:
                model, checked_at = capabilities[worker_id]
                if math.isfinite(checked_at):
                    capability = {
                        'reported_model_sha256': model,
                        'observed_at': checked_at,
                        'fresh': 0 <= now - checked_at <= HEARTBEAT_MAX_AGE_SECONDS,
                    }
            workers.append({
                'worker_id': worker_id,
                'credential_status': 'revoked' if revoked_at is not None else (
                    'active' if expires_at > now else 'expired'
                ),
                'presence': _presence(heartbeat, now),
                'heartbeat_at': heartbeat if heartbeat is not None and math.isfinite(heartbeat) else None,
                'durable_state': 'unknown' if state == 'running' and not active_job else state,
                'assignment': {'job_id': job_id} if active_job else None,
                'capability': capability,
                'telemetry_ref': telemetry.snapshot_in_transaction(db, worker_id) if telemetry else None,
                'version_ref': None,
            })
    return {'observed_at': now, 'workers': workers}
