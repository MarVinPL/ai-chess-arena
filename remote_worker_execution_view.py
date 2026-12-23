"""Read-only view of the phone job the running tournament is waiting for (#359).

The coordinator process remembers which exact job it handed out; every stage is
then read from the durable Worker tables. The view never assigns, stops,
acknowledges or releases anything, and it never exposes a lease or a token.
Missing or contradictory evidence is UNKNOWN, never a guess. The phone does not
report the start of inference, so no stage here claims it.
"""
from contextlib import closing
import math
import sqlite3
import threading
import time

from remote_worker_registry import _last_signal, _presence
from remote_worker_result_journal import WorkerResultJournal

# Live stages after which the tournament no longer waits for a phone move.
_ENDED_STAGES = frozenset({
    'idle', 'stopped', 'completed', 'error', 'failed', 'blocked',
    'game_failed', 'game_finished', 'game_adjudicated',
})


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",
                      (name,)).fetchone() is not None


def _row(db, table, sql, args):
    return db.execute(sql, args).fetchone() if _table(db, table) else None


def _time(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


class RemoteExecutionView:
    """One tournament runs at a time, so one job context is enough."""

    def __init__(self, *, clock=time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._tournament_id = None
        self._job = None
        # Newest job fetched by each authenticated phone. Kept apart from the
        # job context because a phone may poll before the tournament thread
        # reports the assignment.
        self._deliveries = {}

    def begin_tournament(self, tournament_id, *, remote):
        """Forget the previous run; remote=False means the VPS plays."""
        with self._lock:
            self._tournament_id = tournament_id if remote else None
            self._job = None

    def is_remote(self, tournament_id):
        with self._lock:
            return tournament_id is not None and self._tournament_id == tournament_id

    def note_assignment(self, pairing_id, worker_id, job_id):
        """Return True for a new job, False when the same job is still waiting."""
        with self._lock:
            if self._job is not None and self._job['job_id'] == job_id:
                return False
            self._job = {'pairing_id': pairing_id, 'worker_id': worker_id,
                         'job_id': job_id}
            return True

    def note_delivery(self, worker_id, job_id):
        """The authenticated phone has just been given this exact job."""
        with self._lock:
            if self._deliveries.get(worker_id, (None,))[0] != job_id:
                self._deliveries[worker_id] = (job_id, self.clock())

    def snapshot(self, path, live):
        """Stage of the current job, or None when it is not the live pairing's."""
        with self._lock:
            tournament_id = self._tournament_id
            job = dict(self._job) if self._job is not None else None
            if job is not None:
                delivered = self._deliveries.get(job['worker_id'], (None, None))
                job['delivered_at'] = delivered[1] if delivered[0] == job['job_id'] else None
        if (tournament_id is None or job is None
                or live.get('tournament_id') != tournament_id
                or live.get('pairing_id') != job['pairing_id']
                or live.get('execution_phase') != 'game'):
            return None
        now = self.clock()
        view = {
            'tournament_id': tournament_id, **job, 'state': 'UNKNOWN',
            'stop_state': None, 'arena_waiting': live.get('stage') not in _ENDED_STAGES,
            'assigned_at': None, 'result_at': None, 'committed_at': None,
            'committed_ply': None, 'deadline_at': None,
            'last_signal_at': None, 'presence': 'unknown', 'observed_at': now,
        }
        try:
            with closing(sqlite3.connect(str(path), timeout=2)) as db:
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                view.update(self._read(db, view, now))
        except (sqlite3.Error, ValueError):
            # Keep only the identity: a partial read must not look like a stage.
            pass
        return view

    @staticmethod
    def _read(db, view, now):
        worker_id, job_id = view['worker_id'], view['job_id']
        found = {}

        journal = _row(db, 'worker_result_journal',
                       'SELECT worker_id,state,created_at FROM worker_result_journal WHERE job_id=?',
                       (job_id,))
        assignment = _row(db, 'worker_inference_assignments',
                          'SELECT created_at FROM worker_inference_assignments WHERE worker_id=? AND job_id=?',
                          (worker_id, job_id))
        result = _row(db, 'worker_inference_results',
                      'SELECT received_at FROM worker_inference_results WHERE worker_id=? AND job_id=?',
                      (worker_id, job_id))
        lease = _row(db, 'worker_job_safety',
                     'SELECT state,deadline FROM worker_job_safety WHERE worker_id=? AND job_id=?',
                     (worker_id, job_id))
        if assignment is not None:
            found['assigned_at'] = _time(assignment[0])
        if result is not None:
            found['result_at'] = _time(result[0])

        if journal is not None:
            history = WorkerResultJournal.read_admission_history_in_snapshot(db, job_id)
            checkpoint = history['checkpoint'] if history else {}
            if (assignment is None and journal[0] == worker_id and journal[1] == 'applied'
                    and checkpoint.get('tournament_id') == view['tournament_id']
                    and checkpoint.get('pairing_id') == view['pairing_id']):
                found.update(state='CHECKPOINT_COMMITTED', committed_at=_time(journal[2]),
                             committed_ply=checkpoint['ply'])
        elif assignment is not None and lease is not None and lease[0] == 'running':
            deadline = found['deadline_at'] = _time(lease[1])
            if deadline is None or deadline <= now:
                found['state'] = 'EXPIRED'
            elif result is not None:
                found['state'] = 'RESULT_RECEIVED'
            else:
                found['state'] = 'DELIVERED' if view['delivered_at'] is not None else 'ASSIGNED'

        pause = _row(db, 'worker_update_pause_requests',
                     'SELECT phase FROM worker_update_pause_requests WHERE worker_id=? AND job_id=?',
                     (worker_id, job_id))
        if _row(db, 'worker_update_resume',
                'SELECT 1 FROM worker_update_resume WHERE worker_id=? AND job_id=?',
                (worker_id, job_id)) is not None:
            found['stop_state'] = 'PAUSED'
        elif pause is not None:
            found['stop_state'] = ('STOP_ACKNOWLEDGED' if pause[0] == 'acknowledged'
                                   else 'STOP_REQUESTED')

        # Same sources as the Worker registry, plus this job's own contacts.
        signals = [view['delivered_at'], found.get('result_at')]
        for table, column in (('worker_heartbeats', 'observed_at'),
                              ('worker_inference_capabilities', 'checked_at'),
                              ('worker_remote_control', 'seen_at')):
            row = _row(db, table, f'SELECT {column} FROM {table} WHERE worker_id=?', (worker_id,))
            signals.append(row[0] if row else None)
        found['last_signal_at'] = _last_signal(now, *signals)
        found['presence'] = _presence(found['last_signal_at'], now)
        return found


# Shared by the tournament thread, the panel and the Worker API of one process.
current = RemoteExecutionView()
