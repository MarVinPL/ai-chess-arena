"""Group-D source-derived fixture; no real preparation or benchmark."""
from dataclasses import replace
from hashlib import sha256
import hmac
import json
import os
import pytest
import training_d_operations as d
import training_d_profile as dp
import training_local_resources as lr
import training_worker_identity as wi
from training_backend import ContractError
from test_training_d_profile import DIdentityHarness
from test_training_worker_identity import A,B,C
from test_training_shared_resources import owners
from test_training_inference_fixture import ready,assign,poll,checkpoint
from test_training_r1_revision_b import busy,inject_append

@pytest.fixture
def h(tmp_path):return DIdentityHarness(tmp_path)

def api(h):
    return h.ledger.control().d_operations_fixture(lambda:h.now)

def origin(h,s):return h.identity_config[s][0]
def proof(h,s=A,sequence=1,**changes):
    r="local-"+h.identity_aliases[s]
    pid,key=next((pid,key) for rr,pid,key in h.profile.producers if rr==r)
    gen=h.rows("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,))[0][0]
    p=dict(schema=1,origin="SYNTHETIC_FIXTURE",store_uuid=h.ledger._store_uuid,scope=list(s),worker_origin=origin(h,s),
           resource=r,mapping_rev=1,owner_generation=gen,credential_generation=1,producer_id=pid,
           observation_id="idle-"+str(sequence),sequence=sequence,observed_at=h.now,
           joined=True,partial_absent=True,execution_absent=True,restart_fenced=True,observation_sha256="e"*64)
    p.update(changes)
    return dict(p,signature=hmac.new(key,d.IDLE_DOMAIN+d.raw(p),sha256).hexdigest())

def idle(h,t,s=A,sequence=1,**changes):
    return api(h).idle_fixture(s,origin(h,s),t,proof(h,s,sequence,**changes),authority=h.reader)

def reserve(h,t,kind="PREPARE_GGUF",s=A,op="d-operation",ttl=300,artifact=None):
    if artifact is None and kind!="MAINTENANCE":artifact=h.artifact
    return api(h).reserve_fixture(s,origin(h,s),t,kind,op,artifact,ttl,authority=h.op,reader_authority=h.reader)

def validate(h,t,x,s=A,artifact=None):
    if artifact is None and x.ref.kind!="MAINTENANCE":artifact=h.artifact
    return api(h).validate_fixture(s,origin(h,s),t,x.ref,artifact,authority=h.reader,operator_authority=h.op)

def token(h,s=A,ttl=600):return h.issue(s,ttl=ttl)[0]
def setup(h,kind="PREPARE_GGUF"):
    t=token(h);assert idle(h,t).state=="idle"
    x=reserve(h,t,kind);return t,x

@pytest.mark.parametrize("kind",sorted(dp.D_KINDS))
def test_exact_atomic_grant_and_read(h,kind):
    t,x=setup(h,kind)
    assert x.state=="DISPATCH_PENDING" and not x.live_allowed
    assert len(owners(h))==1 and owners(h)[0][5]==1
    assert h.rows("SELECT revision,journal_sequence FROM execution_local_history")==[(0,5),(1,None)]
    assert h.rows("SELECT length(request),length(seal),length(terminal) FROM d_history")==[(2048,3072,3072)]
    before=owners(h);raw=lr._path(h.path,"local-a").read_bytes()
    y=validate(h,t,x);assert y.state=="qualified" and not y.live_allowed
    replay=reserve(h,t,kind);assert replay.state=="historical" and not hasattr(replay,"ref")
    assert owners(h)==before and lr._path(h.path,"local-a").read_bytes()==raw
    with pytest.raises(ContractError,match="ID_CONFLICT"):reserve(h,t,kind,ttl=301)
    with pytest.raises(ContractError,match="D_ADAPTER_NOT_QUALIFIED"):h.local().claim(x.ref,authority=h.op)
    with pytest.raises(ContractError,match="D_ADAPTER_NOT_QUALIFIED"):h.local().terminal(h.evidence(x))
    if kind=="MAINTENANCE":
        with pytest.raises(ContractError):api(h).validate_fixture(A,origin(h,A),t,x.ref,None,authority=h.reader)

@pytest.mark.parametrize("change",[
    {"owner_generation":1},{"credential_generation":2},{"mapping_rev":True},{"joined":False},
    {"execution_absent":False},{"restart_fenced":False},{"partial_absent":False},
    {"producer_id":"untrusted"},{"worker_origin":"https://other.example"},{"scope":list(B)},
    {"resource":"local-b"},{"origin":"LIVE"},{"observed_at":70},{"observed_at":101}])
def test_bad_idle_proof_never_authorizes(h,change):
    t=token(h)
    with pytest.raises(ContractError):idle(h,t,**change)
    assert h.rows("SELECT count(*) FROM d_idle")==[(0,)] and not owners(h)

@pytest.mark.parametrize("age,accepted",[(29,True),(30,False)])
def test_idle_freshness_boundary(h,age,accepted):
    t=token(h);idle(h,t)
    h.now+=age
    if accepted:assert reserve(h,t).state=="DISPATCH_PENDING"
    else:
        with pytest.raises(ContractError,match="D_IDLE_HOLD"):reserve(h,t)
        assert not owners(h)

def test_latest_idle_exact_alias_and_generation(h):
    a=token(h,A);c=token(h,C)
    idle(h,a,A,1);idle(h,c,C,2)
    with pytest.raises(ContractError,match="D_IDLE_HOLD"):reserve(h,a)
    x=reserve(h,c,s=C)
    with pytest.raises(ContractError):validate(h,a,x)
    assert validate(h,c,x,s=C).state=="qualified"

def test_idle_replay_rotation_and_stale_generation(h):
    t=token(h);idle(h,t)
    with pytest.raises(ContractError):idle(h,t,sequence=1)
    t2,_,_=h.issue(A,g=1,ttl=600)
    with pytest.raises(ContractError,match="D_IDLE_HOLD"):reserve(h,t2)
    idle(h,t2,sequence=2,credential_generation=2)
    x=h.grant("LOCAL_TRAINING_PROBE","probe")
    assert h.local().stop(x.ref,"stop-probe",authority=h.stop).state=="STOPPED"
    with pytest.raises(ContractError,match="D_IDLE_HOLD"):reserve(h,t2)
    idle(h,t2,sequence=3,credential_generation=2)
    assert reserve(h,t2).ref.generation==2

@pytest.mark.parametrize("kind",["LOCAL_TRAINING_PROBE","UPDATE","INFERENCE"])
def test_other_owner_blocks_d(h,kind):
    t=token(h);idle(h,t)
    x=h.grant(kind,"other",C)
    with pytest.raises(ContractError,match="RESOURCE_BUSY"):reserve(h,t)
    with pytest.raises(ContractError,match="RESOURCE_BUSY"):idle(h,t,sequence=2)
    assert h.local().stop(x.ref,"stop-other",authority=h.stop).state=="STOPPED"
    with pytest.raises(ContractError,match="D_IDLE_HOLD"):reserve(h,t)

def test_conflicts_and_independent_inference(h):
    a,x=setup(h)
    for k in dp.D_KINDS:
        with pytest.raises(ContractError,match="RESOURCE_BUSY"):reserve(h,a,k,op="other-"+k)
    for k in ("LOCAL_TRAINING_PROBE","UPDATE","INFERENCE"):
        with pytest.raises(ContractError,match="RESOURCE_BUSY"):h.grant(k,"other-"+k,C)
    with pytest.raises(ContractError,match="RESOURCE_BUSY"):assign(h)
    b=ready(h,B);y=assign(h,B,cp=checkpoint(2),jid="job-d-independent",op="independent")
    assert poll(h,b,B).job["lease_token"]==y.ref.lease
    assert poll(h,a).state=="blocked" and poll(h,a).job is None
    assert len(owners(h))==2

@pytest.mark.parametrize("fault",["revoke","rotation","expiry","catalogue","wrong_artifact"])
def test_revalidation_denial_retains_owner(h,fault):
    t,x=setup(h)
    before=owners(h)
    if fault=="revoke":h.revoke(A)
    elif fault=="rotation":t=h.issue(A,g=1,ttl=600)[0]
    elif fault=="expiry":h.now+=300
    elif fault=="catalogue":h.fixture_sql("UPDATE model_admission_decisions SET status='revoked'")
    artifact={**h.artifact,"sha256":"c"*64} if fault=="wrong_artifact" else h.artifact
    with pytest.raises(ContractError):validate(h,t,x,artifact=artifact)
    assert owners(h)==before
    assert h.local().stop(x.ref,"stop-d",authority=h.stop).state=="STOPPING"

def test_t6_then_stop_with_missing_resource_journal(h):
    t,x=setup(h)
    lr._path(h.path,"local-a").unlink()
    h.ledger=h.open()
    assert owners(h)[0][4]=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-d",authority=h.stop).state=="STOPPING"
    assert owners(h)[0][5]==3
    with pytest.raises(ContractError):validate(h,t,x)

@pytest.mark.parametrize("table",["d_idle","d_history"])
def test_missing_projection_denies_admission(h,table):
    t,x=setup(h);before=owners(h)
    h.fixture_sql("DELETE FROM "+table)
    with pytest.raises(ContractError):validate(h,t,x)
    assert owners(h)==before
    # SQL graph damaged: STOP must not report false acceptance.
    with pytest.raises(ContractError):h.local().stop(x.ref,"stop-d",authority=h.stop)

def test_bad_artifact_and_no_idle_no_mutation(h):
    t=token(h)
    with pytest.raises(ContractError,match="D_IDLE_HOLD"):reserve(h,t)
    idle(h,t)
    with pytest.raises(ContractError,match="D_ADMISSION_HOLD"):reserve(h,t,artifact={**h.artifact,"decision_id":99})
    assert not owners(h) and h.rows("SELECT count(*) FROM d_history")==[(0,)]

def pad(h,limit):
    # Canonical rolled-back sizing records only; no SQL rows or authority.
    p=lr._path(h.path,"local-a");base=p.read_bytes()
    seq=len(base.splitlines())-1;last=json.loads(base.splitlines()[-1])[1];added=bytearray()
    while True:
        n=seq+1
        pending=lr._line([n,"PENDING","a"*64],last)
        ack=lr._line([n+1,"ROLLED_BACK",n],json.loads(pending)[1])
        if len(base)+len(added)+len(pending)+len(ack)>limit:break
        added.extend(pending+ack);seq+=2;last=json.loads(ack)[1]
    with p.open("ab") as f:f.write(added);f.flush();os.fsync(f.fileno())

def test_grant_reserves_future_seal_pair(h):
    t=token(h);idle(h,t)
    pad(h,lr.JOURNAL_LIMIT-3*lr.RECORD_MAX)
    old=lr._path(h.path,"local-a").read_bytes()
    with pytest.raises(ContractError,match="D_SEAL_RESERVE"):reserve(h,t)
    assert not owners(h) and h.rows("SELECT count(*) FROM d_history")==[(0,)]
    assert lr._path(h.path,"local-a").read_bytes()==old

def test_other_writer_cannot_spend_seal_reserve(h):
    t,x=setup(h)
    pad(h,lr.JOURNAL_LIMIT-3*lr.RECORD_MAX)
    old=lr._path(h.path,"local-a").read_bytes()
    with pytest.raises(ContractError,match="D_SEAL_RESERVE"):h.revoke(A)
    assert lr._path(h.path,"local-a").read_bytes()==old
    assert validate(h,t,x).state=="qualified"
    assert h.local().stop(x.ref,"stop-d",authority=h.stop).state=="STOPPING"

def test_real_busy_atomic_rollback(h,monkeypatch):
    t=token(h);idle(h,t);hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):reserve(h,t)
    assert hit==["SQLITE_BUSY"] and not owners(h)
    assert h.rows("SELECT count(*) FROM d_history")==[(0,)]
    assert reserve(h,t).state=="DISPATCH_PENDING"

