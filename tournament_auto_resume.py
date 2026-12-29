"""#1020: a tournament interrupted by a server restart continues by itself.

``capture`` runs at boot, before running tournaments are marked ``stopped``, and
remembers those with a checkpoint that nobody asked to stop. The start itself is
a normal waiting request (``tournament_start_requests``) that goes through
``start_tournament`` with every check, so play continues from the last saved move.

One checkpoint gets at most three automatic starts; a new saved move resets the
count. While phones are missing, those that recently played this tournament's
models get the ordinary panel command ``start``: the app stops taking jobs after
a network error and would otherwise wait for a tap. The running tournament sends
the same command when the phone to move stays silent (#1040).
"""
from contextlib import closing
import sqlite3
import time

import tournament_start_requests

ACTOR = 'restart'
MAX_ATTEMPTS = 3
WAIT_SECONDS = 3600
WAKE_SECONDS = 120
READY_SECONDS = 30
RECENT_SECONDS = 86400

_SCHEMA = '''CREATE TABLE IF NOT EXISTS tournament_auto_resume (
    tournament_id INTEGER PRIMARY KEY, checkpoint_sha256 TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    pending INTEGER NOT NULL DEFAULT 0 CHECK(pending IN (0,1)),
    user_stopped INTEGER NOT NULL DEFAULT 0 CHECK(user_stopped IN (0,1)))'''


def capture(db):
    """Boot only, in the caller's transaction, while ``status`` still says ``running``."""
    db.execute(_SCHEMA)
    db.execute('''INSERT INTO tournament_auto_resume (tournament_id,checkpoint_sha256,pending)
        SELECT t.id,c.sha256,1 FROM tournaments t JOIN tournament_checkpoints c ON c.tournament_id=t.id
        WHERE t.status='running'
        ON CONFLICT(tournament_id) DO UPDATE SET pending=1-user_stopped,
        attempts=CASE WHEN checkpoint_sha256 IS excluded.checkpoint_sha256 THEN attempts ELSE 0 END,
        checkpoint_sha256=excluded.checkpoint_sha256''')


def user_stop(path):
    """A person pressed Stop or cancelled the wait: no automatic start any more."""
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute(_SCHEMA)
        db.execute('''INSERT INTO tournament_auto_resume (tournament_id,user_stopped)
            SELECT id,1 FROM tournaments WHERE status='running'
            ON CONFLICT(tournament_id) DO UPDATE SET user_stopped=1''')
        db.execute('UPDATE tournament_auto_resume SET pending=0')


def stop_wanted(path):
    """Read-only: somebody asked to stop the tournament that is still running."""
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute('PRAGMA query_only=ON')
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='tournament_auto_resume'").fetchone() is None:
            return False
        return db.execute("SELECT 1 FROM tournaments t JOIN tournament_auto_resume r ON r.tournament_id=t.id "
                          "WHERE t.status='running' AND r.user_stopped=1").fetchone() is not None


def manual_start(path, tournament_id):
    """Every start forgets the past; an automatic one then records its attempt."""
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute(_SCHEMA)
        db.execute('DELETE FROM tournament_auto_resume WHERE tournament_id=?', (tournament_id,))


