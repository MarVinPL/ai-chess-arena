"""Observational Worker update history (WorkerUpdateEvent, schema 1).

Events describe one APK update operation as reported by the Worker. They are
informational: they never authorize installation, release a hold, resume a job
or replace PendingHold/PendingInstall. A missing event is a gap, never success.
Only ``confirmed_after_restart`` backed by a Package Manager observation of the
target version code counts as a successful update.
"""
from contextlib import closing
import re
import sqlite3
import time
from pathlib import Path

from remote_worker_tokens import WorkerTokenStore

EVENT_MAX_AGE = 7 * 24 * 60 * 60
EVENT_RETENTION = 90 * 24 * 60 * 60
MAX_FUTURE_SKEW = 5 * 60
OPERATION_STALE_AFTER = 24 * 60 * 60
HISTORY_OPERATIONS_PER_WORKER = 20
MAX_EVENTS_PER_OPERATION = len(('download_started', 'downloaded', 'verified', 'awaiting_consent',
                                'install_submitted', 'terminal'))
IDENTIFIER = re.compile(r'[0-9a-f]{32}\Z')
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
EVENT_FIELDS = (
    'schema_version', 'event_id', 'operation_id', 'phase', 'previous_version_code',
    'target_version_code', 'release_identity', 'channel', 'outcome', 'reason_code',
    'evidence_kind', 'observed_at',
)
# Ordered, non-terminal phases. Each operation moves strictly forward.
PROGRESS_PHASES = ('download_started', 'downloaded', 'verified', 'awaiting_consent',
                   'install_submitted')
TERMINAL_OUTCOMES = {'confirmed_after_restart': 'succeeded', 'failed': 'failed',
                     'cancelled': 'cancelled'}
PHASE_RANK = {phase: rank for rank, phase in enumerate(PROGRESS_PHASES)}
PHASE_RANK.update({phase: len(PROGRESS_PHASES) for phase in TERMINAL_OUTCOMES})
REASON_CODES = {
    'failed': frozenset({'download_error', 'checksum_mismatch', 'signature_mismatch',
                         'package_mismatch', 'version_mismatch', 'system_rejected',
                         'storage_error', 'restart_mismatch', 'unknown'}),
    'cancelled': frozenset({'user_cancelled', 'consent_declined', 'superseded', 'unknown'}),
}
# Values that identify the operation. Once known they may not change.
IDENTITY_FIELDS = ('previous_version_code', 'target_version_code', 'release_identity', 'channel')
MAX_VERSION_CODE = 2**53 - 1


class UpdateEventConflict(ValueError):
    """The event changed on retry or does not continue its operation."""


def _prune(db, now):
    db.execute('''DELETE FROM worker_update_events WHERE rowid IN (
        SELECT rowid FROM worker_update_events WHERE received_at <= ?
        ORDER BY received_at LIMIT 256
    )''', (now - EVENT_RETENTION,))


