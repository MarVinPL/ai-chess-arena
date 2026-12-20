"""Authenticated worker presence signal; not proof of job execution capacity.

Heartbeat records are observational only: they never mark workers idle or
reconcile unknown jobs after a coordinator restart.
"""
from contextlib import closing
import sqlite3
import time

from remote_worker_tokens import WorkerTokenStore
from remote_worker_assignment import record_liveness

HEARTBEAT_MAX_AGE_SECONDS = 30


class WorkerHeartbeatStore:
    def __init__(self, db_path, *, clock=time.time):
        self.path = str(db_path)
        self.clock = clock
        self.tokens = WorkerTokenStore(db_path, clock=clock)
        with closing(self._db()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS worker_heartbeats (
                worker_id TEXT PRIMARY KEY, observed_at REAL NOT NULL)''')

    def _db(self):
        return sqlite3.connect(self.path, timeout=10)

    def record(self, worker_id, token):
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            if not self.tokens.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                raise ValueError('Invalid worker credentials')
            db.execute('''INSERT INTO worker_heartbeats VALUES (?,?)
                ON CONFLICT(worker_id) DO UPDATE SET observed_at=excluded.observed_at''',
                (worker_id, now))
            record_liveness(db, worker_id, token, 'heartbeat')

    def authenticate(self, worker_id, token):
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            if not self.tokens.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                raise ValueError('Invalid worker credentials')

    def recent(self, worker_id, *, max_age=HEARTBEAT_MAX_AGE_SECONDS):
        WorkerTokenStore._worker(worker_id)
        if not 0 < max_age <= 300:
            raise ValueError('Invalid heartbeat age')
        with closing(self._db()) as db, db:
            row = db.execute('SELECT observed_at FROM worker_heartbeats WHERE worker_id=?',
                             (worker_id,)).fetchone()
        now = self.clock()
        return bool(row and 0 <= now - row[0] <= max_age)
