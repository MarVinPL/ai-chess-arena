"""Tournament starts that wait for phones, from the panel or the Arena host.

Phones count as ready for 30 seconds only, so a start may wait here: the server
calls the same ``start_tournament``, with every check in place, until the phones
are ready or 20 minutes pass. Any other refusal ends the request.

Tournaments run inside the server process, so a script on the host leaves the
same kind of request (actor ``claude``). The server refuses those unless
``ARENA_HOST_TOURNAMENT_START=1``. Whoever can write the database can queue any
request, so host access itself is the boundary.
"""
from contextlib import closing
import os
import secrets
import sqlite3
import time

ENV = 'ARENA_HOST_TOURNAMENT_START'
AGENT = 'claude'
TTL_SECONDS = 1200
POLL_SECONDS = 5
MAX_REASON = 500
HISTORY_LIMIT = 5


class PhonesNotReady(RuntimeError):
    """The start failed only because a phone is not ready yet."""


class RequestRefused(ValueError):
    """The request was not queued."""


def enabled(environ=os.environ):
    return environ.get(ENV) == '1'


class TournamentStartRequests:
    def __init__(self, path, *, clock=time.time):
        self.path = str(path)
        self.clock = clock
        with closing(self._db()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS tournament_start_requests (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL UNIQUE,
                tournament_id INTEGER NOT NULL, actor TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('queued','started','refused','expired','cancelled')),
                reason TEXT, created_at REAL NOT NULL, expires_at REAL NOT NULL, finished_at REAL)''')
            db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS tournament_start_requests_open
                ON tournament_start_requests(state) WHERE state='queued' ''')

    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _expire(self, db):
        now = self.clock()
        db.execute("UPDATE tournament_start_requests SET state='expired',finished_at=? "
                   "WHERE state='queued' AND expires_at<=?", (now, now))
        return now

    def send(self, tournament_id, *, actor, ttl=TTL_SECONDS):
        """Queue one start; at most one request waits at a time."""
        if type(tournament_id) is not int or tournament_id < 1 \
                or not isinstance(actor, str) or not 1 <= len(actor) <= 120:
            raise ValueError('Invalid start request')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self._expire(db)
            row = db.execute('SELECT status FROM tournaments WHERE id=?', (tournament_id,)).fetchone()
            if row is None:
                raise RequestRefused('unknown_tournament')
            if row['status'] not in ('planned', 'stopped', 'failed'):
                raise RequestRefused('status_' + row['status'])
            if db.execute("SELECT 1 FROM tournament_start_requests WHERE state='queued'").fetchone():
                raise RequestRefused('pending')
            request_id = secrets.token_hex(16)
            db.execute('INSERT INTO tournament_start_requests '
                       "(request_id,tournament_id,actor,state,created_at,expires_at) VALUES (?,?,?,'queued',?,?)",
                       (request_id, tournament_id, actor, now, now + ttl))
        return {'request_id': request_id, 'status': 'waiting_for_phones', 'expires_at': now + ttl}

    def close_open(self, state, reason=None):
        """Withdraw the waiting request, if any."""
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self._expire(db)
            return db.execute("UPDATE tournament_start_requests SET state=?,reason=?,finished_at=? "
                              "WHERE state='queued'", (state, reason, now)).rowcount == 1

    def history(self):
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._expire(db)
            return [dict(row) for row in db.execute(
                'SELECT * FROM tournament_start_requests ORDER BY seq DESC LIMIT ?', (HISTORY_LIMIT,))]

    def waiting(self):
        """The request that waits now, or None."""
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._expire(db)
            row = db.execute("SELECT tournament_id,actor FROM tournament_start_requests "
                             "WHERE state='queued'").fetchone()
        return dict(row) if row else None

    def process(self, start, *, allow_agent=False):
        """Server side: one attempt at the waiting request."""
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._expire(db)
            row = db.execute("SELECT request_id,tournament_id,actor FROM tournament_start_requests "
                             "WHERE state='queued'").fetchone()
        if row is None:
            return None
        try:
            if row['actor'] == AGENT and not allow_agent:
                raise RequestRefused('host_start_disabled')
            start(row['tournament_id'])
            state, reason = 'started', None
        except PhonesNotReady as error:
            state, reason = 'queued', str(error)[:MAX_REASON]
        except Exception as error:  # the request must end, whatever the start said
            state, reason = 'refused', (str(error) or type(error).__name__)[:MAX_REASON]
        with closing(self._db()) as db, db:
            # Cancelled during the attempt: a tournament that did start is recorded as started.
            db.execute('UPDATE tournament_start_requests SET state=?,reason=?,finished_at=? '
                       "WHERE request_id=? AND (state='queued' OR ?='started')",
                       (state, reason, None if state == 'queued' else self.clock(), row['request_id'], state))
        return state


def waiting_until(path, tournament_id, *, clock=time.time):
    """Read-only: when the waiting start of this tournament expires, else None."""
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute('PRAGMA query_only=ON')
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='tournament_start_requests'").fetchone() is None:
            return None
        row = db.execute("SELECT expires_at FROM tournament_start_requests WHERE state='queued' "
                         'AND tournament_id=? AND expires_at>?', (tournament_id, clock())).fetchone()
    return row[0] if row else None


def serve(path, stopping, start, resume, *, stop=lambda: None):
    """Server thread. After a restart only the interrupted tournament may start (#1020).

    ``stop`` does what the panel's Stop does; a script on the host can only leave the mark.
    """
    requests = TournamentStartRequests(path)
    resume.queue_after_boot(requests)
    while not stopping.wait(POLL_SECONDS):
        try:
            if resume.stop_wanted():
                stop()
            resume.process(requests, start, allow_agent=enabled())
        except Exception as error:  # e.g. a locked database; the next round tries again
            print(f'Tournament start request failed: {type(error).__name__}: {error}', flush=True)
