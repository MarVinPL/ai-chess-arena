"""Limits that an Admin proposes to one phone (#912).

A proposal is only a suggestion. The Worker collects it with its own token and
shows how it differs from the limits saved on the phone; nothing changes there
until the person taps "Zastosuj". It names only the limits to change, so the
rest stay as they are. The Arena never reads the saved limits and never uses a
proposal as evidence of what the phone enforces.
"""
from contextlib import closing
import json
import re
import secrets
import sqlite3
import time

from remote_worker_assignment import table_exists
from remote_worker_tokens import WorkerTokenStore

MAX_BYTES = 2**53 - 1
MAX_CONTEXT_OR_THREADS = 2**31 - 1
# The same keys and ranges as DesiredPreferences in android_resource_preferences.rs.
RANGES = {
    'ram_reserve_bytes': (0, MAX_BYTES),
    'disk_reserve_bytes': (0, MAX_BYTES),
    'max_execution_ram_bytes': (0, MAX_BYTES),
    'max_context_size': (1, MAX_CONTEXT_OR_THREADS),
    'max_threads': (1, MAX_CONTEXT_OR_THREADS),
    'min_battery_percent': (0, 100),
    'max_thermal_status': (0, 6),
    'require_charging': None,
}
OUTCOMES = ('applied', 'rejected')
_ID = re.compile(r'[0-9a-f]{32}\Z')
_TABLE = '''CREATE TABLE IF NOT EXISTS worker_limit_proposals (
    worker_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL UNIQUE, limits TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','applied','rejected','withdrawn')),
    actor TEXT NOT NULL, created_at REAL NOT NULL, delivered_at REAL, finished_at REAL)'''


class ProposalRefused(ValueError):
    """Closed reason vocabulary for the panel."""


def checked_limits(limits):
    """At least one known limit, each a value in range or an explicit "not configured"."""
    if not isinstance(limits, dict) or not limits or not set(limits) <= set(RANGES):
        raise ValueError('Invalid limits')
    for key, item in limits.items():
        if item == {'state': 'not_configured'}:
            continue
        if not isinstance(item, dict) or set(item) != {'state', 'value'} or item['state'] != 'configured':
            raise ValueError('Invalid limit')
        value, bounds = item['value'], RANGES[key]
        if bounds is None:
            valid = type(value) is bool
        else:
            valid = type(value) is int and bounds[0] <= value <= bounds[1]
        if not valid:
            raise ValueError('Invalid limit value')
    return limits


class WorkerLimitProposals:
    def __init__(self, path, *, clock=time.time):
        self.path = str(path)
        self.clock = clock

    def _db(self):
        return sqlite3.connect(self.path, timeout=10)

    def propose(self, worker_id, limits, *, actor):
        """The newest proposal replaces the previous one of this Worker."""
        WorkerTokenStore._worker(worker_id)
        if not isinstance(actor, str) or not 1 <= len(actor) <= 120:
            raise ValueError('Invalid actor')
        document = json.dumps(checked_limits(limits), sort_keys=True, separators=(',', ':'))
        proposal_id = secrets.token_hex(16)
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if not table_exists(db, 'worker_tokens') or db.execute(
                    'SELECT 1 FROM worker_tokens WHERE worker_id=?', (worker_id,)).fetchone() is None:
                raise ProposalRefused('unknown_worker')
            db.execute(_TABLE)
            db.execute('INSERT OR REPLACE INTO worker_limit_proposals '
                       "(worker_id,proposal_id,limits,state,actor,created_at) VALUES (?,?,?,'pending',?,?)",
                       (worker_id, proposal_id, document, actor, self.clock()))
        return {'proposal_id': proposal_id, 'state': 'pending'}

    def withdraw(self, worker_id):
        """Take back a proposal that nobody has answered on the phone yet."""
        WorkerTokenStore._worker(worker_id)
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if not table_exists(db, 'worker_limit_proposals') or not db.execute(
                    "UPDATE worker_limit_proposals SET state='withdrawn',finished_at=? "
                    "WHERE worker_id=? AND state='pending'", (self.clock(), worker_id)).rowcount:
                raise ProposalRefused('nothing_pending')
        return {'state': 'withdrawn'}

    def _authenticated(self, db, worker_id, token):
        now = self.clock()
        if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
            raise PermissionError('Worker authentication failed')
        return now

    def poll(self, worker_id, *, machine_token):
        """The waiting proposal, as often as the phone asks, until it is answered."""
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self._authenticated(db, worker_id, machine_token)
            row = db.execute('SELECT proposal_id,limits,delivered_at FROM worker_limit_proposals '
                             "WHERE worker_id=? AND state='pending'", (worker_id,)).fetchone() \
                if table_exists(db, 'worker_limit_proposals') else None
            if row is None:
                return {'state': 'none'}
            if row[2] is None:
                db.execute('UPDATE worker_limit_proposals SET delivered_at=? WHERE proposal_id=?', (now, row[0]))
            return {'state': 'proposal', 'proposal_id': row[0], 'limits': json.loads(row[1])}

    def report(self, worker_id, proposal_id, outcome, *, machine_token):
        """What the person chose on the phone; a repeated equal report is fine."""
        if not isinstance(proposal_id, str) or not _ID.fullmatch(proposal_id) or outcome not in OUTCOMES:
            raise ValueError('Invalid proposal report')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self._authenticated(db, worker_id, machine_token)
            row = db.execute('SELECT state FROM worker_limit_proposals WHERE worker_id=? AND proposal_id=?',
                             (worker_id, proposal_id)).fetchone() \
                if table_exists(db, 'worker_limit_proposals') else None
            if row == (outcome,):
                return {'state': 'recorded'}
            # Replaced or withdrawn meanwhile: an old answer must not settle a new proposal.
            if row != ('pending',):
                raise ValueError('Proposal is not awaiting a report')
            db.execute('UPDATE worker_limit_proposals SET state=?,finished_at=? WHERE proposal_id=?',
                       (outcome, now, proposal_id))
        return {'state': 'recorded'}


def read_proposals(path, *, clock=time.time):
    """Read-only panel view: the newest proposal of each Worker."""
    fields = ('worker_id', 'proposal_id', 'state', 'actor', 'created_at', 'delivered_at', 'finished_at', 'limits')
    with closing(sqlite3.connect(str(path), timeout=10)) as db:
        db.execute('PRAGMA query_only=ON')
        rows = (db.execute(f"SELECT {','.join(fields)} FROM worker_limit_proposals ORDER BY worker_id").fetchall()
                if table_exists(db, 'worker_limit_proposals') else [])
    proposals = [dict(zip(fields, row)) for row in rows]
    for item in proposals:
        item['limits'] = json.loads(item['limits'])
    return {'observed_at': clock(), 'proposals': proposals}
