"""Coordinator-only durable exclusion for preparation and manual benchmark.

Coordinator issues holds; HTTP may only read and revalidate an existing hold. The trusted admission resolver must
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
from remote_worker_jobs import DurableWorkerJobs, reconciliation_conflict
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

    @staticmethod
    def _cleanup_sealed(db, reservation_id):
        return table_exists(db, 'worker_resource_cleanup_evidence') and db.execute(
            'SELECT 1 FROM worker_resource_cleanup_evidence WHERE reservation_id=?',
            (reservation_id,),
        ).fetchone() is not None

    def record_verified_cleanup(self, worker_id, reservation_id, *, observe_cleanup):
        """Coordinator-only adapter for an independent trusted observer.

        The observer must independently establish joined transport, clean staging
        and a terminal fence preventing restart for this reservation. A Worker
        report, expiry or identity comparison alone is NOT such an observation.
        No HTTP route or default observer is provided.
        """
        self.jobs._id(worker_id)
        if not callable(observe_cleanup):
            raise ValueError('Independent cleanup observer unavailable')
        with closing(self.jobs._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(
                'SELECT reservation_id,purpose,admission_json,token_digest,created_at,expires_at '
                'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,),
            ).fetchone()
            if not row or row[0] != reservation_id or self._cleanup_sealed(db, reservation_id):
                raise ValueError('Reservation absent or already sealed')
            artifact = json.loads(row[2])
            binding = dict(worker_id=worker_id, reservation_id=reservation_id,
                           purpose=row[1], artifact=artifact,
                           created_at=row[4], expires_at=row[5])
            # The observer supplies an independently verified, unique observation
            # identifier and exact binding; no bare boolean is accepted.
            observed = observe_cleanup(db, json.loads(json.dumps(binding)))
            if (not isinstance(observed, dict)
                    or set(observed) != {'observation_id', 'binding', 'joined', 'partial_absent', 'terminal_fenced'}
                    or observed['binding'] != binding
                    or any(observed[key] is not True for key in ('joined', 'partial_absent', 'terminal_fenced'))
                    or not isinstance(observed['observation_id'], str)
                    or not re.fullmatch(r'[a-f0-9]{64}', observed['observation_id'])):
                raise ValueError('Independent cleanup not verified')
            try:
                db.execute(
                    'INSERT INTO worker_resource_cleanup_evidence '
                    '(reservation_id,worker_id,purpose,admission_json,token_digest,created_at,expires_at,'
                    'observation_id,verified_at,consumed_at) VALUES (?,?,?,?,?,?,?,?,?,NULL)',
                    (reservation_id, worker_id, row[1], row[2], row[3], row[4], row[5],
                     observed['observation_id'], self.clock()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError('Cleanup observation already recorded') from exc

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
            if self._cleanup_sealed(db, row[0]):
                raise ValueError('Reservation sealed for cleanup')
            check_assignment(db, worker_id, now, resource_owner=True)
            if row[3] != self._admission(db, worker_id, purpose, artifact):
                raise ValueError('Reserved artifact mismatch')
            return True

    def keep_alive(self, worker_id, *, machine_token, reservation_id, purpose):
        """A downloading phone sends only resource-validate, while every check of the
        hold needs a heartbeat at most 30 s old. So the holder's authenticated check
        of its own unexpired hold refreshes that heartbeat, and nothing else does."""
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, machine_token, clock=lambda: now):
                raise PermissionError('Worker authentication failed')
            row = db.execute('SELECT reservation_id,purpose,token_digest,created_at,expires_at '
                             'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,)).fetchone()
            if (row and row[:3] == (reservation_id, purpose, WorkerTokenStore._digest(machine_token))
                    and row[3] <= now < row[4] and table_exists(db, 'worker_heartbeats')):
                db.execute('UPDATE worker_heartbeats SET observed_at=? WHERE worker_id=?', (now, worker_id))

    def transport_snapshot(self, worker_id, *, machine_token, reservation_id=None, purpose=None):
        """Read only: deliver an existing coordinator-issued hold, not a new one."""
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            db.execute('BEGIN')
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, machine_token, clock=lambda: now):
                raise PermissionError('Worker authentication failed')
            row = db.execute('SELECT reservation_id,purpose,token_digest,admission_json,created_at,expires_at '
                             'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,)).fetchone()
            if row is None and reservation_id is None:
                return {'state': 'no_reservation'}
            if (not row or row[2] != WorkerTokenStore._digest(machine_token)
                    or not row[4] <= now < row[5]
                    or (reservation_id is not None and (reservation_id,purpose) != row[:2])):
                raise ValueError('Reservation absent, stale or mismatched')
            if self._cleanup_sealed(db, row[0]):
                raise ValueError('Reservation sealed for cleanup')
            check_assignment(db, worker_id, now, resource_owner=True)
            artifact = json.loads(row[3])
            if self._admission(db, worker_id, row[1], artifact) != row[3]:
                raise ValueError('Admission changed')
            # The current native client only understands single, flat GGUF assets.
            from remote_worker_model_registry import _NAME, _MAX_BYTES
            if (artifact['scope'] != 'PURE_AI' or not _NAME.fullmatch(artifact['source_path'])
                    or not 4 <= artifact['size_bytes'] <= _MAX_BYTES):
                raise ValueError('Unsupported native resource artifact')
            version = db.execute("SELECT draft_filename FROM model_versions WHERE id=?", (artifact['version_id'],)).fetchone()
            if version is None or version[0]:
                raise ValueError('Native companion GGUF not supported')
            return {'state': 'resource_reserved', 'reservation_id': row[0],
                    'purpose': row[1], 'artifact': artifact,
                    'checked_at_unix_ms': int(now * 1000),
                    'expires_at_unix_ms': int(row[5] * 1000)}

    def reconcile(self, worker_id, reservation_id):
        """Trusted coordinator only; consume a previously verified terminal observation.

        No default verifier, no worker-supplied boolean, no expiry-based release.
        Revocation/rotation may require coordinator reconciliation; never grant idle.
        """
        with closing(self.jobs._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT reservation_id,purpose,admission_json,token_digest,created_at,expires_at FROM worker_resource_reservations '
                             'WHERE worker_id=?', (worker_id,)).fetchone()
            if not row or row[0] != reservation_id:
                raise ValueError('Reservation mismatch')
            state = db.execute('SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?', (worker_id,)).fetchone()
            if state not in (('idle_confirmed', None, None), ('unknown', None, None)):
                raise ValueError('Worker state requires reconciliation')
            # #639 S04: never erase other outstanding state; checked before the
            # sealed evidence is consumed. Only this exact reservation is skipped.
            conflict = reconciliation_conflict(db, worker_id, own='worker_resource_reservations')
            if conflict == 'worker_result_journal':
                raise ValueError('Reservation reconciliation has unapplied result')
            if conflict:
                raise ValueError('Reservation reconciliation has conflicting state')
            consumed = db.execute(
                'UPDATE worker_resource_cleanup_evidence SET consumed_at=? '
                'WHERE reservation_id=? AND worker_id=? AND purpose=? AND admission_json=? '
                'AND token_digest=? AND created_at=? AND expires_at=? AND consumed_at IS NULL',
                (self.clock(), reservation_id, worker_id, row[1], row[2], row[3], row[4], row[5]),
            )
            if consumed.rowcount != 1:
                raise ValueError('Cleanup not verified')
            updated = db.execute("UPDATE worker_job_safety SET state='unknown',job_id=NULL,deadline=NULL,updated_at=? "
                       "WHERE worker_id=? AND state IN ('idle_confirmed','unknown') AND job_id IS NULL AND deadline IS NULL",
                       (self.clock(), worker_id))
            if updated.rowcount != 1:
                raise ValueError('Worker state changed')
            for table in ('worker_assignment_liveness', 'worker_heartbeats', 'worker_inference_capabilities'):
                if table_exists(db, table):
                    db.execute(f'DELETE FROM {table} WHERE worker_id=?', (worker_id,))
            deleted = db.execute(
                'DELETE FROM worker_resource_reservations WHERE worker_id=? AND reservation_id=? '
                'AND purpose=? AND admission_json=? AND token_digest=? AND created_at=? AND expires_at=?',
                (worker_id, reservation_id, *row[1:6]),
            )
            if deleted.rowcount != 1:
                raise ValueError('Reservation changed')


# --- #830 practical path: phone-initiated preparation ("Pobierz" in Worker) ---
#
# Deliberate, documented deviation from S06 (Marcin, 21.12.2026, variant A):
# the phone that holds the reservation reports the outcome itself, signed by
# its machine token. That report is recorded as a WORKER REPORT, never as an
# independent cleanup observation, and never consumes or fakes
# worker_resource_cleanup_evidence. reconcile() above stays unchanged.
#
# Size cap equals the phone model cache limit MAX_MODEL_BYTES (#905); whether
# a model fits is decided by the phone's free-RAM check before each start.
NATIVE_PREPARATION_MAX_BYTES = 16 * 1024**3
NATIVE_PREPARATION_TTL_SECONDS = 900
NATIVE_PREPARATION_LIST_LIMIT = 20
WORKER_REPORT_OUTCOMES = ('prepared', 'failed', 'admin_released')


def _ensure_worker_reports(db):
    db.execute('''CREATE TABLE IF NOT EXISTS worker_resource_worker_reports (
        reservation_id TEXT PRIMARY KEY, worker_id TEXT NOT NULL,
        purpose TEXT NOT NULL, admission_json TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN ('prepared','failed','admin_released')),
        actor TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL,
        reported_at REAL NOT NULL)''')


def _native_preparation_artifact(db, model_id, version_id):
    """Exact admitted single-file PURE_AI GGUF small enough for the phone gate."""
    from remote_worker_model_registry import _NAME
    artifact = resolve_admitted_artifact(db, model_id=model_id, version_id=version_id, scope='PURE_AI')
    canonical_admission(artifact)
    if (not _NAME.fullmatch(artifact['source_path'])
            or not 4 <= artifact['size_bytes'] <= NATIVE_PREPARATION_MAX_BYTES):
        raise ValueError('Unsupported native preparation artifact')
    columns = {row[1] for row in db.execute('PRAGMA table_info(model_versions)')}
    draft = 'draft_filename' if 'draft_filename' in columns else 'NULL'
    version = db.execute(f'SELECT {draft} FROM model_versions WHERE id=?', (version_id,)).fetchone()
    if version is None or version[0]:
        raise ValueError('Native companion GGUF not supported')
    return artifact


def admitted_native_models(db):
    """Admitted GGUF files a phone may download (also the panel's catalog)."""
    if not table_exists(db, 'model_admission_decisions') or not table_exists(db, 'model_versions'):
        return []
    rows = db.execute(
        "SELECT v.model_id, v.id, m.name FROM model_versions v "
        "JOIN league_models m ON m.id=v.model_id "
        "JOIN model_admission_decisions d ON d.model_id=v.model_id "
        "WHERE m.active=1 AND m.format='PURE_AI' AND d.status='admitted' "
        "ORDER BY v.model_id, v.id").fetchall()
    models = []
    for model_id, version_id, name in rows:
        try:
            artifact = _native_preparation_artifact(db, model_id, version_id)
        except ValueError:
            continue
        models.append({'model_id': model_id, 'version_id': version_id,
                       'name': str(name)[:120], 'source_path': artifact['source_path'],
                       'sha256': artifact['sha256'], 'size_bytes': artifact['size_bytes'],
                       'license': artifact['license'][:60]})
        if len(models) == NATIVE_PREPARATION_LIST_LIMIT:
            break
    return models


class WorkerPreparationRequests:
    """Worker-token routes resource-models / resource-request / resource-complete
    and the Admin release of an expired, unreported reservation."""

    def __init__(self, path, *, clock, resolve_admission=_resolve_sqlite_admission):
        self.path = str(path)
        self.clock = clock
        self.reservations = WorkerResourceReservations(path, clock=clock, resolve_admission=resolve_admission)
        self.jobs = self.reservations.jobs

    def _authenticated(self, db, worker_id, machine_token, now):
        self.jobs._id(worker_id)
        if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, machine_token, clock=lambda: now):
            raise PermissionError('Worker authentication failed')

    def models(self, worker_id, *, machine_token):
        """Read only: admitted GGUF files the phone may download."""
        with closing(self.jobs._db()) as db, db:
            db.execute('BEGIN')
            now = self.clock()
            self._authenticated(db, worker_id, machine_token, now)
            return {'state': 'models', 'models': admitted_native_models(db),
                    'max_size_bytes': NATIVE_PREPARATION_MAX_BYTES}

    def request(self, worker_id, model_id, version_id, *, machine_token):
        """Phone presses "Pobierz": create the existing prepare_gguf hold.

        The authenticated request is the same presence/idle signal as ready
        plus heartbeat (both token-only). Only a phone the coordinator already
        knows as idle_confirmed (or a first registration) can reserve;
        reserve() then rechecks every blocker, credential and admission.
        """
        for value in (model_id, version_id):
            if type(value) is not int or not 0 < value < 2**53:
                raise ValueError('Invalid model identity')
        from remote_worker_assignment import check_assignment_blockers
        from remote_worker_heartbeat import WorkerHeartbeatStore
        with closing(self.jobs._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            self._authenticated(db, worker_id, machine_token, now)
            artifact = _native_preparation_artifact(db, model_id, version_id)
            resume = self._own_preparation(db, worker_id, machine_token, artifact, now)
            from remote_worker_jobs import consume_idle_update_recovery
            consume_idle_update_recovery(db, worker_id, now)
            # Only its owner may pass its own hold; every other blocker still applies.
            check_assignment_blockers(db, worker_id, resource_owner=resume)
            if not resume:
                from remote_worker_assignment import reject_resource_reservation
                reject_resource_reservation(db, worker_id)
            row = db.execute('SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?',
                             (worker_id,)).fetchone()
            if row is None:
                db.execute("INSERT INTO worker_job_safety (worker_id,job_id,state,deadline,updated_at) "
                           "VALUES (?,NULL,'idle_confirmed',NULL,?)", (worker_id, now))
            elif row == ('idle_confirmed', None, None):
                db.execute("UPDATE worker_job_safety SET updated_at=? WHERE worker_id=? "
                           "AND state='idle_confirmed' AND job_id IS NULL AND deadline IS NULL",
                           (now, worker_id))
            elif row == ('unknown', None, None):
                from remote_worker_assignment import proven_preparation
                from remote_worker_jobs import consume_clean_restart_recovery
                # An interrupted #853 download resumes its own hold, still UNKNOWN.
                if not (resume and proven_preparation(db, worker_id)) and not consume_clean_restart_recovery(db, worker_id, now):
                    raise ValueError('Worker not confirmed idle')
            else:
                raise ValueError('Worker not confirmed idle')
        WorkerHeartbeatStore(self.path, clock=self.clock).record(worker_id, machine_token)
        if resume:
            return self.reservations.transport_snapshot(worker_id, machine_token=machine_token)
        try:
            self.reservations.reserve(worker_id, 'prepare_gguf', artifact, machine_token=machine_token,
                                      ttl_seconds=NATIVE_PREPARATION_TTL_SECONDS)
        except sqlite3.IntegrityError as exc:
            raise ValueError('Reservation already exists') from exc
        return self.reservations.transport_snapshot(worker_id, machine_token=machine_token)

    def _own_preparation(self, db, worker_id, machine_token, artifact, now):
        """Android may kill the app during a background download, and the phone's
        hold then stays behind. When the same credential asks again: an unexpired
        hold for the same file is resumed (True); an expired preparation hold is
        closed as failed so a new one can be made. Anything else is left alone."""
        row = db.execute('SELECT reservation_id,purpose,token_digest,admission_json,created_at,expires_at '
                         'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,)).fetchone()
        if (not row or row[1] != 'prepare_gguf' or row[2] != WorkerTokenStore._digest(machine_token)
                or self.reservations._cleanup_sealed(db, row[0])):
            return False
        if now >= row[5]:
            self._release(db, worker_id, row, 'failed', 'worker', now)
            return False
        return row[3] == self.reservations._admission(db, worker_id, row[1], artifact)

    def _release(self, db, worker_id, row, outcome, actor, now):
        if self.reservations._cleanup_sealed(db, row[0]):
            raise ValueError('Reservation sealed for cleanup')
        state = db.execute('SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?',
                           (worker_id,)).fetchone()
        if state not in (('idle_confirmed', None, None), ('unknown', None, None)):
            raise ValueError('Worker state requires reconciliation')
        conflict = reconciliation_conflict(db, worker_id, own='worker_resource_reservations')
        if conflict:
            raise ValueError('Reservation release has conflicting state')
        _ensure_worker_reports(db)
        try:
            db.execute('INSERT INTO worker_resource_worker_reports VALUES (?,?,?,?,?,?,?,?,?)',
                       (row[0], worker_id, row[1], row[3], outcome, actor, row[4], row[5], now))
        except sqlite3.IntegrityError as exc:
            raise ValueError('Reservation already reported') from exc
        deleted = db.execute(
            'DELETE FROM worker_resource_reservations WHERE worker_id=? AND reservation_id=? '
            'AND purpose=? AND token_digest=? AND admission_json=? AND created_at=? AND expires_at=?',
            (worker_id, *row[:6]),
        )
        if deleted.rowcount != 1:
            raise ValueError('Reservation changed')
        # The phone must announce its (new) local model again before any
        # assignment; the previous alias is no longer evidence.
        if table_exists(db, 'worker_inference_capabilities'):
            db.execute('DELETE FROM worker_inference_capabilities WHERE worker_id=?', (worker_id,))

    def complete(self, worker_id, reservation_id, outcome, sha256, size_bytes, *, machine_token):
        """The reserving phone reports prepared/failed; exact compare-and-delete."""
        if outcome not in ('prepared', 'failed'):
            raise ValueError('Invalid outcome')
        if not isinstance(reservation_id, str) or not re.fullmatch(r'[a-f0-9]{64}', reservation_id):
            raise ValueError('Invalid reservation')
        if outcome == 'prepared' and (not isinstance(sha256, str) or not re.fullmatch(r'[a-f0-9]{64}', sha256)
                                      or type(size_bytes) is not int or size_bytes < 4):
            raise ValueError('Invalid prepared artifact')
        if outcome == 'failed' and (sha256 is not None or size_bytes is not None):
            raise ValueError('Failed outcome carries no artifact')
        with closing(self.jobs._db()) as db, db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            self._authenticated(db, worker_id, machine_token, now)
            row = db.execute('SELECT reservation_id,purpose,token_digest,admission_json,created_at,expires_at '
                             'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,)).fetchone()
            if (not row or row[0] != reservation_id or row[1] != 'prepare_gguf'
                    or row[2] != WorkerTokenStore._digest(machine_token)):
                raise ValueError('Reservation absent or mismatched')
            if outcome == 'prepared':
                artifact = json.loads(row[3])
                if (artifact['sha256'], artifact['size_bytes']) != (sha256, size_bytes):
                    raise ValueError('Prepared artifact mismatch')
            self._release(db, worker_id, row, outcome, 'worker', now)
        return {'state': 'released', 'outcome': outcome}

    def admin_release_expired(self, worker_id, *, actor):
        """ADMIN-confirmed release of an EXPIRED hold the phone never reported."""
        if not isinstance(actor, str) or not 1 <= len(actor) <= 120:
            raise ValueError('Invalid actor')
        with closing(self.jobs._db()) as db, db:
            self.jobs._id(worker_id)
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            row = db.execute('SELECT reservation_id,purpose,token_digest,admission_json,created_at,expires_at '
                             'FROM worker_resource_reservations WHERE worker_id=?', (worker_id,)).fetchone()
            if not row or row[1] != 'prepare_gguf':
                raise ValueError('No preparation reservation')
            if now < row[5]:
                raise ValueError('Reservation not expired')
            self._release(db, worker_id, row, 'admin_released', 'admin:' + actor, now)
        return {'state': 'released', 'outcome': 'admin_released', 'reservation_id': row[0]}
