"""One-time consent for the first GGUF download of an UNKNOWN phone (#853).

After a crash the coordinator does not know whether a phone is idle, so the
ordinary ``resource-request`` refuses. Here the coordinator issues a short
challenge for one Worker, credential revision, origin and admitted artifact.
The phone answers while it holds its exclusive local-operation permit, and the
coordinator checks its own records again before creating one ``prepare_gguf``
hold in the same transaction that consumes the challenge.

The phone's answer never replaces the coordinator's checks. Nothing here writes
``worker_job_safety``: the Worker stays UNKNOWN, so a successful download gives
no right to inference, readiness or an update. A coordinator restart changes the
credential revision, which invalidates every open challenge.
"""
import re
import secrets
import sqlite3
from contextlib import closing

from remote_worker_assignment import check_assignment_blockers, record_liveness, table_exists
from remote_worker_heartbeat import WorkerHeartbeatStore
from remote_worker_jobs import reconciliation_conflict
from remote_worker_resource_reservations import (
    NATIVE_PREPARATION_TTL_SECONDS, WorkerPreparationRequests, _native_preparation_artifact,
)
from remote_worker_tokens import WorkerTokenStore

CHALLENGE_TTL_SECONDS = 60
# Exactly what the phone checks under its local-operation permit.
OBSERVATION = {
    'schema_version': 1, 'local_operation_exclusive': True, 'native_cleanup_certain': True,
    'supervisor_clear': True, 'stop_outbox_empty': True, 'update_hold_absent': True,
    'install_journal_absent': True,
}
_CHALLENGE = re.compile(r'[a-f0-9]{64}\Z')
_UNKNOWN = ('unknown', None, None)


def _unfinished_work(db, worker_id):
    """Work the UNKNOWN row itself no longer names: a restart clears its job id."""
    if table_exists(db, 'remote_job_binding'):
        journal = table_exists(db, 'worker_result_journal')
        applied = ("AND NOT EXISTS (SELECT 1 FROM worker_result_journal r "
                   "WHERE r.job_id=b.job_id AND r.state='applied')") if journal else ''
        if db.execute(f'SELECT 1 FROM remote_job_binding b WHERE b.worker_id=? {applied} LIMIT 1',
                      (worker_id,)).fetchone():
            return True
    # A supervised run counts as finished only with its signed end.
    signed_end = ''.join(
        f' AND NOT EXISTS (SELECT 1 FROM {table} e WHERE e.lease_sha256=w.lease_sha256{condition})'
        for table, condition in (
            ('worker_native_stop_executions', ' AND e.worker_id=w.worker_id AND e.terminated_signature IS NOT NULL'),
            ('worker_native_stop_completed_results', ''),
        ) if table_exists(db, table))
    return any(
        table_exists(db, table) and db.execute(
            f'SELECT 1 FROM {table} w WHERE w.worker_id=?{signed_end} LIMIT 1', (worker_id,)).fetchone()
        for table in ('worker_native_stop_handoffs', 'worker_native_stop_executions'))


