"""TC01–TC08 acceptance in disposable fixtures only. No actual execution."""
from contextlib import closing, contextmanager
import json
import os
import sqlite3

import pytest
import training_tournament_chain as tc
import training_local_resources as lr
import training_inference_fixture as inf
from training_backend import ContractError
from test_training_inference_fixture import ready, assign, result, submit, checkpoint, advance, adapter, origin, poll
from test_training_worker_identity import IdentityHarness,A,B,C
from test_training_shared_resources import owners
from test_training_checkpoint import child_exit

@pytest.fixture
def h(tmp_path):return IdentityHarness(tmp_path)

def path(h,t=1):return tc._path(h.path,t)

def events(h,t=1):
    c=h.ledger.control()
    with tc._anchor(c,t,tc.time.monotonic()+2) as j:
        return list(j.events),j.pending

def finish(h,s=A,cp=None,jid="job-test-a",op="op-a",move="e2e4",producer="local-a-producer",seq=1):
    cp=cp or checkpoint()
    a=ready(h,s);x=assign(h,s,cp,jid,op)
    submit(h,a,result(x.ref,jid,move),s)
    n=advance(cp,move)
    adapter(h).apply_fixture(s,origin(h,s),jid,n,authority=h.op)
    assert h.local().terminal(h.evidence(x,seq=seq,producer=producer)).state=="STOPPED"
    return a,x,n

@pytest.mark.parametrize("damage",["partial","complete","complete-resource-missing","resource-missing","anchor-missing"])
def test_q1_q4_q5_exact_chain_survives_loss(h,damage):
    a,x,n=finish(h);b=ready(h,B)
    old=inf.raw(checkpoint())
    if damage=="partial":
        h.fixture_sql("UPDATE execution_inference_jobs SET result_json=NULL,result_at=NULL,result_credential=NULL,result_sequence=NULL,result_sha256=NULL,applied_checkpoint=NULL,applied_at=NULL,applied_sequence=NULL,applied_sha256=NULL")
        h.fixture_sql("UPDATE execution_inference_positions SET payload=?,sha256=?",(old,inf.digest(old)))
    elif damage.startswith("complete"):
        h.fixture_sql("DELETE FROM execution_inference_jobs")
        h.fixture_sql("DELETE FROM execution_inference_positions")
        h.fixture_sql("DELETE FROM execution_local_history WHERE resource_id='local-a'")
        h.fixture_sql("UPDATE training_resources SET generation_hi=0 WHERE resource_id='local-a'")
    if damage in ("complete-resource-missing","resource-missing"):
        lr._path(h.path,"local-a").unlink()
    if damage=="anchor-missing":path(h).unlink()
    before=owners(h);other=path(h,2).read_bytes()
    with pytest.raises(ContractError):assign(h,B,cp=checkpoint(),jid="job-test-b",op="op-b")
    assert owners(h)==before and path(h,2).read_bytes()==other
    y=assign(h,B,cp=checkpoint(2),jid="job-independent",op="op-independent")
    assert poll(h,b,B).job["job_id"]=="job-independent"
    assert h.local().stop(y.ref,"stop-independent",authority=h.stop).state=="STOPPING"


def test_q3_ordered_chain_exact_receipt_and_cross_resource_continuation(h):
    a,x,n=finish(h);b=ready(h,B)
    with pytest.raises(ContractError,match="INFERENCE_CHECKPOINT"):assign(h,B,cp=checkpoint(),jid="job-test-b",op="op-b")
    y=assign(h,B,cp=n,jid="job-test-b",op="op-b")
    assert poll(h,b,B).job["fen"]==n["fen"] and y.ref.lease!=x.ref.lease
    r=submit(h,b,result(y.ref,"job-test-b","e7e5"),B)
    nn=advance(n,"e7e5")
    ap=adapter(h).apply_fixture(B,origin(h,B),"job-test-b",nn,authority=h.op)
    assert owners(h)[0][4]=="DISPATCH_PENDING"
    ev,pending=events(h)
    assert pending is None and [e["kind"] for e in ev]==["ASSIGN","RESULT","APPLY"]*2
    assert [e["resource"] for e in ev]==["local-a"]*3+["local-b"]*3
    assert ev[3]["predecessor_sha256"]==ev[2]["position_sha256"]==inf.digest(inf.raw(n))
    assert ev[4]["event_receipt_sha256"]==r.receipt_sha256 and ev[5]["event_receipt_sha256"]==ap.receipt_sha256
    assert h.local().terminal(h.evidence(y,producer="local-b-producer")).state=="STOPPED"


