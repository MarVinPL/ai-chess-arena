"""J2 foundation only: terminal evidence fixtures, never a live finalizer."""
import copy
import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
from remote_worker_inference_delivery import _capture_assignment_admission
from remote_worker_result_journal import (
    WorkerResultJournal, encode_assignment_admission_history,
    decode_assignment_admission_history,
)

WORKER = 'worker_history_fixture'
JOB = 'job_history_fixture'
DIGEST = 'a' * 64
RESULT = {'version': 1, 'job_id': JOB, 'uci': 'e2e4'}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@pytest.fixture
def history(tmp_path):
    path = tmp_path / 'synthetic.sqlite'
    seed_assignment_admission(path, DIGEST)
    journal = WorkerResultJournal(path, clock=lambda: 100)
    with closing(sqlite3.connect(path)) as db:
        db.execute('BEGIN')
        admission = json.loads(_capture_assignment_admission(
            db, **FIXTURE_SELECTOR, model_sha256=DIGEST))
    body = dict(schema_version=1, job_id=JOB, worker_id=WORKER,
                admission=admission,
                completion=dict(state='applied', result_sha256=digest(RESULT)),
                checkpoint=dict(tournament_id=1, pairing_id=2, ply=1,
                                predecessor_sha256='1'*64, successor_sha256='2'*64))
    return path, journal, body


def decode(raw, **overrides):
    args = dict(job_id=JOB, worker_id=WORKER, result_json=canonical(RESULT), state='applied')
    args.update(overrides)
    return decode_assignment_admission_history(raw, **args)


def fixture_terminal_record(db, raw, *, state='applied'):
    """Only simulate an already completed transaction; no production writer."""
    db.execute('''INSERT INTO worker_result_journal
        (job_id,worker_id,result_json,state,created_at,admission_history_json)
        VALUES(?,?,?,?,?,?)''', (JOB, WORKER, canonical(RESULT), state, 100, raw))


def test_history_codec_canonical_and_exact_identity(history):
    _, _, body = history
    before = copy.deepcopy(body)
    raw = encode_assignment_admission_history(body)
    assert raw == encode_assignment_admission_history(dict(reversed(list(body.items()))))
    assert decode(raw) == {**before, 'integrity_sha256': digest(before)}
    assert body == before


@pytest.mark.parametrize('field,value', [
    ('schema_version', True), ('schema_version', 2),
    ('job_id', ''), ('worker_id', None),
    ('extra', 'unexpected'),
])
def test_bad_envelope_is_rejected(history, field, value):
    _, _, body = history
    body[field] = value
    with pytest.raises(ValueError):
        encode_assignment_admission_history(body)


@pytest.mark.parametrize('field,value', [
    ('decision_id', True), ('model_id', 0), ('version_id', -1),
    ('scope', 'OTHER'), ('sha256', 'not-a-digest'), ('size_bytes', 3),
    ('revision', 'main'), ('license', ''), ('lease_token', 'synthetic-unexpected-field'),
])
def test_invalid_historical_identity_is_rejected(history, field, value):
    _, _, body = history
    body['admission'][field] = value
    with pytest.raises(ValueError):
        encode_assignment_admission_history(body)


@pytest.mark.parametrize('section,key,value', [
    ('completion','state','pending_application'),
    ('completion','result_sha256','bad'),
    ('checkpoint','ply',False),
    ('checkpoint','pairing_id',0),
    ('checkpoint','successor_sha256','1'*64),
    ('checkpoint','predecessor_sha256','bad'),
])
def test_invalid_terminal_identity_is_rejected(history, section, key, value):
    _, _, body = history
    body[section][key] = value
    with pytest.raises(ValueError):
        encode_assignment_admission_history(body)


@pytest.mark.parametrize('raw', ['', '{}', 'null', '[]', '{bad', 'x'*16385])
def test_malformed_or_oversized_storage_is_rejected(raw):
    with pytest.raises(ValueError):
        decode(raw)


def test_tamper_and_noncanonical_record_rejected(history):
    _, _, body = history
    raw = encode_assignment_admission_history(body)
    record = json.loads(raw)
    record['admission']['decision_id'] = 999
    with pytest.raises(ValueError):
        decode(canonical(record))
    with pytest.raises(ValueError):
        decode(' '+raw)


@pytest.mark.parametrize('overrides', [
    {'state':'pending_application'}, {'job_id':'job_other_fixture'},
    {'worker_id':'worker_other_fixture'},
    {'result_json':canonical({**RESULT,'uci':'d2d4'})},
    {'result_json':canonical({**RESULT,'lease_token':'synthetic-unexpected-field'})},
    {'result_json':json.dumps(RESULT)},
])
def test_terminal_record_cannot_be_substituted(history, overrides):
    _, _, body = history
    with pytest.raises(ValueError):
        decode(encode_assignment_admission_history(body), **overrides)


