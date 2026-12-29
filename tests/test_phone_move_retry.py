"""#1040: a silent phone never costs the saved moves; the game waits for it."""
import sqlite3
import threading
from contextlib import closing

import chess
import pytest

import engine_runner
import league
import server
import tournament_auto_resume as auto
import tournament_checkpoint
from remote_worker_phone_move_provider import ArenaPhonePoolProvider, PhoneMoveUnavailable
from tests.test_restart_recovery import (  # noqa: F401 (fixtures)
    PHONE, SHA, arena, controlled, phone, sent,
)


# --- the phone ----------------------------------------------------------------

def test_expired_move_frees_the_phone_after_it_reports_again(phone):  # noqa: F811
    old = phone.assign()
    phone.clock.now += 599
    assert phone.poll()['state'] == 'assigned'
    phone.clock.now += 1
    # Time alone is not enough: the phone must poll with its own token first.
    assert phone.ready() == 'blocked'
    assert phone.poll() == {'state': 'none'}
    assert phone.ready() == 'ready'
    new = phone.assign('move_87654321')
    with pytest.raises(ValueError):
        phone.submit(old)
    assert phone.submit(new)['state'] == 'received_not_applied'


def test_answer_nobody_collected_in_time_is_dropped(phone):  # noqa: F811
    phone.submit(phone.assign())
    phone.clock.now += 599
    assert phone.poll() == {'state': 'awaiting_arena'}
    phone.clock.now += 1
    assert phone.poll() == {'state': 'none'}
    assert phone.ready() == 'ready'


def test_expired_move_stays_blocked_during_an_update(phone):  # noqa: F811
    phone.assign()
    with closing(sqlite3.connect(phone.path)) as db, db:
        db.execute('INSERT INTO worker_update_holds VALUES (?,?,?,?)',
                   (PHONE, 'b' * 64, phone.clock.now, phone.clock.now + 9000))
    phone.clock.now += 600
    assert phone.poll() == {'state': 'blocked'}
    with closing(sqlite3.connect(phone.path)) as db:
        assert db.execute('SELECT count(*) FROM worker_inference_assignments').fetchone()[0] == 1


def test_wrong_token_does_not_free_an_expired_move(phone):  # noqa: F811
    phone.assign()
    phone.clock.now += 600
    with pytest.raises(PermissionError):
        phone.delivery.poll_authenticated_assignment(PHONE, machine_token='x' * 43)
    assert phone.ready() == 'blocked'


# --- one move -----------------------------------------------------------------

class Turn:
    """One move of the pool provider; ``script`` runs whenever the Arena sleeps."""

    def __init__(self, phone, script, **options):
        self.phone, self.jobs, self.waits = phone, [], []
        self.stop = threading.Event()

        def sleep(seconds):
            phone.clock.now += seconds
            script(self)

        self.pool = ArenaPhonePoolProvider(
            phone.path, clock=phone.clock, sleep=sleep, timeout_seconds=60,
            on_assignment=lambda worker, job, fen, player: self.jobs.append(job),
            on_waiting=lambda player: self.waits.append(phone.clock.now), **options)

    def play(self):
        return self.pool(chess.Board(), {**self.phone.admission, 'model_sha256': SHA}, self.stop, {})


def test_move_is_given_again_after_the_silent_phone_comes_back(phone):  # noqa: F811
    start = phone.clock.now

    def script(turn):
        if phone.clock.now - start < 200:
            return  # silent: the first job expires after 60 s
        answer = phone.poll()
        if answer['state'] == 'none':
            phone.ready()
        elif answer['state'] == 'assigned':
            phone.submit(answer['job'])

    turn = Turn(phone, script, wait_seconds=3600)
    move, _ = turn.play()
    assert move == chess.Move.from_uci('e2e4')
    assert len(set(turn.jobs)) == 2
    assert turn.waits


def test_missing_phone_ends_the_wait_after_the_limit(phone):  # noqa: F811
    phone.clock.now += 60
    start = phone.clock.now
    turn = Turn(phone, lambda turn: None, wait_seconds=300)
    with pytest.raises(PhoneMoveUnavailable):
        turn.play()
    assert 300 <= phone.clock.now - start < 310
    assert 10 <= len(turn.waits) <= 40


def test_three_lost_moves_in_a_row_end_the_wait(phone):  # noqa: F811
    def script(turn):  # announces itself again and again, but never answers
        if phone.poll()['state'] == 'none':
            phone.ready()

    turn = Turn(phone, script, wait_seconds=3600)
    with pytest.raises(PhoneMoveUnavailable):
        turn.play()
    assert len(set(turn.jobs)) == 3


def test_stop_ends_the_wait_at_once(phone):  # noqa: F811
    phone.clock.now += 60
    turn = Turn(phone, lambda turn: turn.stop.set(), wait_seconds=3600)
    with pytest.raises(PhoneMoveUnavailable):
        turn.play()
    assert turn.jobs == []


