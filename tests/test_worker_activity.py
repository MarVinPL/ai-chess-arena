"""#1022: the phone learns what is happening now, and nothing about another Worker."""
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess

import pytest

import league
from remote_worker_activity import worker_activity
from remote_worker_inference_delivery import WorkerInferenceDelivery

ROOT = Path(__file__).resolve().parents[1]
ME, OTHER, THIRD = "phone_me_123456", "phone_other_1234", "phone_third_1234"
FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 14"
NOW = 2_000_000.0


@pytest.fixture
def arena(tmp_path, monkeypatch):
    path = tmp_path / "arena.sqlite"
    monkeypatch.setattr(league, "DB", path)
    monkeypatch.setenv("ARENA_PHONE_INFERENCE_ENABLED", "1")
    league.init()
    WorkerInferenceDelivery(path)
    with sqlite3.connect(path) as db:
        for number, worker in enumerate((ME, OTHER, THIRD), 1):
            db.execute("INSERT INTO league_models(id,name,created_at) VALUES(?,?,'x')", (number, f"Model {number}"))
            db.execute("INSERT INTO model_versions(id,model_id,version_key,sha256,created_at) VALUES(?,?,'v',?,'x')",
                       (number, number, str(number) * 64))
            db.execute("INSERT INTO worker_inference_capabilities(worker_id,model_sha256,checked_at) VALUES(?,?,?)",
                       (worker, str(number) * 64, NOW))
            db.execute("INSERT INTO worker_job_safety(worker_id,job_id,state,deadline,updated_at) "
                       "VALUES(?,NULL,'idle_confirmed',NULL,?)", (worker, NOW))
        db.execute("INSERT INTO tournaments(id,name,created_at) VALUES(10,'T','x')")
        db.executemany("INSERT INTO tournament_entries VALUES(10,?,?)", [(1, 1), (2, 2)])
        db.executemany("INSERT INTO tournament_pairings(id,tournament_id,white_model_id,black_model_id,leg,status)"
                       " VALUES(?,10,?,?,1,?)", [(5, 1, 2, "completed"), (6, 2, 1, "running")])
    return path


def live(stage, **fields):
    return {"stage": stage, "tournament_id": 10, "pairing_id": 6, "stage_started_at": NOW - 35, **fields}


def test_each_side_of_the_game_sees_its_own_turn(arena):
    event = live("generating", worker_id=ME, job_id="move_secret", fen=FEN, model="Model 1")
    common = {"tournament_id": 10, "game": 2, "games": 2, "move": 14, "color": "black",
              "model": "Model 1", "elapsed_seconds": 35}
    assert worker_activity(arena, ME, event, now=NOW) == {**common, "state": "my_move"}
    other = worker_activity(arena, OTHER, event, now=NOW)
    assert other == {**common, "state": "opponent_move"}
    assert not any(secret in json.dumps(other) for secret in (ME, "move_secret", "rnbqkbnr"))


def test_a_worker_outside_the_tournament_learns_only_that_one_is_running(arena):
    event = live("generating", worker_id=ME, fen=FEN, model="Model 1")
    assert worker_activity(arena, THIRD, event, now=NOW) == {"state": "other_tournament"}
    assert worker_activity(arena, THIRD, live("completed"), now=NOW) == {"state": "idle"}


def test_games_played_on_the_vps_are_not_the_phones(arena, monkeypatch):
    monkeypatch.delenv("ARENA_PHONE_INFERENCE_ENABLED")
    assert worker_activity(arena, ME, live("generating", fen=FEN), now=NOW) == {"state": "other_tournament"}