def initialize_update_events(path, *, clock=time.time):
    WorkerTokenStore(path, clock=clock)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS worker_update_events (
            worker_id TEXT NOT NULL, event_id TEXT NOT NULL, schema_version INTEGER NOT NULL,
            operation_id TEXT NOT NULL, phase TEXT NOT NULL, phase_rank INTEGER NOT NULL,
            previous_version_code INTEGER, target_version_code INTEGER, release_identity TEXT,
            channel TEXT, outcome TEXT NOT NULL, reason_code TEXT, evidence_kind TEXT NOT NULL,
            observed_at INTEGER NOT NULL, received_at INTEGER NOT NULL,
            PRIMARY KEY (worker_id, event_id),
            UNIQUE (worker_id, operation_id, phase_rank)
        )''')
        db.execute('''CREATE INDEX IF NOT EXISTS worker_update_events_operation
                      ON worker_update_events (worker_id, operation_id, phase_rank)''')
        db.execute('''CREATE INDEX IF NOT EXISTS worker_update_events_retention
                      ON worker_update_events (received_at)''')
        _prune(db, int(clock()))


def _version_code(value):
    return value is None or (type(value) is int and 1 <= value <= MAX_VERSION_CODE)


def validate_event(event):
    if not isinstance(event, dict) or event.keys() != set(EVENT_FIELDS):
        raise ValueError('Unexpected update event fields')
    if type(event['schema_version']) is not int or event['schema_version'] != 1:
        raise ValueError('Unsupported update event schema')
    for field in ('event_id', 'operation_id'):
        if not isinstance(event[field], str) or not IDENTIFIER.fullmatch(event[field]):
            raise ValueError('Invalid update event identifier')
    if event['event_id'] == event['operation_id']:
        raise ValueError('Event and operation identifiers must differ')
    phase = event['phase']
    if phase not in PHASE_RANK:
        raise ValueError('Invalid update phase')
    if not _version_code(event['previous_version_code']) or not _version_code(event['target_version_code']):
        raise ValueError('Invalid version code')
    previous, target = event['previous_version_code'], event['target_version_code']
    if previous is not None and target is not None and target <= previous:
        raise ValueError('Target version code must be newer')
    identity = event['release_identity']
    if identity is not None and (not isinstance(identity, str) or not SHA256.fullmatch(identity)):
        raise ValueError('Invalid release identity')
    if event['channel'] not in (None, 'latest', 'pre-release'):
        raise ValueError('Invalid release channel')
    if event['evidence_kind'] not in ('declared', 'package_manager'):
        raise ValueError('Invalid evidence kind')
    if event['outcome'] != TERMINAL_OUTCOMES.get(phase, 'pending'):
        raise ValueError('Outcome does not match phase')
    reasons = REASON_CODES.get(phase)
    if (event['reason_code'] is None) != (reasons is None) or (
            reasons is not None and event['reason_code'] not in reasons):
        raise ValueError('Invalid reason code')
    if phase == 'confirmed_after_restart' and (
            event['evidence_kind'] != 'package_manager' or target is None):
        raise ValueError('Confirmation requires a Package Manager observation of the target')
    if type(event['observed_at']) is not int or not 1 <= event['observed_at'] < 2**63:
        raise ValueError('Invalid observation time')


_COLUMNS = ('schema_version, event_id, operation_id, phase, previous_version_code, '
            'target_version_code, release_identity, channel, outcome, reason_code, '
            'evidence_kind, observed_at')


def record_update_event(path, worker_id, token, event, *, admit_identity, clock=time.time):
    """Store one event; returns ('accepted' | 'duplicate', received_at)."""
    validate_event(event)
    values = tuple(event[field] for field in EVENT_FIELDS)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=clock):
            raise PermissionError('Worker authentication failed')
        admit_identity()
        now = int(clock())
        retained = now - EVENT_RETENTION
        previous = db.execute(f'''SELECT {_COLUMNS}, received_at FROM worker_update_events
                                  WHERE worker_id=? AND event_id=?''',
                              (worker_id, event['event_id'])).fetchone()
        if previous:
            if previous[-1] <= retained:
                raise UpdateEventConflict('Event identifier is outside retention')
            if previous[:-1] != values:
                raise UpdateEventConflict('Event ID already used for another observation')
            # A replay returns the original receipt and never refreshes state.
            return 'duplicate', previous[-1]
        if not now - EVENT_MAX_AGE < event['observed_at'] <= now + MAX_FUTURE_SKEW:
            raise UpdateEventConflict('Observation is outside the accepted time window')
        if db.execute('SELECT 1 FROM worker_update_events WHERE event_id=? AND worker_id<>?',
                      (event['event_id'], worker_id)).fetchone():
            raise UpdateEventConflict('Event identifier belongs to another Worker')
        if db.execute('''SELECT 1 FROM worker_update_events WHERE operation_id=? AND worker_id<>?''',
                      (event['operation_id'], worker_id)).fetchone():
            raise UpdateEventConflict('Operation identifier belongs to another Worker')
        rows = db.execute(f'''SELECT {_COLUMNS}, received_at FROM worker_update_events
                              WHERE worker_id=? AND operation_id=? ORDER BY phase_rank''',
                          (worker_id, event['operation_id'])).fetchall()
        if any(row[-1] <= retained for row in rows):
            raise UpdateEventConflict('Operation is outside retention')
        rank = PHASE_RANK[event['phase']]
        if rows:
            last = dict(zip(EVENT_FIELDS, rows[-1]))
            if last['phase'] in TERMINAL_OUTCOMES:
                raise UpdateEventConflict('Operation already finished')
            if rank <= PHASE_RANK[last['phase']]:
                raise UpdateEventConflict('Phase does not advance the operation')
            if event['observed_at'] < last['observed_at']:
                raise UpdateEventConflict('Observation is older than the operation state')
            known = {}
            for row in rows:
                for field, value in zip(EVENT_FIELDS, row):
                    if field in IDENTITY_FIELDS and value is not None:
                        known[field] = value
            for field, value in known.items():
                if event[field] != value:
                    raise UpdateEventConflict('Operation identity changed')
        db.execute(f'''INSERT INTO worker_update_events (
                    worker_id, {_COLUMNS}, phase_rank, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                   (worker_id, *values, rank, now))
        _prune(db, now)
    return 'accepted', now


