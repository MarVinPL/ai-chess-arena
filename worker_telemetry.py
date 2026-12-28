"""Opt-in Android observations in the Arena database, separate from job state."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import math
import re
import secrets
import sqlite3
import time

from remote_worker_tokens import WorkerTokenStore


STREAMS = {'profile', 'resources'}
HEX = re.compile(r'[0-9a-f]{32}')
WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}')
HOUR_MS = 3_600_000
RESOURCE_LIMITS = {
    'sample_window_ms': 120_000,
    'system_ram_available_bytes': 2**60,
    'process_pss_bytes': 2**60,
    'system_cpu_busy_percent': 100,
    'process_cpu_percent_of_one_core': 102_400,
    'app_storage_available_bytes': 2**60,
    'swap_total_bytes': 2**60,
    'swap_free_bytes': 2**60,
    'battery_percent': 100,
    'thermal_status': 6,
}
PERCENT_FIELDS = {'system_cpu_busy_percent', 'process_cpu_percent_of_one_core'}
# Ranges accepted from a phone, the same as in the Android app. Headroom 1.0 is
# Android's severe throttling threshold and may be exceeded.
THERMAL_READINGS = {'battery_temperature_c': (-40, 120), 'thermal_headroom': (0, 10)}
PROFILE_DECLARED = {
    'manufacturer', 'model', 'soc_manufacturer', 'soc_model', 'android_release',
    'android_api', 'supported_abis', 'vulkan_advertised',
}
PROFILE_DETECTED = {'process_logical_processors', 'cpu_features', 'kernel_memory_total_bytes', 'gpu_model'}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _exact_subset(value, allowed):
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ValueError('Invalid telemetry payload')


def _integer(value, limit):
    if type(value) is not int or not 0 <= value <= limit:
        raise ValueError('Invalid telemetry integer')
    return value


def _flag(value):
    if type(value) is not bool:
        raise ValueError('Invalid telemetry flag')
    return value


def _text(value):
    if (not isinstance(value, str) or not 1 <= len(value.encode('utf-8')) <= 96
            or not value.isprintable() or not value.strip()):
        raise ValueError('Invalid telemetry text')
    return value


def _text_list(items):
    if not isinstance(items, list) or len(items) > 16:
        raise ValueError('Invalid telemetry list')
    return [_text(item) for item in items]


def resource_sample_window(sample):
    """Return the inclusive resource freshness window for a snapshot view."""
    if not isinstance(sample, dict) or not isinstance(sample.get('payload'), dict):
        return None
    observed, received = sample.get('observed_at_ms'), sample.get('received_at_ms')
    if type(observed) is not int or type(received) is not int:
        return None
    freshness = 15_000 if sample['payload'].get('active') is True else 60_000
    start = min(observed, received)
    return start, start + freshness


def resource_sample_is_fresh(sample, now_ms):
    window = resource_sample_window(sample)
    return window is not None and window[0] <= now_ms <= window[1]


def _resource_values(payload):
    _exact_subset(payload, RESOURCE_LIMITS.keys() | THERMAL_READINGS.keys() | {'charging', 'active'})
    values = {}
    for field, value in payload.items():
        if value is None:
            values[field] = None
        elif field in ('charging', 'active'):
            values[field] = _flag(value)
        elif field in THERMAL_READINGS:
            low, high = THERMAL_READINGS[field]
            if type(value) not in (int, float) or not low <= value <= high:
                raise ValueError('Invalid telemetry temperature')
            values[field] = float(value)
        elif field in PERCENT_FIELDS:
            if type(value) not in (int, float) or not 0 <= value <= RESOURCE_LIMITS[field] or not math.isfinite(value):
                raise ValueError('Invalid telemetry utilization')
            values[field] = float(value)
        else:
            values[field] = _integer(value, RESOURCE_LIMITS[field])
    swap_free, swap_total = values.get('swap_free_bytes'), values.get('swap_total_bytes')
    if swap_free is not None and swap_total is not None and swap_free > swap_total:
        raise ValueError('Inconsistent SWAP sample')
    return values


def _profile_values(payload):
    _exact_subset(payload, {'declared', 'detected'})
    if payload.keys() != {'declared', 'detected'}:
        raise ValueError('Incomplete hardware profile')
    declared, detected = payload['declared'], payload['detected']
    _exact_subset(declared, PROFILE_DECLARED)
    _exact_subset(detected, PROFILE_DETECTED)
    validators = {
        'android_api': lambda value: _integer(value, 1024),
        'supported_abis': _text_list,
        'vulkan_advertised': _flag,
        'cpu_features': _text_list,
        'process_logical_processors': lambda value: _integer(value, 1024),
        'kernel_memory_total_bytes': lambda value: _integer(value, 2**60),
    }
    return {section: {
        key: None if value is None else validators.get(key, _text)(value)
        for key, value in fields.items()
    } for section, fields in payload.items()}



class TelemetryConflict(ValueError):
    """Stale consent generation or incompatible report identity."""


class TelemetryConsentDenied(PermissionError):
    """Authenticated Worker has no current consent for this report."""


def invalidate_consent_in_transaction(db, worker_id):
    """Fence telemetry on token replacement/revocation in the caller's write transaction.

    Token-only databases need no telemetry schema. Never create or purge it here.
    """
    if not db.in_transaction:
        raise ValueError('Telemetry invalidation requires a transaction')
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_telemetry_preferences'").fetchone():
        return
    row = db.execute('SELECT enabled FROM worker_telemetry_preferences WHERE worker_id=?', (worker_id,)).fetchone()
    if row and row[0]:
        db.execute('UPDATE worker_telemetry_preferences SET epoch=?, enabled=0 WHERE worker_id=?',
                   (secrets.token_hex(16), worker_id))
        for table in ('worker_telemetry_cursors', 'worker_telemetry_receipts'):
            db.execute(f'DELETE FROM {table} WHERE worker_id=?', (worker_id,))


@dataclass(frozen=True)
class TelemetryReport:
    schema_version: int
    worker_id: str
    consent_epoch: str
    stream_kind: str
    sequence: int
    sample_id: str
    observed_at_ms: int
    payload: dict

    def canonical(self):
        if (type(self.schema_version) is not int or self.schema_version != 1
                or not isinstance(self.stream_kind, str) or self.stream_kind not in STREAMS):
            raise ValueError('Unsupported telemetry schema')
        if not isinstance(self.worker_id, str) or not WORKER.fullmatch(self.worker_id):
            raise ValueError('Invalid telemetry worker')
        for identity in (self.consent_epoch, self.sample_id):
            if not isinstance(identity, str) or not HEX.fullmatch(identity):
                raise ValueError('Invalid telemetry identity')
        if not _integer(self.sequence, 2**63-1) or not _integer(self.observed_at_ms, 2**63-1):
            raise ValueError('Invalid telemetry sequence or timestamp')
        values = _profile_values(self.payload) if self.stream_kind == 'profile' else _resource_values(self.payload)
        canonical = _json(values)
        if len(canonical.encode('utf-8')) > 1400:
            raise ValueError('Telemetry payload exceeds storage limit')
        digest = hashlib.sha256(_json([
            self.schema_version, self.worker_id, self.consent_epoch, self.stream_kind,
            self.sequence, self.sample_id, self.observed_at_ms, values,
        ]).encode()).hexdigest()
        return canonical, digest


class WorkerTelemetryStore:
    def __init__(self, path, *, clock=time.time, raw_hours=24, aggregate_days=30,
                 raw_limit=6000, receipt_limit=128):
        self.path = path
        self.clock = clock
        self.raw_ms = _integer(raw_hours, 24) * HOUR_MS
        self.aggregate_ms = _integer(aggregate_days, 30) * 24 * HOUR_MS
        self.raw_limit = _integer(raw_limit, 6000)
        self.receipt_limit = _integer(receipt_limit, 128)
        if not all((self.raw_ms, self.aggregate_ms, self.raw_limit, self.receipt_limit)):
            raise ValueError('Telemetry retention must be positive')

    @contextmanager
    def _db(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()

    def ensure_schema(self):
        with self._db(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS worker_telemetry_preferences(
                worker_id TEXT PRIMARY KEY, epoch TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1))
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_telemetry_cursors(
                worker_id TEXT NOT NULL, epoch TEXT NOT NULL, kind TEXT NOT NULL, high_water INTEGER NOT NULL,
                PRIMARY KEY(worker_id, epoch, kind)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_telemetry_receipts(
                worker_id TEXT NOT NULL, epoch TEXT NOT NULL, kind TEXT NOT NULL, sequence INTEGER NOT NULL,
                sample_id TEXT NOT NULL, digest TEXT NOT NULL, received_at_ms INTEGER NOT NULL,
                PRIMARY KEY(worker_id, epoch, kind, sequence), UNIQUE(worker_id, epoch, kind, sample_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_telemetry_profiles(
                worker_id TEXT PRIMARY KEY, epoch TEXT NOT NULL, sequence INTEGER NOT NULL,
                sample_id TEXT NOT NULL, observed_at_ms INTEGER NOT NULL, received_at_ms INTEGER NOT NULL, payload TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_telemetry_samples(
                worker_id TEXT NOT NULL, epoch TEXT NOT NULL, sequence INTEGER NOT NULL,
                sample_id TEXT NOT NULL, observed_at_ms INTEGER NOT NULL, received_at_ms INTEGER NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(worker_id, epoch, sequence)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_telemetry_aggregates(
                worker_id TEXT NOT NULL, epoch TEXT NOT NULL, hour_ms INTEGER NOT NULL, counters TEXT NOT NULL,
                PRIMARY KEY(worker_id, epoch, hour_ms)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS worker_sample_retention ON worker_telemetry_samples(received_at_ms)")
            db.execute("CREATE INDEX IF NOT EXISTS worker_aggregate_retention ON worker_telemetry_aggregates(hour_ms)")
            db.execute("CREATE INDEX IF NOT EXISTS worker_receipt_retention ON worker_telemetry_receipts(received_at_ms)")
            db.execute("""CREATE INDEX IF NOT EXISTS worker_sample_quota
                ON worker_telemetry_samples(worker_id,received_at_ms DESC)""")
            db.execute("""CREATE INDEX IF NOT EXISTS worker_aggregate_quota
                ON worker_telemetry_aggregates(worker_id,hour_ms DESC)""")

    def _authorize(self, db, worker_id, token, now):
        if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now / 1000):
            raise PermissionError('Worker token rejected')

    def consent(self, worker_id, token):
        with self._db() as db:
            db.execute('BEGIN')
            self._authorize(db, worker_id, token, int(self.clock() * 1000))
            row = db.execute(
                'SELECT epoch,enabled FROM worker_telemetry_preferences WHERE worker_id=?', (worker_id,)
            ).fetchone()
            return {'enabled': bool(row and row['enabled']), 'consent_epoch': row['epoch'] if row else None}

    def set_consent(self, worker_id, token, *, enabled, expected_epoch=None, purge=False):
        _flag(enabled)
        _flag(purge)
        if enabled and purge:
            raise ValueError('Disable telemetry before deleting samples')
        if expected_epoch is not None and (
            not isinstance(expected_epoch, str) or not HEX.fullmatch(expected_epoch)
        ):
            raise ValueError('Invalid expected consent epoch')
        with self._db(write=True) as db:
            self._authorize(db, worker_id, token, int(self.clock() * 1000))
            previous = db.execute(
                'SELECT epoch,enabled FROM worker_telemetry_preferences WHERE worker_id=?', (worker_id,)
            ).fetchone()
            previous_epoch = previous['epoch'] if previous else None
            unchanged = previous is not None and bool(previous['enabled']) == enabled
            if expected_epoch != previous_epoch:
                raise TelemetryConflict('Telemetry consent has changed')
            epoch = previous_epoch if unchanged else secrets.token_hex(16)
            db.execute("""INSERT INTO worker_telemetry_preferences VALUES(?,?,?)
                ON CONFLICT(worker_id) DO UPDATE SET epoch=excluded.epoch, enabled=excluded.enabled
            """, (worker_id, epoch, enabled))
            if previous and not enabled:
                for table in ('worker_telemetry_cursors', 'worker_telemetry_receipts'):
                    db.execute(f'DELETE FROM {table} WHERE worker_id=?', (worker_id,))
            if purge:
                for table in ('worker_telemetry_profiles','worker_telemetry_samples','worker_telemetry_aggregates'):
                    db.execute(f'DELETE FROM {table} WHERE worker_id=?', (worker_id,))
                from remote_worker_sleep_diary import purge as purge_sleep_diary
                purge_sleep_diary(db, worker_id)
            return {'enabled': enabled, 'consent_epoch': epoch}

    def _aggregate(self, db, worker_id, epoch, received_at, fields):
        hour = (received_at // HOUR_MS) * HOUR_MS
        existing = db.execute("""SELECT counters FROM worker_telemetry_aggregates
            WHERE worker_id=? AND epoch=? AND hour_ms=?""", (worker_id, epoch, hour)).fetchone()
        counters = json.loads(existing['counters']) if existing else {}
        for key, value in fields.items():
            if type(value) not in (int, float) or key == 'sample_window_ms':
                continue
            counter = counters.setdefault(key, {'count': 0, 'sum': 0, 'min': value, 'max': value})
            counter['count'] += 1
            counter['sum'] += value
            counter['min'] = min(counter['min'], value)
            counter['max'] = max(counter['max'], value)
        db.execute("""INSERT INTO worker_telemetry_aggregates VALUES(?,?,?,?)
            ON CONFLICT(worker_id,epoch,hour_ms) DO UPDATE SET counters=excluded.counters
        """, (worker_id, epoch, hour, _json(counters)))

    def record(self, report: TelemetryReport, token):
        payload, digest = report.canonical()
        key = (report.worker_id, report.consent_epoch, report.stream_kind)
        with self._db(write=True) as db:
            now = int(self.clock() * 1000)
            self._authorize(db, report.worker_id, token, now)
            preference = db.execute("""SELECT 1 FROM worker_telemetry_preferences
                WHERE worker_id=? AND epoch=? AND enabled=1""", key[:2]).fetchone()
            if not preference:
                raise TelemetryConsentDenied('Telemetry consent unavailable')
            receipts = db.execute("""SELECT sequence,sample_id,digest,received_at_ms FROM worker_telemetry_receipts
                WHERE worker_id=? AND epoch=? AND kind=? AND (sequence=? OR sample_id=?)
            """, (*key, report.sequence, report.sample_id)).fetchall()
            if receipts:
                if (len(receipts) == 1 and receipts[0]['digest'] == digest
                        and receipts[0]['received_at_ms'] >= now - self.raw_ms):
                    return {'sample_id': report.sample_id, 'received_at_ms': receipts[0]['received_at_ms']}
                raise TelemetryConflict('Conflicting telemetry identity')
            high = db.execute("""SELECT high_water FROM worker_telemetry_cursors
                WHERE worker_id=? AND epoch=? AND kind=?""", key).fetchone()
            if high and report.sequence <= high['high_water']:
                raise TelemetryConflict('Telemetry replay outside receipt window')
            if not now - self.raw_ms <= report.observed_at_ms <= now + 300_000:
                raise ValueError('Observation outside accepted time window')

            values = (*key[:2], report.sequence, report.sample_id, report.observed_at_ms, now, payload)
            if report.stream_kind == 'profile':
                db.execute("""INSERT INTO worker_telemetry_profiles VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(worker_id) DO UPDATE SET epoch=excluded.epoch, sequence=excluded.sequence,
                        sample_id=excluded.sample_id, observed_at_ms=excluded.observed_at_ms,
                        received_at_ms=excluded.received_at_ms, payload=excluded.payload
                """, values)
            else:
                db.execute('INSERT INTO worker_telemetry_samples VALUES(?,?,?,?,?,?,?)', values)
                self._aggregate(db, key[0], key[1], now, json.loads(payload))
                db.execute("""DELETE FROM worker_telemetry_aggregates WHERE rowid IN(
                    SELECT rowid FROM worker_telemetry_aggregates WHERE worker_id=?
                    ORDER BY hour_ms DESC, rowid DESC LIMIT -1 OFFSET ?
                )""", (key[0], self.aggregate_ms // HOUR_MS + 1))
                db.execute("""DELETE FROM worker_telemetry_samples WHERE rowid IN(
                    SELECT rowid FROM worker_telemetry_samples WHERE worker_id=?
                    ORDER BY received_at_ms DESC, rowid DESC LIMIT -1 OFFSET ?
                )""", (key[0], self.raw_limit))
            db.execute("""INSERT INTO worker_telemetry_cursors VALUES(?,?,?,?)
                ON CONFLICT(worker_id,epoch,kind) DO UPDATE SET high_water=excluded.high_water
            """, (*key, report.sequence))
            db.execute('INSERT INTO worker_telemetry_receipts VALUES(?,?,?,?,?,?,?)',
                       (*key, report.sequence, report.sample_id, digest, now))
            db.execute("""DELETE FROM worker_telemetry_receipts WHERE rowid IN(
                SELECT rowid FROM worker_telemetry_receipts WHERE worker_id=? AND epoch=? AND kind=?
                ORDER BY sequence DESC LIMIT -1 OFFSET ?
            )""", (*key, self.receipt_limit))
            return {'sample_id': report.sample_id, 'received_at_ms': now}

    def cleanup(self, limit=1000):
        if not _integer(limit, 1000):
            raise ValueError('Cleanup batch must be positive')
        with self._db(write=True) as db:
            now = int(self.clock() * 1000)
            for table, field, cutoff in (
                ('worker_telemetry_samples','received_at_ms',now-self.raw_ms),
                ('worker_telemetry_receipts','received_at_ms',now-self.raw_ms),
                ('worker_telemetry_aggregates','hour_ms',now-self.aggregate_ms-HOUR_MS+1),
            ):
                db.execute(f"""DELETE FROM {table} WHERE rowid IN(
                    SELECT rowid FROM {table} WHERE {field} < ? ORDER BY {field} LIMIT ?
                )""", (cutoff, limit))

    def aggregate_history(self, worker_id, *, limit=48):
        if not _integer(limit, 721):
            raise ValueError('History page must be positive')
        cutoff = int(self.clock() * 1000) - self.aggregate_ms - HOUR_MS
        with self._db() as db:
            rows = db.execute("""SELECT a.hour_ms,a.counters
                FROM worker_telemetry_aggregates a
                JOIN worker_telemetry_preferences p ON p.worker_id=a.worker_id AND p.epoch=a.epoch AND p.enabled=1
                WHERE a.worker_id=? AND a.hour_ms>? ORDER BY a.hour_ms DESC LIMIT ?
            """, (worker_id, cutoff, limit)).fetchall()
        return [{'hour_ms': row['hour_ms'], 'counters': json.loads(row['counters'])} for row in rows]

    def snapshot(self, worker_id):
        """Trusted WWW use after session authorization; no credential material."""
        with self._db() as db:
            db.execute('BEGIN')
            return self.snapshot_in_transaction(db, worker_id)

    def snapshot_in_transaction(self, db, worker_id, *, now_ms=None):
        """Include telemetry in a caller-owned consistent Arena snapshot."""
        if not db.in_transaction:
            raise ValueError('Telemetry snapshot requires an active database transaction')
        now = int(self.clock() * 1000) if now_ms is None else now_ms
        if type(now) is not int or now < 0:
            raise ValueError('Invalid telemetry snapshot time')
        # A caller-owned transaction may use tuple rows (assignment guards).
        # Do not change the connection-wide row factory.
        cursor = db.cursor()
        cursor.row_factory = sqlite3.Row
        result = {'enabled': False, 'profile': None, 'resources': None}
        preference = cursor.execute("""SELECT epoch FROM worker_telemetry_preferences
            WHERE worker_id=? AND enabled=1""", (worker_id,)).fetchone()
        if not preference:
            return result
        result['enabled'] = True
        for key, table in (
            ('profile','worker_telemetry_profiles'), ('resources','worker_telemetry_samples'),
        ):
            row = cursor.execute(f"""SELECT sequence,sample_id,observed_at_ms,received_at_ms,payload
                FROM {table} WHERE worker_id=? AND epoch=? ORDER BY sequence DESC LIMIT 1
            """, (worker_id, preference['epoch'])).fetchone()
            if row is None or (key == 'resources' and row['received_at_ms'] < now - self.raw_ms):
                continue
            view = dict(row)
            view['payload'] = json.loads(view['payload'])
            if key == 'resources':
                view['fresh'] = resource_sample_is_fresh(view, now)
            result[key] = view
        return result
