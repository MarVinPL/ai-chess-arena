"""Display labels for Workers (#691): a human name stored next to, never instead of, the Worker identity.

The label is cosmetic: it never authorizes anything and the technical ``worker_id``
stays the only key used by tokens, heartbeats and jobs.
"""
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from pathlib import Path

MAX_LABEL = 40
_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')


class WorkerLabelRefused(Exception):
    def __init__(self, reason_code):
        super().__init__(reason_code)
        self.reason_code = reason_code


def normalize(label):
    """Trimmed NFC text of 1..40 printable characters, or '' to clear."""
    if not isinstance(label, str):
        raise WorkerLabelRefused('invalid')
    text = unicodedata.normalize('NFC', label).strip()
    if len(text) > MAX_LABEL or any(not ch.isprintable() for ch in text):
        raise WorkerLabelRefused('invalid')
    return text


def set_label(db_path, worker_id, label, actor):
    if not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id):
        raise WorkerLabelRefused('invalid')
    text = normalize(label)
    with closing(sqlite3.connect(str(db_path), timeout=5)) as db:
        db.execute('PRAGMA busy_timeout=5000')
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'worker_tokens' not in tables or db.execute(
                'SELECT 1 FROM worker_tokens WHERE worker_id=?', (worker_id,)).fetchone() is None:
            raise WorkerLabelRefused('unknown_worker')
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS worker_labels('
                   'worker_id TEXT PRIMARY KEY, label TEXT NOT NULL, updated_at INTEGER NOT NULL, '
                   'updated_by TEXT NOT NULL)')
        if text:
            db.execute('INSERT INTO worker_labels(worker_id,label,updated_at,updated_by) VALUES(?,?,?,?) '
                       'ON CONFLICT(worker_id) DO UPDATE SET label=excluded.label, '
                       'updated_at=excluded.updated_at, updated_by=excluded.updated_by',
                       (worker_id, text, int(time.time()), str(actor)[:128]))
        else:
            db.execute('DELETE FROM worker_labels WHERE worker_id=?', (worker_id,))
        db.commit()
    return text


def set_hidden(db_path, worker_id, hidden, actor):
    """Hide or show one existing Worker in the panel list. Cosmetic and reversible: the credential,
    heartbeats and jobs are untouched and the Worker keeps working. Table created on first use."""
    if not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id) or type(hidden) is not bool:
        raise WorkerLabelRefused('invalid')
    with closing(sqlite3.connect(str(db_path), timeout=5)) as db:
        db.execute('PRAGMA busy_timeout=5000')
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'worker_tokens' not in tables or db.execute(
                'SELECT 1 FROM worker_tokens WHERE worker_id=?', (worker_id,)).fetchone() is None:
            raise WorkerLabelRefused('unknown_worker')
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS worker_hidden('
                   'worker_id TEXT PRIMARY KEY, hidden_at INTEGER NOT NULL, hidden_by TEXT NOT NULL)')
        if hidden:
            db.execute('INSERT OR IGNORE INTO worker_hidden(worker_id,hidden_at,hidden_by) VALUES(?,?,?)',
                       (worker_id, int(time.time()), str(actor)[:128]))
        else:
            db.execute('DELETE FROM worker_hidden WHERE worker_id=?', (worker_id,))
        db.commit()
    return hidden


def read_hidden(db_path):
    """Set of hidden worker ids; empty when the table does not exist yet. Read-only."""
    uri = Path(db_path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_hidden'").fetchone() is None:
            return set()
        return {row[0] for row in db.execute('SELECT worker_id FROM worker_hidden')}


def read_labels(db_path):
    """{worker_id: label}; empty when the table does not exist yet. Read-only."""
    uri = Path(db_path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_labels'").fetchone() is None:
            return {}
        return dict(db.execute('SELECT worker_id, label FROM worker_labels'))