def test_additive_schema_preserves_old_rows_and_is_idempotent(tmp_path):
    path = tmp_path / 'legacy.sqlite'
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE worker_result_journal(
            job_id TEXT PRIMARY KEY,worker_id TEXT NOT NULL,result_json TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending_application','applied')),created_at REAL NOT NULL)""")
        db.execute('INSERT INTO worker_result_journal VALUES(?,?,?,?,?)',
                   (JOB, WORKER, canonical(RESULT), 'applied', 100))
    WorkerResultJournal(path)
    WorkerResultJournal(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT * FROM worker_result_journal').fetchall() == [
            (JOB, WORKER, canonical(RESULT), 'applied', 100.0, None)]
        assert [r[1] for r in db.execute('PRAGMA table_info(worker_result_journal)')].count(
            'admission_history_json') == 1
        db.execute('BEGIN')
        assert WorkerResultJournal.read_admission_history_in_snapshot(db, JOB) is None
        assert WorkerResultJournal.read_admission_history_in_snapshot(db, 'job_unknown_fixture') is None


def test_incompatible_history_column_is_not_rewritten(tmp_path):
    path = tmp_path / 'legacy.sqlite'
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE worker_result_journal(
            job_id TEXT PRIMARY KEY,worker_id TEXT NOT NULL,result_json TEXT NOT NULL,
            state TEXT NOT NULL,created_at REAL NOT NULL,admission_history_json INTEGER)""")
    with pytest.raises(ValueError, match='Incompatible'):
        WorkerResultJournal(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('PRAGMA table_info(worker_result_journal)').fetchall()[-1][2] == 'INTEGER'


def test_old_positional_writer_rejected_without_changing_rows(history):
    path, _, _ = history
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(sqlite3.OperationalError):
            db.execute('INSERT INTO worker_result_journal VALUES(?,?,?,?,?)',
                       (JOB, WORKER, canonical(RESULT), 'applied', 100))
        assert db.execute('SELECT COUNT(*) FROM worker_result_journal').fetchone() == (0,)


def test_legacy_named_writer_and_apply_keep_history_null(tmp_path):
    path = tmp_path / 'legacy.sqlite'
    journal = WorkerResultJournal(path, clock=lambda:100)
    journal.assign(WORKER, JOB, timeout_seconds=90)
    assert journal.stage_validated(WORKER, JOB, RESULT)
    assert journal.pending() == [(JOB, WORKER, RESULT)]
    assert journal.apply_atomically(JOB, lambda db, owner, result: None)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT state,admission_history_json FROM worker_result_journal').fetchone() == ('applied', None)


def test_history_read_requires_snapshot_and_is_nonmutating(history):
    path, _, body = history
    raw = encode_assignment_admission_history(body)
    with closing(sqlite3.connect(path)) as db, db:
        fixture_terminal_record(db, raw)
    # Retention survives restart and later policy changes, not reauthorization.
    WorkerResultJournal(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE model_admission_decisions SET status='revoked'")
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(ValueError, match='snapshot'):
            WorkerResultJournal.read_admission_history_in_snapshot(db, JOB)
        db.execute('BEGIN')
        before = db.total_changes
        assert WorkerResultJournal.read_admission_history_in_snapshot(db, JOB)['admission'] == body['admission']
        assert db.total_changes == before
        assert db.execute("SELECT status FROM model_admission_decisions").fetchone() == ('revoked',)
        assert db.execute('SELECT COUNT(*) FROM worker_job_safety').fetchone() == (0,)


def test_history_fixture_is_not_pending_or_reapplied(history):
    path, journal, body = history
    with closing(sqlite3.connect(path)) as db, db:
        fixture_terminal_record(db, encode_assignment_admission_history(body))
    assert journal.pending() == []
    assert not journal.apply_atomically(JOB, lambda *args: pytest.fail('history must never replay'))


def test_pending_history_is_invalid_on_audit_read(history):
    path, _, body = history
    with closing(sqlite3.connect(path)) as db, db:
        fixture_terminal_record(db, encode_assignment_admission_history(body), state='pending_application')
    with closing(sqlite3.connect(path)) as db:
        db.execute('BEGIN')
        with pytest.raises(ValueError):
            WorkerResultJournal.read_admission_history_in_snapshot(db, JOB)
        assert db.execute('SELECT state FROM worker_result_journal').fetchone() == ('pending_application',)


def test_rollback_of_synthetic_terminal_write_preserves_previous_state(history):
    path, _, body = history
    with closing(sqlite3.connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        fixture_terminal_record(db, encode_assignment_admission_history(body))
        db.rollback()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT COUNT(*) FROM worker_result_journal').fetchone() == (0,)
