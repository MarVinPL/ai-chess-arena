"""Shared, transaction-local admission checks for worker reservations."""
from remote_worker_tokens import WorkerTokenStore


def table_exists(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,),
    ).fetchone() is not None


def resource_reserved(db, worker_id):
    return table_exists(db, 'worker_resource_reservations') and db.execute(
        'SELECT 1 FROM worker_resource_reservations WHERE worker_id=?',
        (worker_id,),
    ).fetchone() is not None


def reject_resource_reservation(db, worker_id):
    # Expiry never proves cleanup. The same row excludes both purposes.
    if resource_reserved(db, worker_id):
        raise ValueError('Worker resource reservation requires reconciliation')


def credential_for_worker(db, worker_id):
    if table_exists(db, 'worker_tokens'):
        return db.execute(
            'SELECT token_digest,expires_at,revoked_at FROM worker_tokens WHERE worker_id=?',
            (worker_id,),
        ).fetchone()
    return None


def check_assignment_blockers(db, worker_id, *, for_readiness=False, resource_owner=False):
    from remote_worker_jobs import DurableWorkerJobs

    DurableWorkerJobs._reject_update_hold(db, worker_id, resource_owner=resource_owner)
    DurableWorkerJobs._reject_pending_pause(db, worker_id)
    DurableWorkerJobs._reject_pending_resume(db, worker_id)
    assignment_blocks = (
        ('worker_idle_update_recovery', 'Worker not confirmed idle: update recovery pending'),
        ('worker_inference_assignments', 'Worker not confirmed idle: inference assignment remains unresolved'),
    )
    for table, message in (() if for_readiness else assignment_blocks):
        if table_exists(db, table) and db.execute(
            f'SELECT 1 FROM {table} WHERE worker_id=?', (worker_id,),
        ).fetchone():
            raise ValueError(message)
    if table_exists(db, 'worker_result_journal') and db.execute(
        "SELECT 1 FROM worker_result_journal WHERE worker_id=? AND state='pending_application'",
        (worker_id,),
    ).fetchone():
        raise ValueError('Worker has unapplied result')


def proven_preparation(db, worker_id):
    """#853: this Worker's current hold came from a consumed one-time challenge."""
    return table_exists(db, 'worker_preparation_challenges') and db.execute(
        """SELECT 1 FROM worker_resource_reservations r JOIN worker_preparation_challenges c
        ON c.reservation_id=r.reservation_id AND c.worker_id=r.worker_id
        WHERE r.worker_id=? AND r.purpose='prepare_gguf'""", (worker_id,),
    ).fetchone() is not None


def check_assignment(db, worker_id, now, *, phone_job=None, offline=False, heartbeat_max_age=30, resource_owner=False):
    """Check the exact SQLite snapshot the caller will write under BEGIN IMMEDIATE."""
    check_assignment_blockers(db, worker_id, resource_owner=resource_owner)
    idle = db.execute(
        'SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?', (worker_id,),
    ).fetchone()
    credential = credential_for_worker(db, worker_id)
    if offline and credential is None:
        if idle is not None and idle != ('idle_confirmed', None, None):
            raise ValueError('Worker not confirmed idle: unresolved job state')
        return False
    # Such a hold passes only its own checks; the Worker itself stays UNKNOWN.
    proven = resource_owner and idle == ('unknown', None, None) and proven_preparation(db, worker_id)
    if idle != ('idle_confirmed', None, None) and not proven:
        raise ValueError('Worker must first be confirmed idle: unresolved job state')
    if not credential or credential[2] is not None or not credential[1] > now:
        raise ValueError('Worker credential not current')
    channel = 'ready' if phone_job is not None else 'heartbeat'
    if not table_exists(db, 'worker_assignment_liveness') or not db.execute(
        'SELECT 1 FROM worker_assignment_liveness WHERE worker_id=? AND channel=? AND token_digest=?',
        (worker_id, channel, credential[0]),
    ).fetchone():
        raise ValueError('Worker heartbeat or readiness is not from the current credential')
    if phone_job is None:
        presence = db.execute(
            'SELECT observed_at FROM worker_heartbeats WHERE worker_id=?', (worker_id,),
        ).fetchone() if table_exists(db, 'worker_heartbeats') else None
        if not presence or not 0 <= now - presence[0] <= heartbeat_max_age:
            raise ValueError('Worker heartbeat is not current')
        return True
    capability = db.execute(
        'SELECT model_sha256,checked_at,protocol_version,'
        + ('engine_id' if 'engine_id' in {r[1] for r in db.execute('PRAGMA table_info(worker_inference_capabilities)')} else 'NULL')
        + ' FROM worker_inference_capabilities WHERE worker_id=?',
        (worker_id,),
    ).fetchone()
    if not capability or capability[0] != phone_job['model_sha256'] or not 0 <= now - capability[1] <= 30:
        raise ValueError('Worker did not recently confirm the requested local model')
    if capability[2] < phone_job['version']:
        raise ValueError('Worker protocol is incompatible with job')
    # #869: the engine must match exactly; no silent fallback to another one.
    from remote_worker_protocol import DEFAULT_ENGINE
    wanted = phone_job.get('engine_id', DEFAULT_ENGINE) if phone_job['version'] == 5 else DEFAULT_ENGINE
    if (capability[3] or DEFAULT_ENGINE) != wanted:
        raise ValueError('Worker engine is incompatible with job')
    return True


def record_liveness(db, worker_id, token, channel):
    db.execute(
        """INSERT INTO worker_assignment_liveness VALUES (?,?,?)
        ON CONFLICT(worker_id,channel) DO UPDATE SET token_digest=excluded.token_digest""",
        (worker_id, channel, WorkerTokenStore._digest(token)),
    )
