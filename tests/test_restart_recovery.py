"""#1020: a phone and its tournament continue by themselves after a server restart."""
import sqlite3
from contextlib import closing

import pytest

import league
import server
import tournament_auto_resume as auto
import tournament_checkpoint
import tournament_start_requests as tsr
from remote_worker_commands import WorkerCommands
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_job_registry import WorkerJobRegistry
from remote_worker_tokens import WorkerTokenStore
from tests.test_worker_preparation_requests import ART, seed_admitted

PHONE = 'phone-restart-0001'
SHA = ART['sha256']
FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


class Phone:
    """One phone talking to the coordinator, with the server restarts around it."""

    def __init__(self, path, clock):
        self.path, self.clock = path, clock
        self.token = WorkerTokenStore(path, clock=clock).issue(PHONE)
        self.delivery = WorkerInferenceDelivery(path, clock=clock)

    def ready(self):
        return self.delivery.register_local_ready(PHONE, SHA, 4, machine_token=self.token)

    def poll(self):
        return self.delivery.poll_authenticated_assignment(PHONE, machine_token=self.token)

    def assign(self, job_id='move_12345678', timeout=600):
        self.delivery.assign_from_arena(PHONE, {
            'version': 4, 'job_id': job_id, 'fen': FEN, 'variant': 'standard',
            'legal_moves': sorted(m.uci() for m in server.chess.Board(FEN).legal_moves),
            'model_sha256': SHA, 'max_tokens': 16, 'timeout_seconds': timeout,
        }, admission=self.admission)
        return self.poll()['job']

    def restart(self, *, clean=True):
        registry = WorkerJobRegistry(self.path, clock=self.clock)
        if clean:
            registry.mark_clean_shutdown()
        registry.recover_after_restart()

    def submit(self, job, uci='e2e4'):
        return self.delivery.submit_authenticated_inference_result(PHONE, {
            'version': 2, 'job_id': job['job_id'], 'uci': uci, 'lease_token': job['lease_token'],
        }, machine_token=self.token)


@pytest.fixture
def phone(tmp_path, monkeypatch):
    path = tmp_path / 'arena.sqlite3'
    monkeypatch.setattr(league, 'DB', path)
    league.init()
    clock = Clock()
    phone = Phone(path, clock)
    seed_admitted(path)
    phone.admission = {key: ART[key] for key in ('model_id', 'version_id', 'decision_id', 'scope')}
    assert phone.ready() == 'ready'
    return phone


def test_interrupted_move_frees_the_phone_only_after_its_deadline(phone):
    phone.assign()
    phone.clock.now += 100
    phone.restart()
    phone.clock.now += 499
    assert phone.poll() == {'state': 'blocked'}
    assert phone.ready() == 'blocked'
    phone.clock.now += 1
    # Time alone is not enough: the phone must come back and poll first.
    assert phone.ready() == 'blocked'
    assert phone.poll() == {'state': 'none'}
    assert phone.ready() == 'ready'
    assert phone.assign('move_87654321')['job_id'] == 'move_87654321'


def test_late_answer_is_refused_before_and_after_the_phone_is_free(phone):
    old = phone.assign()
    phone.restart()
    with pytest.raises(ValueError):
        phone.submit(old)
    phone.clock.now += 600
    assert phone.poll() == {'state': 'none'}
    with pytest.raises(ValueError):
        phone.submit(old)
    assert phone.ready() == 'ready'
    new = phone.assign('move_87654321')
    with pytest.raises(ValueError):
        phone.submit(old)
    assert phone.submit(new)['state'] == 'received_not_applied'


def test_answer_stored_before_the_restart_is_dropped(phone):
    phone.submit(phone.assign())
    phone.restart()
    phone.clock.now += 600
    assert phone.poll() == {'state': 'none'}
    assert phone.ready() == 'ready'


def test_second_restart_keeps_the_first_deadline(phone):
    phone.assign()
    phone.restart()
    phone.clock.now += 300
    phone.restart()
    phone.clock.now += 300
    assert phone.poll() == {'state': 'none'}
    phone.restart()
    assert phone.ready() == 'ready'


def test_idle_phone_survives_two_quick_clean_restarts(phone):
    phone.restart()
    phone.restart()
    assert phone.ready() == 'ready'


def test_idle_phone_after_a_crash_waits_one_full_move(phone):
    phone.restart(clean=False)
    phone.clock.now += 599
    phone.poll()
    assert phone.ready() == 'blocked'
    phone.clock.now += 1
    phone.poll()
    assert phone.ready() == 'ready'


