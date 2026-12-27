"""Durable coordinator-owned update safety state; no worker-side writes.

Only coordinator-validated transitions may modify this registry. Missing rows,
expired leases and interrupted tasks fail closed. This is not a job scheduler.
"""
import hashlib
import hmac
import re
from contextlib import closing
from pathlib import Path
import secrets
import sqlite3
import time

import remote_worker_restart_recovery
from remote_worker_tokens import WorkerTokenStore

_ID = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')


# Outstanding per-worker states that a trusted reconciliation must never erase.
# Each caller skips only the table of the exact hold it is reconciling.
RECONCILIATION_CONFLICT_TABLES = (
    'worker_update_holds', 'worker_update_pause_requests',
    'worker_update_resume', 'worker_idle_update_recovery',
    'worker_inference_assignments', 'worker_journal_init_fences',
    'worker_resource_reservations', 'worker_model_maintenance_holds',
)


CLEAN_RESTART_RECOVERY_TTL_SECONDS = 86400


def _any_outstanding_state(db, worker_id):
    from remote_worker_assignment import table_exists
    for table in RECONCILIATION_CONFLICT_TABLES:
        if table_exists(db, table) and db.execute(
            f'SELECT 1 FROM {table} WHERE worker_id=?', (worker_id,),
        ).fetchone():
            return table
    if table_exists(db, 'worker_result_journal') and db.execute(
        "SELECT 1 FROM worker_result_journal WHERE worker_id=? AND state='pending_application'",
        (worker_id,),
    ).fetchone():
        return 'worker_result_journal'
    return None


def clear_clean_restart_recovery(db, worker_id):
    from remote_worker_assignment import table_exists
    remote_worker_restart_recovery.clear(db, worker_id)
    if table_exists(db, 'worker_clean_restart_recovery'):
        db.execute('DELETE FROM worker_clean_restart_recovery WHERE worker_id=?', (worker_id,))


def consume_clean_restart_recovery(db, worker_id, now):
    """Atomically promote ('unknown', None, None) -> ('idle_confirmed', None, None)
    using a one-time ticket written only during clean coordinator shutdown (#899).

    Must run inside the caller's BEGIN IMMEDIATE transaction after worker authentication.
    """
    from remote_worker_assignment import table_exists
    if not table_exists(db, 'worker_clean_restart_recovery'):
        return False
    ticket = db.execute(
        'SELECT marked_at FROM worker_clean_restart_recovery WHERE worker_id=?',
        (worker_id,),
    ).fetchone()
    if not ticket or not (0 <= now - ticket[0] <= CLEAN_RESTART_RECOVERY_TTL_SECONDS):
        return False
    if _any_outstanding_state(db, worker_id):
        return False
    restored = db.execute(
        """UPDATE worker_job_safety SET state='idle_confirmed',
        updated_at=? WHERE worker_id=? AND state='unknown'
        AND job_id IS NULL AND deadline IS NULL""",
        (now, worker_id),
    )
    if restored.rowcount != 1:
        return False
    db.execute('DELETE FROM worker_clean_restart_recovery WHERE worker_id=?', (worker_id,))
    return True


def consume_idle_update_recovery(db, worker_id, now):
    """Use up the one-time receipt of a finished, idle app update.

    An authenticated readiness and an authenticated model request are the same
    presence signal, so either may restore idle. The phone needs the request
    first when the update lost its local model record. A row that is already
    idle only drops the leftover receipt. Other outstanding state is the
    caller's check. Runs inside the caller's BEGIN IMMEDIATE transaction.
    """
    receipt = db.execute(
        'SELECT released_at FROM worker_idle_update_recovery WHERE worker_id=?', (worker_id,)).fetchone()
    if not receipt:
        return False
    idle = db.execute("SELECT 1 FROM worker_job_safety WHERE worker_id=? AND state='idle_confirmed' "
                      'AND job_id IS NULL AND deadline IS NULL', (worker_id,)).fetchone()
    if not idle and not (0 <= now - receipt[0] <= 86400 and db.execute(
            "UPDATE worker_job_safety SET state='idle_confirmed',updated_at=? WHERE worker_id=? "
            "AND state='unknown' AND job_id IS NULL AND deadline IS NULL", (now, worker_id)).rowcount == 1):
        return False
    db.execute('DELETE FROM worker_idle_update_recovery WHERE worker_id=?', (worker_id,))
    return True


def reconciliation_conflict(db, worker_id, *, own):
    """Return the first conflicting table for worker_id, or None.

    Read inside the caller's BEGIN IMMEDIATE transaction. A pending result
    application is reported as 'worker_result_journal'. Uncertainty is never
    treated as a release: callers must refuse and roll back.
    """
    from remote_worker_assignment import table_exists
    if own not in RECONCILIATION_CONFLICT_TABLES:
        raise ValueError('Unknown reconciliation owner')
    for table in RECONCILIATION_CONFLICT_TABLES:
        if table != own and table_exists(db, table) and db.execute(
            f'SELECT 1 FROM {table} WHERE worker_id=?', (worker_id,),
        ).fetchone():
            return table
    if table_exists(db, 'worker_result_journal') and db.execute(
        "SELECT 1 FROM worker_result_journal WHERE worker_id=? AND state='pending_application'",
        (worker_id,),
    ).fetchone():
        return 'worker_result_journal'
    return None