@pytest.mark.parametrize("phase",["r-PENDING","r-COMMITTED"])
def test_append_failure_no_success(h,monkeypatch,phase):
    t=token(h);idle(h,t);hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,"write-error",hit)
        with pytest.raises(ContractError):reserve(h,t)
    assert hit==[(phase,"write-error")]
    if phase=="r-PENDING":
        assert not owners(h) and reserve(h,t).state=="DISPATCH_PENDING"
    else:
        assert owners(h)[0][4]=="DISPATCH_PENDING"
        with pytest.raises(ContractError):reserve(h,t)
        c=h.ledger.control()
        with c._connection("ro") as db:
            _,active,_=h.local()._graph(db)
        assert h.local().stop(active["local-a"][0],"stop-d",authority=h.stop).state=="STOPPING"

def test_idle_capacity_no_reuse(h):
    t=token(h)
    for i in range(1,17):assert idle(h,t,sequence=i).state=="idle"
    with pytest.raises(ContractError,match="D_IDLE_FULL"):idle(h,t,sequence=17)
    assert h.rows("SELECT count(*) FROM d_idle")==[(16,)]
    assert reserve(h,t).state=="DISPATCH_PENDING"

def test_profile_8_has_no_d_facade(tmp_path):
    from test_training_worker_identity import IdentityHarness
    h=IdentityHarness(tmp_path)
    with pytest.raises(ContractError):api(h)