# --- an app update during a game (#309) ---------------------------------------

HOLD = 'c' * 64


def test_move_due_during_an_app_update_waits_and_is_played_once(phone):  # noqa: F811
    """The installer ends the app between two moves; the game goes on by itself."""
    jobs = phone.delivery.jobs
    jobs.reserve_update(PHONE, hold_token=HOLD, machine_token=phone.token)
    start = phone.clock.now
    given_while_installing = []

    def script(turn):
        if phone.clock.now - start < 200:
            given_while_installing.extend(turn.jobs)
            return  # installing: longer than one move may take (60 s)
        if phone.clock.now - start < 201:
            jobs.release_update_hold(PHONE, HOLD, machine_token=phone.token)
            return
        answer = phone.poll()
        if answer['state'] == 'none':
            assert phone.ready() == 'ready'
        elif answer['state'] == 'assigned':
            phone.submit(answer['job'])

    turn = Turn(phone, script, wait_seconds=3600)
    move, _ = turn.play()
    assert move == chess.Move.from_uci('e2e4')
    assert given_while_installing == []
    # The installation used up none of the three attempts of this position.
    assert len(set(turn.jobs)) == 1


def test_app_killed_during_a_move_gets_the_same_move_again(phone):  # noqa: F811
    """E.g. an APK installed by hand: no reservation, the process just dies."""
    def script(turn):
        if phone.clock.now - start < 40:
            return  # the old process took the job and died; the new one starts
        answer = phone.poll()
        if answer['state'] == 'assigned':
            phone.submit(answer['job'])

    start = phone.clock.now
    turn = Turn(phone, script, wait_seconds=3600)
    move, _ = turn.play()
    assert move == chess.Move.from_uci('e2e4')
    assert len(set(turn.jobs)) == 1


# --- Start for the silent phone -----------------------------------------------

def test_only_the_phone_of_the_asked_model_is_woken(controlled):  # noqa: F811
    auto.wake_phones(controlled.path, controlled.tid, models=['c' * 64], clock=controlled.clock)
    assert sent(controlled) == []
    auto.wake_phones(controlled.path, controlled.tid, models=[SHA], clock=controlled.clock)
    auto.wake_phones(controlled.path, controlled.tid, models=[SHA], clock=controlled.clock)
    assert sent(controlled) == [('start', auto.ACTOR)]


def test_phone_with_a_job_gets_start_only_when_the_move_takes_long(monkeypatch):
    calls = []
    now = [1000.0]
    monkeypatch.setattr(auto, 'wake_phones', lambda path, tid, *, models: calls.append((now[0], tid, models)))
    waker = server._PhoneWaker(7, clock=lambda: now[0])
    for _ in range(12):
        waker.assigned('job-1', {'model_sha256': SHA})
        now[0] += 10
    assert calls == []
    waker.assigned('job-1', {'model_sha256': SHA})
    assert calls == [(1120.0, 7, [SHA])]
    waker.assigned('job-2', {'model_sha256': SHA})
    assert len(calls) == 1


def test_failed_wake_never_breaks_the_game(monkeypatch):
    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError('database is locked')

    monkeypatch.setattr(auto, 'wake_phones', locked)
    server._PhoneWaker(7).wake([{'model_sha256': SHA}])


# --- the tournament -----------------------------------------------------------

class LocalRuntime:
    def request_cancel(self):
        pass

    def stop(self):
        pass

    def shutdown(self):
        pass


@pytest.fixture
def game(tmp_path, monkeypatch):
    """A phone tournament whose phones answer two moves and then go silent."""
    from admission_fixture import pin_fixture_models
    path = tmp_path / 'arena.sqlite3'
    monkeypatch.setattr(server, 'DB', path)
    monkeypatch.setattr(league, 'DB', path)
    monkeypatch.setattr(server, 'tournament_runtime', None)
    monkeypatch.setattr(server, 'tournament_error', '')
    monkeypatch.setattr(server, 'tournament_stop_event', threading.Event())
    monkeypatch.setattr(server, 'live_status', dict(server.live_status))
    monkeypatch.setenv('ARENA_PHONE_INFERENCE_ENABLED', '1')
    server.db_init()
    for name, digest in (('Alpha', 'a' * 64), ('Beta', 'b' * 64)):
        league.register_model(
            name, source=f'https://example.test/{name}.gguf', license='Apache-2.0', license_verified=True,
            metadata={'filename': name + '.gguf', 'sha256': digest, 'size_bytes': 100,
                      'source_path': name + '.gguf', 'download_url': f'https://example.test/{name}.gguf',
                      'inference': {'thinking': False, 'temperature': 0, 'max_tokens': 16}})
    pin_fixture_models()
    tid = league.create_round_robin('Telefony')['id']
    monkeypatch.setattr(server, 'tournament_preflight', lambda *_a, **_k: {
        'ready': True, 'entrants': [], 'runtime_available': True})
    monkeypatch.setattr(server.runtime_factory, 'create_runtime', lambda *_a, **_k: LocalRuntime())
    monkeypatch.setattr(server.passkey_test, 'questions_for_tournament', lambda *_a, **_k: [])
    monkeypatch.setattr(server, 'cleanup_unneeded_models', lambda *_a, **_k: [])

    class Phones:
        delivery = None
        answers = ['e2e4', 'e7e5']
        options = {}

        def __init__(self, database, **options):
            Phones.options = options

        def __call__(self, board, player, stop_event, kwargs):
            if not Phones.answers:
                Phones.silent()
                raise PhoneMoveUnavailable('No ready phone')
            return chess.Move.from_uci(Phones.answers.pop(0)), {'seconds': 1.0}

        @staticmethod
        def silent():
            pass

        def commit_checkpoint_for_record(self, tournament_id, checkpoint, record):
            tournament_checkpoint.save(path, tournament_id, checkpoint)

    monkeypatch.setattr('remote_worker_phone_move_provider.ArenaPhonePoolProvider', Phones)
    Phones.tid, Phones.path = tid, path
    Phones.answers = ['e2e4', 'e7e5']
    return Phones