def test_previous_unproductive_attempt_requires_terminal(h):
    a=ready(h);b=ready(h,B);x=assign(h)
    with pytest.raises(ContractError,match="INFERENCE_POSITION_BUSY"):assign(h,B,jid="job-test-b",op="op-b")
    h.local().stop(x.ref,"stop-no-result",authority=h.stop)
    assert h.local().terminal(h.evidence(x,rev=2)).state=="STOPPED"
    y=assign(h,B,jid="job-test-b",op="op-b")
    assert [e["kind"] for e in events(h)[0]]==["ASSIGN","ASSIGN"]
    assert poll(h,b,B).job["lease_token"]==y.ref.lease


@pytest.mark.parametrize("damage",["replace","symlink","hardlink","truncated","missing"])
def test_pinned_file_fault_is_scoped_and_stop_independent(h,damage):
    a=ready(h);b=ready(h,B);x=assign(h);p=path(h)
    if damage=="replace":
        copy=p.with_suffix(".other");copy.write_bytes(p.read_bytes());copy.chmod(0o600);copy.replace(p)
    elif damage=="symlink":
        p.rename(p.with_suffix(".old"));p.symlink_to(p.with_suffix(".old"))
    elif damage=="hardlink":os.link(p,p.with_suffix(".link"))
    elif damage=="truncated":p.write_bytes(p.read_bytes()[:-1])
    else:p.unlink()
    with pytest.raises(ContractError):poll(h,a)
    with pytest.raises(ContractError):h.local().terminal(h.evidence(x))
    h.ledger.guard_path.unlink();lr._path(h.path,"local-a").unlink()
    assert h.local().recover(x.ref,authority=h.recovery).state=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-pinned",authority=h.stop).state=="STOPPING"
    y=assign(h,B,cp=checkpoint(2),jid="job-other",op="op-other")
    assert poll(h,b,B).job["lease_token"]==y.ref.lease


def test_q2_pending_result_deadline_and_no_release(h):
    a=ready(h);x=assign(h);submit(h,a,result(x.ref))
    h.now=701;b,_,_=h.issue(A,g=1,ttl=600)
    assert poll(h,b).state=="awaiting_arena"
    with pytest.raises(ContractError,match="INFERENCE_FENCED"):adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
    assert h.local().stop(x.ref,"stop-late",authority=h.stop).state=="STOPPING"
    with pytest.raises(ContractError,match="INFERENCE_RESULT_PENDING"):h.local().terminal(h.evidence(x,rev=2))
    assert owners(h)[0][4]=="STOPPING"


@pytest.mark.parametrize("kind",["ASSIGN","RESULT","APPLY"])
@pytest.mark.parametrize("stage",range(6))
def test_real_adapter_process_death_windows(h,monkeypatch,kind,stage):
    a=ready(h);x=None
    if kind!="ASSIGN":x=assign(h)
    if kind=="APPLY":submit(h,a,result(x.ref))
    initial=len(events(h)[0]);ta=tc._Anchor.append;ra=lr._Journal.append
    def tappend(j,k,v):
        if k=="PENDING" and stage==0:os._exit(76)
        ta(j,k,v)
        if (k=="PENDING" and stage==1) or (k=="COMMITTED" and stage==5):os._exit(76)
    def rappend(j,k,v):
        if k=="COMMITTED" and stage==3:os._exit(76)
        ra(j,k,v)
        if (k=="PENDING" and stage==2) or (k=="COMMITTED" and stage==4):os._exit(76)
    def operation():
        if kind=="ASSIGN":return assign(h)
        if kind=="RESULT":return submit(h,a,result(x.ref))
        return adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
    def child():
        with monkeypatch.context() as mm:
            mm.setattr(tc._Anchor,"append",tappend);mm.setattr(lr._Journal,"append",rappend)
            operation()
    child_exit(child,76)
    committed,pending=events(h)
    assert len(committed)==initial+int(stage==5)
    assert bool(pending)==(1<=stage<=4)
    if kind=="ASSIGN":assert bool(owners(h))==(stage>=3)
    else:
        col="result_json" if kind=="RESULT" else "applied_checkpoint"
        assert (h.rows("SELECT "+col+" FROM execution_inference_jobs")[0][0] is not None)==(stage>=3)
        assert owners(h)[0][4]=="DISPATCH_PENDING"
    # Exact resource anchor outcome as well as tournament outcome.
    c=h.ledger.control()
    with lr._journal(c,"local-a") as j:
        assert bool(j.pending)==(2<=stage<=3)
        if stage>=4:
            e=committed[-1] if stage==5 else pending[1]
            assert j.committed[e["resource_sequence"]]==e["resource_receipt_sha256"]
    if 1<=stage<=4:
        with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):operation()
    elif stage==0:
        assert operation() is not None
    else:
        assert operation() is not None
    # STOP independently retains potentially claimed owner even with
    # unresolved dual acknowledgement; no real inference is executed.
    if kind!="ASSIGN":assert h.local().stop(x.ref,"stop-crash",authority=h.stop).state=="STOPPING"


