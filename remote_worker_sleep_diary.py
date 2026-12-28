"""Diary of a sleeping phone (#1083): evidence for a later Doze diagnosis.

Two independent sources share one table. ``arena`` rows are silences that the
Arena itself noticed between two command polls. ``phone`` rows come from the
Worker app and say what Android was doing; they need the telemetry consent.
Nothing here influences jobs, leases or readiness.
"""
from contextlib import closing
import json
import sqlite3
import time

from remote_worker_assignment import table_exists
from remote_worker_tokens import WorkerTokenStore

# A healthy phone polls every 7-8 s and needs up to 29 s when the page hands over.
GAP_SECONDS = 45
KEEP_SECONDS = 30 * 86400
KEEP_ROWS = 6000
MAX_ENTRIES = 8
PHONE_KINDS = frozenset({
    'on', 'off', 'doze_on', 'doze_off', 'light_on', 'light_off', 'screen_on', 'screen_off',
    'power_on', 'power_off', 'tick', 'gap', 'step',
})
_FLAGS = ('doze', 'screen', 'power', 'exempt', 'saver')
# Extra numbers by kind: milliseconds, a count, or 0/1.
_EXTRA = {'gap': ('ms', 'asleep_ms', 'failed'), 'step': ('ms', 'asleep_ms', 'ok')}
_MAX_NUMBER = 40 * 86_400_000
_STARTED = time.time()


def ensure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS worker_sleep_diary (
        worker_id TEXT NOT NULL, source TEXT NOT NULL CHECK(source IN ('arena','phone')),
        at_ms INTEGER NOT NULL, kind TEXT NOT NULL, entry TEXT NOT NULL,
        PRIMARY KEY(worker_id,source,at_ms))''')


def _store(db, worker_id, source, at_ms, kind, entry):
    # A batch repeated after a lost answer changes nothing.
    db.execute('INSERT OR IGNORE INTO worker_sleep_diary VALUES (?,?,?,?,?)',
               (worker_id, source, at_ms, kind, json.dumps(entry, sort_keys=True, separators=(',', ':'))))


def _trim(db, worker_id, source, now):
    db.execute('DELETE FROM worker_sleep_diary WHERE at_ms<?', (int((now - KEEP_SECONDS) * 1000),))
    db.execute('''DELETE FROM worker_sleep_diary WHERE worker_id=? AND source=? AND at_ms<=(
        SELECT at_ms FROM worker_sleep_diary WHERE worker_id=? AND source=?
        ORDER BY at_ms DESC LIMIT 1 OFFSET ?)''', (worker_id, source, worker_id, source, KEEP_ROWS))


def note_contact(db, worker_id, now, *, started=None):
    """Before the poll time is overwritten: keep a silence that has just ended."""
    row = db.execute('SELECT seen_at FROM worker_remote_control WHERE worker_id=? AND allowed=1',
                     (worker_id,)).fetchone()
    if row is None or now - row[0] < GAP_SECONDS:
        return
    started = _STARTED if started is None else started
    _store(db, worker_id, 'arena', int(now * 1000), 'gap', {
        'ms': int((now - row[0]) * 1000),
        # The Arena was not listening for a part of it.
        'arena_restarted': row[0] < started,
    })
    _trim(db, worker_id, 'arena', now)


def _entry(value):
    """One phone row: (at_ms, kind, entry), or ValueError."""
    if not isinstance(value, dict) or not isinstance(value.get('kind'), str) or value['kind'] not in PHONE_KINDS:
        raise ValueError('Invalid diary entry')
    kind = value['kind']
    extra = _EXTRA.get(kind, ())
    if set(value) != {'at', 'kind', 'light', 'battery', *_FLAGS, *extra}:
        raise ValueError('Invalid diary entry')
    if any(type(value[name]) is not bool for name in _FLAGS):
        raise ValueError('Invalid diary flag')
    # Light Doze is readable from Android 13 on.
    if value['light'] is not None and type(value['light']) is not bool:
        raise ValueError('Invalid diary flag')
    battery = value['battery']
    if battery is not None and (type(battery) is not int or not 0 <= battery <= 100):
        raise ValueError('Invalid diary battery')
    if type(value['at']) is not int or not 0 < value['at'] < 2**53 or any(
            type(value[name]) is not int or not 0 <= value[name] <= _MAX_NUMBER for name in extra):
        raise ValueError('Invalid diary number')
    return value['at'], kind, {k: v for k, v in value.items() if k not in ('at', 'kind')}


class WorkerSleepDiary:
    def __init__(self, path, *, clock=time.time):
        self.path = str(path)
        self.clock = clock

    def record(self, worker_id, entries, *, machine_token):
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ENTRIES:
            raise ValueError('Invalid diary')
        rows = [_entry(entry) for entry in entries]
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, machine_token, clock=lambda: now):
                raise PermissionError('Worker authentication failed')
            if not table_exists(db, 'worker_telemetry_preferences') or not db.execute(
                    'SELECT 1 FROM worker_telemetry_preferences WHERE worker_id=? AND enabled=1',
                    (worker_id,)).fetchone():
                return {'state': 'disabled'}
            ensure(db)
            low, high = (now - KEEP_SECONDS) * 1000, (now + 300) * 1000
            for at_ms, kind, entry in rows:
                # A row with an impossible time is dropped, so it cannot block the rest.
                if low <= at_ms <= high:
                    _store(db, worker_id, 'phone', at_ms, kind, entry)
            _trim(db, worker_id, 'phone', now)
        return {'state': 'recorded'}


def purge(db, worker_id):
    """With the telemetry of a person who asks to delete it; the caller commits."""
    if table_exists(db, 'worker_sleep_diary'):
        db.execute("DELETE FROM worker_sleep_diary WHERE worker_id=? AND source='phone'", (worker_id,))
