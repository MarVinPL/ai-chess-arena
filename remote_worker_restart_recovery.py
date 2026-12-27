"""Free a phone whose move was cut off (#1020) or never came back in time (#1040).

At boot every Worker becomes ``unknown``. For the ones that were computing a
move, or were idle when the server crashed, this module remembers until when
the phone could still be working. The phone is freed in two steps, never by
time alone:

1. After that moment the phone itself polls for work with its own token. The
   old assignment is deleted, so a late answer has nothing to attach to.
2. The one-time ticket from #899 is written. The phone's next ``ready``, which
   the app sends only when it computes nothing, turns it into ``idle_confirmed``.

A move that simply ran out of time while the server kept running (#1040) is freed
in the same two steps, because its lease already refuses every answer.

Any update hold, pause, resume, maintenance, reservation or STOP handoff keeps
the phone blocked. Checkpoints and moves are never touched here.
"""
from remote_worker_assignment import table_exists

# The longest lease a phone move can have (ArenaPhoneMoveProvider).
MAX_MOVE_SECONDS = 600
_TABLE = 'worker_restart_recovery'


def ensure_schema(db):
    db.execute(f'''CREATE TABLE IF NOT EXISTS {_TABLE} (
        worker_id TEXT PRIMARY KEY, job_id TEXT, free_after REAL NOT NULL,
        boot_at REAL NOT NULL)''')


def clear(db, worker_id):
    if table_exists(db, _TABLE):
        db.execute(f'DELETE FROM {_TABLE} WHERE worker_id=?', (worker_id,))


def remember_interrupted(db, now):
    """Call at boot, in the transaction that is about to set every Worker ``unknown``.

    Workers already ``unknown`` keep what an earlier restart remembered, unless
    something else has written their state since: ``boot_at`` is the ``updated_at``
    that the boot leaves behind, and any other value makes the note worthless.
    """
    db.execute(f'''DELETE FROM {_TABLE} WHERE NOT EXISTS (SELECT 1 FROM worker_job_safety s
        WHERE s.worker_id={_TABLE}.worker_id AND s.state='unknown' AND s.updated_at={_TABLE}.boot_at)''')
    if table_exists(db, 'worker_inference_assignments'):
        db.execute(f'''INSERT OR REPLACE INTO {_TABLE}
            SELECT s.worker_id,s.job_id,s.deadline,? FROM worker_job_safety s
            JOIN worker_inference_assignments a ON a.worker_id=s.worker_id AND a.job_id=s.job_id
            WHERE s.state='running' AND s.deadline IS NOT NULL''', (now,))
    # Idle without a clean-shutdown ticket: the server crashed.
    db.execute(f'''INSERT OR REPLACE INTO {_TABLE}
        SELECT worker_id,NULL,?,? FROM worker_job_safety
        WHERE state='idle_confirmed' AND job_id IS NULL AND deadline IS NULL
        AND worker_id NOT IN (SELECT worker_id FROM worker_clean_restart_recovery)''',
               (now + MAX_MOVE_SECONDS, now))
    db.execute(f'UPDATE {_TABLE} SET boot_at=?', (now,))


def _expired_job(db, worker_id, now):
    """The job whose lease ran out while the server kept running (#1040), else None."""
    row = db.execute(
        '''SELECT s.job_id FROM worker_job_safety s JOIN worker_inference_assignments a
        ON a.worker_id=s.worker_id AND a.job_id=s.job_id
        WHERE s.worker_id=? AND s.state='running' AND s.deadline<=?''', (worker_id, now),
    ).fetchone()
    return row[0] if row else None


def is_due(db, worker_id, now):
    return _expired_job(db, worker_id, now) is not None or table_exists(db, _TABLE) and db.execute(
        f'''SELECT 1 FROM {_TABLE} r JOIN worker_job_safety s ON s.worker_id=r.worker_id
        AND s.state='unknown' AND s.updated_at=r.boot_at WHERE r.worker_id=? AND r.free_after<=?''',
        (worker_id, now),
    ).fetchone() is not None


def void_interrupted_move(db, worker_id, now):
    """Step 1, inside the caller's BEGIN IMMEDIATE after authenticating the poll."""
    from remote_worker_jobs import reconciliation_conflict
    if not db.in_transaction:
        raise ValueError('Restart recovery requires an active transaction')
    if not is_due(db, worker_id, now):
        return False
    expired = _expired_job(db, worker_id, now)
    if expired is None:
        job_id = db.execute(f'SELECT job_id FROM {_TABLE} WHERE worker_id=?', (worker_id,)).fetchone()[0]
    else:
        job_id = expired
    state = db.execute('SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?',
                       (worker_id,)).fetchone()
    assigned = db.execute('SELECT job_id FROM worker_inference_assignments WHERE worker_id=?',
                          (worker_id,)).fetchone()
    if (expired is None and state != ('unknown', None, None) or assigned != (None if job_id is None else (job_id,))
            or reconciliation_conflict(db, worker_id, own='worker_inference_assignments')
            or table_exists(db, 'worker_native_stop_handoffs') and db.execute(
                'SELECT 1 FROM worker_native_stop_handoffs WHERE worker_id=?', (worker_id,)).fetchone()):
        return False
    if job_id is not None:
        db.execute('DELETE FROM worker_inference_results WHERE worker_id=? AND job_id=?', (worker_id, job_id))
        db.execute('DELETE FROM worker_inference_assignments WHERE worker_id=? AND job_id=?', (worker_id, job_id))
    if expired is not None:
        db.execute("UPDATE worker_job_safety SET state='unknown',job_id=NULL,deadline=NULL,updated_at=? "
                   'WHERE worker_id=?', (now, worker_id))
    clear(db, worker_id)
    db.execute('INSERT OR REPLACE INTO worker_clean_restart_recovery (worker_id,marked_at) VALUES (?,?)',
               (worker_id, now))
    return True