@pytest.mark.parametrize("event,expected", [
    (live("passkey_generating", question_no=2, model="Model 2"),
     {"state": "model_check", "question": 2, "model": "Model 2"}),
    (live("passkey_question", question_no=0, model="Model 2"),
     {"state": "model_check", "question": 0, "model": "Model 2"}),
    (live("waiting_for_phones"), {"state": "waiting_for_phones"}),
    (live("pairing_select"), {"state": "preparing"}),
    (live("move_played", fen=FEN, model="Model 1"), {"state": "game", "move": 14, "color": "black"}),
    (live("game_running", fen=None), {"state": "game"}),
])
def test_stages_become_closed_codes(arena, event, expected):
    view = worker_activity(arena, ME, event, now=NOW)
    assert view == {"tournament_id": 10, "game": 2, "games": 2, "elapsed_seconds": 35, **expected}


@pytest.mark.parametrize("stage,state", [
    ("completed", "finished"), ("stopped", "stopped"), ("error", "failed"), ("blocked", "failed")])
def test_an_ended_tournament(arena, stage, state):
    assert worker_activity(arena, ME, live(stage, error="/private/path"), now=NOW) == {
        "state": state, "tournament_id": 10}


def test_the_reason_a_phone_cannot_play_comes_first(arena):
    event = live("waiting_for_phones")
    with sqlite3.connect(arena) as db:
        db.execute("UPDATE worker_job_safety SET state='unknown' WHERE worker_id=?", (ME,))
    assert worker_activity(arena, ME, event, now=NOW) == {"state": "unconfirmed"}
    with sqlite3.connect(arena) as db:
        # A pending one-time ticket clears the state with the next readiness report.
        db.execute("INSERT INTO worker_idle_update_recovery(worker_id,released_at) VALUES(?,?)", (ME, NOW))
    assert worker_activity(arena, ME, event, now=NOW)["state"] == "waiting_for_phones"
    with sqlite3.connect(arena) as db:
        db.execute("INSERT INTO worker_update_holds VALUES(?,?,?,?)", (ME, "a" * 64, NOW, NOW + 50))
    assert worker_activity(arena, ME, event, now=NOW) == {"state": "paused"}


@pytest.mark.parametrize("event", [None, {}, {"stage": "idle"}, {"stage": "error", "tournament_id": True}])
def test_no_tournament(arena, event):
    assert worker_activity(arena, ME, event, now=NOW) == {"state": "idle"}


def test_the_view_never_writes_and_survives_an_empty_database(arena, tmp_path):
    before = arena.read_bytes()
    worker_activity(arena, ME, live("generating", worker_id=ME, fen=FEN), now=NOW)
    assert arena.read_bytes() == before
    assert worker_activity(tmp_path / "empty.sqlite", ME, live("starting"), now=NOW) == {"state": "other_tournament"}


