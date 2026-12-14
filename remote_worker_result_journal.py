"""Coordinator-owned crash-safe result staging; not a scheduler integration.

A validated result is staged exactly once. The caller must separately apply it
idempotently to the chess scheduler; this module does not claim that step.
"""
from contextlib import closing
import hashlib
import re
import json
import sqlite3
import time
from remote_worker_jobs import DurableWorkerJobs


# The J2 codec is evidence only. It cannot authorize execution, release
# a lease or commit a checkpoint.
_HISTORY_MAX_BYTES = 16384
_HISTORY_ADMISSION_KEYS = frozenset({
    'model_id', 'version_id', 'decision_id', 'scope', 'sha256', 'size_bytes',
    'source_path', 'repo_id', 'revision', 'license',
})


def _history_canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _history_digest(value):
    return hashlib.sha256(_history_canonical(value).encode('utf-8')).hexdigest()


def _is_digest(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _positive_id(value):
    return type(value) is int and value > 0


def _validate_history_payload(body):
    if type(body) is not dict or set(body) != {
        'schema_version', 'job_id', 'worker_id', 'admission', 'completion', 'checkpoint',
    } or type(body['schema_version']) is not int or body['schema_version'] != 1:
        raise ValueError('Invalid admission history contract')
    DurableWorkerJobs._id(body['job_id'])
    DurableWorkerJobs._id(body['worker_id'])
    admission = body['admission']
    if (type(admission) is not dict or set(admission) != _HISTORY_ADMISSION_KEYS
            or not all(_positive_id(admission[key]) for key in ('model_id', 'version_id', 'decision_id'))
            or admission['scope'] != 'PURE_AI' or not _is_digest(admission['sha256'])
            or type(admission['size_bytes']) is not int or admission['size_bytes'] < 4
            or not all(isinstance(admission[key], str) and admission[key].strip()
                       for key in ('source_path', 'repo_id', 'revision', 'license'))
            or not re.fullmatch(r'[a-f0-9]{40}', admission['revision'])):
        raise ValueError('Invalid historical admission identity')
    completion = body['completion']
    if (type(completion) is not dict or set(completion) != {'state', 'result_sha256'}
            or completion['state'] != 'applied' or not _is_digest(completion['result_sha256'])):
        raise ValueError('Invalid historical completion')
    checkpoint = body['checkpoint']
    if (type(checkpoint) is not dict or set(checkpoint) != {
            'tournament_id', 'pairing_id', 'ply', 'predecessor_sha256', 'successor_sha256',
        } or not all(_positive_id(checkpoint[key]) for key in ('tournament_id', 'pairing_id', 'ply'))
            or not all(_is_digest(checkpoint[key]) for key in ('predecessor_sha256', 'successor_sha256'))
            or checkpoint['predecessor_sha256'] == checkpoint['successor_sha256']):
        raise ValueError('Invalid historical checkpoint identity')


def _history_result_digest(result_json, job_id):
    # History retains only the minimal non-secret result projection.
    # This codec does not validate chess legality or prove finalization.
    try:
        result = json.loads(result_json)
    except (ValueError, TypeError) as exc:
        raise ValueError('Invalid historical result') from exc
    if (type(result) is not dict or set(result) != {'version', 'job_id', 'uci'}
            or type(result['version']) is not int or result['version'] != 1
            or result['job_id'] != job_id
            or not isinstance(result['uci'], str)
            or not re.fullmatch(r'[a-h][1-8][a-h][1-8][qrbn]?', result['uci'])
            or _history_canonical(result) != result_json):
        raise ValueError('Invalid historical result projection')
    return _history_digest(result)


def encode_assignment_admission_history(body):
    """Pure codec for an already qualified terminal record, not proof of it.

    The future coordinator integration must verify original admission,
    completion and checkpoint in its own transaction before using this codec.
    """
    _validate_history_payload(body)
    encoded = _history_canonical({**body, 'integrity_sha256': _history_digest(body)})
    if len(encoded.encode('utf-8')) > _HISTORY_MAX_BYTES:
        raise ValueError('Admission history too large')
    return encoded


def decode_assignment_admission_history(raw, *, job_id, worker_id, result_json, state):
    """Verify audit record integrity/row consistency, never authorize execution.

    NULL is legacy/absent evidence, not a valid historical decision. No
    current authority lookup, backfill, or database mutation is performed.
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw.encode('utf-8')) > _HISTORY_MAX_BYTES:
        raise ValueError('Invalid admission history encoding')
    try:
        record = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ValueError('Invalid admission history encoding') from exc
    if type(record) is not dict or 'integrity_sha256' not in record:
        raise ValueError('Invalid admission history envelope')
    body = {key: value for key, value in record.items() if key != 'integrity_sha256'}
    if encode_assignment_admission_history(body) != raw:
        raise ValueError('Admission history integrity mismatch')
    if (state != 'applied' or body['job_id'] != job_id or body['worker_id'] != worker_id
            or body['completion']['result_sha256'] != _history_result_digest(result_json, job_id)):
        raise ValueError('Admission history row mismatch')
    return record


class WorkerResultJournal(DurableWorkerJobs):
    def __init__(self, path, *, clock=time.time):
        super().__init__(path, clock=clock)
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self.ensure_schema_in_transaction(db)

    @staticmethod
    def ensure_schema_in_transaction(db):
        """Reuse the B9.4 schema on the existing coordinator connection."""
        if not db.in_transaction:
            raise ValueError('Journal schema requires an active transaction')
        db.execute('''CREATE TABLE IF NOT EXISTS worker_result_journal (
            job_id TEXT PRIMARY KEY, worker_id TEXT NOT NULL,
            result_json TEXT NOT NULL, state TEXT NOT NULL
            CHECK(state IN ('pending_application','applied')), created_at REAL NOT NULL)''')
        columns = {row[1]: row for row in db.execute('PRAGMA table_info(worker_result_journal)')}
        if 'admission_history_json' not in columns:
            db.execute('ALTER TABLE worker_result_journal ADD COLUMN admission_history_json TEXT')
        elif (columns['admission_history_json'][2].upper() != 'TEXT'
              or columns['admission_history_json'][3] != 0
              or columns['admission_history_json'][4] is not None
              or columns['admission_history_json'][5] != 0):
            raise ValueError('Incompatible admission history column')

    @staticmethod
    def read_admission_history_in_snapshot(db, job_id):
        """Read audit evidence on the caller's connection; no init or writes."""
        DurableWorkerJobs._id(job_id)
        if not db.in_transaction:
            raise ValueError('History read requires an active snapshot')
        row = db.execute(
            'SELECT worker_id,result_json,state,admission_history_json '
            'FROM worker_result_journal WHERE job_id=?', (job_id,),
        ).fetchone()
        if row is None:
            return None
        return decode_assignment_admission_history(
            row[3], job_id=job_id, worker_id=row[0], result_json=row[1], state=row[2],
        )

    def stage_validated(self, worker_id, job_id, result):
        """Only call after validating result against the assigned board/job.

        The safety transition and replayable result commit are one transaction.
        """
        self._id(worker_id)
        self._id(job_id)
        if not isinstance(result, dict) or result.get('job_id') != job_id:
            raise ValueError('Invalid validated result')
        payload = json.dumps(result, sort_keys=True, separators=(',', ':'), allow_nan=False)
        if len(payload) > 16384:
            raise ValueError('Result too large')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT worker_id, result_json FROM worker_result_journal WHERE job_id=?', (job_id,)).fetchone()
            if previous:
                if previous != (worker_id, payload):
                    raise ValueError('Conflicting result for job')
                return False
            now = self.clock()
            updated = db.execute('''UPDATE worker_job_safety SET job_id=NULL,
                state='idle_confirmed',deadline=NULL,updated_at=?
                WHERE worker_id=? AND job_id=? AND state='running' AND deadline>?''',
                (now, worker_id, job_id, now))
            if updated.rowcount != 1:
                raise ValueError('Missing, expired or non-running job')
            db.execute('''INSERT INTO worker_result_journal(job_id,worker_id,result_json,state,created_at) VALUES (?, ?, ?, 'pending_application', ?)''',
                       (job_id, worker_id, payload, now))
            return True

    def pending(self):
        with closing(self._db()) as db, db:
            rows = db.execute('''SELECT job_id,worker_id,result_json FROM worker_result_journal
                WHERE state='pending_application' ORDER BY created_at,job_id''').fetchall()
        return [(job, worker, json.loads(payload)) for job, worker, payload in rows]

    def apply_atomically(self, job_id, apply_in_transaction):
        """Apply staged result and acknowledge it in the same SQLite transaction.

        Callback receives (db, worker_id, result). It MUST use this connection
        for all durable scheduler updates and avoid external side effects.
        This adapter is not connected to the production tournament runner.
        """
        self._id(job_id)
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT worker_id,result_json,state FROM worker_result_journal WHERE job_id=?', (job_id,)).fetchone()
            if row is None:
                raise ValueError('Unknown staged result')
            worker_id, payload, state = row
            if state == 'applied':
                return False
            if state != 'pending_application':
                raise ValueError('Invalid result state')
            apply_in_transaction(db, worker_id, json.loads(payload))
            updated = db.execute("UPDATE worker_result_journal SET state='applied' WHERE job_id=? AND state='pending_application'", (job_id,))
            if updated.rowcount != 1:
                raise ValueError('Result application race')
            return True

    def apply_checkpoint_atomically(self, job_id, tournament_id, checkpoint, *, expected_sha256):
        """Checkpoint CAS + result acknowledgement; no live scheduler dispatch."""
        from tournament_checkpoint import save_in_transaction
        def apply(db, _worker_id, result):
            import chess
            import hashlib
            from remote_worker_protocol import validate_result
            row = db.execute('SELECT payload_json,sha256 FROM tournament_checkpoints WHERE tournament_id=?', (tournament_id,)).fetchone()
            if row is None or row[1] != expected_sha256 or hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
                raise ValueError('Checkpoint changed or corrupted')
            previous = json.loads(row[0])
            if previous.get('phase') != 'game' or checkpoint.get('phase') != 'game':
                raise ValueError('Not an active game checkpoint')
            if previous.get('pairing') != checkpoint.get('pairing') or previous.get('tournament_id') != tournament_id:
                raise ValueError('Pairing mismatch')
            old_moves = previous.get('moves')
            new_moves = checkpoint.get('moves')
            if not isinstance(old_moves, list) or not isinstance(new_moves, list) or len(new_moves) != len(old_moves) + 1 or new_moves[:-1] != old_moves:
                raise ValueError('Checkpoint must append exactly one move')
            from elimination_chess import checkpoint_board
            board = checkpoint_board(previous)
            if checkpoint.get('variant', 'standard') != previous.get('variant', 'standard'):
                raise ValueError('Checkpoint variant changed')
            move = validate_result(result, {'job_id': job_id}, board)
            if new_moves[-1].get('uci') != move.uci():
                raise ValueError('Move does not match validated result')
            board.push(move)
            if checkpoint.get('fen') != board.fen() or checkpoint.get('side_to_move') != ('white' if board.turn else 'black'):
                raise ValueError('Resulting board mismatch')
            save_in_transaction(db, tournament_id, checkpoint, expected_sha256=expected_sha256)
        return self.apply_atomically(job_id, apply)
