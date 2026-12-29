from admission_fixture import pin_fixture_models
import sqlite3
import threading
import pytest
import server
import league
import passkey_test
import chess

REAL_PREFLIGHT = server.tournament_preflight

@pytest.fixture
def arena(tmp_path, monkeypatch):
    monkeypatch.delenv("ARENA_PHONE_INFERENCE_ENABLED", raising=False)
    db=tmp_path/'arena.sqlite3'
    for module in (server, league):
        monkeypatch.setattr(module,'DB',db)
    for key,value in {
        'LOG_DIR':tmp_path/'logs','MODEL_RESPONSES_LOG':tmp_path/'responses.jsonl',
        'LIVE_EVENTS_LOG':tmp_path/'events.jsonl','tournament_runtime':None,
        'tournament_thread':None,'tournament_stop_event':threading.Event(),
        'tournament_error':'','cleanup_unneeded_models':lambda *a,**k:None,
        'tournament_preflight':lambda *a:{'ready':True,'entrants':[1,2,3],'runtime_available':True},
        '_prepare_single_model':lambda player,**k:{'path':player['name']},
        '_prepare_game_models':lambda white,black,**k:({'path':white['name']},{'path':black['name']})
    }.items():
        monkeypatch.setattr(server,key,value)
    events=[]
    monkeypatch.setattr(server,'set_live',lambda stage,message,**fields:events.append((stage,fields)))
    server.db_init()
    for name, digest in [('Alpha','a'*64),('Beta','b'*64),('Gamma','c'*64)]:
        league.register_model(name,source=f'https://example.test/{name}.gguf',license='Apache-2.0',
            license_verified=True,metadata={'filename':name+'.gguf','sha256':digest,'size_bytes':100})
    pin_fixture_models()
    tid=league.create_round_robin('JIT fixture')['id']
    class Runtime:
        def request_cancel(self): pass
        def stop(self): pass
        def shutdown(self): pass
    monkeypatch.setattr(server.runtime_factory,'create_runtime',lambda **k:Runtime())
    yield db,tid,events

def test_first_game_precedes_third_model_test_and_resume_preserves_answers(arena,monkeypatch):
    db,tid,events=arena
    calls=[]
    def answer(runtime,path,question,event,**kw):
        calls.append(('test',path))
        return {'status':'answered','answer':'fixture','seconds':0.1}
    monkeypatch.setattr(passkey_test,'ask_passkey_question',answer)
    class Runner:
        def __init__(self,runtime,*,move_provider=None):
            assert move_provider is None, "JIT local runner must not use remote inference"
        def play_game(self,white,black,event,**kw):
            calls.append(('game',white['name'],black['name']))
            event.set()
            return {'status':'stopped'}
    monkeypatch.setattr(server.engine_runner,'SequentialChessRunner',Runner)
    for _ in range(2):
        server.start_tournament(tid)
        server.tournament_thread.join(5)
        assert not server.tournament_thread.is_alive()
        with sqlite3.connect(db) as c:
            assert c.execute('select status from tournaments where id=?',(tid,)).fetchone()[0]=='stopped',server.tournament_error
            assert c.execute('select count(*) from passkey_test_answers where tournament_id=?',(tid,)).fetchone()[0]==6
    first_game=next(x for x in calls if x[0]=='game')
    tested=[x[1] for x in calls if x[0]=='test']
    assert set(tested)==set(first_game[1:])
    assert len(tested)==6
    assert calls[-2:]==[first_game,first_game]
    assert all(f.get('pairing_id') and f.get('white') and f.get('black') for stage,f in events if stage=='passkey_question')
    assert server.tournament_checkpoint.load(db,tid) is not None

@pytest.mark.parametrize('result_status',['stopped','failed',None])
def test_incomplete_control_answer_never_starts_game(arena,monkeypatch,result_status):
    db,tid,events=arena
    calls=[]
    def answer(*a,**kw):
        calls.append('test')
        return {'status':result_status,'answer':'','seconds':None}
    monkeypatch.setattr(passkey_test,'ask_passkey_question',answer)
    class Runner:
        def __init__(self,runtime,*,move_provider=None):
            assert move_provider is None, "JIT local runner must not use remote inference"
        def play_game(self,*a,**kw):
            calls.append('game')
            raise AssertionError('Incomplete control test must not start game')
    monkeypatch.setattr(server.engine_runner,'SequentialChessRunner',Runner)
    with sqlite3.connect(db) as c:
        c.execute("update tournaments set status='running' where id=?", (tid,))
    server.tournament_auto_resume.user_stop(db)
    with sqlite3.connect(db) as c:
        c.execute("update tournaments set status='stopped' where id=?", (tid,))
    server.start_tournament(tid)
    # Starting again by hand lifts the earlier Stop for the next server restart (#1020).
    with sqlite3.connect(db) as c:
        assert c.execute('select count(*) from tournament_auto_resume').fetchone()[0] == 0
    server.tournament_thread.join(5)
    assert not server.tournament_thread.is_alive()
    assert calls==['test']
    assert 'Test kontrolny modelu nie został ukończony' in server.tournament_error
    with sqlite3.connect(db) as c:
        assert c.execute('select status from tournaments where id=?',(tid,)).fetchone()[0]=='failed'
        assert c.execute('select count(*) from passkey_test_answers where tournament_id=?',(tid,)).fetchone()[0]==0
        assert c.execute("select count(*) from tournament_pairings where tournament_id=? and status!='pending'",(tid,)).fetchone()[0]==0
    assert server.tournament_checkpoint.load(db,tid) is None


def test_start_may_wait_only_when_a_ready_phone_is_all_that_is_missing(arena, monkeypatch):
    db, tid, _ = arena
    monkeypatch.setattr(server, 'tournament_preflight', REAL_PREFLIGHT)
    monkeypatch.setenv('ARENA_PHONE_INFERENCE_ENABLED', '1')
    assert server.tournament_preflight(tid)['only_phones_missing'] is True
    with pytest.raises(server.TournamentPhonesNotReadyError):
        server.start_tournament(tid)
    with sqlite3.connect(db) as c:
        c.execute('UPDATE model_versions SET license_verified=0 WHERE id=(SELECT MIN(id) FROM model_versions)')
    assert server.tournament_preflight(tid)['only_phones_missing'] is False
    with pytest.raises(server.TournamentPreflightError) as error:
        server.start_tournament(tid)
    assert not isinstance(error.value, server.TournamentPhonesNotReadyError)


def test_waiting_start_names_both_models_to_prepare(arena, monkeypatch):
    # Issue #1043: the real preflight entries have no SHA-256, so nothing was fetched.
    db, tid, _ = arena
    monkeypatch.setattr(server, 'tournament_preflight', REAL_PREFLIGHT)
    monkeypatch.setenv('ARENA_PHONE_INFERENCE_ENABLED', '1')
    monkeypatch.setenv(server.worker_model_sync.ENV, '1')
    prepared = []
    monkeypatch.setattr(server.worker_model_sync, 'prepare',
                        lambda path, digests, **kw: prepared.append(set(digests)))
    pair = server._next_phone_pair(tid)
    with pytest.raises(server.TournamentPhonesNotReadyError):
        server.start_tournament(tid)
    with sqlite3.connect(db) as c:
        expected = {c.execute('SELECT sha256 FROM model_versions WHERE model_id=?', (m,)).fetchone()[0] for m in pair}
    assert prepared == [expected] and len(expected) == 2