def rows(game):
    with closing(sqlite3.connect(game.path)) as db:
        return (db.execute('SELECT status FROM tournaments WHERE id=?', (game.tid,)).fetchone()[0],
                db.execute('SELECT count(*) FROM games').fetchone()[0],
                [row[0] for row in db.execute('SELECT status FROM tournament_pairings WHERE tournament_id=? '
                                              "AND status<>'pending'", (game.tid,))])


def saved_moves(game):
    return [move['uci'] for move in tournament_checkpoint.load(game.path, game.tid)['moves']]


def test_lost_phone_pauses_the_tournament_and_keeps_the_moves(game):
    server.tournament_loop(game.tid)
    assert rows(game) == ('stopped', 0, ['running'])
    assert saved_moves(game) == ['e2e4', 'e7e5']
    live = server.get_live()
    assert live['stage'] == 'stopped' and 'Wznów' in live['message']
    # The same game goes on from the last saved move.
    game.answers = ['g1f3']
    server.tournament_loop(game.tid)
    assert rows(game) == ('stopped', 0, ['running'])
    assert saved_moves(game) == ['e2e4', 'e7e5', 'g1f3']


def test_stop_during_the_wait_is_an_ordinary_stop(game):
    game.silent = staticmethod(lambda: server.tournament_stop_event.set())
    server.tournament_loop(game.tid)
    assert rows(game) == ('stopped', 0, ['running'])
    assert server.get_live()['message'] == 'Turniej wstrzymany; możliwe wznowienie'


def test_failure_of_the_engine_itself_still_ends_the_game(game, monkeypatch):
    def broken():
        raise engine_runner.RunnerError('Silnik padł')

    game.silent = staticmethod(broken)
    monkeypatch.setattr(server.adjudication, 'adjudicate_failure',
                        lambda *_a, **_k: {'status': 'unresolved', 'reason': 'test'})
    server.tournament_loop(game.tid)
    assert rows(game)[:2] == ('failed', 1)
    assert tournament_checkpoint.load(game.path, game.tid) is None


def test_game_waits_an_hour_and_says_so_once(game, monkeypatch):
    shown, woken = [], []
    original = server.set_live
    monkeypatch.setattr(server, 'set_live', lambda stage, *a, **k: (shown.append(stage), original(stage, *a, **k)))
    monkeypatch.setattr(auto, 'wake_phones', lambda path, tid, *, models: woken.append((tid, models)))

    def silent():
        for _ in range(3):
            game.options['on_waiting']({'name': 'Alpha', 'model_sha256': 'a' * 64})
        assert server.get_live()['last_move']['uci'] == 'e7e5'

    game.silent = staticmethod(silent)
    server.tournament_loop(game.tid)
    assert game.options['wait_seconds'] == 3600
    assert shown.count('waiting_for_phones') == 1
    assert woken == [(game.tid, ['a' * 64])] * 3


def test_game_starts_without_the_opponents_phone_and_waits_only_at_its_move(game, monkeypatch):
    """No phone is looked for before the side to move asks for one."""
    asked = []
    game.answers = ['e2e4']
    original = game.__call__

    def ask(self, board, player, stop_event, kwargs):
        asked.append(player['name'])
        return original(self, board, player, stop_event, kwargs)

    monkeypatch.setattr(game, '__call__', ask)
    server.tournament_loop(game.tid)
    assert asked == ['Alpha', 'Beta']
    assert rows(game) == ('stopped', 0, ['running'])
    assert saved_moves(game) == ['e2e4']
    assert server._next_phone_pair(game.tid)[0] == 2  # Beta is to move after Wznów