@pytest.mark.parametrize("kind",["ASSIGN","RESULT","APPLY"])
def test_actual_busy_commit_rolls_back_both_journals(h,kind):
    a=ready(h);x=None
    if kind!="ASSIGN":x=assign(h)
    if kind=="APPLY":submit(h,a,result(x.ref))
    previous=events(h);before=owners(h)
    with closing(sqlite3.connect(h.ledger.path,timeout=.1)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM execution_inference_jobs").fetchall()
        with pytest.raises(ContractError,match="DATABASE_HOLD") as e:
            if kind=="ASSIGN":assign(h)
            elif kind=="RESULT":submit(h,a,result(x.ref))
            else:adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
        assert e.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
        reader.rollback()
    assert events(h)==previous and owners(h)==before
    with lr._journal(h.ledger.control(),"local-a") as j:assert j.pending is None
    if kind=="ASSIGN":assert assign(h).state=="DISPATCH_PENDING"
    elif kind=="RESULT":assert submit(h,a,result(x.ref)).state=="received_not_applied"
    else:assert adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op).state=="applied_owner_retained"


def test_stale_route_discovery_cannot_return_payload(h,monkeypatch):
    a=ready(h)
    original=tc.locked_chain;triggered=False
    @contextmanager
    def changed(c,r,t=None,binding=tc._UNSET):
        nonlocal triggered
        if binding is None and not triggered:
            triggered=True;assign(h)
        with original(c,r,t,binding) as chain:yield chain
    with monkeypatch.context() as mm:
        mm.setattr(tc,"locked_chain",changed)
        with pytest.raises(ContractError,match="INFERENCE_FENCED"):poll(h,a)
    assert triggered and poll(h,a).state=="assigned"


def test_lock_order_and_scoped_contention(h,monkeypatch):
    a,x,n=finish(h);b=ready(h,B)
    trace=[];orig_t=tc._anchor;orig_r=lr._journal;orig_db=type(h.ledger.control())._connection
    @contextmanager
    def tlock(c,t,d):
        with orig_t(c,t,d) as j:
            trace.append(("t",t))
            yield j
    @contextmanager
    def rlock(c,r,deadline=None):
        with orig_r(c,r,deadline=deadline) as j:
            trace.append(("r",r))
            yield j
    @contextmanager
    def connection(c,mode,*args,**kw):
        with orig_db(c,mode,*args,**kw) as db:
            if mode=="rw":trace.append(("db",mode))
            yield db
    with monkeypatch.context() as mm:
        mm.setattr(tc,"_anchor",tlock);mm.setattr(lr,"_journal",rlock)
        mm.setattr(type(h.ledger.control()),"_connection",connection)
        y=assign(h,B,cp=n,jid="job-test-b",op="op-b")
    assert trace==[("t",1),("r","local-a"),("r","local-b"),("db","rw")]
    with tc._anchor(h.ledger.control(),1,tc.time.monotonic()+2):
        with pytest.raises(ContractError,match="TOURNAMENT_CHAIN_BUSY"):poll(h,b,B)
        z=assign(h,A,cp=checkpoint(2),jid="job-independent",op="op-independent")
        assert poll(h,a).job["lease_token"]==z.ref.lease
    assert h.local().stop(y.ref,"stop-locked",authority=h.stop).state=="STOPPING"


