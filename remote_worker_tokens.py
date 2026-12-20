"""SQLite-backed worker credentials; transport and admin authorization are external.

Tokens are only returned once at issuance. Never expose this module directly as
an unauthenticated HTTP endpoint. SQLite file access must be restricted to VPS.
"""
from __future__ import annotations
from contextlib import closing

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')
_OPERATION = re.compile(r'[0-9a-f]{32}\Z')
_ACTOR = re.compile(r'[A-Za-z0-9_.@-]{1,64}\Z')
# Process-epoch key for opaque credential revisions (Issue #691 / B0.2): a restart
# invalidates every revision handed out earlier. Never logged, never persisted.
_REVISION_KEY = secrets.token_bytes(32)
# Durable receipts are intentionally never cleaned up automatically (Issue #691 A1.4).
MAX_OPERATION_RECEIPTS = 10000
# Created lazily on the first administrative CREATE so token-only databases keep their schema.
_OPERATIONS_DDL = '''CREATE TABLE IF NOT EXISTS worker_credential_operations (
                operation_id TEXT PRIMARY KEY CHECK(length(operation_id)=32),
                actor TEXT NOT NULL, action TEXT NOT NULL CHECK(action IN ('create')),
                worker_id TEXT NOT NULL, ttl_seconds INTEGER NOT NULL,
                created_at INTEGER NOT NULL, outcome TEXT NOT NULL CHECK(outcome IN ('committed')),
                expires_at INTEGER NOT NULL, credential_revision TEXT NOT NULL)'''


# Created lazily on the first administrative ROTATE (own table: the CREATE receipts keep their CHECK).
_ROTATIONS_DDL = '''CREATE TABLE IF NOT EXISTS worker_credential_rotations (
                operation_id TEXT PRIMARY KEY CHECK(length(operation_id)=32),
                actor TEXT NOT NULL, worker_id TEXT NOT NULL, ttl_seconds INTEGER NOT NULL,
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, credential_revision TEXT NOT NULL)'''


class WorkerTokenError(ValueError):
    pass


class WorkerCredentialRefused(WorkerTokenError):
    """Closed reason_code (invalid, identity_exists, operation_conflict, unavailable)."""

    def __init__(self, reason_code: str):
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True)
class CreateReceipt:
    operation_id: str
    worker_id: str
    expires_at: int
    credential_revision: str
    token: str | None  # only on the first committed execution; replays never return it
    replayed: bool


