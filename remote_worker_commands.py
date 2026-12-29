"""Panel -> phone commands from one closed list, pulled by the phone.

The Arena never connects to a phone. An Admin queues at most one command for
one Worker; the Worker collects it over its own authenticated poll, and only
while the person at the phone keeps "Pozwól sterować z panelu" switched on.
A command is a request: the phone checks its own limits and may refuse. It
never carries a path, URL, limit, token or free text, never assigns a job and
never touches worker_job_safety, reservations or checkpoints. A download names
an admitted model by its two ids; a removal or a comparison with a chosen model
names a cached file by SHA-256.

Claude (the project's agent) may queue the same commands as actor ``claude``,
only while the Admin keeps the per-app switch on in the panel.
"""
from contextlib import closing
import json
import re
import secrets
import sqlite3
import time

import remote_worker_sleep_diary
from remote_worker_tokens import WorkerTokenStore

KINDS = ('connect', 'start', 'stop', 'download', 'remove', 'update', 'compare', 'compare_pause',
         'nord_download', 'nord_remove', 'monitoring_on', 'monitoring_off',
         'speed', 'speed_stop', 'compare_model', 'open')
# These need an app that reports its cached models (stage B).
MODEL_KINDS = ('download', 'remove')
# compare_model plays the engine comparison with one cached GGUF file (llama.cpp).
_NEEDS_CACHE = (*MODEL_KINDS, 'compare_model')
REASONS = ('stopped_on_phone', 'not_connected', 'busy', 'unsupported', 'failed', 'no_wifi', 'up_to_date')
AGENT = 'claude'
TTL_SECONDS = 600
# After delivery the phone has this long to report before the panel stops waiting.
REPORT_SECONDS = 120
# A model download or app update may take as long as a slow network needs, and any
# command that needs the phone to itself first waits for its move or download to end.
DOWNLOAD_REPORT_SECONDS = 1800
_INSTANT_KINDS = ('connect', 'stop', 'compare_pause', 'speed_stop', 'open')
MAX_CACHED = 16
MAX_DETAIL = 200
MAX_RUNS = 6
_RUN_NAME = re.compile(r'[a-z0-9.-]{1,22}\Z')
_RUN_FIELDS = ('done', 'total', 'accepted', 'good', 'blunders', 'mean_loss', 'random_loss', 'median_seconds')
LISTENING_SECONDS = 30
HISTORY_LIMIT = 5
_ID = re.compile(r'[0-9a-f]{32}\Z')
_SPEED_OUTCOMES = ('completed', 'stopped', 'timed_out', 'failed')
_PUSH_TOKEN = re.compile(r'[A-Za-z0-9_:.-]{20,1024}\Z')
_DIGEST = re.compile(r'[0-9a-f]{64}\Z')
_COMMANDS = '''CREATE TABLE IF NOT EXISTS worker_remote_commands (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, command_id TEXT NOT NULL UNIQUE,
    worker_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('connect','start','stop','download','remove','update','compare','compare_pause','nord_download','nord_remove','monitoring_on','monitoring_off','speed','speed_stop','compare_model','open')),
    state TEXT NOT NULL CHECK(state IN ('queued','delivered','done','refused','expired','replaced')),
    reason TEXT, actor TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL,
    delivered_at REAL, finished_at REAL,
    push TEXT CHECK(push IN ('sent','failed')),
    model_id INTEGER, version_id INTEGER, sha256 TEXT, detail TEXT)'''


def _report_seconds(kind):
    return REPORT_SECONDS if kind in _INSTANT_KINDS else DOWNLOAD_REPORT_SECONDS


class CommandRefused(ValueError):
    """Closed reason vocabulary for the panel."""