@pytest.mark.parametrize("ids",[(0,), (True,), (1,1), tuple(range(1,34)), (2**53,)])
def test_bad_provisioning_configuration(h,ids):
    with pytest.raises(ContractError,match="TOURNAMENT_CONFIGURATION"):h.open(tournaments=ids)

def test_scope_is_immutable_and_unconfigured_hold(h):
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):h.open(tournaments=(1,2))
    a=ready(h)
    with pytest.raises(ContractError,match="TOURNAMENT_CONFIGURATION"):assign(h,cp=checkpoint(33))
    assert owners(h)==[] and not path(h,33).exists()


def test_max_bootstrap_physical_bounds(tmp_path):
    from cryptography.hazmat.primitives.asymmetric import ec
    from test_training_worker_identity import der
    from training_backend import Backend,BackendScope
    import training_lifecycle as lc
    import training_worker_identity as wi
    scopes=[("n"*94+str(i).zfill(2),"w"*94+str(i).zfill(2)) for i in range(64)]
    aliases={s:"r"*89+str(i%8) for i,s in enumerate(scopes)}
    origin="https://"+("a"*63+".")*3+"b"*60
    cfg={s:(origin,der(ec.generate_private_key(ec.SECP256R1()))) for s in scopes}
    roles=[object() for _ in range(5)]
    m={BackendScope("a"*92+str(i).zfill(4),Backend.ZEROGPU,"r"*92+str(i).zfill(4)):"c"*92+str(i).zfill(4) for i in range(256)}
    ids=tuple(range(2**53-32,2**53))
    ledger=lc.IsolatedTrainingLedger(tmp_path,operator=roles[0],observer=roles[1],reader=roles[2],stop=roles[3],
        recovery=roles[4],resource_map=m,local_aliases=aliases,worker_identities=cfg,tournaments=ids,
        clock=lambda:100,source=lambda s:None,create=True)
    identity=json.loads(ledger._identity)
    pins=tc.check_pins(identity["tournament_pins_v1"],ids,identity["local_journals"],(identity["device"],identity["inode"]))
    assert len(ledger._identity)<=4096 and len(pins)==32
    assert len(identity["local_journals"])==8
    allocated=0
    for t,pin in pins.items():
        p=tc._path(tmp_path,t);st=p.stat()
        assert (st.st_dev,st.st_ino)==pin and st.st_size<=tc.RECORD_MAX
        assert st.st_blocks*512<=tc.CAP+tc.OVERHEAD
        allocated+=st.st_blocks*512
        with tc._anchor(ledger.control(),t,tc.time.monotonic()+2) as j:assert j.events==[] and j.pending is None
    for r,*pin in identity["local_journals"]:
        st=lr._path(tmp_path,r).stat()
        assert [st.st_dev,st.st_ino]==pin and st.st_blocks*512<=lr.JOURNAL_LIMIT+tc.OVERHEAD
        allocated+=st.st_blocks*512
    allocated+=tmp_path.stat().st_blocks*512
    assert allocated<=lr.JOURNAL_AGGREGATE
    assert 8*(lr.JOURNAL_LIMIT+tc.OVERHEAD)+32*(tc.CAP+tc.OVERHEAD)+tc.OVERHEAD==15269888
    assert len(list(tmp_path.glob("training-tournament-*.guard")))==32
    with ledger._read() as db:
        assert db.execute("SELECT cap_bytes FROM training_store_policy").fetchone()==(2_000_000_000,)
        assert wi.IDENTITY_CAP==4194304 and lr.HISTORY_CAP==34078720
        inf.budget(db)
    print("TC bootstrap: 32 tournaments + 8 resources, allocated",allocated,"identity bytes",len(ledger._identity),"reserved 15269888/16777216")