class WorkerPreparationProof(WorkerPreparationRequests):
    """Worker-token routes resource-challenge / resource-prove."""

    def __init__(self, path, **options):
        super().__init__(path, **options)
        WorkerHeartbeatStore(self.path, clock=self.clock)
        with closing(self.jobs._db()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS worker_preparation_challenges (
                challenge_id TEXT PRIMARY KEY, worker_id TEXT NOT NULL,
                credential_revision TEXT NOT NULL, origin TEXT NOT NULL,
                admission_json TEXT NOT NULL, safety_updated_at REAL NOT NULL,
                issued_at REAL NOT NULL, expires_at REAL NOT NULL,
                consumed_at REAL, reservation_id TEXT UNIQUE,
                CHECK ((consumed_at IS NULL) = (reservation_id IS NULL)))''')

    def _expired_own_hold(self, db, worker_id, machine_token, now):
        row = db.execute('SELECT reservation_id,purpose,token_digest,expires_at '
                         'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,)).fetchone()
        if row is None:
            return False
        if (row[1] != 'prepare_gguf' or row[2] != WorkerTokenStore._digest(machine_token) or now < row[3]
                or self.reservations._cleanup_sealed(db, row[0])):
            raise ValueError('Worker resource reservation requires reconciliation')
        return True

    def _eligible(self, db, worker_id, machine_token, now):
        """Every coordinator-side blocker; returns the time of the UNKNOWN row and
        whether this credential's own expired hold must be closed first (#854)."""
        expired = self._expired_own_hold(db, worker_id, machine_token, now)
        check_assignment_blockers(db, worker_id, resource_owner=expired)
        if (reconciliation_conflict(db, worker_id, own='worker_resource_reservations')
                or _unfinished_work(db, worker_id)):
            raise ValueError('Worker has unresolved work')
        row = db.execute('SELECT state,job_id,deadline,updated_at FROM worker_job_safety WHERE worker_id=?',
                         (worker_id,)).fetchone()
        if not row or row[:3] != _UNKNOWN:
            raise ValueError('Preparation proof not applicable')
        return row[3], expired

    def _artifact(self, db, worker_id, model_id, version_id):
        for value in (model_id, version_id):
            if type(value) is not int or not 0 < value < 2**53:
                raise ValueError('Invalid model identity')
        artifact = _native_preparation_artifact(db, model_id, version_id)
        return self.reservations._admission(db, worker_id, 'prepare_gguf', artifact)

    def challenge(self, worker_id, model_id, version_id, *, origin, machine_token):
        with closing(self.jobs._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            self._authenticated(db, worker_id, machine_token, now)
            safety_updated_at, _expired = self._eligible(db, worker_id, machine_token, now)
            admission = self._artifact(db, worker_id, model_id, version_id)
            challenge_id = secrets.token_hex(32)
            # Only the newest unanswered challenge of a Worker can be used.
            db.execute('DELETE FROM worker_preparation_challenges WHERE worker_id=? AND consumed_at IS NULL',
                       (worker_id,))
            db.execute('INSERT INTO worker_preparation_challenges VALUES (?,?,?,?,?,?,?,?,NULL,NULL)',
                       (challenge_id, worker_id, WorkerTokenStore.credential_revision(db, worker_id), origin,
                        admission, safety_updated_at, now, now + CHALLENGE_TTL_SECONDS))
        return {'state': 'preparation_challenge', 'challenge_id': challenge_id,
                'ttl_seconds': CHALLENGE_TTL_SECONDS}

    def prove(self, worker_id, challenge_id, model_id, version_id, observation, *, origin, machine_token):
        if not isinstance(challenge_id, str) or not _CHALLENGE.fullmatch(challenge_id):
            raise ValueError('Invalid challenge')
        if (not isinstance(observation, dict) or set(observation) != set(OBSERVATION)
                or any(type(observation[key]) is not type(value) or observation[key] != value
                       for key, value in OBSERVATION.items())):
            raise ValueError('Phone did not confirm local quiescence')
        with closing(self.jobs._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            self._authenticated(db, worker_id, machine_token, now)
            safety_updated_at, expired = self._eligible(db, worker_id, machine_token, now)
            admission = self._artifact(db, worker_id, model_id, version_id)
            row = db.execute(
                'SELECT worker_id,credential_revision,origin,admission_json,safety_updated_at,issued_at,'
                'expires_at,consumed_at FROM worker_preparation_challenges WHERE challenge_id=?',
                (challenge_id,)).fetchone()
            expected = (worker_id, WorkerTokenStore.credential_revision(db, worker_id), origin, admission,
                        safety_updated_at)
            if not row or row[:5] != expected or row[7] is not None or not row[5] <= now < row[6]:
                raise ValueError('Challenge absent, used, expired or superseded')
            if expired:
                self._release(db, worker_id, db.execute(
                    'SELECT reservation_id,purpose,token_digest,admission_json,created_at,expires_at '
                    'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,)).fetchone(),
                    'failed', 'worker', now)
            reservation_id = secrets.token_hex(32)
            try:
                db.execute('INSERT INTO worker_resource_reservations VALUES (?,?,?,?,?,?,?)',
                           (worker_id, reservation_id, 'prepare_gguf', WorkerTokenStore._digest(machine_token),
                            admission, now, now + NATIVE_PREPARATION_TTL_SECONDS))
            except sqlite3.IntegrityError as exc:
                raise ValueError('Reservation already exists') from exc
            db.execute('UPDATE worker_preparation_challenges SET consumed_at=?,reservation_id=? '
                       'WHERE challenge_id=? AND consumed_at IS NULL', (now, reservation_id, challenge_id))
            # The same presence signal as resource-request, in the same transaction.
            db.execute('''INSERT INTO worker_heartbeats VALUES (?,?)
                ON CONFLICT(worker_id) DO UPDATE SET observed_at=excluded.observed_at''', (worker_id, now))
            record_liveness(db, worker_id, machine_token, 'heartbeat')
        return self.reservations.transport_snapshot(worker_id, machine_token=machine_token)
