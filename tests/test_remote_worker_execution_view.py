"""#359 E: durable stages of the phone job shown on the progress card."""
import json
import shutil
import sqlite3
import subprocess
import threading
from pathlib import Path
from unittest.mock import patch

import chess
import pytest

import server
import remote_worker_execution_view
from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
from remote_worker_execution_view import RemoteExecutionView
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_phone_move_provider import ArenaPhoneMoveProvider
from remote_worker_tokens import WorkerTokenStore
from test_worker_phone_move_provider import (
    MODEL, WORKER, initialize_arena_checkpoint, next_arena_checkpoint,
)

ROOT = Path(__file__).resolve().parents[1]
LIVE = {'tournament_id': 1, 'pairing_id': 42, 'execution_phase': 'game', 'stage': 'generating'}


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def phone(tmp_path):
    """A fenced (v4) job handed out by the real delivery module."""
    db, clock = tmp_path / 'view.sqlite', Clock()
    seed_assignment_admission(db, MODEL)
    delivery = WorkerInferenceDelivery(db, clock=clock)
    token = WorkerTokenStore(db, clock=clock).issue(WORKER)
    assert delivery.register_local_ready(WORKER, MODEL, 4, machine_token=token) == 'ready'
    checkpoint = initialize_arena_checkpoint(db)
    delivery.assign_from_arena(WORKER, {
        'version': 4, 'job_id': 'move_view_0001', 'fen': chess.STARTING_FEN,
        'legal_moves': sorted(move.uci() for move in chess.Board().legal_moves),
        'model_sha256': MODEL, 'max_tokens': 16, 'timeout_seconds': 60, 'variant': 'standard',
    }, admission=FIXTURE_SELECTOR)
    view = RemoteExecutionView(clock=clock)
    view.begin_tournament(1, remote=True)
    assert view.note_assignment(42, WORKER, 'move_view_0001')
    return db, clock, delivery, token, view, checkpoint


def submit(db, delivery, uci='e2e4'):
    job = delivery.poll_assigned_job(WORKER)['job']
    delivery.submit_inference_result(WORKER, {
        'version': 2, 'job_id': job['job_id'], 'uci': uci, 'lease_token': job['lease_token']})


def test_stages_follow_durable_state_without_claiming_inference(phone):
    db, clock, delivery, _token, view, checkpoint = phone
    first = view.snapshot(db, LIVE)
    assert (first['state'], first['assigned_at'], first['delivered_at']) == ('ASSIGNED', 1000.0, None)
    assert first['deadline_at'] == 1060.0 and first['arena_waiting']

    clock.now = 1003.0
    view.note_delivery(WORKER, 'move_view_0001')
    clock.now = 1009.0
    view.note_delivery(WORKER, 'move_view_0001')  # A later poll keeps the first time.
    seen = view.snapshot(db, LIVE)
    assert (seen['state'], seen['delivered_at'], seen['presence']) == ('DELIVERED', 1003.0, 'online')

    submit(db, delivery)
    received = view.snapshot(db, LIVE)
    assert (received['state'], received['committed_ply']) == ('RESULT_RECEIVED', None)

    after, _ = next_arena_checkpoint(checkpoint, 'e2e4')
    delivery.finalize_arena_result(WORKER, 'move_view_0001', 'e2e4', tournament_id=1, checkpoint=after)
    done = view.snapshot(db, {**LIVE, 'stage': 'move_played'})
    assert (done['state'], done['committed_ply'], done['deadline_at']) == ('CHECKPOINT_COMMITTED', 1, None)


def test_view_has_no_secrets_and_writes_nothing(phone):
    db, _clock, delivery, token, view, _ = phone
    lease = delivery.poll_assigned_job(WORKER)['job']['lease_token']
    with sqlite3.connect(db) as conn:
        before = list(conn.iterdump())
    text = json.dumps(view.snapshot(db, LIVE))
    assert lease not in text and token not in text and 'lease' not in text
    with sqlite3.connect(db) as conn:
        assert list(conn.iterdump()) == before


def test_expired_unknown_and_missing_evidence_are_not_a_running_stage(phone):
    db, clock, _delivery, _token, view, _ = phone
    clock.now = 1060.0
    assert view.snapshot(db, LIVE)['state'] == 'EXPIRED'
    assert view.snapshot(db, LIVE)['presence'] == 'stale'
    assert not view.snapshot(db, {**LIVE, 'stage': 'game_failed'})['arena_waiting']
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE worker_job_safety SET state='unknown'")
    assert view.snapshot(db, LIVE)['state'] == 'UNKNOWN'
    empty = view.snapshot(db.with_name('empty.sqlite'), LIVE)
    assert (empty['state'], empty['last_signal_at']) == ('UNKNOWN', None)


def test_stop_request_ack_and_pause_are_separate(phone):
    db, _clock, _delivery, _token, view, _ = phone
    assert view.snapshot(db, LIVE)['stop_state'] is None
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO worker_update_pause_requests (worker_id,job_id,request_id,phase,created_at) "
                     "VALUES (?,'move_other_0001','r1','acknowledged',1)", (WORKER,))
    assert view.snapshot(db, LIVE)['stop_state'] is None  # Another job's ACK.
    for phase, expected in (('requested', 'STOP_REQUESTED'), ('acknowledged', 'STOP_ACKNOWLEDGED')):
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE worker_update_pause_requests SET job_id='move_view_0001',phase=?", (phase,))
        assert view.snapshot(db, LIVE)['stop_state'] == expected
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO worker_update_resume VALUES (?,'move_view_0001','r1','{}','x',1)", (WORKER,))
    assert view.snapshot(db, LIVE)['stop_state'] == 'PAUSED'