def _operation_view(events, now):
    last = events[-1]
    phases = [event['phase'] for event in events]
    # Progress phases expected before (and including) the last reported one.
    expected = list(PROGRESS_PHASES[:PHASE_RANK[last['phase']] + 1])
    progressed = [phase for phase in phases if phase not in TERMINAL_OUTCOMES]
    if last['phase'] in TERMINAL_OUTCOMES:
        state = last['outcome']
        # Failure and cancellation may legitimately end an operation early.
        gap = last['phase'] == 'confirmed_after_restart' and progressed != expected
    else:
        state = 'unknown' if now - last['observed_at'] >= OPERATION_STALE_AFTER else 'in_progress'
        gap = progressed != expected
    identity = {}
    for event in events:
        for field in IDENTITY_FIELDS:
            if event[field] is not None:
                identity[field] = event[field]
    return {
        'operation_id': last['operation_id'],
        **{field: identity.get(field) for field in IDENTITY_FIELDS},
        'state': state,
        'last_phase': last['phase'],
        'reason_code': last['reason_code'],
        'gap': gap,
        'started_at': events[0]['observed_at'],
        'last_observed_at': last['observed_at'],
        'events': [{key: event[key] for key in (
            'event_id', 'phase', 'outcome', 'reason_code', 'evidence_kind',
            'observed_at', 'received_at')} for event in events],
    }


def update_history(path, *, clock=time.time, per_worker=HISTORY_OPERATIONS_PER_WORKER):
    """Recent operations per registered Worker, newest first, from one snapshot."""
    now = int(clock())
    uri = Path(path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        rows = db.execute(f'''SELECT e.worker_id, {", ".join("e." + c for c in _COLUMNS.split(", "))},
                    e.received_at,
                    MAX(e.observed_at) OVER (PARTITION BY e.worker_id, e.operation_id) AS operation_at
                FROM worker_tokens t JOIN worker_update_events e ON e.worker_id=t.worker_id
                WHERE e.received_at>?
                ORDER BY e.worker_id, operation_at DESC, e.operation_id, e.phase_rank''',
                          (now - EVENT_RETENTION,)).fetchall()
    workers = {}
    for row in rows:
        operations = workers.setdefault(row['worker_id'], {})
        if row['operation_id'] not in operations and len(operations) >= per_worker:
            continue
        operations.setdefault(row['operation_id'], []).append(dict(row))
    return {
        'observed_at': now,
        'workers': [
            {'worker_id': worker_id,
             'operations': [_operation_view(events, now) for events in operations.values()]}
            for worker_id, operations in workers.items()
        ],
    }