@pytest.mark.parametrize('table,values', [
    ('worker_update_holds', (PHONE, 'x', 0, 9e12)),
    ('worker_model_maintenance_holds', (PHONE, 'x', 0, 9e12)),
    ('worker_update_pause_requests', (PHONE, 'move_12345678', 'r', 'requested', 0, None)),
    ('worker_update_resume', (PHONE, 'move_12345678', 'r', '{}', 'x', 0)),
])
def test_update_or_maintenance_still_blocks(phone, table, values):
    phone.assign()
    phone.restart()
    with closing(sqlite3.connect(phone.path)) as db, db:
        db.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(values))})", values)
    phone.clock.now += 700
    assert phone.poll() == {'state': 'blocked'}
    with closing(sqlite3.connect(phone.path)) as db, db:
        assert db.execute('SELECT count(*) FROM worker_inference_assignments').fetchone() == (1,)
        db.execute(f'DELETE FROM {table}')
    assert phone.poll() == {'state': 'none'}


def test_stop_supervisor_handoff_still_blocks(phone):
    phone.assign()
    phone.restart()
    with closing(sqlite3.connect(phone.path)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS worker_native_stop_handoffs '
                   '(worker_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, lease_sha256 TEXT NOT NULL)')
        db.execute('INSERT INTO worker_native_stop_handoffs VALUES (?,?,?)', (PHONE, 'move_12345678', 'x'))
    phone.clock.now += 700
    assert phone.poll() == {'state': 'blocked'}


def test_wrong_token_frees_nothing(phone):
    phone.assign()
    phone.restart()
    phone.clock.now += 700
    with pytest.raises(PermissionError):
        phone.delivery.poll_authenticated_assignment(PHONE, machine_token='x' * 43)
    assert phone.ready() == 'blocked'


def test_revoked_phone_is_never_freed(phone):
    phone.assign()
    phone.restart()
    phone.delivery.jobs.invalidate(PHONE)
    phone.clock.now += 700
    assert phone.poll() == {'state': 'blocked'}


def test_any_later_change_of_the_worker_state_cancels_the_recovery(phone):
    phone.assign()
    phone.restart()
    with closing(sqlite3.connect(phone.path)) as db, db:
        db.execute("UPDATE worker_job_safety SET state='unknown',updated_at=?", (phone.clock.now + 5,))
    phone.clock.now += 10
    phone.restart()
    phone.clock.now += 700
    assert phone.poll() == {'state': 'blocked'}


# --- tournament ---------------------------------------------------------------

@pytest.fixture
def arena(phone, monkeypatch):
    monkeypatch.setattr(server, 'DB', phone.path)
    monkeypatch.setattr(server, 'tournament_thread', None)
    server.db_init()
    with closing(sqlite3.connect(phone.path)) as db, db:
        tid = db.execute("INSERT INTO tournaments(name,status,created_at) VALUES ('T','running','x')").lastrowid
        db.execute('INSERT INTO tournament_entries VALUES (?,?,?)',
                   (tid, phone.admission['model_id'], phone.admission['version_id']))
    phone.tid = tid
    save(phone, 0)
    return phone


def save(arena, ply):
    tournament_checkpoint.save(arena.path, arena.tid, {
        'tournament_id': arena.tid, 'schema_version': 1, 'moves': ['m'] * ply})


def status(arena, value=None):
    with closing(sqlite3.connect(arena.path)) as db, db:
        if value:
            db.execute('UPDATE tournaments SET status=? WHERE id=?', (value, arena.tid))
        return db.execute('SELECT status FROM tournaments WHERE id=?', (arena.tid,)).fetchone()[0]


def boot(arena, start, *, live=None, rounds=1):
    """What the server does at startup, then ``rounds`` turns of the start thread."""
    server.db_init()
    requests = tsr.TournamentStartRequests(arena.path, clock=arena.clock)
    resume = auto.TournamentAutoResume(arena.path, clock=arena.clock, live=live or (lambda *a, **k: None))
    resume.queue_after_boot(requests)
    return [resume.process(requests, start) for _ in range(rounds)]


def started(arena):
    def start(tournament_id):
        assert tournament_id == arena.tid
        status(arena, 'running')
    return start


def waiting(_):
    raise tsr.PhonesNotReady('brak telefonu')


def test_interrupted_tournament_waits_for_phones_and_starts_once(arena):
    assert boot(arena, waiting, rounds=2) == ['queued', 'queued']
    assert status(arena) == 'stopped'
    requests = tsr.TournamentStartRequests(arena.path, clock=arena.clock)
    resume = auto.TournamentAutoResume(arena.path, clock=arena.clock)
    assert resume.process(requests, started(arena)) == 'started'
    assert resume.process(requests, pytest.fail) is None


def test_restart_while_waiting_does_not_lose_or_count_the_attempt(arena):
    for _ in range(5):
        assert boot(arena, waiting) == ['queued']
    assert boot(arena, started(arena)) == ['started']