@pytest.mark.parametrize("op",["idle","grant"])
def test_one_commit_no_second_authority(h,monkeypatch,op):
    t=token(h)
    if op=="grant":idle(h,t)
    calls=[];orig=wi._AuthorizationWriter.commit
    def commit(db):
        calls.append(db.in_transaction)
        return orig(db)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        v=idle(h,t) if op=="idle" else reserve(h,t)
    assert calls==[True] and not v.live_allowed

def test_resolver_refuses_other_sqlite_schemas(h):
    c=h.ledger.control()
    # SQLite's own empty TEMP namespace is not an attached authority.
    with c._connection("rw") as db:
        db.execute("SELECT count(*) FROM dbstat").fetchone()
        assert dp.resolve(db,c._d_profile,h.artifact)
    for stmt in ("CREATE TEMP TABLE league_models(id INTEGER)","ATTACH DATABASE ':memory:' AS other"):
        with c._connection("rw") as db:
            db.execute(stmt)
            with pytest.raises(ContractError,match="D_PROFILE_HOLD"):dp.resolve(db,c._d_profile,h.artifact)

def test_auth_roles_and_bounded_idle(h):
    t=token(h);p=proof(h)
    with pytest.raises(ContractError):api(h).idle_fixture(A,origin(h,A),t,p,authority=h.op)
    with pytest.raises(ContractError):idle(h,t,observation_id="x"*2000)
    idle(h,t)
    for a,b in ((h.reader,h.reader),(h.op,h.op)):
        with pytest.raises(ContractError):api(h).reserve_fixture(A,origin(h,A),t,"BENCHMARK","role-test",h.artifact,300,
                                                                 authority=a,reader_authority=b)
    assert not owners(h)

