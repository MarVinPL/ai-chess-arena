"""#1043: unused models on phones and the automatic stop → download → start."""
import sqlite3
from contextlib import closing

import pytest

import remote_worker_commands as rwc
import remote_worker_resource_reservations as reservations
import tournament_auto_resume
import worker_command_admin
import worker_model_sync as sync
from remote_worker_tokens import WorkerTokenStore

W, OTHER = 'phone-worker-01', 'phone-worker-02'
A, B, OLD = 'a' * 64, 'b' * 64, 'c' * 64


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


class Env:
    def __init__(self, path):
        self.path, self.clock = path, Clock()
        self.commands = rwc.WorkerCommands(path, clock=self.clock)
        tokens = WorkerTokenStore(path, clock=self.clock)
        self.tokens = {W: tokens.issue(W), OTHER: tokens.issue(OTHER)}

    def sql(self, statement, *args):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(statement, args).fetchall()

    def poll(self, worker, cached, **report):
        return self.commands.poll(worker, True, machine_token=self.tokens[worker], cached=cached, **report)

    def step(self, digests=(A,)):
        return sync.prepare(self.path, list(digests), clock=self.clock, notify=lambda *args: None)

    def answer(self, worker, cached, outcome='done', reason=None, detail=None):
        """The phone takes the queued command and reports it."""
        command = self.poll(worker, cached)
        self.commands.report(worker, command['command_id'], outcome, reason,
                             machine_token=self.tokens[worker], detail=detail)
        self.clock.now += 1
        return command['kind']


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv(sync.ENV, '1')
    monkeypatch.setenv(worker_command_admin.ENV_SWITCH, '1')
    catalog = [{'model_id': 1, 'version_id': 1, 'name': 'A', 'sha256': A, 'size_bytes': 100},
               {'model_id': 2, 'version_id': 2, 'name': 'B', 'sha256': B, 'size_bytes': 200}]
    monkeypatch.setattr(reservations, 'admitted_native_models', lambda db: catalog)
    env = Env(tmp_path / 'w.sqlite3')
    env.sql('CREATE TABLE tournaments (id INTEGER PRIMARY KEY, status TEXT)')
    env.sql('CREATE TABLE tournament_entries (tournament_id INTEGER, version_id INTEGER)')
    env.sql('CREATE TABLE model_versions (id INTEGER PRIMARY KEY, sha256 TEXT)')
    env.sql("INSERT INTO tournaments VALUES (1,'planned'), (2,'finished')")
    env.sql('INSERT INTO model_versions VALUES (1,?), (2,?), (3,?)', A, B, OLD)
    env.sql('INSERT INTO tournament_entries VALUES (1,1), (1,2), (2,3)')
    env.sql('CREATE TABLE worker_inference_capabilities (worker_id TEXT PRIMARY KEY, model_sha256 TEXT, checked_at REAL)')
    env.sql('CREATE TABLE worker_job_safety (worker_id TEXT PRIMARY KEY, state TEXT, deadline REAL)')
    return env


def test_unused_keeps_open_tournaments_last_choice_and_qwen4(env):
    env.sql('INSERT INTO worker_inference_capabilities VALUES (?,?,0)', W, 'd' * 64)
    with closing(sqlite3.connect(env.path)) as db:
        assert sync.unused(db, W, [A, B, OLD, 'd' * 64, sync.NORD_PACK]) == [OLD]
        assert sync.unused(db, OTHER, ['d' * 64]) == ['d' * 64]


def test_stop_download_start_one_after_another(env):
    env.poll(W, [])
    assert len(env.step()) == 1
    assert env.step() == []  # waits for the phone
    assert env.answer(W, []) == 'stop'
    env.step()
    assert env.answer(W, [A]) == 'download'
    env.step()
    assert env.answer(W, [A]) == 'start'
    assert env.step() == []  # the phone is loading the model
    env.sql('INSERT INTO worker_inference_capabilities VALUES (?,?,?)', W, A, env.clock.now)
    env.clock.now += 1
    assert env.step() == []


def test_two_models_go_to_two_phones_and_one_is_preferred_where_cached(env):
    env.poll(W, [B])
    env.poll(OTHER, [A])
    env.step((A, B))
    kinds = {}
    for worker, cached in ((W, [B]), (OTHER, [A])):
        env.answer(worker, cached)
    env.step((A, B))
    for worker, cached in ((W, [B]), (OTHER, [A])):
        command = env.poll(worker, cached)
        kinds[worker] = command['model_id']
    assert kinds == {W: 2, OTHER: 1}


