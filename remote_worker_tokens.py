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
from pathlib import Path

_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')


class WorkerTokenError(ValueError):
    pass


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