def _comparison(report):
    """The phone's engine comparison (#890): short rows of numbers, never moves or text."""
    def number(value, *, whole):
        if value is None and not whole:
            return True
        return type(value) in ((int,) if whole else (int, float)) and 0 <= value <= 1_000_000

    def name(value):
        return isinstance(value, str) and _RUN_NAME.fullmatch(value) is not None

    if not (isinstance(report, dict) and set(report) == {'runs', 'live'}
            and isinstance(report['runs'], list) and len(report['runs']) <= MAX_RUNS):
        raise ValueError('Invalid comparison report')
    runs = []
    for row in report['runs']:
        if not (isinstance(row, list) and len(row) in (1, 1 + len(_RUN_FIELDS)) and name(row[0])
                and all(number(value, whole=index < 5) for index, value in enumerate(row[1:]))):
            raise ValueError('Invalid comparison report')
        runs.append({'name': row[0], **dict(zip(_RUN_FIELDS, row[1:]))})
    live = report['live']
    if live is not None:
        if not (isinstance(live, list) and len(live) == 2 and name(live[0]) and number(live[1], whole=True)):
            raise ValueError('Invalid comparison report')
        live = {'name': live[0], 'done': live[1]}
    return {'runs': runs, 'live': live}


def _speed(report):
    """The phone's speed measurement (#395): the round in progress and the newest run.

    ``error`` is there only when the last measurement failed: one plain line from the app.
    """
    def number(value):
        return value is None or (type(value) in (int, float) and 0 <= value <= 10_000_000_000)

    if not (isinstance(report, dict) and set(report) - {'error'} == {'live', 'run'}):
        raise ValueError('Invalid speed report')
    live, run = report['live'], report['run']
    if not (live is None or (type(live) is int and 0 <= live <= 100)):
        raise ValueError('Invalid speed report')
    if run is not None:
        if not (isinstance(run, list) and len(run) == 8
                and isinstance(run[0], str) and re.fullmatch(r'[0-9a-f]{8}', run[0])
                and run[2] in _SPEED_OUTCOMES and all(number(run[i]) for i in (1, 3, 4, 5, 6, 7))):
            raise ValueError('Invalid speed report')
        run = dict(zip(('model_sha', 'observed', 'outcome', 'repeats', 'move_ms', 'prompt_tps',
                        'decode_tps', 'load_ms'), run))
    result = {'live': live, 'run': run}
    if 'error' in report:
        error = report['error']
        if not (isinstance(error, str) and 1 <= len(error) <= MAX_DETAIL):
            raise ValueError('Invalid speed report')
        result['error'] = ''.join(c if c.isprintable() else ' ' for c in error)
    return result