def test_the_opponents_phone_is_not_given_the_model_to_move(env):
    env.poll(W, [A, B])
    env.sql('INSERT INTO worker_inference_capabilities VALUES (?,?,?)', W, B, env.clock.now - 60)
    assert sync.prepare(env.path, [A], keep=(A, B), clock=env.clock, notify=lambda *args: None) == []
    env.poll(OTHER, [])
    assert len(sync.prepare(env.path, [A], keep=(A, B), clock=env.clock, notify=lambda *args: None)) == 1
    assert env.poll(OTHER, [])['kind'] == 'stop'


def test_no_space_removes_the_largest_unused_file_then_retries(env):
    env.poll(W, [OLD])
    env.step()
    env.answer(W, [OLD])
    env.step()
    env.answer(W, [OLD], 'refused', 'failed', 'insufficient_storage: Brak miejsca na model i rezerwę')
    env.step()
    command = env.poll(W, [OLD])
    assert (command['kind'], command['sha256']) == ('remove', OLD)
    env.commands.report(W, command['command_id'], 'done', None, machine_token=env.tokens[W])
    env.clock.now += 1
    env.step()
    assert env.answer(W, []) == 'download'


def test_gives_up_after_three_downloads_in_an_hour(env):
    env.poll(W, [])
    downloads = 0
    for _ in range(20):
        if not env.step():
            break
        command = env.poll(W, [])
        failed = command['kind'] == 'download'
        downloads += failed
        env.commands.report(W, command['command_id'], 'refused' if failed else 'done',
                            'failed' if failed else None, machine_token=env.tokens[W])
        env.clock.now += 1
    assert downloads == sync.MAX_DOWNLOADS_PER_HOUR
    assert env.step() == []


def test_nothing_for_a_computing_phone_a_stopped_one_or_when_switched_off(env, monkeypatch):
    env.poll(W, [])
    env.sql("INSERT INTO worker_job_safety VALUES (?,'running',?)", W, env.clock.now + 60)
    assert env.step() == []
    env.sql('DELETE FROM worker_job_safety')
    env.commands.send(W, 'stop', actor='admin')
    env.answer(W, [])
    assert env.step() == []
    env.commands.send(W, 'start', actor='admin')
    env.answer(W, [])
    monkeypatch.delenv(sync.ENV)
    assert env.step() == []


def test_own_stop_does_not_block_the_wake_up(env):
    env.poll(W, [])
    env.commands.send(W, 'stop', actor=sync.ACTOR)
    env.answer(W, [])
    env.clock.now += 200
    env.sql('INSERT INTO worker_inference_capabilities VALUES (?,?,?)', W, A, env.clock.now - 100)
    tournament_auto_resume.wake_phones(env.path, 1, clock=env.clock)
    assert env.poll(W, [])['kind'] == 'start'


def test_panel_view_lists_unused(env):
    env.poll(W, [A, OLD])
    assert rwc.read_commands(env.path, clock=env.clock)['workers'][0]['unused'] == [OLD]


def last_ready(env, worker, sha256, engine):
    env.sql('ALTER TABLE worker_inference_capabilities ADD COLUMN engine_id TEXT')
    env.sql('INSERT INTO worker_inference_capabilities VALUES (?,?,?,?)', worker, sha256, env.clock.now, engine)


def test_a_phone_with_llama_cpp_off_is_left_alone(env):
    # #1112: it would take the file and still report ready with nord, or not at all.
    env.poll(W, [A], llama_enabled=False)
    assert env.step() == []
    env.poll(OTHER, [], llama_enabled=True)
    assert len(env.step()) == 1
    assert env.poll(W, [A], llama_enabled=False) == {'state': 'none'}
    assert env.poll(OTHER, [], llama_enabled=True)['kind'] == 'stop'


def test_a_phone_is_used_again_once_llama_cpp_is_on(env):
    last_ready(env, W, 'd' * 64, 'nord')
    env.poll(W, [], llama_enabled=False)
    assert env.step() == []
    # The switch counts, not the readiness reported before it was changed.
    env.poll(W, [], llama_enabled=True)
    assert len(env.step()) == 1


@pytest.mark.parametrize('engine,commands', [('nord', 0), (None, 1)])
def test_an_older_app_is_judged_by_the_engine_it_was_last_ready_with(env, engine, commands):
    last_ready(env, W, 'd' * 64, engine)
    env.poll(W, [], llama_enabled=False)
    env.poll(W, [])  # an app that does not send the switch forgets the earlier one
    assert len(env.step()) == commands
