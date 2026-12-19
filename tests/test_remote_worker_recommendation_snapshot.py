"""Actual coordinator SQLite snapshots, with synthetic runtime evidence only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import sqlite3

import pytest

import league
import model_admission
import tournament_checkpoint
from admission_fixture import pin_fixture_models
from android_model_resource_policy import (
    AndroidMemoryEstimate, AndroidModelConfiguration, AndroidOperatorLimits,
)
from model_allowlist import resolve_admitted_artifact
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_recommendations import DecisionWindow, read_recommendation_telemetry
from remote_worker_recommendation_snapshot import (
    RuntimeFitEvidence, SelectedExecution, read_coordinator_recommendations,
)
from remote_worker_result_journal import WorkerResultJournal
from remote_worker_tokens import WorkerTokenStore
from worker_telemetry import TelemetryReport, WorkerTelemetryStore

WORKER = 'android_test_01'
OTHER = 'android_test_02'
NOW = 1_780_000_000.0


@pytest.fixture
def arena(tmp_path, monkeypatch):
    path = tmp_path / 'arena.sqlite3'
    monkeypatch.setattr(league, 'DB', path)
    monkeypatch.setattr(league, 'MODEL_DIR', tmp_path/'managed')
    league.init()
    tournament_checkpoint.ensure_schema(path)
    with closing(league.connect()) as db, db:
        db.execute('ALTER TABLE tournaments ADD COLUMN resume_blocked INTEGER NOT NULL DEFAULT 0')
        for n, digest in [('alpha','a'*64),('beta','b'*64)]:
            mid = db.execute("INSERT INTO league_models(name,created_at) VALUES(?,'test')",(n,)).lastrowid
            db.execute("""INSERT INTO model_versions(model_id,version_key,filename,sha256,size_bytes,
                source,license,license_verified,created_at) VALUES(?,'q4',?,?,100,?,'MIT',1,'test')""",
                (mid,n+'.gguf',digest,f'https://huggingface.co/fixture/{n}'))
    pin_fixture_models()
    tournament_id = league.create_round_robin('Synthetic')['id']
    with closing(league.connect()) as db, db:
        db.execute("UPDATE tournaments SET status='running' WHERE id=?",(tournament_id,))
        pair = league.pending_league_pairings(db,tournament_id,limit=1).fetchone()
        mid = pair['white_model_id']
        version = db.execute('SELECT version_id FROM tournament_entries WHERE tournament_id=? AND model_id=?',
                             (tournament_id,mid)).fetchone()[0]
        approval = resolve_admitted_artifact(db,model_id=mid,version_id=version,scope='PURE_AI')
    configuration = AndroidModelConfiguration(approval['sha256'],approval['size_bytes'],'cpu',2048,2)
    selected = SelectedExecution(tournament_id,pair['id'],'white',mid,version,approval['decision_id'],
                                 'PURE_AI',configuration)
    clock = [NOW]
    now = lambda:clock[0]
    delivery = WorkerInferenceDelivery(path,clock=now)
    WorkerResultJournal(path,clock=now)
    tokens = WorkerTokenStore(path,clock=now)
    telemetry = WorkerTelemetryStore(path,clock=now)
    telemetry.ensure_schema()
    secrets = {}
    for worker in (WORKER,OTHER):
        token = tokens.issue(worker,ttl_seconds=60)
        secrets[worker]=token
        assert delivery.register_local_ready(worker,configuration.sha256,4,machine_token=token)=='ready'
        epoch=telemetry.set_consent(worker,token,enabled=True)['consent_epoch']
        ms=int(now()*1000)
        telemetry.record(TelemetryReport(1,worker,epoch,'profile',1,'1'*32,ms,
            {'declared':{},'detected':{'process_logical_processors':4}}),token)
        telemetry.record(TelemetryReport(1,worker,epoch,'resources',1,'2'*32,ms,
            {'system_ram_available_bytes':200,'app_storage_available_bytes':200,'active':None}),token)
    return path,selected,clock,tokens,telemetry,secrets


def fit_reader(db, selection, worker_id, now_ms):
    """Test-only trusted evidence, using the *same* transaction.

    Real backend/limits/estimate/cache provenance is not yet available.
    Synthetic values exercise integration, not the physical Android.
    """
    assert db.in_transaction and db.execute('PRAGMA query_only').fetchone()==(1,)
    t=read_recommendation_telemetry(db,worker_id,now_ms=now_ms)
    if not t.consent_epoch or not t.snapshot['resources']:
        return None
    return RuntimeFitEvidence(worker_id,selection,t.consent_epoch,t.snapshot['resources']['sample_id'],
        DecisionWindow(now_ms,now_ms+10000),AndroidOperatorLimits(10,10),
        frozenset({'cpu'}),AndroidMemoryEstimate(selection.configuration,100,40,30))


def evaluate(arena, *, selection=None, reader=fit_reader, worker_ids=None):
    path,selected,clock,*_=arena
    return read_coordinator_recommendations(path,selection or selected,worker_ids=worker_ids,
        runtime_evidence_reader=reader,clock=lambda:clock[0])


def dump(path):
    with closing(sqlite3.connect(path)) as db:
        return '\n'.join(db.iterdump())


def write(path,sql,params=()):
    with closing(sqlite3.connect(path)) as db,db:
        db.execute(sql,params)


def test_one_connection_read_only_rank_and_no_fabricated_fit(arena,monkeypatch):
    path,selected,*_=arena
    before=dump(path)
    connections=[]
    original=sqlite3.connect
    def connect(*args,**kwargs):
        assert args[0].endswith('?mode=ro') and kwargs['uri']
        db=original(*args,**kwargs)
        connections.append(db)
        return db
    with monkeypatch.context() as m:
        m.setattr(sqlite3,'connect',connect)
        result=evaluate(arena)
    assert len(connections)==1
    assert result.queue_reason=='queue_current' and result.admission_reason=='admission_current'
    assert result.selected_pairing_id==selected.pairing_id
    assert [(r.worker_id,r.status,r.rank) for r in result.recommendations]==[
        (WORKER,'recommended',1),(OTHER,'recommended',2)]
    assert all(r.valid_until_ms==int(NOW*1000)+5000 for r in result.recommendations)
    missing=evaluate(arena,reader=None)
    assert all(r.status=='unknown' and r.rank is None for r in missing.recommendations)
    assert dump(path)==before


@pytest.mark.parametrize('mutation',[
    "INSERT INTO worker_update_holds VALUES ('android_test_01','synthetic',1,2)",
    "INSERT INTO worker_model_maintenance_holds VALUES ('android_test_01','synthetic',1,2)",
    "INSERT INTO worker_journal_init_fences VALUES ('android_test_01','synthetic',X'00',1)",
    "INSERT INTO worker_resource_reservations VALUES ('android_test_01','synthetic','prepare_gguf',X'00','{}',1,2)",
    "INSERT INTO worker_update_pause_requests VALUES ('android_test_01','job_test','req_test','requested',1,NULL)",
    "INSERT INTO worker_update_resume VALUES ('android_test_01','job_test','req_test','{}','digest',1)",
    "INSERT INTO worker_idle_update_recovery VALUES ('android_test_01',1)",
    "INSERT INTO worker_inference_assignments(worker_id,job_id,job_json,created_at) VALUES ('android_test_01','job_test','{}',1)",
    "INSERT INTO worker_result_journal(job_id,worker_id,result_json,state,created_at) VALUES ('job_test','android_test_01','{}','pending_application',1)",
    "UPDATE worker_job_safety SET state='unknown' WHERE worker_id='android_test_01'",
    "UPDATE worker_job_safety SET deadline=1 WHERE worker_id='android_test_01'",
    "UPDATE worker_inference_capabilities SET checked_at=1 WHERE worker_id='android_test_01'",
    "UPDATE worker_inference_capabilities SET protocol_version=2 WHERE worker_id='android_test_01'",
    "UPDATE worker_inference_capabilities SET model_sha256='wrong' WHERE worker_id='android_test_01'",
    "DELETE FROM worker_assignment_liveness WHERE worker_id='android_test_01'",
])
def test_shared_blockers_dominate_fit(arena,mutation):
    path,*_=arena
    write(path,mutation)
    before=dump(path)
    result=evaluate(arena)
    rows={r.worker_id:r for r in result.recommendations}
    assert rows[WORKER].status=='unavailable' and 'worker_blocked' in rows[WORKER].reasons
    assert rows[OTHER].status=='recommended' and rows[OTHER].rank==1
    assert dump(path)==before


@pytest.mark.parametrize('field,value',[
    ('decision_id',999),('version_id',999),('side','black'),
])
def test_exact_selection_not_sha_only(arena,field,value):
    path,selected,*_=arena
    before=dump(path)
    result=evaluate(arena,selection=replace(selected,**{field:value}))
    assert all(r.status=='unavailable' for r in result.recommendations)
    assert dump(path)==before


def test_revoked_opponent_blocks(arena):
    path,selected,*_=arena
    with closing(league.connect()) as db,db:
        opponent=db.execute('SELECT black_model_id FROM tournament_pairings WHERE id=?',
                            (selected.pairing_id,)).fetchone()[0]
        model_admission.apply_decision(db,model_id=opponent,action='revoke',confirm=True,reason='test')
    result=evaluate(arena)
    assert result.admission_reason=='exact_admission_blocked'
    assert all(r.status=='unavailable' for r in result.recommendations)


def test_current_credential_consent_and_same_clock_new_epoch(arena):
    path,selected,clock,tokens,store,secrets=arena
    epoch=store.consent(WORKER,secrets[WORKER])['consent_epoch']
    store.set_consent(WORKER,secrets[WORKER],enabled=False,expected_epoch=epoch)
    rows={r.worker_id:r for r in evaluate(arena).recommendations}
    assert rows[WORKER].status=='unknown' and 'telemetry_consent_disabled' in rows[WORKER].reasons
    replacement=tokens.issue(WORKER)
    rows={r.worker_id:r for r in evaluate(arena).recommendations}
    assert rows[WORKER].status=='unavailable' and 'worker_blocked' in rows[WORKER].reasons
    assert WorkerInferenceDelivery(path,clock=lambda:clock[0]).register_local_ready(
        WORKER,selected.configuration.sha256,4,machine_token=replacement)=='ready'
    off=store.consent(WORKER,replacement)
    new_epoch=store.set_consent(WORKER,replacement,enabled=True,expected_epoch=off['consent_epoch'])['consent_epoch']
    assert epoch!=new_epoch
    rows={r.worker_id:r for r in evaluate(arena).recommendations}
    assert rows[WORKER].status=='unknown' and rows[WORKER].resource_sample_id is None
    tokens.revoke(WORKER)
    assert {r.worker_id:r for r in evaluate(arena).recommendations}[WORKER].status=='unavailable'


@pytest.mark.parametrize('mutation',['hold','rotate','consent','assignment','admission','checkpoint'])
def test_parallel_writer_next_snapshot_observes_change_without_mixing(arena,mutation):
    path,selected,clock,tokens,store,secrets=arena
    write(path,'PRAGMA journal_mode=WAL')
    once=[False]
    def writer():
        if mutation=='hold':
            write(path,'INSERT INTO worker_update_holds VALUES (?,?,?,?)',(WORKER,'hold',1,2))
        elif mutation=='rotate':
            tokens.issue(WORKER)
        elif mutation=='consent':
            current=store.consent(WORKER,secrets[WORKER])
            store.set_consent(WORKER,secrets[WORKER],enabled=False,expected_epoch=current['consent_epoch'])
        elif mutation=='assignment':
            import chess
            job = {'version':4, 'job_id':'job_test_01', 'fen':chess.STARTING_FEN,
                   'model_sha256':selected.configuration.sha256, 'timeout_seconds':60,
                   'max_tokens':16, 'variant':'standard',
                   'legal_moves':sorted(m.uci() for m in chess.Board().legal_moves)}
            assert WorkerInferenceDelivery(path,clock=lambda:clock[0]).assign_from_arena(WORKER,job, admission=dict(model_id=selected.model_id, version_id=selected.version_id, decision_id=selected.decision_id, scope=selected.scope))=='job_test_01'
        elif mutation=='admission':
            with closing(league.connect()) as db,db:
                model_admission.apply_decision(db,model_id=selected.model_id,action='revoke',confirm=True,reason='test')
        else:
            tournament_checkpoint.save(path,selected.tournament_id,
                {'schema_version':1,'tournament_id':selected.tournament_id,
                 'pairing':{'id':selected.pairing_id},'side_to_move':'white'})
    def reader(db,selection,worker,now_ms):
        if not once[0]:
            once[0]=True
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(writer).result(timeout=8)
        return fit_reader(db,selection,worker,now_ms)
    old=evaluate(arena,reader=reader)
    assert all(r.status=='recommended' for r in old.recommendations)
    new=evaluate(arena)
    row={r.worker_id:r for r in new.recommendations}[WORKER]
    assert row.status==('unknown' if mutation in ('consent','checkpoint') else 'unavailable')
    assert old.computed_at_ms==new.computed_at_ms
    after=dump(path)
    evaluate(arena)
    assert dump(path)==after


def test_queue_priority_checkpoint_running_and_draft_no_seeding(arena):
    path,selected,*_=arena
    with closing(league.connect()) as db:
        other=db.execute("SELECT id,white_model_id FROM tournament_pairings WHERE id<>? ORDER BY id LIMIT 1",
                         (selected.pairing_id,)).fetchone()
    later=evaluate(arena,selection=replace(selected,pairing_id=other[0],model_id=other[1]))
    assert later.selected_pairing_id==selected.pairing_id and later.queue_reason=='pairing_not_next'
    tournament_checkpoint.save(path,selected.tournament_id,
        {'schema_version':1,'tournament_id':selected.tournament_id,'pairing':{'id':other[0]}})
    prioritized=evaluate(arena)
    assert prioritized.selected_pairing_id==other[0] and prioritized.queue_reason=='pairing_not_next'
    write(path,"UPDATE tournament_checkpoints SET sha256='corrupt'")
    assert evaluate(arena).queue_reason=='checkpoint_blocked'
    tournament_checkpoint.delete(path,selected.tournament_id)
    write(path,"UPDATE tournament_pairings SET status='running' WHERE id=?",(selected.pairing_id,))
    assert evaluate(arena).queue_reason=='checkpoint_blocked'
    write(path,"UPDATE tournament_pairings SET status='completed'")
    write(path,"UPDATE tournaments SET rules_version='2'")
    before=dump(path)
    assert evaluate(arena).queue_reason=='no_existing_pairing'
    assert dump(path)==before


def test_runtime_evidence_wrong_epoch_sample_configuration_or_expired(arena):
    for change in (
        {'consent_epoch':'f'*32}, {'resource_sample_id':'f'*32},
        {'window':DecisionWindow(1,2)}, {'worker_id':'wrong'},
        {'selection':replace(arena[1],decision_id=999)},
        {'verified_cached_sha256':'f'*64},
    ):
        def reader(db,selection,worker,now_ms):
            return replace(fit_reader(db,selection,worker,now_ms),**change)
        assert all(r.status=='unknown' for r in evaluate(arena,reader=reader).recommendations)


def test_missing_authority_and_missing_db_fail_closed(arena,tmp_path):
    path,*_=arena
    write(path,'DROP TABLE worker_resource_reservations')
    assert all(r.status=='unknown' for r in evaluate(arena).recommendations)
    missing=tmp_path/'missing.sqlite3'
    with pytest.raises(sqlite3.OperationalError):
        read_coordinator_recommendations(missing,arena[1])
    assert not missing.exists()


def test_reader_cannot_write_and_parallel_readers_are_deterministic(arena):
    before=dump(arena[0])
    def reader(db,*args):
        db.execute("UPDATE tournaments SET status='stopped'")
    with pytest.raises(sqlite3.OperationalError):
        evaluate(arena,reader=reader)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:evaluate(arena),range(12)))
    assert all(r==results[0] for r in results)
    assert dump(arena[0])==before


def test_digest_alias_ambiguity_is_not_exact_android_admission(arena):
    path,selected,*_=arena
    with closing(league.connect()) as db,db:
        db.execute("""INSERT INTO model_versions(model_id,version_key,filename,sha256,size_bytes,
            source,license,license_verified,metadata_json,created_at)
            SELECT model_id,'second','other.gguf',sha256,size_bytes,source,license,license_verified,
            metadata_json,created_at FROM model_versions WHERE id=?""",(selected.version_id,))
    result=evaluate(arena)
    assert result.admission_reason=='exact_admission_blocked'
    assert all(r.status=='unavailable' for r in result.recommendations)


def test_existing_draft_round_priority_and_no_round_creation(arena):
    path,selected,*_=arena
    with closing(league.connect()) as db,db:
        pair=db.execute('SELECT white_model_id,black_model_id FROM tournament_pairings WHERE id=?',
                        (selected.pairing_id,)).fetchone()
        db.execute("UPDATE tournament_pairings SET status='completed'")
        db.execute("UPDATE tournaments SET rules_version='2'")
        for seed,mid in enumerate(pair,1):
            db.execute('INSERT INTO tournament_seeds VALUES(?,?,?)',(selected.tournament_id,mid,seed))
        # Deliberately insert match 2 before match 1. No scheduling mutation.
        db.execute("UPDATE tournament_pairings SET stage='draft',round_no=1,match_no=2,status='pending' WHERE id=?",
                   (selected.pairing_id,))
        other=db.execute("SELECT id,white_model_id FROM tournament_pairings WHERE id<>?",(selected.pairing_id,)).fetchone()
        db.execute("UPDATE tournament_pairings SET stage='draft',round_no=1,match_no=1,status='pending' WHERE id=?",
                   (other['id'],))
    before=dump(path)
    result=evaluate(arena)
    assert result.selected_pairing_id==other['id'] and result.queue_reason=='pairing_not_next'
    assert dump(path)==before


@pytest.mark.parametrize('sql,reason', [
    ("UPDATE tournaments SET status='stopped'",'tournament_not_running'),
    ("UPDATE tournaments SET resume_blocked=1",'resume_blocked'),
])
def test_paused_or_blocked_tournament_does_not_recommend(arena,sql,reason):
    write(arena[0],sql)
    result=evaluate(arena)
    assert result.queue_reason==reason
    assert all(r.status=='unavailable' for r in result.recommendations)


def test_readiness_boundary_and_cache_proof_not_inferred(arena):
    path,selected,clock,*_=arena
    # Refresh the local telemetry independently of the older readiness proof.
    store=arena[4]
    for worker,token in arena[5].items():
        epoch=store.consent(worker,token)['consent_epoch']
        clock[0]=NOW+29
        store.record(TelemetryReport(1,worker,epoch,'resources',2,'3'*32,int(clock[0]*1000),
            {'system_ram_available_bytes':200,'app_storage_available_bytes':10,'active':False}),token)
    clock[0]=NOW+30
    def no_cache(db,selection,worker,now_ms):
        return fit_reader(db,selection,worker,now_ms)
    assert all(r.status=='unavailable' for r in evaluate(arena,reader=no_cache).recommendations)
    def verified_cache(db,selection,worker,now_ms):
        # Synthetic proof only: test the optional source contract and deadline.
        return replace(fit_reader(db,selection,worker,now_ms),verified_cached_sha256=selection.configuration.sha256)
    result=evaluate(arena,reader=verified_cache)
    assert all(r.status=='recommended' and r.valid_until_ms==int(clock[0]*1000)+1
               for r in result.recommendations)
    clock[0]+=0.002
    assert all(r.status=='unavailable' for r in evaluate(arena,reader=verified_cache).recommendations)


def test_companion_artifact_does_not_silently_count_as_single_gguf(arena):
    import json
    from urllib.parse import quote
    path,selected,*_=arena
    with closing(league.connect()) as db,db:
        row=db.execute('SELECT snapshot_json FROM model_admission_decisions WHERE model_id=?',
                       (selected.model_id,)).fetchone()
        snap=json.loads(row[0]); name='draft.gguf'
        snap['draft_pin']={'source_path':name,'sha256':'d'*64,'size_bytes':100}
        raw=json.dumps(snap)
        url=f"https://huggingface.co/{snap['repo_id']}/resolve/{snap['revision']}/{quote(name)}"
        db.execute("""UPDATE model_versions SET draft_filename=?,draft_source_path=?,draft_sha256=?,
            draft_size_bytes=100,draft_download_url=? WHERE id=?""",
            (name,name,'d'*64,url,selected.version_id))
        db.execute('UPDATE model_admission_decisions SET snapshot_json=? WHERE model_id=?',(raw,selected.model_id))
        db.execute('UPDATE model_admission_history SET snapshot_json=? WHERE id=?',(raw,selected.decision_id))
    result=evaluate(arena)
    assert result.admission_reason=='draft_execution_configuration_unconfirmed'
    assert all(r.status=='unknown' for r in result.recommendations)

def test_shared_clock_once_and_runtime_window_caps_recommendation(arena):
    calls=[]
    def clock():
        calls.append(True)
        return arena[2][0]
    def reader(db,selection,worker,now_ms):
        return replace(fit_reader(db,selection,worker,now_ms),
                       window=DecisionWindow(now_ms,now_ms+777))
    result=read_coordinator_recommendations(arena[0],arena[1],
        runtime_evidence_reader=reader,clock=clock)
    assert len(calls)==1
    assert all(r.status=='recommended' and r.valid_until_ms==result.computed_at_ms+777
               for r in result.recommendations)


def test_candidate_bound_rejects_duplicate_or_overflow(arena):
    for ids in ([WORKER,WORKER], [f'android_test_{i:04d}' for i in range(257)]):
        with pytest.raises(ValueError,match='candidates'):
            evaluate(arena,worker_ids=ids)