def test_page_turns_codes_into_plain_words():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    html = (ROOT / "remote_worker_gui/public/index.html").read_text(encoding="utf-8")
    script = html[html.index("// #1022: one plain answer"):html.index("function showComputeStatus(){")]
    harness = """
const assert=require('node:assert/strict');
const nodes={},notices=[];let accept=true;
global.document={getElementById:id=>nodes[id]??={dataset:{},textContent:'',hidden:false}};
global.window={arenaBackground:false,__TAURI__:{core:{invoke:async(name,args)=>{notices.push([name,args]);return accept;}}}};
let phonePaired=false,phoneSupported=false,phoneWorkerEnabled=false,phoneWorkerRunning=false;
""" + script + """
const on={paired:true,enabled:true,running:true,job:'ready',error:''};
const say=(activity,local={},failed=false,since=0)=>{const v=describeWorkerNow({...on,...local},activity,failed,since);return [v.title,v.detail.trim(),v.game];};
const game={tournament_id:10,game:1,games:2,move:14,color:'black',model:'Llama 3.2',elapsed_seconds:55};
(async()=>{
 assert.equal(say(null,{paired:false})[0],'Brak połączenia z Areną');
 assert.deepEqual(say({...game,state:'my_move'},{},false,10),['Telefon liczy ruch','Trwa 1 min.','Turniej #10 · partia 1 z 2 · ruch 14 (czarne) · Llama 3.2']);
 assert.equal(say({...game,state:'my_move'},{job:'received_not_applied'})[0],'Arena zapisuje ruch');
 assert.equal(say({...game,state:'opponent_move'})[0],'Myśli przeciwnik');
 assert.equal(say({state:'model_check',question:2,model:'Llama 3.2'})[0],'Pytania kontrolne: 2 z 3');
 assert.equal(say({state:'model_check',question:0})[0],'Pytanie kontrolne');
 assert.match(say({state:'waiting_for_phones'})[1],/Ten telefon jest gotowy/);
 assert.match(say({state:'waiting_for_phones'},{job:'blocked'})[1],/nie przyjęła jeszcze gotowości/);
 assert.match(say({state:'unconfirmed'},{job:'blocked'})[1],/Zezwól na aktualizację teraz/);
 assert.equal(say({state:'my_move'},{job:'no_native_model'})[0],'Brak modelu w telefonie');
 assert.equal(say(null,{},true)[0],'Stan Areny nieznany');
 // #1039: a lost connection is not "stopped"; the phone goes on by itself.
 assert.deepEqual(say({...game,state:'my_move'},{job:'arena_unreachable'}).slice(0,2),['Brak łączności z Areną','Telefon próbuje dalej sam. Nic nie musisz robić.']);
 // A stopped phone says so first, with the reason and what waits for it.
 let stopped=say({...game,state:'opponent_move'},{enabled:false,running:false,error:'Brak sieci.'});
 assert.equal(stopped[0],'Zatrzymany po błędzie');assert.match(stopped[1],/^Brak sieci\\. Naciśnij Start.*Turniej #10 trwa\\.$/);
 assert.deepEqual(say({state:'idle'},{enabled:false,running:false}),['Zatrzymany','Naciśnij Start, aby odbierać zadania.','']);
 assert.equal(say(null,{enabled:false})[0],'Kończy bieżący ruch');
 assert.equal(say(null,{enabled:false,running:false,job:'engine_disabled'})[0],'Silnik jest wyłączony');
 // An older Arena sends no state, a newer one may send an unknown code.
 assert.equal(say(null)[0],'Czeka na zadanie');assert.equal(say({state:'something_new'})[0],'Czeka na zadanie');

 phonePaired=phoneSupported=phoneWorkerEnabled=true;
 arenaActivity={at:Date.now(),value:{...game,state:'opponent_move'},failed:false};
 showWorkerNow();
 assert.equal(nodes.workerNowTitle.textContent,'Myśli przeciwnik');assert.deepEqual(notices,[]);
 window.arenaBackground=true;showWorkerNow();
 arenaActivity.value.elapsed_seconds=300;showWorkerNow();          // time alone is not news
 assert.deepEqual(notices,[['background_status',{title:'Myśli przeciwnik',text:'Turniej #10 · partia 1 z 2 · ruch 14 (czarne) · Llama 3.2'}]]);
 await new Promise(setImmediate);
 accept=false;arenaActivity.value={state:'idle'};showWorkerNow();await new Promise(setImmediate);
 showWorkerNow();assert.equal(notices.length,3);                   // the service was not up yet: again
 phoneSupported=false;showWorkerNow();assert.equal(nodes.workerNow.hidden,true); // a computer
})().catch(e=>{console.error(e);process.exit(1);});
"""
    subprocess.run(["node", "-e", harness], check=True)


def test_notification_is_updated_only_while_the_service_runs():
    kotlin = (ROOT / "remote_worker_gui/android/WorkerBackground.kt").read_text(encoding="utf-8")
    body = kotlin[kotlin.index("fun showStatus("):kotlin.index("internal fun stopIntent(")]
    assert body.count("WorkerPush.handledInBackground") == 2  # also after reaching the main thread
    assert "startForeground" not in body
    rust = (ROOT / "remote_worker_gui/src-tauri/src/lib.rs").read_text(encoding="utf-8")
    assert "background_status, suspend_background_for_update" in rust