@pytest.mark.parametrize("route_name",["poll","result","read","apply","terminal"])
def test_all_successor_routes_require_prior_resource_anchor(h,route_name):
    a,x,n=finish(h);b=ready(h,B)
    y=assign(h,B,cp=n,jid="job-test-b",op="op-b")
    if route_name in ("read","apply","terminal"):
        submit(h,b,result(y.ref,"job-test-b","e7e5"),B)
    if route_name=="terminal":
        adapter(h).apply_fixture(B,origin(h,B),"job-test-b",advance(n,"e7e5"),authority=h.op)
    before=owners(h);prior_events=events(h)
    lr._path(h.path,"local-a").unlink()
    api=adapter(h)
    def operation():
        if route_name=="poll":return poll(h,b,B)
        if route_name=="result":return submit(h,b,result(y.ref,"job-test-b","e7e5"),B)
        if route_name=="read":return api.read_result_fixture(B,origin(h,B),"job-test-b",authority=h.op)
        if route_name=="apply":return api.apply_fixture(B,origin(h,B),"job-test-b",advance(n,"e7e5"),authority=h.op)
        return h.local().terminal(h.evidence(y,producer="local-b-producer"))
    with pytest.raises(ContractError,match="LOCAL_JOURNAL_HOLD"):operation()
    assert owners(h)==before and events(h)==prior_events
    assert h.local().stop(y.ref,"stop-cross-resource",authority=h.stop).state=="STOPPING"


def test_ordered_validator_requires_order_not_only_set(h):
    a,x,n=finish(h);b=ready(h,B)
    y=assign(h,B,cp=n,jid="job-test-b",op="op-b")
    ev,pending=events(h)
    assert pending is None and len(ev)==4
    p=path(h);header=json.loads(p.read_bytes().splitlines()[0])[0]
    # A test-only internally canonical but semantically invalid event order.
    # This is not a supported journal rewrite or reconciliation operation.
    reordered=[ev[0],ev[2],ev[1],ev[3]]
    data=bytearray(lr._line(header,"0"*64));prev=json.loads(data)[1]
    for i,e in enumerate(reordered):
        for v in ([2*i+1,"PENDING",e],[2*i+2,"COMMITTED",2*i+1]):
            bline=lr._line(v,prev);data.extend(bline);prev=json.loads(bline)[1]
    p.write_bytes(data)
    before=owners(h)
    with pytest.raises(ContractError,match="TOURNAMENT_CHAIN_HOLD"):poll(h,b,B)
    assert owners(h)==before
    assert h.local().stop(y.ref,"stop-order",authority=h.stop).state=="STOPPING"


def test_full_tournament_anchor_reserves_both_records(h,monkeypatch):
    a=ready(h);p=path(h);before=p.read_bytes()
    with monkeypatch.context() as mm:
        mm.setattr(tc,"CAP",len(before)+2*tc.RECORD_MAX-1)
        with pytest.raises(ContractError,match="TOURNAMENT_CHAIN_FULL"):assign(h)
    assert p.read_bytes()==before and owners(h)==[]
    assert h.rows("SELECT count(*) FROM execution_inference_jobs")==[(0,)]
    assert assign(h).state=="DISPATCH_PENDING"


def test_concurrent_same_tournament_one_owner(h):
    import threading,queue
    a=ready(h);b=ready(h,B);barrier=threading.Barrier(3);out=queue.Queue()
    def worker(s,jobid,op):
        try:
            barrier.wait(3)
            out.put(("OK",assign(h,s,jid=jobid,op=op)))
        except ContractError as e:out.put(("HOLD",str(e)))
        except BaseException as e:out.put(("ERROR",repr(e)))
    threads=[threading.Thread(target=worker,args=(A,"job-test-a","op-a")),
             threading.Thread(target=worker,args=(B,"job-test-b","op-b"))]
    for t in threads:t.start()
    barrier.wait(3)
    for t in threads:t.join(5);assert not t.is_alive()
    rows=[out.get_nowait() for _ in threads]
    assert sorted(k for k,_ in rows)==["HOLD","OK"]
    assert next(v for k,v in rows if k=="HOLD")=="INFERENCE_POSITION_BUSY"
    assert len(owners(h))==len(events(h)[0])==1
    assert h.rows("SELECT count(*) FROM execution_inference_jobs")==[(1,)]