class DurableWorkerJobs:
    def __init__(self, path, *, clock=time.time):
        self.path = str(path)
        self.clock = clock
        with closing(self._db()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS worker_job_safety (
                worker_id TEXT PRIMARY KEY, job_id TEXT, state TEXT NOT NULL
                CHECK(state IN ('running','idle_confirmed','unknown')),
                deadline REAL, updated_at REAL NOT NULL)''')

            db.execute('''CREATE TABLE IF NOT EXISTS worker_resource_reservations (
                worker_id TEXT PRIMARY KEY, reservation_id TEXT NOT NULL UNIQUE,
                purpose TEXT NOT NULL CHECK(purpose IN ('prepare_gguf','benchmark')),
                token_digest BLOB NOT NULL, admission_json TEXT NOT NULL,
                created_at REAL NOT NULL, expires_at REAL NOT NULL)''')

            db.execute('''CREATE TABLE IF NOT EXISTS worker_resource_cleanup_evidence (
                reservation_id TEXT PRIMARY KEY, worker_id TEXT NOT NULL,
                purpose TEXT NOT NULL, admission_json TEXT NOT NULL, token_digest BLOB NOT NULL,
                created_at REAL NOT NULL, expires_at REAL NOT NULL,
                observation_id TEXT NOT NULL UNIQUE, verified_at REAL NOT NULL,
                consumed_at REAL)''')

            db.execute('''CREATE TABLE IF NOT EXISTS worker_update_holds (
                worker_id TEXT PRIMARY KEY, hold_token TEXT NOT NULL,
                created_at REAL NOT NULL, expires_at REAL NOT NULL)''')

            # Model-cache maintenance reservation: blocks *new* assignments
            # while a trusted coordinator reconciles the local runtime.
            # This reservation is NOT permission to delete a GGUF file.
            db.execute('''CREATE TABLE IF NOT EXISTS worker_model_maintenance_holds (
                worker_id TEXT PRIMARY KEY, hold_token TEXT NOT NULL,
                created_at REAL NOT NULL, expires_at REAL NOT NULL)''')
            db.execute("""CREATE TABLE IF NOT EXISTS worker_update_release_receipts (
                worker_id TEXT NOT NULL, hold_sha256 TEXT NOT NULL,
                released_at_unix_ms INTEGER NOT NULL,
                PRIMARY KEY (worker_id, hold_sha256))""")

            db.execute("""CREATE TABLE IF NOT EXISTS worker_journal_init_fences (
                worker_id TEXT PRIMARY KEY, nonce TEXT NOT NULL,
                token_digest BLOB NOT NULL, created_at REAL NOT NULL)""")

            db.execute("""CREATE TABLE IF NOT EXISTS worker_journal_init_origins (
                worker_id TEXT PRIMARY KEY, nonce TEXT NOT NULL, origin TEXT NOT NULL)""")

            db.execute("""CREATE TABLE IF NOT EXISTS worker_journal_init_completions (
                worker_id TEXT NOT NULL, nonce TEXT NOT NULL, token_digest BLOB NOT NULL,
                pair_marker TEXT NOT NULL, PRIMARY KEY (worker_id, nonce))""")

            db.execute("""CREATE TABLE IF NOT EXISTS worker_journal_baselines (
                worker_id TEXT PRIMARY KEY, token_digest BLOB NOT NULL, origin TEXT NOT NULL,
                version_code INTEGER NOT NULL, nonce TEXT)""")

            # Shared coordinator lock. Requests must block a racing new
            # assignment before a trusted STOP/checkpoint ACK is delivered.
            db.execute('''CREATE TABLE IF NOT EXISTS worker_update_pause_requests (
                worker_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                phase TEXT NOT NULL CHECK(phase IN ('requested','acknowledged')),
                created_at REAL NOT NULL,
                acknowledged_at REAL
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS worker_update_resume (
                worker_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                checkpoint_json TEXT NOT NULL,
                checkpoint_sha256 TEXT NOT NULL,
                created_at REAL NOT NULL
            )''')
            # Only a previously idle, explicitly released update reservation
            # can produce this one-time recovery proof. An UNKNOWN worker
            # without it must never re-enroll as idle after a crash.
            db.execute('''CREATE TABLE IF NOT EXISTS worker_idle_update_recovery (
                worker_id TEXT PRIMARY KEY,
                released_at REAL NOT NULL
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS worker_clean_restart_recovery (
                worker_id TEXT PRIMARY KEY,
                marked_at REAL NOT NULL
            )''')
            remote_worker_restart_recovery.ensure_schema(db)

    @staticmethod
    def _guard_journal_init_writes(db, table, *, predicate='1'):
        # These persistent triggers also cover callers writing through their own
        # SQLite connection. Safety may still be invalidated to UNKNOWN.
        for operation in ('INSERT', 'UPDATE'):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS journal_init_guard_{table}_{operation}
                BEFORE {operation} ON {table}
                WHEN {predicate} AND EXISTS (
                    SELECT 1 FROM worker_journal_init_fences WHERE worker_id=NEW.worker_id
                )
                BEGIN
                    SELECT RAISE(ABORT, 'Worker journal initialization fenced');
                END""")

    @staticmethod
    def _journal_init_fenced(db, worker_id):
        return db.execute('SELECT 1 FROM worker_journal_init_fences WHERE worker_id=?',
                          (worker_id,)).fetchone() is not None

    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute('PRAGMA busy_timeout=10000')
        return db

    @staticmethod
    def _id(value):
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError('Invalid identifier')

    @staticmethod
    def _reject_pending_resume(db, worker_id):
        # A locally stored resumable job remains owned by the coordinator
        # even after Android completed and the update hold was released.
        # Never start an unrelated assignment or a second installer before
        # the interrupted job has been reconciled by the resume dispatcher.
        if db.execute(
            'SELECT 1 FROM worker_update_resume WHERE worker_id=?',
            (worker_id,)
        ).fetchone():
            raise ValueError('Worker resume checkpoint pending; assignment blocked')

    @staticmethod
    def _reject_pending_pause(db, worker_id):
        # A requested or ACKed pause is not idle. Block assignment even if
        # another coordinator thread commits the last job concurrently.
        if db.execute(
            'SELECT 1 FROM worker_update_pause_requests WHERE worker_id=?',
            (worker_id,)
        ).fetchone():
            raise ValueError('Worker pause for update pending; assignment blocked')

    @staticmethod
    def _reject_model_maintenance_hold(db, worker_id):
        # Expiry alone NEVER releases a model-maintenance reservation.
        if db.execute(
            'SELECT 1 FROM worker_model_maintenance_holds WHERE worker_id=?',
            (worker_id,),
        ).fetchone():
            raise ValueError('Worker model maintenance requires reconciliation')

    @staticmethod
    def _reject_update_hold(db, worker_id, *, resource_owner=False):
        from remote_worker_assignment import reject_resource_reservation

        if not resource_owner:
            reject_resource_reservation(db, worker_id)
        if DurableWorkerJobs._journal_init_fenced(db, worker_id):
            raise ValueError('Worker journal initialization fenced')
        # HOLD IS DURABLE AND FAIL-CLOSED: even an expired hold continues
        # blocking assignments until explicit coordinator reconciliation.
        # An expiry alone never proves that Android's installer has finished.
        if db.execute('SELECT 1 FROM worker_update_holds WHERE worker_id=?',
                      (worker_id,)).fetchone():
            raise ValueError('Worker reserved for update; assignment blocked')
        DurableWorkerJobs._reject_model_maintenance_hold(db, worker_id)

    def reserve_model_maintenance(self, worker_id, *, ttl_seconds=300):
        """Coordinator-only, atomically fence out new work for cache inspection.

        Requires a fresh idle row and no outstanding inference, update, STOP
        or resume state. A successful hold is only a durable EXCLUSION LOCK.
        It cannot prove Android has closed its GGUF descriptors or authorize
        deletion. Do not expose this method through worker-facing HTTP.
        """
        self._id(worker_id)
        if type(ttl_seconds) is not int or not 30 <= ttl_seconds <= 900:
            raise ValueError('Invalid maintenance TTL')
        from remote_worker_assignment import check_assignment
        token = secrets.token_hex(32)
        with closing(self._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            check_assignment(db, worker_id, now)
            state = db.execute(
                'SELECT updated_at FROM worker_job_safety WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            if not state or not 0 <= now - state[0] <= 30:
                raise ValueError('Worker has no fresh terminal idle confirmation')
            db.execute(
                'INSERT INTO worker_model_maintenance_holds VALUES (?,?,?,?)',
                (worker_id, token, now, now + ttl_seconds),
            )
        return token

    def release_model_maintenance(self, worker_id, token, *, observer=None, envelope=None):
        """Trusted coordinator reconciliation, never an HTTP boolean or idle proof.

        Verifier must establish bound local join/cleanup for this exact hold.
        Expiry and credential revocation never release a hold on their own.
        Without an installed trusted verifier, release fails closed.
        """
        from remote_worker_assignment import table_exists
        from remote_worker_cleanup_observer import TrustedCleanupObserver
        self._id(worker_id)
        if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{64}', token):
            raise ValueError('Invalid maintenance token')
        with closing(self._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            hold = db.execute(
                'SELECT hold_token,created_at,expires_at FROM worker_model_maintenance_holds WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            if not hold or not secrets.compare_digest(hold[0], token):
                raise ValueError('Maintenance hold mismatch')
            state = db.execute(
                'SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            if state not in (('idle_confirmed', None, None), ('unknown', None, None)):
                raise ValueError('Worker state requires reconciliation')
            # Reuse the independently authenticated terminal observation contract.
            # Bind to this exact hold, not a worker-supplied boolean or reusable proof.
            binding = dict(worker_id=worker_id, purpose='model_maintenance',
                           reservation_id=hashlib.sha256(token.encode('ascii')).hexdigest(),
                           created_at=hold[1], expires_at=hold[2])
            if type(observer) is not TrustedCleanupObserver:
                raise ValueError('Maintenance cleanup not verified')
            observed = observer.verify(envelope, binding, clock=self.clock)
            # Other outstanding states must not be silently erased by reconciliation.
            conflict = reconciliation_conflict(db, worker_id, own='worker_model_maintenance_holds')
            if conflict == 'worker_result_journal':
                raise ValueError('Maintenance reconciliation has unapplied result')
            if conflict:
                raise ValueError('Maintenance reconciliation has conflicting state')
            # Reuse the cleanup ledger; the maintenance observation is consumed
            # in the same transaction as the hold release. No raw capability is stored.
            try:
                db.execute(
                    'INSERT INTO worker_resource_cleanup_evidence '
                    '(reservation_id,worker_id,purpose,admission_json,token_digest,created_at,expires_at,'
                    'observation_id,verified_at,consumed_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (binding['reservation_id'], worker_id, binding['purpose'], '{}',
                     bytes.fromhex(binding['reservation_id']), hold[1], hold[2],
                     observed['observation_id'], self.clock(), self.clock()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError('Maintenance cleanup observation already consumed') from exc
            changed = db.execute(
                "UPDATE worker_job_safety SET state='unknown',updated_at=? "
                "WHERE worker_id=? AND state IN ('idle_confirmed','unknown') AND job_id IS NULL AND deadline IS NULL",
                (self.clock(), worker_id),
            )
            if changed.rowcount != 1:
                raise ValueError('Worker state changed')
            for table in ('worker_assignment_liveness', 'worker_heartbeats', 'worker_inference_capabilities'):
                if table_exists(db, table):
                    db.execute(f'DELETE FROM {table} WHERE worker_id=?', (worker_id,))
            deleted = db.execute(
                'DELETE FROM worker_model_maintenance_holds WHERE worker_id=? AND hold_token=?',
                (worker_id, token),
            )
            if deleted.rowcount != 1:
                raise ValueError('Maintenance hold changed')

    def _reject_released_update_hold(self, db, worker_id, token):
        digest = hashlib.sha256(token.encode('ascii')).hexdigest()
        if db.execute(
            'SELECT 1 FROM worker_update_release_receipts WHERE worker_id=? AND hold_sha256=?',
            (worker_id, digest),
        ).fetchone():
            raise ValueError('Update reservation capability was already released')

    def _authenticate_update_worker(self, db, worker_id, machine_token):
        # Trusted coordinator callers have no machine credential. HTTP callers
        # must use the same snapshot for the credential and reservation state.
        if machine_token is not None and not WorkerTokenStore.authenticate_in_snapshot(
            db, worker_id, machine_token, clock=self.clock,
        ):
            raise PermissionError('Worker authentication failed during update operation')

    def attest_idle_for_update(self, worker_id, *, operator_confirmed):
        """Admin attestation that an idle phone may reserve an update NOW.

        Equivalent to a just-committed terminal result: it writes the same
        fresh ``idle_confirmed`` row that ``complete`` writes, so the normal
        30-second freshness window, ``update-safety`` and the atomic
        ``reserve_update`` transaction stay the only path to installation.
        It never creates a hold, never authorizes installation and never
        erases outstanding state: any job, lease, fence, reservation, pause,
        resume, maintenance hold, update hold or unapplied result refuses.
        A later assignment overwrites the row as usual.
        """
        from remote_worker_assignment import table_exists
        self._id(worker_id)
        if operator_confirmed is not True:
            raise ValueError('Explicit operator confirmation required')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            token = db.execute(
                'SELECT expires_at,revoked_at FROM worker_tokens WHERE worker_id=?',
                (worker_id,),
            ).fetchone() if table_exists(db, 'worker_tokens') else None
            if not token or token[1] is not None or token[0] <= now:
                raise ValueError('Worker credential is not active')
            row = db.execute(
                'SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            if row is not None and row not in (('idle_confirmed', None, None), ('unknown', None, None)):
                raise ValueError('Worker has a job or lease; update window refused')
            for table in ('worker_update_holds', 'worker_update_pause_requests',
                          'worker_update_resume', 'worker_inference_assignments',
                          'worker_journal_init_fences', 'worker_resource_reservations',
                          'worker_model_maintenance_holds'):
                if table_exists(db, table) and db.execute(
                    f'SELECT 1 FROM {table} WHERE worker_id=?', (worker_id,),
                ).fetchone():
                    raise ValueError('Worker has outstanding state; update window refused')
            if table_exists(db, 'worker_result_journal') and db.execute(
                "SELECT 1 FROM worker_result_journal WHERE worker_id=? AND state='pending_application'",
                (worker_id,),
            ).fetchone():
                raise ValueError('Worker has unapplied results; update window refused')
            db.execute('''INSERT INTO worker_job_safety VALUES (?,NULL,'idle_confirmed',NULL,?)
                ON CONFLICT(worker_id) DO UPDATE SET job_id=NULL,state='idle_confirmed',
                deadline=NULL,updated_at=excluded.updated_at''', (worker_id, now))
            # The confirmed idle replaces the receipt of an earlier update.
            consume_idle_update_recovery(db, worker_id, now)
        return now

    def reserve_update(self, worker_id, *, ttl_seconds=300, hold_token=None, machine_token=None):
        """Atomically reserve a recently confirmed idle worker for update.

        Only a coordinator-controlled call may invoke this method. The token
        is a random capability; never expose it to worker listing or logs.
        Expiry limits its validity for installation, not the durable block.
        """
        self._id(worker_id)
        if type(ttl_seconds) is not int or not 30 <= ttl_seconds <= 900:
            raise ValueError('Invalid update hold TTL')
        # Android journals its CSPRNG-generated hold token securely BEFORE
        # calling the coordinator, so a lost response cannot orphan the hold.
        # Legacy trusted callers may still let the server generate the token.
        if hold_token is None:
            token = secrets.token_hex(32)
        elif (not isinstance(hold_token, str) or
              not re.fullmatch(r'[0-9a-f]{64}', hold_token)):
            raise ValueError('Invalid client-generated update hold token')
        else:
            token = hold_token
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._authenticate_update_worker(db, worker_id, machine_token)
            now = self.clock()
            self._reject_update_hold(db, worker_id)
            self._reject_released_update_hold(db, worker_id, token)
            self._reject_pending_pause(db, worker_id)
            self._reject_pending_resume(db, worker_id)
            row = db.execute('''SELECT state,job_id,deadline,updated_at
                                FROM worker_job_safety WHERE worker_id=?''',
                             (worker_id,)).fetchone()
            if not row or row[0] != 'idle_confirmed' or row[1] is not None or (
                row[2] is not None
            ) or not (0 <= now - row[3] <= 30):
                raise ValueError('Worker idle is not freshly confirmed')
            db.execute(
                'DELETE FROM worker_idle_update_recovery WHERE worker_id=?',
                (worker_id,),
            )
            db.execute('''INSERT INTO worker_update_holds
                (worker_id,hold_token,created_at,expires_at) VALUES (?,?,?,?)''',
                (worker_id, token, now, now + ttl_seconds))
        return token

    def validate_update_hold(self, worker_id, token):
        """Return true only for currently usable reservation evidence."""
        self._id(worker_id)
        if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{64}', token):
            return False
        with closing(self._db()) as db, db:
            row = db.execute('''SELECT hold_token,expires_at FROM worker_update_holds
                                WHERE worker_id=?''', (worker_id,)).fetchone()
        return bool(row and secrets.compare_digest(row[0], token)
                    and self.clock() < row[1])

    def inspect_update_hold(self, worker_id, token, *, machine_token=None):
        """Read-only recovery evidence for the original, journaled token.

        'absent' does NOT prove that Android PackageInstaller has finished.
        'expired' remains a durable assignment block, not an auto-release.
        A different token is rejected without disclosing reservation details.
        """
        self._id(worker_id)
        if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{64}', token):
            raise ValueError('Invalid update reservation capability')
        with closing(self._db()) as db, db:
            db.execute('BEGIN')
            self._authenticate_update_worker(db, worker_id, machine_token)
            row = db.execute(
                'SELECT hold_token,expires_at FROM worker_update_holds WHERE worker_id=?',
                (worker_id,)
            ).fetchone()
            if row is None:
                return 'absent'
            if not secrets.compare_digest(row[0], token):
                raise ValueError('Update reservation mismatch')
            return 'active' if self.clock() < row[1] else 'expired'

    def release_update_hold(self, worker_id, token, *, machine_token=None):
        """Explicit coordinator release. Only the exact token clears a hold.

        An expired reservation stays blocked; an authenticated release holding
        the original token can still recover it after expiry.

        Android journals the token before asking for the reservation, so a
        refused or undelivered request leaves the phone with a token that never
        reserved anything. An authenticated release then retires that token
        durably (reserve and pause finalization both refuse a retired token, so
        a late request cannot revive it) without touching the Worker state. A
        reservation held under another token still refuses.
        """
        self._id(worker_id)
        if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{64}', token):
            raise ValueError('Invalid update reservation')
        hold_sha256 = hashlib.sha256(token.encode('ascii')).hexdigest()
        with closing(self._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            self._authenticate_update_worker(db, worker_id, machine_token)
            row = db.execute('''SELECT hold_token FROM worker_update_holds
                                WHERE worker_id=?''', (worker_id,)).fetchone()
            if machine_token is not None:
                existing = db.execute(
                    'SELECT released_at_unix_ms FROM worker_update_release_receipts '
                    'WHERE worker_id=? AND hold_sha256=?', (worker_id, hold_sha256),
                ).fetchone()
                if existing:
                    if row and secrets.compare_digest(row[0], token):
                        raise ValueError('Reused update reservation capability')
                    return hold_sha256, existing[0]
                if row is None:
                    released_at = int(self.clock() * 1000)
                    db.execute(
                        'INSERT INTO worker_update_release_receipts VALUES (?,?,?)',
                        (worker_id, hold_sha256, released_at),
                    )
                    return hold_sha256, released_at
            if not row or not secrets.compare_digest(row[0], token):
                raise ValueError('Wrong update reservation')
            worker = db.execute(
                'SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            pause = db.execute(
                'SELECT 1 FROM worker_update_pause_requests WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            resume = db.execute(
                'SELECT 1 FROM worker_update_resume WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            db.execute('DELETE FROM worker_update_holds WHERE worker_id=?',
                       (worker_id,))
            db.execute(
                'DELETE FROM worker_idle_update_recovery WHERE worker_id=?',
                (worker_id,),
            )
            now = self.clock()
            if worker == ('idle_confirmed', None, None) and not pause and not resume:
                # A genuine idle update has no interrupted inference to
                # recover. The original exact hold-token release is trusted;
                # the next authenticated on-phone readiness may consume this
                # bounded proof ONCE to clear UNKNOWN after OS installation.
                db.execute(
                    'INSERT INTO worker_idle_update_recovery VALUES (?,?)',
                    (worker_id, now),
                )
            # Releasing the hold is NOT proof that the app came back online.
            # Even a verified idle update becomes UNKNOWN until its one-time
            # recovery evidence and on-phone local model are both checked.
            db.execute('''UPDATE worker_job_safety SET state='unknown',
                          job_id=NULL,deadline=NULL,updated_at=?
                          WHERE worker_id=?''', (now, worker_id))
            released_at = int(now * 1000)
            db.execute(
                'INSERT INTO worker_update_release_receipts VALUES (?,?,?)',
                (worker_id, hold_sha256, released_at),
            )
        return hold_sha256, released_at

    def assign(self, worker_id, job_id, *, timeout_seconds):
        """Reserve a registered worker, or a synthetic identity in the local session harness."""
        from remote_worker_assignment import check_assignment

        self._id(worker_id)
        self._id(job_id)
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 86400:
            raise ValueError('Invalid timeout')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            check_assignment(db, worker_id, now, offline=True)
            db.execute('''INSERT INTO worker_job_safety VALUES (?,?,'running',?,?)
                ON CONFLICT(worker_id) DO UPDATE SET job_id=excluded.job_id,
                state='running',deadline=excluded.deadline,updated_at=excluded.updated_at''',
                (worker_id, job_id, now + timeout_seconds, now))
            clear_clean_restart_recovery(db, worker_id)

    def complete(self, worker_id, job_id):
        """Only after coordinator validates and commits terminal result."""
        self._id(worker_id)
        self._id(job_id)
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._reject_update_hold(db, worker_id)
            self._reject_pending_pause(db, worker_id)
            self._reject_pending_resume(db, worker_id)
            # Phone assignments can only be completed by the authoritative
            # atomic checkpoint transaction, never by the legacy terminal API.
            if db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='worker_inference_assignments'"
            ).fetchone() and db.execute(
                "SELECT 1 FROM worker_inference_assignments WHERE worker_id=?", (worker_id,)
            ).fetchone():
                raise ValueError('Phone assignment requires atomic checkpoint finalization')
            now = self.clock()
            result = db.execute('''UPDATE worker_job_safety SET job_id=NULL,
                state='idle_confirmed',deadline=NULL,updated_at=?
                WHERE worker_id=? AND job_id=? AND state='running' AND deadline>?''',
                (now, worker_id, job_id, now))
            if result.rowcount != 1:
                raise ValueError('Missing, expired or non-running job')

    def state(self, worker_id):
        self._id(worker_id)
        with closing(self._db()) as db, db:
            row = db.execute('SELECT state,deadline FROM worker_job_safety WHERE worker_id=?', (worker_id,)).fetchone()
            from remote_worker_assignment import resource_reserved
            if resource_reserved(db, worker_id):
                return 'unknown'
        if not row:
            return 'unknown'
        if row[0] == 'running' and (row[1] is None or row[1] <= self.clock()):
            return 'unknown'
        return row[0]

    def update_safety_snapshot(self, worker_id, *, max_idle_age_seconds=30):
        """Coordinator-owned evidence: stale terminal state must not imply idle.

        Return a snapshot only. This cannot reserve idle, block job assignment,
        or authorize installation. A new assignment may begin immediately.
        """
        self._id(worker_id)
        if type(max_idle_age_seconds) not in (int, float) or not 0 < max_idle_age_seconds <= 30:
            raise ValueError('Invalid idle evidence lifetime')
        with closing(self._db()) as db, db:
            db.execute('BEGIN')
            row = db.execute(
                'SELECT state,deadline,updated_at FROM worker_job_safety WHERE worker_id=?',
                (worker_id,)
            ).fetchone()
            fenced = self._journal_init_fenced(db, worker_id)
            from remote_worker_assignment import resource_reserved
            fenced = fenced or resource_reserved(db, worker_id)
            hold = db.execute(
                'SELECT 1 FROM worker_update_holds WHERE worker_id=?',
                (worker_id,)
            ).fetchone()
            maintenance = db.execute('SELECT 1 FROM worker_model_maintenance_holds WHERE worker_id=?', (worker_id,)).fetchone()
            pause = db.execute(
                'SELECT 1 FROM worker_update_pause_requests WHERE worker_id=?',
                (worker_id,)
            ).fetchone()
            resume = db.execute(
                'SELECT 1 FROM worker_update_resume WHERE worker_id=?',
                (worker_id,)
            ).fetchone()
        now = self.clock()
        # An in-flight stop request is never fresh idle evidence, even if
        # another process has just committed a terminal job result.
        if not row or fenced or hold or maintenance or pause or resume:
            return 'unknown', None
        state, deadline, updated_at = row
        if state == 'running':
            return ('running', 1) if deadline is not None and deadline > now else ('unknown', None)
        # Only a recently committed terminal result can prove idle. Never
        # refresh an old DB row merely because a read-only API was called.
        if state == 'idle_confirmed' and updated_at is not None and (
            0 <= now - updated_at <= max_idle_age_seconds
        ):
            return 'idle_confirmed', 0
        return 'unknown', None

    def approve_journal_baseline(self, worker_id, origin, version_code):
        """Offline operator attestation of the device's reconciled baseline."""
        from urllib.parse import urlsplit

        from remote_worker_tokens import WorkerTokenStore

        WorkerTokenStore._worker(worker_id)

        parsed = urlsplit(origin)
        host = parsed.hostname
        if (
            not host or origin != f'https://{host}' or len(host) > 253
            or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                   for label in host.split('.'))
        ):
            raise ValueError('Expected canonical HTTPS origin')
        if type(version_code) is not int or not 0 < version_code < 2**63:
            raise ValueError('Invalid installed version code')
        with closing(self._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            credential = db.execute(
                'SELECT token_digest FROM worker_tokens WHERE worker_id=? AND revoked_at IS NULL AND expires_at>?',
                (worker_id, self.clock()),
            ).fetchone()
            if not credential or self._journal_init_fenced(db, worker_id):
                raise ValueError('Worker credential or journal state prevents approval')
            # Approval is a separate offline action. Preserve its original
            # binding if the Worker already has an approval or rotates tokens.
            result = db.execute(
                'INSERT INTO worker_journal_baselines VALUES (?,?,?,?,NULL) ON CONFLICT(worker_id) DO NOTHING',
                (worker_id, credential[0], origin, version_code),
            )
            if result.rowcount != 1:
                raise ValueError('Worker already has a baseline approval')

    def acquire_journal_init(self, worker_id, token, nonce, *, admit, origin=None, retry=False, baseline_version=None):
        """Durable non-expiring fence. No automatic release on timeout/restart."""
        if baseline_version is not None and (type(baseline_version) is not int or not 0 < baseline_version < 2**63):
            raise ValueError('Invalid installed version code')
        from remote_worker_tokens import WorkerTokenStore
        if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
            raise ValueError('Invalid nonce')
        with closing(self._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=self.clock):
                return None
            admit(worker_id)
            approval = db.execute(
                'SELECT token_digest,origin,version_code,nonce FROM worker_journal_baselines WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            if baseline_version is not None:
                if (not approval or approval[:3] != (WorkerTokenStore._digest(token), origin, baseline_version)
                        or approval[3] not in (None, nonce)):
                    raise ValueError('Missing or conflicting baseline approval')
            elif approval and approval[3] == nonce:
                raise ValueError('Baseline version required for this retry')
            existing = self._journal_init_fenced(db, worker_id)
            if existing:
                binding = db.execute(
                    """SELECT f.nonce,f.token_digest,o.origin FROM worker_journal_init_fences f
                    JOIN worker_journal_init_origins o USING (worker_id,nonce)
                    WHERE f.worker_id=?""", (worker_id,),
                ).fetchone()
                if not retry or origin is None or binding != (nonce, WorkerTokenStore._digest(token), origin):
                    raise ValueError('Initialization already fenced; reconciliation required')
            if db.execute(
                'SELECT 1 FROM worker_journal_init_completions WHERE worker_id=? AND nonce=?', (worker_id, nonce),
            ).fetchone():
                raise ValueError('Initialization already completed')
            row = db.execute(
                'SELECT state,job_id,deadline,updated_at FROM worker_job_safety WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            from remote_worker_assignment import reject_resource_reservation
            reject_resource_reservation(db, worker_id)
            for table in ('worker_update_holds', 'worker_update_pause_requests',
                          'worker_update_resume', 'worker_inference_assignments',
                          'worker_idle_update_recovery', 'worker_model_maintenance_holds'):
                if db.execute(f'SELECT 1 FROM {table} WHERE worker_id=?', (worker_id,)).fetchone():
                    raise ValueError('Unresolved worker state')
            if db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='worker_result_journal'"
            ).fetchone() and db.execute(
                "SELECT 1 FROM worker_result_journal WHERE worker_id=? AND state='pending_application'",
                (worker_id,),
            ).fetchone():
                raise ValueError('Worker has unapplied result')
            self._guard_journal_init_writes(
                db, 'worker_job_safety',
                predicate="(NEW.state != 'unknown' OR NEW.job_id IS NOT NULL OR NEW.deadline IS NOT NULL)",
            )
            for table in ('worker_update_holds', 'worker_update_pause_requests',
                          'worker_update_resume', 'worker_idle_update_recovery',
                          'worker_inference_assignments', 'worker_inference_capabilities', 'worker_model_maintenance_holds'):
                self._guard_journal_init_writes(db, table)
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                db.rollback()
                return None
            if existing:
                if baseline_version is not None and approval[3] != nonce:
                    raise ValueError('Baseline approval is not bound to this fence')
                if not row or row[:3] not in (('idle_confirmed', None, None), ('unknown', None, None)):
                    raise ValueError('Worker state changed during initialization')
            else:
                if baseline_version is not None and approval[3] is not None:
                    raise ValueError('Baseline approval has already been used')
                if baseline_version is not None and row is None:
                    db.execute("INSERT INTO worker_job_safety VALUES (?,NULL,'unknown',NULL,?)", (worker_id, now))
                elif not row or row[:3] != ('idle_confirmed', None, None) or not 0 <= now - row[3] <= 30:
                    raise ValueError('Worker not freshly idle')
                if baseline_version is not None:
                    db.execute('UPDATE worker_journal_baselines SET nonce=? WHERE worker_id=?', (nonce, worker_id))
                db.execute(
                    'INSERT INTO worker_journal_init_fences (worker_id,nonce,token_digest,created_at) VALUES (?,?,?,?)',
                    (worker_id, nonce, WorkerTokenStore._digest(token), now),
                )
                if origin is not None:
                    db.execute('INSERT INTO worker_journal_init_origins VALUES (?,?,?)', (worker_id, nonce, origin))
        return {
            'contract_version': 1, 'authenticated': True, 'source': 'coordinator',
            'worker_id': worker_id, 'nonce': nonce, 'fenced': True,
            'checked_at_unix_ms': int(now * 1000), 'install_allowed': False,
            **({'baseline_version': baseline_version} if baseline_version is not None else {}),
        }

    def complete_journal_init(self, worker_id, token, nonce, pair_marker, *, origin, admit):
        """Acknowledge a durable pair, then require fresh independent idle reconciliation."""
        from remote_worker_tokens import WorkerTokenStore

        if (not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce)
                or not isinstance(pair_marker, str) or not re.fullmatch(r'[0-9a-f]{64}', pair_marker)):
            raise ValueError('Invalid journal initialization confirmation')
        with closing(self._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=self.clock):
                return None
            admit(worker_id)
            digest = WorkerTokenStore._digest(token)
            expected = hashlib.sha256(b'\0'.join(
                (origin.encode('ascii'), worker_id.encode('ascii'), digest, nonce.encode('ascii'))
            )).hexdigest()
            if not hmac.compare_digest(expected, pair_marker):
                raise ValueError('Journal confirmation identity mismatch')

            fence = db.execute('SELECT nonce,token_digest FROM worker_journal_init_fences WHERE worker_id=?',
                               (worker_id,)).fetchone()
            if fence and (fence != (nonce, digest) or db.execute(
                'SELECT origin FROM worker_journal_init_origins WHERE worker_id=? AND nonce=?',
                (worker_id, nonce),
            ).fetchone() != (origin,)):
                raise ValueError('Journal initialization fence changed')
            receipt = db.execute(
                'SELECT token_digest,pair_marker FROM worker_journal_init_completions WHERE worker_id=? AND nonce=?',
                (worker_id, nonce),
            ).fetchone()
            if receipt != (digest, pair_marker):
                if receipt or not fence:
                    raise ValueError('Missing or conflicting journal initialization fence')
                state = db.execute(
                    'SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?', (worker_id,),
                ).fetchone()
                if state not in (('idle_confirmed', None, None), ('unknown', None, None)):
                    raise ValueError('Worker state changed during journal initialization')
                now = self.clock()
                if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                    return None
                db.execute(
                    """UPDATE worker_job_safety SET state='unknown',updated_at=?
                    WHERE worker_id=? AND job_id IS NULL AND deadline IS NULL""", (now, worker_id),
                )
                db.execute(
                    'INSERT INTO worker_journal_init_completions VALUES (?,?,?,?)',
                    (worker_id, nonce, digest, pair_marker),
                )
                deleted = db.execute(
                    'DELETE FROM worker_journal_init_fences WHERE worker_id=? AND nonce=? AND token_digest=?',
                    (worker_id, nonce, digest),
                )
                if deleted.rowcount != 1:
                    raise ValueError('Journal initialization fence changed')
                db.execute('DELETE FROM worker_journal_init_origins WHERE worker_id=? AND nonce=?',
                           (worker_id, nonce))
        return {
            'contract_version': 1, 'authenticated': True, 'source': 'coordinator',
            'worker_id': worker_id, 'nonce': nonce, 'completed': True,
            'state': 'unknown', 'install_allowed': False,
        }

    @staticmethod
    def journal_evidence(path, worker_id, token, nonce, *, admit, clock=time.time):
        """Read-only advisory evidence, never authority to initialize or install."""
        from remote_worker_tokens import WorkerTokenStore
        if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
            raise ValueError('Invalid evidence nonce')
        # Never instantiate a schema-creating store on this read-only route.
        uri = Path(path).resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db, db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            started = clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=clock):
                return None
            admit(worker_id)
            row = db.execute(
                'SELECT state,job_id,deadline,updated_at FROM worker_job_safety WHERE worker_id=?',
                (worker_id,)).fetchone()
            # Missing schema is uncertainty, not evidence of an empty registry.
            tables = ('worker_update_holds', 'worker_update_pause_requests',
                      'worker_update_resume', 'worker_inference_assignments',
                      'worker_idle_update_recovery', 'worker_journal_init_fences', 'worker_model_maintenance_holds')
            flags = {}
            for table in tables:
                exists = db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",
                    (table,)).fetchone()
                flags[table] = (bool(db.execute(
                    f'SELECT 1 FROM {table} WHERE worker_id=?', (worker_id,)).fetchone())
                    if exists else None)
            now = clock()
            # Do not publish a freshly timestamped old snapshot or expired token.
            if not 0 <= now - started <= 3:
                raise ValueError('Snapshot deadline exceeded')
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                return None
            idle = bool(row and row[0] == 'idle_confirmed' and row[1] is None
                        and row[2] is None and row[3] is not None
                        and 0 <= now - row[3] <= 30)
            from remote_worker_assignment import resource_reserved
            clear = idle and not resource_reserved(db, worker_id) and all(value is False for value in flags.values())
            return {
                'contract_version': 1, 'authenticated': True, 'source': 'coordinator',
                'worker_id': worker_id, 'nonce': nonce,
                'checked_at_unix_ms': int(started * 1000),
                'state': 'idle_confirmed' if clear else 'unknown',
                'active_tasks': 0 if clear else None,
                'hold_present': flags['worker_update_holds'],
                'pause_present': flags['worker_update_pause_requests'],
                'checkpoint_present': flags['worker_update_resume'],
                'assignment_present': flags['worker_inference_assignments'],
                'release_recovery_present': flags['worker_idle_update_recovery'],
                'snapshot_only': True, 'initialization_allowed': False,
                'install_allowed': False,
            }

    def mark_clean_shutdown(self):
        """Record one-time recovery tickets for workers cleanly idle at graceful shutdown (#899).

        Only called after HTTP stops on SIGTERM/SIGINT; never on crash/SIGKILL.
        Workers with any active job, hold, reservation or pending result are skipped.
        """
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            # A Worker that has not come back since the last restart keeps its ticket.
            db.execute("DELETE FROM worker_clean_restart_recovery WHERE worker_id NOT IN "
                       "(SELECT worker_id FROM worker_job_safety WHERE state='unknown')")
            rows = db.execute(
                "SELECT worker_id FROM worker_job_safety "
                "WHERE state='idle_confirmed' AND job_id IS NULL AND deadline IS NULL"
            ).fetchall()
            marked = 0
            for (worker_id,) in rows:
                if _any_outstanding_state(db, worker_id):
                    continue
                db.execute(
                    'INSERT INTO worker_clean_restart_recovery (worker_id, marked_at) VALUES (?, ?)',
                    (worker_id, now),
                )
                marked += 1
            return marked

    def recover_after_restart(self):
        """Invalidate every persisted idle/running claim on coordinator boot.

        Call before accepting new worker traffic. A fresh coordinator must
        explicitly reconcile jobs before any worker can be declared idle.
        Interrupted moves are remembered first (#1020), so the phone can be
        freed once its lease has run out and it reports again.
        """
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            remote_worker_restart_recovery.remember_interrupted(db, now)
            db.execute("""UPDATE worker_job_safety SET state='unknown',
                job_id=NULL, deadline=NULL, updated_at=?""", (now,))

    def invalidate(self, worker_id):
        """Coordinator restart/revocation/uncertain state: never infer idle."""
        self._id(worker_id)
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            clear_clean_restart_recovery(db, worker_id)
            db.execute('''INSERT INTO worker_job_safety VALUES (?,NULL,'unknown',NULL,?)
                ON CONFLICT(worker_id) DO UPDATE SET job_id=NULL,state='unknown',
                deadline=NULL,updated_at=excluded.updated_at''', (worker_id, self.clock()))