def wake_phones(path, tournament_id, *, models=None, clock=time.time):
    """Send the panel command ``start`` to the silent phones of this tournament.

    ``models`` (SHA-256) limits it to the phones that play these models. An app that
    is already taking jobs ignores the command, so a computing phone is not disturbed.
    """
    import worker_command_admin
    if not worker_command_admin.enabled():
        return
    from remote_worker_commands import CommandRefused, WorkerCommands
    from worker_push import notify_in_background
    commands = WorkerCommands(path, clock=clock)
    now = clock()
    with closing(sqlite3.connect(path, timeout=10)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='worker_inference_capabilities'").fetchone() is None:
            return
        workers = [row[0] for row in db.execute(
            '''SELECT DISTINCT c.worker_id,c.model_sha256 FROM worker_inference_capabilities c
            JOIN model_versions v ON v.sha256=c.model_sha256
            JOIN tournament_entries e ON e.version_id=v.id
            WHERE e.tournament_id=? AND c.checked_at>? AND c.checked_at<?''',
            (tournament_id, now - RECENT_SECONDS, now - READY_SECONDS)) if models is None or row[1] in models]
        last = {worker_id: db.execute(
            "SELECT kind,created_at FROM worker_remote_commands WHERE worker_id=? "
            "AND kind IN ('start','stop') AND actor<>'sync' ORDER BY seq DESC LIMIT 1", (worker_id,)).fetchone()
            for worker_id in workers}
    for worker_id in workers:
        kind, at = last[worker_id] or (None, 0)
        if kind == 'stop' or now - at < WAKE_SECONDS:
            continue  # stopped from the panel, or asked a moment ago
        try:
            command = commands.send(worker_id, 'start', actor=ACTOR)
        except CommandRefused:
            continue  # panel control is off on the phone, or another command waits
        notify_in_background(commands, command['command_id'])


class TournamentAutoResume:
    def __init__(self, path, *, clock=time.time, live=lambda *args, **fields: None):
        self.path = str(path)
        self.clock = clock
        self.live = live
        self.shown = None

    def _db(self):
        return sqlite3.connect(self.path, timeout=10)

    def _pending(self):
        with closing(self._db()) as db, db:
            db.execute(_SCHEMA)
            return db.execute('SELECT tournament_id,checkpoint_sha256,attempts FROM tournament_auto_resume '
                              'WHERE pending=1 ORDER BY tournament_id DESC LIMIT 1').fetchone()

    def stop_wanted(self):
        return stop_wanted(self.path)

    def _give_up(self, tournament_id):
        with closing(self._db()) as db, db:
            db.execute('UPDATE tournament_auto_resume SET pending=0 WHERE tournament_id=?', (tournament_id,))

    def _show(self, stage, message, tournament_id, **fields):
        if self.shown != (stage, message):
            self.shown = (stage, message)
            self.live(stage, message, tournament_id=tournament_id, **fields)

    def queue_after_boot(self, requests):
        """Replace whatever waited before the restart with the interrupted tournament."""
        requests.close_open('cancelled', 'server_restart')
        row = self._pending()
        if row is None:
            return
        tournament_id, _, attempts = row
        if attempts >= MAX_ATTEMPTS:
            self._give_up(tournament_id)
            self._show('stopped', 'Turniej nie został wznowiony: po restarcie serwera było już 3 prób bez '
                       'nowego ruchu. Sprawdź telefony i naciśnij Wznów.', tournament_id)
            return
        try:
            requests.send(tournament_id, actor=ACTOR, ttl=WAIT_SECONDS)
        except tournament_start_requests.RequestRefused as error:
            self._refused(tournament_id, str(error))

    def _refused(self, tournament_id, reason):
        self._give_up(tournament_id)
        self._show('blocked', 'Turniej nie został wznowiony po restarcie serwera: ' + reason,
                   tournament_id, error=reason)

    def process(self, requests, start, *, allow_agent=False):
        """One turn of the start thread, for every waiting request."""
        pending = self._pending()
        waiting = requests.waiting()
        ours = waiting is not None and waiting['actor'] == ACTOR
        if ours and (pending is None or pending[0] != waiting['tournament_id']):
            requests.close_open('cancelled', 'superseded')  # started by hand or cancelled
            return None
        if not ours:
            if pending is not None:
                self._give_up(pending[0])
                self._show('stopped', 'Turniej nie został wznowiony: telefony nie zgłosiły gotowości przez '
                           'godzinę po restarcie serwera. Naciśnij Wznów.', pending[0])
            return requests.process(start, allow_agent=allow_agent)
        tournament_id, digest, attempts = pending
        state = requests.process(start, allow_agent=allow_agent)
        if state == 'started':
            with closing(self._db()) as db, db:
                # A Stop pressed since the start already has its own row and wins.
                db.execute('INSERT INTO tournament_auto_resume (tournament_id,checkpoint_sha256,attempts) '
                           'VALUES (?,?,?) ON CONFLICT(tournament_id) DO UPDATE SET '
                           'checkpoint_sha256=excluded.checkpoint_sha256,attempts=excluded.attempts',
                           (tournament_id, digest, attempts + 1))
        elif state == 'refused':
            self._refused(tournament_id, requests.history()[0]['reason'])
        elif state == 'queued':
            self._show('waiting_for_phones', 'Serwer został uruchomiony ponownie. Turniej ruszy sam od '
                       'ostatniego zapisanego ruchu, gdy telefon z modelem na ruchu zgłosi gotowość.', tournament_id)
            wake_phones(self.path, tournament_id, clock=self.clock)
        return state