class WorkerCommands:
    def __init__(self, path, *, clock=time.time):
        self.path = str(path)
        self.clock = clock
        with closing(self._db()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS worker_remote_control (
                worker_id TEXT PRIMARY KEY, allowed INTEGER NOT NULL CHECK(allowed IN (0,1)),
                seen_at REAL NOT NULL)''')
            self._migrate(db)
            db.execute(_COMMANDS)
            db.execute('''CREATE TABLE IF NOT EXISTS worker_push_tokens (
                worker_id TEXT PRIMARY KEY, push_token TEXT NOT NULL UNIQUE, updated_at REAL NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS worker_agent_access (
                worker_id TEXT PRIMARY KEY, allowed INTEGER NOT NULL CHECK(allowed IN (0,1)),
                actor TEXT NOT NULL, updated_at REAL NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS worker_phone_models (
                worker_id TEXT PRIMARY KEY, models TEXT NOT NULL, seen_at REAL NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS worker_phone_comparisons (
                worker_id TEXT PRIMARY KEY, report TEXT NOT NULL, seen_at REAL NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS worker_phone_speed (
                worker_id TEXT PRIMARY KEY, report TEXT NOT NULL, seen_at REAL NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS worker_phone_engines (
                worker_id TEXT PRIMARY KEY, llama_enabled INTEGER NOT NULL CHECK(llama_enabled IN (0,1)),
                seen_at REAL NOT NULL)''')
            remote_worker_sleep_diary.ensure(db)
            db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS worker_remote_commands_open
                ON worker_remote_commands(worker_id) WHERE state IN ('queued','delivered')''')

    def _db(self):
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def _migrate(db):
        """Older tables allow fewer kinds in a CHECK; SQLite can only rebuild the table."""
        def outdated():
            row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                             "AND name='worker_remote_commands'").fetchone()
            return row is not None and "'open'" not in row[0]
        if not outdated():
            return
        db.execute('BEGIN IMMEDIATE')
        if outdated():
            db.execute('ALTER TABLE worker_remote_commands RENAME TO worker_remote_commands_old')
            db.execute(_COMMANDS)
            old = ','.join(row[1] for row in db.execute('PRAGMA table_info(worker_remote_commands_old)'))
            db.execute(f'INSERT INTO worker_remote_commands ({old}) SELECT {old} FROM worker_remote_commands_old')
            db.execute('DROP TABLE worker_remote_commands_old')
        db.commit()

    @staticmethod
    def _expire(db, worker_id, now):
        db.execute("UPDATE worker_remote_commands SET state='expired',finished_at=? WHERE worker_id=? "
                   "AND ((state='queued' AND expires_at<=?) OR (state='delivered' "
                   "AND delivered_at<=?-CASE WHEN kind IN ('connect','stop','compare_pause','speed_stop','open') THEN ? ELSE ? END))",
                   (now, worker_id, now, now, REPORT_SECONDS, DOWNLOAD_REPORT_SECONDS))

    def _authenticated(self, db, worker_id, token, now):
        if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
            raise PermissionError('Worker authentication failed')

    def set_agent(self, worker_id, allowed, *, actor):
        """Admin switch for Claude; switching off also cancels what Claude queued."""
        WorkerTokenStore._worker(worker_id)
        if type(allowed) is not bool or not isinstance(actor, str) or not 1 <= len(actor) <= 120 or actor == AGENT:
            raise ValueError('Invalid agent access')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            if db.execute('SELECT 1 FROM worker_remote_control WHERE worker_id=?', (worker_id,)).fetchone() is None:
                raise CommandRefused('unsupported')
            db.execute('INSERT INTO worker_agent_access VALUES (?,?,?,?) ON CONFLICT(worker_id) DO UPDATE '
                       'SET allowed=excluded.allowed,actor=excluded.actor,updated_at=excluded.updated_at',
                       (worker_id, int(allowed), actor, now))
            if not allowed:
                db.execute("UPDATE worker_remote_commands SET state='refused',reason='switched_off',finished_at=? "
                           "WHERE worker_id=? AND actor=? AND state IN ('queued','delivered')",
                           (now, worker_id, AGENT))
        return {'agent': allowed}

    def send(self, worker_id, kind, *, actor, model_id=None, version_id=None, sha256=None):
        """Admin (or Claude) queues one command. Stop replaces whatever was still open."""
        WorkerTokenStore._worker(worker_id)
        if kind not in KINDS or not isinstance(actor, str) or not 1 <= len(actor) <= 120:
            raise ValueError('Invalid command')
        ids = (model_id, version_id)
        if kind == 'download':
            if sha256 is not None or not all(type(v) is int and 0 < v < 2**53 for v in ids):
                raise ValueError('Invalid model identity')
        elif kind in ('remove', 'compare_model'):
            if ids != (None, None) or not isinstance(sha256, str) or not _DIGEST.fullmatch(sha256):
                raise ValueError('Invalid model digest')
        elif (*ids, sha256) != (None, None, None):
            raise ValueError('Invalid command')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            row = db.execute('SELECT allowed FROM worker_remote_control WHERE worker_id=?', (worker_id,)).fetchone()
            if row is None:
                raise CommandRefused('unsupported')
            if row[0] != 1:
                raise CommandRefused('not_allowed')
            if actor == AGENT and db.execute('SELECT 1 FROM worker_agent_access WHERE worker_id=? AND allowed=1',
                                             (worker_id,)).fetchone() is None:
                raise CommandRefused('agent_not_allowed')
            if kind in _NEEDS_CACHE:
                cached = db.execute('SELECT models FROM worker_phone_models WHERE worker_id=?',
                                    (worker_id,)).fetchone()
                if cached is None:
                    raise CommandRefused('unsupported')
                if kind == 'compare_model' and sha256 not in json.loads(cached[0]):
                    raise CommandRefused('model')
            if kind == 'download':
                from remote_worker_resource_reservations import admitted_native_models
                if not any((m['model_id'], m['version_id']) == ids for m in admitted_native_models(db)):
                    raise CommandRefused('model')
            self._expire(db, worker_id, now)
            if kind == 'stop':
                db.execute("UPDATE worker_remote_commands SET state='replaced',finished_at=? "
                           "WHERE worker_id=? AND state IN ('queued','delivered')", (now, worker_id))
            elif kind == 'compare_pause' and db.execute(
                    "UPDATE worker_remote_commands SET state='replaced',finished_at=? WHERE worker_id=? "
                    "AND kind IN ('compare','compare_model') AND state IN ('queued','delivered')", (now, worker_id)).rowcount:
                pass  # a comparison that was still waiting is simply taken back
            elif kind == 'speed_stop' and db.execute(
                    "UPDATE worker_remote_commands SET state='replaced',finished_at=? WHERE worker_id=? "
                    "AND kind='speed' AND state IN ('queued','delivered')", (now, worker_id)).rowcount:
                pass  # the same for a speed measurement that was not reported yet
            elif db.execute("SELECT 1 FROM worker_remote_commands WHERE worker_id=? "
                            "AND state IN ('queued','delivered')", (worker_id,)).fetchone():
                raise CommandRefused('pending')
            command_id = secrets.token_hex(16)
            db.execute('INSERT INTO worker_remote_commands (command_id,worker_id,kind,state,actor,created_at,'
                       "expires_at,model_id,version_id,sha256) VALUES (?,?,?,'queued',?,?,?,?,?,?)",
                       (command_id, worker_id, kind, actor, now, now + TTL_SECONDS, model_id, version_id, sha256))
        return {'command_id': command_id, 'kind': kind, 'state': 'queued', 'expires_at': now + TTL_SECONDS}

    def poll(self, worker_id, allowed, *, machine_token, cached=None, comparison=None, speed=None,
             llama_enabled=None):
        """Record the phone's switch and hand over at most one command, once.

        ``cached`` lists the SHA-256 of the GGUF files on the phone; apps that
        send it can also download and remove models. ``comparison`` is the progress
        of the engine comparison; a poll without it keeps the last one, because the
        app leaves it out when the request would be too large. ``speed`` is the speed
        measurement and is kept the same way. ``llama_enabled`` is the person's
        llama.cpp switch on the phone (#1112); a poll without it forgets the last one.
        """
        if type(allowed) is not bool:
            raise ValueError('Invalid remote control flag')
        if cached is not None and not (isinstance(cached, list) and len(cached) <= MAX_CACHED and all(
                isinstance(item, str) and _DIGEST.fullmatch(item) for item in cached)):
            raise ValueError('Invalid cached models')
        if comparison is not None:
            comparison = _comparison(comparison)
        if speed is not None:
            speed = _speed(speed)
        if llama_enabled is not None and type(llama_enabled) is not bool:
            raise ValueError('Invalid engine switch')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            self._authenticated(db, worker_id, machine_token, now)
            if allowed:
                remote_worker_sleep_diary.note_contact(db, worker_id, now)
            db.execute('INSERT INTO worker_remote_control VALUES (?,?,?) ON CONFLICT(worker_id) DO UPDATE '
                       'SET allowed=excluded.allowed,seen_at=excluded.seen_at', (worker_id, int(allowed), now))
            self._expire(db, worker_id, now)
            if not allowed:
                db.execute("UPDATE worker_remote_commands SET state='refused',reason='switched_off',finished_at=? "
                           "WHERE worker_id=? AND state IN ('queued','delivered')", (now, worker_id))
                db.execute('DELETE FROM worker_push_tokens WHERE worker_id=?', (worker_id,))
                db.execute('DELETE FROM worker_phone_models WHERE worker_id=?', (worker_id,))
                db.execute('DELETE FROM worker_phone_comparisons WHERE worker_id=?', (worker_id,))
                db.execute('DELETE FROM worker_phone_speed WHERE worker_id=?', (worker_id,))
                db.execute('DELETE FROM worker_phone_engines WHERE worker_id=?', (worker_id,))
                return {'state': 'none'}
            if comparison is not None:
                db.execute('INSERT INTO worker_phone_comparisons VALUES (?,?,?) ON CONFLICT(worker_id) DO UPDATE '
                           'SET report=excluded.report,seen_at=excluded.seen_at',
                           (worker_id, json.dumps(comparison), now))
            if speed is not None:
                db.execute('INSERT INTO worker_phone_speed VALUES (?,?,?) ON CONFLICT(worker_id) DO UPDATE '
                           'SET report=excluded.report,seen_at=excluded.seen_at',
                           (worker_id, json.dumps(speed), now))
            if llama_enabled is None:
                db.execute('DELETE FROM worker_phone_engines WHERE worker_id=?', (worker_id,))
            else:
                db.execute('INSERT INTO worker_phone_engines VALUES (?,?,?) ON CONFLICT(worker_id) DO UPDATE '
                           'SET llama_enabled=excluded.llama_enabled,seen_at=excluded.seen_at',
                           (worker_id, int(llama_enabled), now))
            if cached is None:
                db.execute('DELETE FROM worker_phone_models WHERE worker_id=?', (worker_id,))
            else:
                db.execute('INSERT INTO worker_phone_models VALUES (?,?,?) ON CONFLICT(worker_id) DO UPDATE '
                           'SET models=excluded.models,seen_at=excluded.seen_at',
                           (worker_id, json.dumps(cached), now))
            row = db.execute("SELECT command_id,kind,model_id,version_id,sha256 FROM worker_remote_commands "
                             "WHERE worker_id=? AND state='queued'", (worker_id,)).fetchone()
            # An app downgraded after the command was queued cannot run a model command.
            if row is None or (row[1] in _NEEDS_CACHE and cached is None):
                return {'state': 'none'}
            db.execute("UPDATE worker_remote_commands SET state='delivered',delivered_at=? WHERE command_id=?",
                       (now, row[0]))
            command = {'state': 'command', 'command_id': row[0], 'kind': row[1]}
            if row[1] == 'download':
                command.update(model_id=row[2], version_id=row[3])
            elif row[1] in ('remove', 'compare_model'):
                command.update(sha256=row[4])
            return command

    def report(self, worker_id, command_id, outcome, reason, *, machine_token, detail=None, install=False):
        """The phone reports a delivered command; a repeated equal report is fine.

        ``install`` marks a verified official APK that the phone wants to install
        now. The ordered update then stands for the Admin's "Zezwól na aktualizację
        teraz": the same check either confirms the idle phone for 30 seconds or
        records the command as refused. It never reserves or authorizes the install,
        needs the same server switch. Claude's order counts too: it exists only while
        the Admin's per-Worker switch for Claude is on (switching it off refuses it).
        """
        if (not isinstance(command_id, str) or not _ID.fullmatch(command_id)
                or not ((outcome == 'done' and reason is None) or (outcome == 'refused' and reason in REASONS))
                or not (detail is None or (outcome == 'refused' and isinstance(detail, str)
                                           and 1 <= len(detail) <= MAX_DETAIL))):
            raise ValueError('Invalid command report')
        if type(install) is not bool or (install and outcome != 'done'):
            raise ValueError('Invalid command report')
        if detail is not None:  # one plain line; an odd space must not lose the report
            detail = ''.join(c if c.isprintable() else ' ' for c in detail)
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            self._authenticated(db, worker_id, machine_token, now)
            row = db.execute('SELECT state,reason,kind FROM worker_remote_commands WHERE command_id=? AND worker_id=?',
                             (command_id, worker_id)).fetchone()
            if install and (row is None or row[2] != 'update' or row[0] != 'delivered'):
                raise ValueError('No update is being installed')
            if row is not None and row[:2] == (outcome, reason):
                return {'state': 'recorded'}
            if row is None or row[0] != 'delivered':
                raise ValueError('Command is not awaiting a report')
            db.execute('UPDATE worker_remote_commands SET state=?,reason=?,finished_at=?,detail=? '
                       'WHERE command_id=?', (outcome, reason, now, detail, command_id))
        if install:
            from remote_worker_jobs import DurableWorkerJobs
            from worker_update_window_admin import enabled
            refusal = None if enabled() else 'Okno aktualizacji jest wyłączone na serwerze'
            try:
                if refusal is None:
                    DurableWorkerJobs(self.path, clock=self.clock).attest_idle_for_update(
                        worker_id, operator_confirmed=True)
            except ValueError:
                refusal = 'Arena ma nierozliczone zadanie tego telefonu'
            if refusal is not None:
                with closing(self._db()) as db, db:
                    db.execute("UPDATE worker_remote_commands SET state='refused',reason='failed',detail=? "
                               'WHERE command_id=?', (refusal, command_id))
                return {'state': 'not_idle'}
        return {'state': 'recorded'}

    def register_push(self, worker_id, push_token, *, machine_token):
        """Remember where to send the wake-up; only while the phone allows control."""
        if not isinstance(push_token, str) or not _PUSH_TOKEN.fullmatch(push_token):
            raise ValueError('Invalid push token')
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = self.clock()
            self._authenticated(db, worker_id, machine_token, now)
            if db.execute('SELECT 1 FROM worker_remote_control WHERE worker_id=? AND allowed=1',
                          (worker_id,)).fetchone() is None:
                raise ValueError('Remote control is not allowed')
            # One installation has one token: after a new worker id the old row is stale.
            db.execute('DELETE FROM worker_push_tokens WHERE worker_id=? OR push_token=?', (worker_id, push_token))
            db.execute('INSERT INTO worker_push_tokens VALUES (?,?,?)', (worker_id, push_token, now))
        return {'state': 'registered'}

    def push_target(self, command_id):
        """(token, seconds left) for a command that still waits. Stop needs no wake-up."""
        with closing(self._db()) as db:
            row = db.execute("SELECT t.push_token,c.expires_at FROM worker_remote_commands c "
                             "JOIN worker_push_tokens t ON t.worker_id=c.worker_id "
                             "WHERE c.command_id=? AND c.state='queued' AND c.kind<>'stop'", (command_id,)).fetchone()
        left = row[1] - self.clock() if row else 0
        return (row[0], left) if left > 0 else None

    def push_opens(self, command_id):
        """Whether the wake-up of this command should also open the app."""
        with closing(self._db()) as db:
            row = db.execute('SELECT kind FROM worker_remote_commands WHERE command_id=?', (command_id,)).fetchone()
        return row is not None and row[0] == 'open'

    def push_result(self, command_id, push_token, result):
        with closing(self._db()) as db, db:
            db.execute('UPDATE worker_remote_commands SET push=? WHERE command_id=?',
                       ('sent' if result == 'sent' else 'failed', command_id))
            if result == 'gone':
                db.execute('DELETE FROM worker_push_tokens WHERE push_token=?', (push_token,))


def read_commands(path, *, clock=time.time):
    """Read-only panel view: both switches, cached models, the catalog and latest commands."""
    now = clock()
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute('PRAGMA query_only=ON')
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'worker_remote_control' not in tables:
            return {'observed_at': now, 'workers': [], 'catalog': []}
        from remote_worker_resource_reservations import admitted_native_models
        catalog = [{key: model[key] for key in ('model_id', 'version_id', 'name', 'sha256', 'size_bytes')}
                   for model in admitted_native_models(db)] if 'league_models' in tables else []
        columns = {row[1] for row in db.execute('PRAGMA table_info(worker_remote_commands)')}
        extra = [name for name in ('model_id', 'version_id', 'sha256', 'detail') if name in columns]
        fields = ['command_id', 'kind', 'state', 'reason', 'actor', 'created_at', 'expires_at',
                  'delivered_at', 'finished_at', 'push', *extra]
        agents = ({row[0] for row in db.execute('SELECT worker_id FROM worker_agent_access WHERE allowed=1')}
                  if 'worker_agent_access' in tables else set())
        phone_models = (dict(db.execute('SELECT worker_id,models FROM worker_phone_models'))
                        if 'worker_phone_models' in tables else {})
        comparisons = ({row[0]: {**json.loads(row[1]), 'seen_at': row[2]} for row in db.execute(
            'SELECT worker_id,report,seen_at FROM worker_phone_comparisons')}
            if 'worker_phone_comparisons' in tables else {})
        for report in comparisons.values():
            for run in report['runs']:  # the phone sends only the start of a model's digest
                digest = run['name'][6:] if run['name'].startswith('llama-') else ''
                names = [model['name'] for model in catalog if digest and model['sha256'].startswith(digest)]
                if names:
                    run['model'] = names[0].split(' [')[0].split('/')[-1]
        speeds = ({row[0]: {**json.loads(row[1]), 'seen_at': row[2]} for row in db.execute(
            'SELECT worker_id,report,seen_at FROM worker_phone_speed')}
            if 'worker_phone_speed' in tables else {})
        for report in speeds.values():
            run = report['run']
            if run:
                names = [model['name'] for model in catalog if model['sha256'].startswith(run['model_sha'])]
                if names:
                    run['model'] = names[0].split(' [')[0].split('/')[-1]
        import worker_model_sync
        llama = worker_model_sync.reported_llama(db)
        workers = {}
        for worker_id, allowed, seen_at, push in db.execute(
                'SELECT worker_id,allowed,seen_at,EXISTS(SELECT 1 FROM worker_push_tokens t '
                'WHERE t.worker_id=c.worker_id) FROM worker_remote_control c ORDER BY worker_id'):
            workers[worker_id] = {'worker_id': worker_id, 'allowed': allowed == 1, 'seen_at': seen_at,
                                  'push': allowed == 1 and push == 1,
                                  'listening': allowed == 1 and 0 <= now - seen_at <= LISTENING_SECONDS,
                                  'agent': worker_id in agents,
                                  'comparison': comparisons.get(worker_id),
                                  'speed': speeds.get(worker_id),
                                  'llama_enabled': llama.get(worker_id),
                                  'models': (json.loads(phone_models[worker_id])
                                             if worker_id in phone_models else None),
                                  'unused': worker_model_sync.unused(
                                      db, worker_id, json.loads(phone_models.get(worker_id, '[]'))),
                                  'commands': []}
            for row in db.execute(
                    f"SELECT {','.join(fields)} FROM worker_remote_commands "
                    'WHERE worker_id=? ORDER BY seq DESC LIMIT ?', (worker_id, HISTORY_LIMIT)):
                item = dict(zip(fields, row))
                if ((item['state'] == 'queued' and item['expires_at'] <= now)
                        or (item['state'] == 'delivered'
                            and item['delivered_at'] <= now - _report_seconds(item['kind']))):
                    item['state'] = 'expired'
                workers[worker_id]['commands'].append(item)
        return {'observed_at': now, 'workers': list(workers.values()), 'catalog': catalog}