class WorkerTokenStore:
    def __init__(self, path: str | Path, *, clock=time.time):
        self.path = str(path)
        self.clock = clock
        with closing(self._connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS worker_tokens (
                worker_id TEXT PRIMARY KEY, token_digest BLOB NOT NULL,
                expires_at INTEGER NOT NULL, revoked_at INTEGER)''')
            db.execute('''CREATE TABLE IF NOT EXISTS worker_assignment_liveness (
                worker_id TEXT NOT NULL, channel TEXT NOT NULL CHECK(channel IN ('ready','heartbeat')),
                token_digest BLOB NOT NULL, PRIMARY KEY(worker_id,channel))''')

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute('PRAGMA busy_timeout=10000')
        return db

    @staticmethod
    def _digest(token: str) -> bytes:
        return hashlib.sha256(token.encode('ascii')).digest()

    @staticmethod
    def _worker(worker_id: str):
        if not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id):
            raise WorkerTokenError('Invalid worker ID')

    def issue(self, worker_id: str, *, ttl_seconds: int = 30 * 86400) -> str:
        """Admin-only operation: replaces prior token for this worker."""
        self._worker(worker_id)
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 90 * 86400:
            raise WorkerTokenError('Invalid token TTL')
        token = secrets.token_urlsafe(32)
        digest = self._digest(token)
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''INSERT INTO worker_tokens VALUES (?, ?, ?, NULL)
                ON CONFLICT(worker_id) DO UPDATE SET
                token_digest=excluded.token_digest,
                expires_at=excluded.expires_at, revoked_at=NULL''',
                (worker_id, digest, int(self.clock()) + ttl_seconds))
            from worker_telemetry import invalidate_consent_in_transaction
            invalidate_consent_in_transaction(db, worker_id)
        return token

    def authenticate(self, worker_id: str, token: str) -> bool:
        with closing(self._connect()) as db, db:
            return self.authenticate_in_snapshot(db, worker_id, token, clock=self.clock)

    @staticmethod
    def authenticate_in_snapshot(db, worker_id: str, token: str, *, clock=time.time) -> bool:
        """Authenticate against the caller's SQLite transaction."""
        if not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id):
            return False
        if not isinstance(token, str) or not 24 <= len(token) <= 512 or not token.isascii():
            return False
        row = db.execute('SELECT token_digest, expires_at, revoked_at FROM worker_tokens WHERE worker_id=?',
                         (worker_id,)).fetchone()
        return bool(row and row[2] is None and row[1] > clock()
                    and hmac.compare_digest(row[0], WorkerTokenStore._digest(token)))

    def revoke(self, worker_id: str) -> None:
        """Admin-only operation: immediately invalidates existing token."""
        self._worker(worker_id)
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            changed = db.execute('UPDATE worker_tokens SET revoked_at=? WHERE worker_id=?',
                                 (int(self.clock()), worker_id))
            if changed.rowcount:
                from worker_telemetry import invalidate_consent_in_transaction
                invalidate_consent_in_transaction(db, worker_id)

    # --- Issue #691: administrative CREATE for a brand-new Worker identity -------------
    # Authorization (Admin role, step-up, Origin/CSRF) is the caller's job (#692); this
    # layer only guarantees the data-level invariants. REVOKE/ROTATE stay on HOLD.

    @staticmethod
    def credential_revision(db, worker_id: str) -> str | None:
        """Opaque CAS value derived from the current credential row; not an authenticator."""
        row = db.execute('SELECT token_digest, expires_at, revoked_at FROM worker_tokens WHERE worker_id=?',
                         (worker_id,)).fetchone()
        if not row:
            return None
        message = b'|'.join((b'worker-credential-revision-v1', worker_id.encode('ascii'), bytes(row[0]),
                             str(row[1]).encode('ascii'), str(row[2]).encode('ascii')))
        return hmac.new(_REVISION_KEY, message, hashlib.sha256).hexdigest()

    @staticmethod
    def _identity_known(db, worker_id: str) -> bool:
        """True when ANY table keyed by worker_id holds a row for it. Fails closed."""
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        if 'worker_tokens' not in tables:
            return True
        for name in tables:
            if name == 'worker_credential_operations':
                continue
            quoted = '"' + name.replace('"', '""') + '"'
            columns = [c[1] for c in db.execute(f'PRAGMA table_info({quoted})')]
            if not columns:
                return True
            if 'worker_id' in columns and db.execute(
                    f'SELECT 1 FROM {quoted} WHERE worker_id=? LIMIT 1', (worker_id,)).fetchone():
                return True
        return False

    def create_new(self, worker_id: str, *, ttl_seconds: int, operation_id: str, actor: str) -> CreateReceipt:
        self._worker(worker_id)
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 90 * 86400:
            raise WorkerCredentialRefused('invalid')
        if not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id):
            raise WorkerCredentialRefused('invalid')
        if not isinstance(actor, str) or not _ACTOR.fullmatch(actor):
            raise WorkerCredentialRefused('invalid')
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute(_OPERATIONS_DDL)
            prior = db.execute('SELECT actor, action, worker_id, ttl_seconds, expires_at, credential_revision '
                               'FROM worker_credential_operations WHERE operation_id=?', (operation_id,)).fetchone()
            if prior:
                if prior[:4] != (actor, 'create', worker_id, ttl_seconds):
                    raise WorkerCredentialRefused('operation_conflict')
                return CreateReceipt(operation_id, worker_id, prior[4], prior[5], None, True)
            count = db.execute('SELECT COUNT(*) FROM worker_credential_operations').fetchone()[0]
            if count >= MAX_OPERATION_RECEIPTS:
                raise WorkerCredentialRefused('unavailable')
            if self._identity_known(db, worker_id):
                raise WorkerCredentialRefused('identity_exists')
            now = int(self.clock())
            token = secrets.token_urlsafe(32)
            # Plain INSERT (no UPSERT): the PRIMARY KEY is the last line of defence.
            db.execute('INSERT INTO worker_tokens VALUES (?, ?, ?, NULL)',
                       (worker_id, self._digest(token), now + ttl_seconds))
            from worker_telemetry import invalidate_consent_in_transaction
            invalidate_consent_in_transaction(db, worker_id)
            revision = self.credential_revision(db, worker_id)
            db.execute('INSERT INTO worker_credential_operations VALUES (?,?,?,?,?,?,?,?,?)',
                       (operation_id, actor, 'create', worker_id, ttl_seconds, now, 'committed',
                        now + ttl_seconds, revision))
        return CreateReceipt(operation_id, worker_id, now + ttl_seconds, revision, token, False)

    def rotate(self, worker_id: str, *, ttl_seconds: int, operation_id: str, actor: str) -> CreateReceipt:
        """Issue a NEW token for an EXISTING Worker identity (Issue #691 ROTATE).

        The old token stops working at once (its digest is replaced), the worker_id stays the
        same and telemetry consent is invalidated exactly as for ``issue``. Idempotent per
        ``operation_id``: a replay with the same arguments returns the receipt without a token.
        """
        self._worker(worker_id)
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 90 * 86400:
            raise WorkerCredentialRefused('invalid')
        if not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id):
            raise WorkerCredentialRefused('invalid')
        if not isinstance(actor, str) or not _ACTOR.fullmatch(actor):
            raise WorkerCredentialRefused('invalid')
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute(_ROTATIONS_DDL)
            prior = db.execute('SELECT actor, worker_id, ttl_seconds, expires_at, credential_revision '
                               'FROM worker_credential_rotations WHERE operation_id=?', (operation_id,)).fetchone()
            if prior:
                if prior[:3] != (actor, worker_id, ttl_seconds):
                    raise WorkerCredentialRefused('operation_conflict')
                return CreateReceipt(operation_id, worker_id, prior[3], prior[4], None, True)
            count = db.execute('SELECT COUNT(*) FROM worker_credential_rotations').fetchone()[0]
            if count >= MAX_OPERATION_RECEIPTS:
                raise WorkerCredentialRefused('unavailable')
            if not db.execute('SELECT 1 FROM worker_tokens WHERE worker_id=?', (worker_id,)).fetchone():
                raise WorkerCredentialRefused('unknown_worker')
            now = int(self.clock())
            token = secrets.token_urlsafe(32)
            db.execute('UPDATE worker_tokens SET token_digest=?, expires_at=?, revoked_at=NULL WHERE worker_id=?',
                       (self._digest(token), now + ttl_seconds, worker_id))
            from worker_telemetry import invalidate_consent_in_transaction
            invalidate_consent_in_transaction(db, worker_id)
            revision = self.credential_revision(db, worker_id)
            db.execute('INSERT INTO worker_credential_rotations VALUES (?,?,?,?,?,?,?)',
                       (operation_id, actor, worker_id, ttl_seconds, now, now + ttl_seconds, revision))
        return CreateReceipt(operation_id, worker_id, now + ttl_seconds, revision, token, False)

    def read_operation(self, operation_id: str) -> dict | None:
        """Historical receipt only: never a token, digest or current readiness."""
        if not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id):
            raise WorkerCredentialRefused('invalid')
        with closing(self._connect()) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_credential_operations'").fetchone():
                return None
            row = db.execute('SELECT operation_id, actor, action, worker_id, created_at, outcome, expires_at, '
                             'credential_revision FROM worker_credential_operations WHERE operation_id=?',
                             (operation_id,)).fetchone()
        keys = ('operation_id', 'actor', 'action', 'worker_id', 'created_at', 'outcome', 'expires_at',
                'credential_revision')
        return dict(zip(keys, row)) if row else None