@pytest.mark.parametrize("after_commit",[False,True])
def test_ambiguous_sql_commit(h,monkeypatch,after_commit):
    from test_training_r1_revision_b import ioerr
    t=token(h);idle(h,t);orig=wi._AuthorizationWriter.commit;hit=[]
    def commit(db):
        hit.append(db.in_transaction)
        if after_commit:orig(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        with pytest.raises(ContractError,match="DATABASE_HOLD"):reserve(h,t)
    assert hit==[True] and bool(owners(h))==after_commit
    assert h.rows("SELECT count(*) FROM d_history")==[(int(after_commit),)]
    with pytest.raises(ContractError):reserve(h,t)
    if after_commit:
        c=h.ledger.control()
        with c._connection("ro") as db:
            _,active,_=h.local()._graph(db)
        assert h.local().stop(active["local-a"][0],"stop-ambiguous",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("phase",["before-pending","after-pending","before-ack","after-ack"])
def test_real_process_exit(h,phase):
    from test_training_checkpoint import child_exit
    t=token(h);idle(h,t)
    orig=lr._Journal.append
    k="PENDING" if phase.endswith("pending") else "COMMITTED"
    def append(j,kind,v):
        if kind==k and phase.startswith("before"):os._exit(76)
        orig(j,kind,v)
        if kind==k and phase.startswith("after"):os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(lr._Journal,"append",append)
            reserve(h,t)
        os._exit(77)
    child_exit(child,76)
    committed=phase.endswith("ack")
    assert bool(owners(h))==committed
    assert h.rows("SELECT count(*) FROM d_history")==[(int(committed),)]
    if phase=="before-pending":assert reserve(h,t).state=="DISPATCH_PENDING"
    elif phase=="after-ack":assert reserve(h,t).state=="historical"
    else:
        with pytest.raises(ContractError):reserve(h,t)
    if committed:
        c=h.ledger.control()
        with c._connection("ro") as db:
            _,active,_=h.local()._graph(db)
        assert h.local().stop(active["local-a"][0],"stop-crash",authority=h.stop).state=="STOPPING"

def test_multiprocess_alias_single_winner(h):
    import multiprocessing as mp
    t=token(h);idle(h,t)
    ctx=mp.get_context("fork");barrier=ctx.Barrier(2);out=ctx.Queue()
    def worker(i):
        barrier.wait(5)
        try:v=reserve(h,t,op="race-"+str(i)).state
        except ContractError as e:v=str(e)
        out.put(v)
    ps=[ctx.Process(target=worker,args=(i,)) for i in range(2)]
    for p in ps:p.start()
    try:
        for p in ps:p.join(10);assert p.exitcode==0
        assert sorted(out.get(timeout=2) for _ in ps)==["DISPATCH_PENDING","RESOURCE_BUSY"]
        assert len(owners(h))==1 and h.rows("SELECT count(*) FROM d_history")==[(1,)]
    finally:
        for p in ps:
            if p.is_alive():p.terminate();p.join()

def test_lost_idle_record_detected_by_journal(h):
    t=token(h);idle(h,t)
    h.fixture_sql("DELETE FROM d_idle")
    with pytest.raises(ContractError):reserve(h,t)
    assert not owners(h)

def test_stop_independent_when_resource_locked(h):
    t,x=setup(h);c=h.ledger.control()
    with lr._journal(c,"local-a"):
        assert h.local().stop(x.ref,"stop-locked",authority=h.stop).state=="STOPPING"
    with pytest.raises(ContractError):validate(h,t,x)

@pytest.mark.parametrize("phase",["r-PENDING","r-COMMITTED"])
@pytest.mark.parametrize("fault",["short-write","fsync-error"])
def test_local_ack_failure_existing_sr15_policy(h,monkeypatch,phase,fault):
    t=token(h);idle(h,t);hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,fault,hit)
        with pytest.raises(ContractError):reserve(h,t)
    assert hit==[(phase,fault)]
    committed=phase=="r-COMMITTED"
    assert bool(owners(h))==committed
    if committed and fault=="fsync-error":
        # Same existing resource journal parser and fresh open/fsync: a
        # complete ACK can qualify historical receipt, never new execution.
        assert reserve(h,t).state=="historical"
    else:
        with pytest.raises(ContractError):reserve(h,t)
    if committed:
        c=h.ledger.control()
        with c._connection("ro") as db:_,active,_=h.local()._graph(db)
        assert h.local().stop(active["local-a"][0],"stop-ack",authority=h.stop).state=="STOPPING"

def test_weighted_d_slot_exact_boundary(h):
    import training_inference_fixture as inf
    t,x=setup(h);c=h.ledger.control()
    with c._connection("rw") as db:
        db.execute("SAVEPOINT sizing")
        try:
            # Keep a real D grant and preallocated D row. Other rows are
            # deliberately invalid sizing-only histories, never committed.
            for i in range(58):
                r="scratch-d-"+str(i)
                db.execute("INSERT INTO training_resources VALUES(?,0)",(r,))
                db.execute("INSERT INTO execution_local_history VALUES(?,1,0,?,?,NULL)",(r,b"x"*3072,"a"*64))
            inf.budget(db)
            db.execute("INSERT INTO execution_local_history VALUES('scratch-d-0',2,0,?,?,NULL)",(b"x"*3072,"a"*64))
            with pytest.raises(ContractError,match="INFERENCE_STORAGE_HOLD"):inf.budget(db)
        finally:
            db.execute("ROLLBACK TO sizing");db.execute("RELEASE sizing")
    assert owners(h)[0][4]=="DISPATCH_PENDING" and validate(h,t,x).state=="qualified"
