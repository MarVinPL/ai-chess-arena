"""Host-side tournament start: short-lived, one at a time, same start function."""
import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import tournament_auto_resume
import tournament_start_requests as tsr


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def env(tmp_path):
    path, clock = tmp_path / 'a.sqlite3', Clock()
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE tournaments(id INTEGER PRIMARY KEY, status TEXT)')
        db.executemany('INSERT INTO tournaments VALUES (?,?)', [(10, 'planned'), (11, 'completed')])
    return tsr.TournamentStartRequests(path, clock=clock), clock, path


def test_waits_for_ready_phones_then_starts_once(env):
    requests, _, _ = env
    requests.send(10, actor='panel')
    calls, ready = [], [False]

    def start(tournament_id):
        calls.append(tournament_id)
        if not ready[0]:
            raise tsr.PhonesNotReady('brak gotowego telefonu')

    assert requests.process(start) == 'queued'
    assert requests.history()[0]['reason'] == 'brak gotowego telefonu'
    ready[0] = True
    assert requests.process(start) == 'started'
    assert requests.process(start) is None
    assert calls == [10, 10]
    assert (requests.history()[0]['state'], requests.history()[0]['reason']) == ('started', None)


def test_other_refusal_ends_the_request(env):
    requests, _, _ = env
    requests.send(10, actor='panel')

    def start(_):
        raise RuntimeError('Inny turniej jest już uruchomiony')

    assert requests.process(start) == 'refused'
    assert requests.history()[0]['reason'] == 'Inny turniej jest już uruchomiony'
    assert requests.process(start) is None


def test_expired_or_cancelled_request_never_starts(env):
    requests, clock, _ = env
    requests.send(10, actor='panel')
    clock.now += tsr.TTL_SECONDS
    assert requests.process(pytest.fail) is None
    assert requests.history()[0]['state'] == 'expired'
    requests.send(10, actor='panel')
    assert requests.close_open('cancelled') is True
    assert requests.close_open('cancelled') is False
    assert requests.process(pytest.fail) is None


def test_send_refuses_unknown_finished_and_second(env):
    requests, _, _ = env
    for tournament_id, reason in ((99, 'unknown_tournament'), (11, 'status_completed')):
        with pytest.raises(tsr.RequestRefused, match=reason):
            requests.send(tournament_id, actor='panel')
    with pytest.raises(ValueError):
        requests.send(True, actor='panel')
    requests.send(10, actor='panel')
    with pytest.raises(tsr.RequestRefused, match='pending'):
        requests.send(10, actor='panel')


def test_restart_cancels_what_waited(env):
    requests, _, path = env
    tsr.TournamentStartRequests(path).send(10, actor='panel')
    stopping = threading.Event()
    stopping.set()
    tsr.serve(path, stopping, pytest.fail, tournament_auto_resume.TournamentAutoResume(path))
    assert (requests.history()[0]['state'], requests.history()[0]['reason']) == ('cancelled', 'server_restart')


def test_host_script_needs_the_server_switch(env):
    requests, _, _ = env
    requests.send(10, actor=tsr.AGENT)
    assert requests.process(pytest.fail) == 'refused'
    assert requests.history()[0]['reason'] == 'host_start_disabled'
    requests.send(10, actor=tsr.AGENT)
    assert requests.process(lambda _: None, allow_agent=True) == 'started'


def test_waiting_is_reported_for_its_tournament_only(env):
    requests, clock, path = env
    requests.send(10, actor='panel')
    assert tsr.waiting_until(path, 10, clock=clock) == clock.now + 1200
    assert tsr.waiting_until(path, 11, clock=clock) is None
    clock.now += 1200
    assert tsr.waiting_until(path, 10, clock=clock) is None


def test_off_unless_exactly_enabled():
    assert not tsr.enabled({})
    assert not tsr.enabled({tsr.ENV: 'true'})
    assert tsr.enabled({tsr.ENV: '1'})


def test_script_queues_and_reports(env):
    _, _, path = env
    script = Path(tsr.__file__).parent / 'scripts' / 'claude_tournament_command.py'

    def run(*args):
        return subprocess.run([sys.executable, str(script), '--db', str(path), *args],
                              capture_output=True, text=True, env={**os.environ})

    assert json.loads(run('start', '10').stdout)['ok'] is True
    again = run('start', '10')
    assert (again.returncode, json.loads(again.stdout)['reason']) == (1, 'pending')
    assert json.loads(run('status').stdout)[0]['actor'] == 'claude'
    assert json.loads(run('cancel').stdout) == {'ok': True}


def test_script_stop_ends_the_running_tournament_within_one_round(env):
    _, _, path = env
    script = Path(tsr.__file__).parent / 'scripts' / 'claude_tournament_command.py'

    def stop(tournament_id):
        done = subprocess.run([sys.executable, str(script), '--db', str(path), 'stop', tournament_id],
                              capture_output=True, text=True)
        return done.returncode, json.loads(done.stdout)

    def served():
        """What the server thread does in one round."""
        stops = []

        class OneRound:
            rounds = 0

            def wait(self, _):
                self.rounds += 1
                return self.rounds > 1

        tsr.serve(path, OneRound(), pytest.fail, tournament_auto_resume.TournamentAutoResume(path),
                  stop=lambda: stops.append(True))
        return stops

    assert stop('10') == (1, {'ok': False, 'reason': 'status_planned'})
    assert stop('99') == (1, {'ok': False, 'reason': 'unknown_tournament'})
    with sqlite3.connect(path) as db:
        db.execute("UPDATE tournaments SET status='running' WHERE id=10")
    assert served() == []
    assert stop('10') == (0, {'ok': True, 'status': 'stop_requested'})
    assert served() == [True]
    with sqlite3.connect(path) as db:
        db.execute("UPDATE tournaments SET status='stopped' WHERE id=10")
    assert served() == []
    # A new start forgets the old Stop.
    tournament_auto_resume.manual_start(path, 10)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE tournaments SET status='running' WHERE id=10")
    assert served() == []