def test_other_context_never_inherits_the_job(phone):
    db, _clock, _delivery, _token, view, _ = phone
    for change in ({'tournament_id': 2}, {'pairing_id': 43}, {'pairing_id': None},
                   {'execution_phase': 'model_test'}):
        assert view.snapshot(db, {**LIVE, **change}) is None
    view.note_delivery('android_other_phone_1', 'move_view_0001')
    view.note_delivery(WORKER, 'move_older_0001')
    assert view.snapshot(db, LIVE)['state'] == 'ASSIGNED'
    view.begin_tournament(1, remote=True)  # Resume of the same tournament.
    assert view.snapshot(db, LIVE) is None
    view.begin_tournament(1, remote=False)
    assert not view.is_remote(1) and not view.is_remote(None)


def test_delivery_before_the_assignment_report_is_kept(phone):
    db, _clock, _delivery, _token, view, _ = phone
    view.begin_tournament(1, remote=True)
    view.note_delivery(WORKER, 'move_view_0001')
    view.note_assignment(42, WORKER, 'move_view_0001')
    assert view.snapshot(db, LIVE)['state'] == 'DELIVERED'


def test_live_payload_names_the_phone_as_executor(phone):
    db, _clock, _delivery, _token, view, _ = phone
    status = {**LIVE, 'events': [{}], 'game_state': 'active'}
    with patch.object(server, 'live_status', status), patch.object(server, 'DB', db), \
            patch.object(server, '_local_execution_resources', return_value={}), \
            patch.object(remote_worker_execution_view, 'current', view):
        live = server.get_live()
        assert (live['executor'], live['remote_worker_status']) == ('remote', 'observed')
        assert live['remote_execution']['state'] == 'ASSIGNED'
        status['execution_phase'] = 'model_test'  # Passkey questions run on the VPS.
        assert server.get_live()['executor'] == 'local'
        assert server.get_live()['remote_execution'] is None
        status['stage'] = 'stopped'
        assert server.get_live()['executor'] is None


def test_repeated_assignment_report_adds_no_event():
    status = {'stage': 'idle', 'events': []}
    with patch.object(server, 'live_status', status), patch.object(server, '_append_jsonl') as log, \
            patch.object(server.time, 'time', side_effect=[10, 20]):
        assert not server.refresh_live('move_1')
        server.set_live('generating', 'x', job_id='move_1', worker_id=WORKER)
        assert not server.refresh_live('move_2')
        assert server.refresh_live('move_1')
    assert (status['updated_at'], status['stage_started_at'], len(status['events'])) == (20, 10, 1)
    assert log.call_count == 1


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js unavailable')
def test_card_describes_each_stage():
    script = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync('web/js/arena.js','utf8');
const start=source.indexOf('function renderLocalExecutionResources(');
const end=source.indexOf('async function refreshLive()',start);
const nodes=Object.fromEntries(['stage','context','time','resources','download','bytes'].map(k=>['[data-execution-'+k+']',{textContent:''}]));
const sandbox=vm.createContext({document:{querySelectorAll:()=>[{querySelector:s=>nodes[s]}]}});
vm.runInContext(source.slice(start,end),sandbox);
const text=k=>nodes['[data-execution-'+k+']'].textContent;
const show=(remote,live={})=>sandbox.renderExecutionProgress({stage:'generating',message:'Zadanie przydzielone telefonowi',
  tournament_id:1,pairing_id:42,execution_phase:'game',game_state:'active',executor:'remote',
  remote_worker_status:'observed',remote_execution:remote&&{worker_id:'phone_1',arena_waiting:true,presence:'online',last_signal_at:100,...remote},...live},105);
for(const [state,label] of [['ASSIGNED','jeszcze go nie odebrał'],['DELIVERED','Telefon odebrał zadanie'],
  ['RESULT_RECEIVED','zapis niepotwierdzony'],['EXPIRED','Minął czas'],['UNKNOWN','Etap nieznany'],['bogus','Etap nieznany']]){
  show({state});
  assert(text('stage').includes(label),text('stage'));
  assert(!text('stage').includes('oblicza')&&!text('stage').includes('przydzielone telefonowi'));
  assert(text('context').includes('telefon (Worker)')&&!text('context').includes('lokalny VPS'));
}
show({state:'DELIVERED',assigned_at:90,delivered_at:95,deadline_at:200});
for(const part of ['Przydzielono: ','Odebrano przez telefon: ','Limit czasu: '])assert(text('time').includes(part));
show({state:'CHECKPOINT_COMMITTED',committed_ply:7,committed_at:101},{stage:'move_played',message:'Ruch 7: e4'});
assert(text('stage').includes('Ruch 7: e4')&&text('stage').includes('Telefon: Ruch zapisany (półruch 7)'));
show({state:'ASSIGNED',stop_state:'STOP_REQUESTED',presence:'stale'});
assert(text('context').includes('zatrzymanie niepotwierdzone')&&text('context').includes('Ostatni sygnał telefonu: '));
show({state:'DELIVERED',arena_waiting:false},{stage:'game_failed',message:'Błąd',game_state:'failed'});
assert(text('stage').includes('Arena już nie czeka'));
show({state:'ASSIGNED',last_signal_at:null,presence:'unknown'});
assert(text('context').includes('Brak sygnału z telefonu'));
show(null);
assert(text('stage').includes('Zadanie przydzielone telefonowi'));
"""
    subprocess.run(['node', '-e', script], cwd=ROOT, check=True)
