"""Observational Worker version reports stored in the Arena database."""
from contextlib import closing
import re
import sqlite3
import time
from pathlib import Path

from remote_worker_tokens import WorkerTokenStore

REPORT_MAX_AGE = 24 * 60 * 60
REPORT_RETENTION = 90 * REPORT_MAX_AGE
MAX_FUTURE_SKEW = 5 * 60
REPORT_ID = re.compile(r'[0-9a-f]{32}\Z')
APP_VERSION = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?\Z')
REPORT_FIELDS = (
    'schema_version', 'report_id', 'app_version', 'installed_version_code',
    'selected_channel', 'protocol_version', 'evidence_kind', 'observed_at',
)


class VersionReportConflict(ValueError):
    """The report changed on retry or would replace a newer observation."""


def _prune(db, now):
    db.execute('''DELETE FROM worker_version_reports WHERE rowid IN (
        SELECT rowid FROM worker_version_reports WHERE received_at <= ?
        ORDER BY received_at LIMIT 128
    )''', (now - REPORT_RETENTION,))


def initialize_version_reports(path, *, clock=time.time):
    WorkerTokenStore(path, clock=clock)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS worker_version_reports (
            worker_id TEXT NOT NULL, report_id TEXT NOT NULL, schema_version INTEGER NOT NULL,
            app_version TEXT NOT NULL, installed_version_code INTEGER, selected_channel TEXT,
            protocol_version INTEGER, evidence_kind TEXT NOT NULL, observed_at INTEGER NOT NULL,
            received_at INTEGER NOT NULL, PRIMARY KEY (worker_id, report_id)
        )''')
        db.execute('''CREATE INDEX IF NOT EXISTS worker_version_reports_latest
                      ON worker_version_reports (worker_id, observed_at DESC)''')
        db.execute('''CREATE INDEX IF NOT EXISTS worker_version_reports_retention
                      ON worker_version_reports (received_at)''')
        _prune(db, int(clock()))


def _validate(report):
    if not isinstance(report, dict) or report.keys() != set(REPORT_FIELDS):
        raise ValueError('Unexpected version report fields')
    if type(report['schema_version']) is not int or report['schema_version'] != 1:
        raise ValueError('Unsupported version report schema')
    report_id, app_version = report['report_id'], report['app_version']
    if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id):
        raise ValueError('Invalid report ID')
    if not isinstance(app_version, str) or len(app_version) > 64 or not APP_VERSION.fullmatch(app_version):
        raise ValueError('Invalid app version')
    for field, maximum in (('installed_version_code', 2**53 - 1), ('protocol_version', 65535)):
        value = report[field]
        if value is not None and (type(value) is not int or not 1 <= value <= maximum):
            raise ValueError('Invalid version number')
    if report['selected_channel'] not in (None, 'latest', 'pre-release'):
        raise ValueError('Invalid release channel')
    if report['evidence_kind'] not in ('declared', 'package_manager'):
        raise ValueError('Invalid evidence kind')
    if report['evidence_kind'] == 'package_manager' and report['installed_version_code'] is None:
        raise ValueError('Package Manager observation requires a version code')
    if type(report['observed_at']) is not int or not 1 <= report['observed_at'] < 2**63:
        raise ValueError('Invalid observation time')


def record_version_report(path, worker_id, token, report, *, admit_identity, clock=time.time):
    _validate(report)
    values = tuple(report[field] for field in REPORT_FIELDS)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=clock):
            raise PermissionError('Worker authentication failed')
        admit_identity()
        now = int(clock())
        observed_at = report['observed_at']
        previous = db.execute('''SELECT schema_version, report_id, app_version,
                    installed_version_code, selected_channel, protocol_version, evidence_kind, observed_at,
                    received_at FROM worker_version_reports WHERE worker_id=? AND report_id=?''',
                              (worker_id, report['report_id'])).fetchone()
        if previous and previous[-1] > now - REPORT_RETENTION:
            if previous[:-1] != values:
                raise VersionReportConflict('Report ID already used for another observation')
            return 'duplicate', previous[-1]
        if not now - REPORT_MAX_AGE < observed_at <= now + MAX_FUTURE_SKEW:
            raise VersionReportConflict('Observation is outside the accepted time window')
        latest = db.execute('''SELECT observed_at FROM worker_version_reports
                               WHERE worker_id=? AND received_at>? ORDER BY observed_at DESC LIMIT 1''',
                            (worker_id, now - REPORT_RETENTION)).fetchone()
        if latest and observed_at <= latest[0]:
            raise VersionReportConflict('Observation is not newer')
        if previous:
            raise VersionReportConflict('Report identifier is outside retention')
        db.execute('''INSERT INTO worker_version_reports (
                    worker_id, schema_version, report_id, app_version, installed_version_code,
                    selected_channel, protocol_version, evidence_kind, observed_at, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (worker_id, *values, now))
        _prune(db, now)
    return 'accepted', now


def latest_version_reports(path, *, clock=time.time):
    now = int(clock())
    uri = Path(path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        rows = db.execute('''SELECT r.worker_id, r.schema_version, r.report_id, r.app_version,
                    r.installed_version_code, r.selected_channel, r.protocol_version, r.evidence_kind,
                    r.observed_at, r.received_at
                FROM worker_tokens t JOIN worker_version_reports r
                    ON r.worker_id=t.worker_id AND r.report_id=(
                        SELECT report_id FROM worker_version_reports
                        WHERE worker_id=t.worker_id AND received_at>?
                        ORDER BY observed_at DESC LIMIT 1
                    )
                ORDER BY r.worker_id''', (now - REPORT_RETENTION,)).fetchall()
    return {
        'observed_at': now,
        'versions': [dict(row, installed_release_identity=None,
                          stale=now - row['observed_at'] >= REPORT_MAX_AGE) for row in rows],
    }
