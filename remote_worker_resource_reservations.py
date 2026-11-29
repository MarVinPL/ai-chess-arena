"""Coordinator-only durable exclusion for preparation and manual benchmark.

No HTTP endpoint or scheduler activation. The trusted admission resolver must
read the same SQLite transaction and return the exact current #460 decision.
A missing resolver denies operation. A reservation is not proof of GGUF bytes,
local quiescence, STOP/ACK, or permission to mutate a tournament checkpoint.
"""
import json
import re
import secrets
import sqlite3
from contextlib import closing

from model_allowlist import resolve_admitted_artifact
from remote_worker_assignment import check_assignment, table_exists
from remote_worker_jobs import DurableWorkerJobs
from remote_worker_tokens import WorkerTokenStore

_FIELDS = {'model_id', 'version_id', 'decision_id', 'repo_id', 'revision',
           'source_path', 'sha256', 'size_bytes', 'license', 'scope'}


def canonical_admission(value):
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise ValueError('Missing exact admission identity')
    for key in ('model_id', 'version_id', 'decision_id', 'size_bytes'):
        if type(value[key]) is not int or value[key] <= 0:
            raise ValueError('Invalid admission identity')
    for key in _FIELDS - {'model_id', 'version_id', 'decision_id', 'size_bytes'}:
        if not isinstance(value[key], str) or not value[key].strip():
            raise ValueError('Invalid admission identity')
    if not re.fullmatch('[a-f0-9]{64}', value['sha256']) or not re.fullmatch('[a-f0-9]{40}', value['revision']):
        raise ValueError('Invalid pinned artifact')
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _resolve_sqlite_admission(db, _worker_id, _purpose, artifact):
    try:
        return resolve_admitted_artifact(
            db, model_id=artifact['model_id'], version_id=artifact['version_id'], scope=artifact['scope'],
        )
    except sqlite3.Error as exc:
        raise ValueError('Authoritative admission resolver unavailable') from exc


class WorkerResourceReservations:
    def __init__(self, path, *, clock, resolve_admission=_resolve_sqlite_admission):
        self.jobs = DurableWorkerJobs(path, clock=clock)
        self.clock = clock
        self.resolve_admission = resolve_admission

    def _admission(self, db, worker_id, purpose, artifact):
        expected = canonical_admission(artifact)
        if self.resolve_admission is None:
            raise ValueError('Authoritative admission resolver unavailable')
        if canonical_admission(self.resolve_admission(db, worker_id, purpose, artifact)) != expected:
            raise ValueError('Admission changed')
        return expected

    def reserve(self, worker_id, purpose, artifact, *, machine_token, ttl_seconds=300):
        self.jobs._id(worker_id)
        if purpose not in ('prepare_gguf', 'benchmark'):
            raise ValueError('Invalid reservation purpose')
        if type(ttl_seconds) is not int or not 30 <= ttl_seconds <= 900:
            raise ValueError('Invalid reservation lifetime')
        with closing(self.jobs._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, machine_token, clock=lambda: now):
                raise PermissionError('Worker authentication failed')
            check_assignment(db, worker_id, now)
            idle = db.execute('SELECT updated_at FROM worker_job_safety WHERE worker_id=?', (worker_id,)).fetchone()
            if not idle or not 0 <= now - idle[0] <= 30:
                raise ValueError('Worker idle evidence stale')
            admission = self._admission(db, worker_id, purpose, artifact)
            reservation_id = secrets.token_hex(32)
            db.execute('INSERT INTO worker_resource_reservations VALUES (?,?,?,?,?,?,?)',
                       (worker_id, reservation_id, purpose, WorkerTokenStore._digest(machine_token),
                        admission, now, now + ttl_seconds))
        return reservation_id

    def validate(self, worker_id, reservation_id, purpose, artifact, *, machine_token):
        """Reauthorize before transfer/publication/start; never releases on denial."""
        with closing(self.jobs._db()) as db, db:
            db.execute('BEGIN')
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, machine_token, clock=lambda: now):
                raise PermissionError('Worker authentication failed')
            row = db.execute('SELECT reservation_id,purpose,token_digest,admission_json,created_at,expires_at '
                             'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,)).fetchone()
            if not row or row[:3] != (reservation_id, purpose, WorkerTokenStore._digest(machine_token)) or not row[4] <= now < row[5]:
                raise ValueError('Reservation absent, stale or mismatched')
            check_assignment(db, worker_id, now, resource_owner=True)
            if row[3] != self._admission(db, worker_id, purpose, artifact):
                raise ValueError('Reserved artifact mismatch')
            return True

    def reconcile(self, worker_id, reservation_id, *, verify_cleanup):
        """Trusted coordinator only; verifier must check bound join/cleanup evidence.

        No default verifier, no worker-supplied boolean, no expiry-based release.
        Revocation/rotation may require coordinator reconciliation; never grant idle.
        """
        with closing(self.jobs._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT reservation_id,purpose,admission_json FROM worker_resource_reservations '
                             'WHERE worker_id=?', (worker_id,)).fetchone()
            if not row or row[0] != reservation_id:
                raise ValueError('Reservation mismatch')
            state = db.execute('SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?', (worker_id,)).fetchone()
            if state not in (('idle_confirmed', None, None), ('unknown', None, None)):
                raise ValueError('Worker state requires reconciliation')
            if verify_cleanup(db, worker_id, reservation_id, row[1], json.loads(row[2])) is not True:
                raise ValueError('Cleanup not verified')
            updated = db.execute("UPDATE worker_job_safety SET state='unknown',job_id=NULL,deadline=NULL,updated_at=? "
                       "WHERE worker_id=? AND state IN ('idle_confirmed','unknown') AND job_id IS NULL AND deadline IS NULL",
                       (self.clock(), worker_id))
            if updated.rowcount != 1:
                raise ValueError('Worker state changed')
            for table in ('worker_assignment_liveness', 'worker_heartbeats', 'worker_inference_capabilities'):
                if table_exists(db, table):
                    db.execute(f'DELETE FROM {table} WHERE worker_id=?', (worker_id,))
            db.execute('DELETE FROM worker_resource_reservations WHERE worker_id=? AND reservation_id=?',
                       (worker_id, reservation_id))