def test_three_attempts_without_a_new_move_then_the_reason_is_shown(arena):
    for _ in range(3):
        assert boot(arena, started(arena)) == ['started']
    shown = []
    assert boot(arena, pytest.fail, live=lambda *a, **k: shown.append((a, k))) == [None]
    assert status(arena) == 'stopped'
    assert shown[0][0][0] == 'stopped' and '3 prób' in shown[0][0][1]
    # A person may still resume by hand, and that gives new attempts.
    auto.manual_start(arena.path, arena.tid)
    status(arena, 'running')
    assert boot(arena, started(arena)) == ['started']


def test_a_new_move_resets_the_attempts(arena):
    for ply in range(1, 6):
        assert boot(arena, started(arena)) == ['started']
        save(arena, ply)


def test_tournament_stopped_by_the_user_is_never_resumed(arena):
    # Already stopped before the restart.
    status(arena, 'stopped')
    assert boot(arena, pytest.fail) == [None]
    # Stop pressed, but the restart came before the runner finished stopping.
    status(arena, 'running')
    auto.user_stop(arena.path)
    assert boot(arena, pytest.fail) == [None]
    assert boot(arena, pytest.fail) == [None]


def test_cancelled_wait_stays_cancelled_after_the_next_restart(arena):
    assert boot(arena, waiting) == ['queued']
    assert tsr.TournamentStartRequests(arena.path, clock=arena.clock).close_open('cancelled')
    auto.user_stop(arena.path)
    assert boot(arena, pytest.fail) == [None]


def test_no_checkpoint_means_no_automatic_start(arena):
    tournament_checkpoint.delete(arena.path, arena.tid)
    assert boot(arena, pytest.fail) == [None]
    assert status(arena) == 'failed'


def test_other_refusal_ends_the_wait_and_shows_the_reason(arena):
    def refuse(_):
        raise RuntimeError('Checkpoint jest uszkodzony')

    shown = []
    assert boot(arena, refuse, live=lambda *a, **k: shown.append(a)) == ['refused']
    assert shown[-1][0] == 'blocked' and 'Checkpoint jest uszkodzony' in shown[-1][1]
    assert boot(arena, pytest.fail) == [None]


def test_expired_wait_is_over_and_says_so(arena):
    shown = []
    live = lambda *a, **k: shown.append(a)
    boot(arena, waiting, live=live)
    arena.clock.now += auto.WAIT_SECONDS
    resume = auto.TournamentAutoResume(arena.path, clock=arena.clock, live=live)
    requests = tsr.TournamentStartRequests(arena.path, clock=arena.clock)
    assert resume.process(requests, pytest.fail) is None
    assert shown[-1][0] == 'stopped'
    assert boot(arena, pytest.fail) == [None]


# --- waking the phone ---------------------------------------------------------

def commands(arena):
    return WorkerCommands(arena.path, clock=arena.clock)


def sent(arena):
    with closing(sqlite3.connect(arena.path)) as db:
        return db.execute('SELECT kind,actor FROM worker_remote_commands ORDER BY seq').fetchall()


@pytest.fixture
def controlled(arena, monkeypatch):
    monkeypatch.setenv('ARENA_WORKER_REMOTE_COMMANDS', '1')
    commands(arena).poll(PHONE, True, machine_token=arena.token)
    arena.clock.now += 60
    return arena


def test_waiting_sends_start_to_the_phone_of_this_tournament(controlled):
    boot(controlled, waiting, rounds=3)
    assert sent(controlled) == [('start', auto.ACTOR)]
    # The phone may stop again while the server restarts: repeat, but not every round.
    got = commands(controlled).poll(PHONE, True, machine_token=controlled.token)
    commands(controlled).report(PHONE, got['command_id'], 'done', None, machine_token=controlled.token)
    boot(controlled, waiting, rounds=2)
    assert len(sent(controlled)) == 1
    controlled.clock.now += auto.WAKE_SECONDS
    boot(controlled, waiting)
    assert len(sent(controlled)) == 2


@pytest.mark.parametrize('case', ['switch_off', 'not_allowed', 'stopped_from_panel', 'other_model', 'old_phone', 'ready_now'])
def test_phone_is_left_alone(controlled, monkeypatch, case):
    before = 0
    if case == 'switch_off':
        monkeypatch.delenv('ARENA_WORKER_REMOTE_COMMANDS')
    elif case == 'not_allowed':
        commands(controlled).poll(PHONE, False, machine_token=controlled.token)
    elif case == 'stopped_from_panel':
        commands(controlled).send(PHONE, 'stop', actor='admin')
        got = commands(controlled).poll(PHONE, True, machine_token=controlled.token)
        commands(controlled).report(PHONE, got['command_id'], 'done', None, machine_token=controlled.token)
        before = 1
    elif case == 'other_model':
        with closing(sqlite3.connect(controlled.path)) as db, db:
            db.execute("UPDATE worker_inference_capabilities SET model_sha256=?", ('b' * 64,))
    elif case == 'old_phone':
        controlled.clock.now += 86400
    elif case == 'ready_now':
        controlled.ready()
    boot(controlled, waiting)
    assert len(sent(controlled)) == before
