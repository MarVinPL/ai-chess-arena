"""TC06-R2: real isolated adapter; no execution or production writes."""
from contextlib import closing
import errno
import json
import os
import sqlite3
import time
import tracemalloc
import pytest
import training_tournament_chain as tc
import training_local_resources as lr
import training_worker_identity as wi
from training_backend import ContractError
from test_training_inference_fixture import ready, assign, result, submit, checkpoint, advance, adapter, origin, poll
from test_training_worker_identity import IdentityHarness,A,B
from test_training_shared_resources import owners
from test_training_tournament_chain import events, finish
from test_training_r1_revision_b import busy, inject_append, snap, data, setup

@pytest.fixture
def h(tmp_path):return IdentityHarness(tmp_path)

def fail_busy(h,op,monkeypatch):
    hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError,match="DATABASE_HOLD"):op()
    assert hit==["SQLITE_BUSY"]

def outcomes(h,t=1):
    c=h.ledger.control()
    with tc._anchor(c,t,time.monotonic()+2) as j:return list(j.outcomes)

def rewrite_fixture(path,change):
    # Disposable fixture only, never a repair operation.
    rows=[json.loads(line)[0] for line in path.read_bytes().splitlines()]
    change(rows)
    prev="0"*64;out=bytearray()
    for row in rows:
        line=lr._line(row,prev);out.extend(line);prev=json.loads(line)[1]
    path.write_bytes(out)

@pytest.mark.parametrize("kind",["ASSIGN","RESULT","APPLY"])
@pytest.mark.parametrize("disposition",["COMMITTED","ROLLED_BACK"])
@pytest.mark.parametrize("target",["tournament","resource"])
def test_fresh_sync_fault_then_exact_qualification(h,monkeypatch,kind,disposition,target):
    a,b,op=setup(h,kind)
    if disposition=="ROLLED_BACK":fail_busy(h,op,monkeypatch)
    else:op()
    before=snap(h);files=data(h)
    path=tc._path(h.path,1) if target=="tournament" else lr._path(h.path,"local-a")
    pin=path.stat();real=os.fsync;hits=[]
    def sync(fd):
        st=os.fstat(fd)
        if (st.st_dev,st.st_ino)==(pin.st_dev,pin.st_ino):
            hits.append(fd);raise OSError(errno.EIO,"R2 persistent fsync error")
        return real(fd)
    with monkeypatch.context() as mm:
        mm.setattr(os,"fsync",sync)
        for _ in range(2):
            with pytest.raises(ContractError):op()
            assert snap(h)==before and data(h)==files
    assert len(hits)==2
    obs=op();assert not obs.live_allowed
    if disposition=="COMMITTED":assert snap(h)==before and data(h)==files
    else:assert len(outcomes(h))>=2

@pytest.mark.parametrize("damage",["outcome","sequence","receipt","duplicate","missing-counterpart"])
def test_rollback_pair_mismatch(h,monkeypatch,damage):
    ready(h);fail_busy(h,lambda:assign(h),monkeypatch)
    t=tc._path(h.path,1);r=lr._path(h.path,"local-a")
    if damage=="outcome":rewrite_fixture(r,lambda rows:rows[-1].__setitem__(1,"COMMITTED"))
    elif damage=="sequence":rewrite_fixture(t,lambda rows:rows[-2][2].__setitem__("resource_sequence",1))
    elif damage=="receipt":rewrite_fixture(t,lambda rows:rows[-2][2].__setitem__("resource_receipt_sha256","f"*64))
    elif damage=="duplicate":
        def edit(rows):
            e=rows[-2][2];n=rows[-1][0]
            rows.extend([[n+1,"PENDING",e],[n+2,"ROLLED_BACK",n+1]])
        rewrite_fixture(t,edit)
    else:rewrite_fixture(r,lambda rows:rows.__delitem__(slice(-2,None)))
    before=snap(h);files=data(h)
    with pytest.raises(ContractError):assign(h)
    assert snap(h)==before and data(h)==files

def test_rollback_only_membership_and_independence(h,monkeypatch):
    ready(h);b=ready(h,B)
    fail_busy(h,lambda:assign(h),monkeypatch)
    assert owners(h)==[]
    lr._path(h.path,"local-a").unlink()
    with pytest.raises(ContractError,match="LOCAL_JOURNAL_HOLD"):
        assign(h,B,jid="job-other",op="op-other")
    y=assign(h,B,cp=checkpoint(2),jid="job-disjoint",op="op-disjoint")
    assert poll(h,b,B).job["lease_token"]==y.ref.lease
    assert h.local().stop(y.ref,"stop-r2",authority=h.stop).state=="STOPPING"

def test_later_sequence_after_proven_rollback(h,monkeypatch):
    a=ready(h);fail_busy(h,lambda:assign(h),monkeypatch)
    x=assign(h);out=outcomes(h)
    assert [v[1] for v in out]==["ROLLED_BACK","COMMITTED"]
    assert out[0][2]["resource_sequence"]<out[1][2]["resource_sequence"]
    assert x.ref.generation==1 and len(owners(h))==1
    assert poll(h,a).job["lease_token"]==x.ref.lease

@pytest.mark.parametrize("route",["assign","poll","result","read","apply","terminal"])
def test_recheck_after_open_detects_changed_snapshot(h,monkeypatch,route):
    a=ready(h);x=None
    if route!="assign":x=assign(h)
    if route in ("read","apply","terminal"):submit(h,a,result(x.ref))
    if route=="terminal":adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
    def op():
        if route=="assign":return assign(h)
        if route=="poll":return poll(h,a)
        if route=="result":return submit(h,a,result(x.ref))
        if route=="read":return adapter(h).read_result_fixture(A,origin(h,A),"job-test-a",authority=h.op)
        if route=="apply":return adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
        return h.local().terminal(h.evidence(x))
    old=tc._Anchor.recheck;hit=[]
    def changed(j,c):
        if not hit:
            hit.append(True)
            # Controlled fixture fault after initial parse, before fresh validation.
            p=tc._path(h.path,1)
            with p.open("ab") as f:f.write(b"x")
        return old(j,c)
    before=snap(h)
    with monkeypatch.context() as mm:
        mm.setattr(tc._Anchor,"recheck",changed)
        with pytest.raises(ContractError):op()
    assert hit==[True] and snap(h)==before
    if x:assert h.local().stop(x.ref,"stop-recheck",authority=h.stop).state=="STOPPING"

def test_t6_reopen_preserves_unknown_and_no_payload(h):
    a=ready(h);x=assign(h)
    h.ledger=h.open()
    assert owners(h)[0][4]=="UNKNOWN"
    assert poll(h,a).job is None
    assert h.local().stop(x.ref,"stop-reopened",authority=h.stop).state=="STOPPING"

def test_one_commit_no_ack_or_sql_mutation_on_replay(h,monkeypatch):
    a=ready(h);calls=[]
    original=wi._AuthorizationWriter.commit
    def commit(db):
        calls.append(db.in_transaction);return original(db)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        x=assign(h)
    assert calls==[True]
    before=snap(h);files=data(h)
    assert assign(h)==x and poll(h,a).job["lease_token"]==x.ref.lease
    assert snap(h)==before and data(h)==files

def test_max_rollback_history_bounded(h):
    # Generate canonical scratch evidence using the real encoders, then
    # measure the parser at its byte cap, not a physical storage test.
    ready(h);c=h.ledger.control();tp=tc._path(h.path,1);rp=lr._path(h.path,"local-a")
    def fill(path,cap,tournament):
        payload=path.read_bytes();last=json.loads(payload.splitlines()[-1])[1]
        seq=len(payload.splitlines())-1;count=0;chunks=[payload];size=len(payload)
        while True:
            n=seq+1
            if tournament:
                body={"resource":"local-a","generation":1,"kind":"ASSIGN","resource_sequence":n,
                      **{k:"a"*64 for k in ("resource_receipt_sha256","assignment_sha256","predecessor_sha256","position_sha256","event_receipt_sha256")}}
            else:body="a"*64
            line=lr._line([n,"PENDING",body],last);ack=lr._line([n+1,"ROLLED_BACK",n],json.loads(line)[1])
            if size+len(line)+len(ack)>cap:break
            chunks.extend([line,ack]);size+=len(line)+len(ack);seq=n+1;last=json.loads(ack)[1];count+=1
        path.write_bytes(b"".join(chunks));return count,size
    tn,tb=fill(tp,tc.CAP,True);rn,rb=fill(rp,lr.JOURNAL_LIMIT,False)
    tracemalloc.start();start=time.monotonic()
    with tc._anchor(c,1,time.monotonic()+2) as j:
        assert len(j.outcomes)==tn and j.participants()=={"local-a"};j.recheck(c)
    with lr._journal(c,"local-a") as j:
        assert len(j.outcomes)==rn+2;j.recheck()
    elapsed=time.monotonic()-start;_,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
    print("R2 bounded parser",tn,tb,rn,rb,"peak_bytes",peak,"elapsed",elapsed)
    assert tb<=tc.CAP and rb<=lr.JOURNAL_LIMIT and peak<32*1024*1024

@pytest.mark.parametrize("target",["tournament","resource"])
def test_fresh_sync_inside_writer_fails_after_initial_sync(h,monkeypatch,target):
    a=ready(h);x=assign(h)
    path=tc._path(h.path,1) if target=="tournament" else lr._path(h.path,"local-a")
    pin=path.stat();orig=os.fsync;hits=[]
    def sync(fd):
        st=os.fstat(fd)
        if (st.st_dev,st.st_ino)==(pin.st_dev,pin.st_ino):
            hits.append(True)
            if len(hits)==2:raise OSError(errno.EIO,"R2 final writer sync")
        return orig(fd)
    before=snap(h);files=data(h)
    with monkeypatch.context() as mm:
        mm.setattr(os,"fsync",sync)
        with pytest.raises(ContractError):poll(h,a)
    assert len(hits)==2 and snap(h)==before and data(h)==files
    assert poll(h,a).job["lease_token"]==x.ref.lease

def test_sql_ghost_at_rolled_back_sequence(h):
    a=ready(h);x=assign(h)
    def change(rows):rows[-1][1]="ROLLED_BACK"
    rewrite_fixture(tc._path(h.path,1),change)
    rewrite_fixture(lr._path(h.path,"local-a"),change)
    before=snap(h)
    with pytest.raises(ContractError):poll(h,a)
    assert snap(h)==before
    assert h.local().stop(x.ref,"stop-ghost",authority=h.stop).state=="STOPPING"

def test_rollback_only_lock_and_shared_dependency(h,monkeypatch):
    a=ready(h);b=ready(h,B)
    fail_busy(h,lambda:assign(h),monkeypatch)
    c=h.ledger.control()
    with lr._journal(c,"local-a"):
        with pytest.raises(ContractError,match="LOCAL_JOURNAL_BUSY"):
            assign(h,B,jid="job-locked",op="op-locked")
        # A separate tournament with no dependency on A still works.
        y=assign(h,B,cp=checkpoint(2),jid="job-other",op="op-other")
        assert poll(h,b,B).job["lease_token"]==y.ref.lease
    assert h.local().stop(y.ref,"stop-other",authority=h.stop).state=="STOPPING"

def test_max_paired_rollback_history_full_adapter(h):
    ready(h);tp=tc._path(h.path,1);rp=lr._path(h.path,"local-a")
    td=tp.read_bytes();rd=rp.read_bytes()
    ts=len(td.splitlines())-1;rs=len(rd.splitlines())-1
    th=json.loads(td.splitlines()[-1])[1];rh=json.loads(rd.splitlines()[-1])[1]
    count=0
    while True:
        t=ts+1;r=rs+1
        e={"resource":"local-a","generation":1,"kind":"ASSIGN","resource_sequence":r,
           **{k:"a"*64 for k in ("resource_receipt_sha256","assignment_sha256","predecessor_sha256","position_sha256","event_receipt_sha256")}}
        tl=lr._line([t,"PENDING",e],th);ta=lr._line([t+1,"ROLLED_BACK",t],json.loads(tl)[1])
        rl=lr._line([r,"PENDING","a"*64],rh);ra=lr._line([r+1,"ROLLED_BACK",r],json.loads(rl)[1])
        if len(td)+len(tl)+len(ta)>tc.CAP:break
        td+=tl+ta;rd+=rl+ra;ts+=2;rs+=2;th=json.loads(ta)[1];rh=json.loads(ra)[1];count+=1
    tp.write_bytes(td);rp.write_bytes(rd)
    before=snap(h);files=data(h)
    tracemalloc.start();start=time.monotonic()
    with pytest.raises(ContractError,match="TOURNAMENT_CHAIN_FULL"):assign(h)
    elapsed=time.monotonic()-start;_,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
    assert snap(h)==before and data(h)==files
    assert len(td)<=tc.CAP and len(rd)<=lr.JOURNAL_LIMIT and peak<32*1024*1024
    print("R2 max paired rollback adapter",count,len(td),len(rd),"peak_bytes",peak,"elapsed",elapsed)

@pytest.mark.parametrize("kind",["ASSIGN","RESULT","APPLY"])
@pytest.mark.parametrize("disposition",["COMMITTED","ROLLED_BACK"])
def test_final_error_process_death_then_new_control(h,monkeypatch,kind,disposition):
    from test_training_checkpoint import child_exit
    from test_training_r1_revision_b import verify_sql,verify_followup
    a,b,op=setup(h,kind);before=snap(h)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            hit=[]
            inject_append(mm,"t-"+disposition,"fsync-error",hit)
            if disposition=="ROLLED_BACK":
                with busy(h,mm,[]):
                    with pytest.raises(ContractError):op()
            else:
                with pytest.raises(ContractError):op()
            assert hit==[("t-"+disposition,"fsync-error")]
        os._exit(76)
    child_exit(child,76)
    committed=disposition=="COMMITTED"
    verify_sql(h,kind,before,committed)
    assert outcomes(h)[-1][1]==disposition
    verify_followup(h,a,b,op,kind,committed,"EXACT_REPLAY" if committed else "NEW_FIXTURE_EVENT","R2 real death after final error")

@pytest.mark.parametrize("disposition",["COMMITTED","ROLLED_BACK"])
def test_final_error_full_ledger_t6_reopen(h,monkeypatch,disposition):
    a,b,op=setup(h,"ASSIGN")
    with monkeypatch.context() as mm:
        hit=[];inject_append(mm,"t-"+disposition,"fsync-error",hit)
        if disposition=="ROLLED_BACK":
            with busy(h,mm,[]):
                with pytest.raises(ContractError):op()
        else:
            with pytest.raises(ContractError):op()
        assert hit==[("t-"+disposition,"fsync-error")]
    h.ledger=h.open()
    if disposition=="COMMITTED":
        assert owners(h)[0][4]=="UNKNOWN"
        assert poll(h,a).job is None
        with h.ledger.control()._connection("ro") as db:
            _,active,_=h.local()._graph(db)
        assert h.local().stop(active["local-a"][0],"stop-r2-full",authority=h.stop).state=="STOPPING"
    else:
        assert owners(h)==[]
        assert not op().live_allowed

@pytest.mark.parametrize("target",["tournament","resource"])
def test_changed_after_fresh_sync_holds(h,monkeypatch,target):
    a=ready(h);x=assign(h)
    path=tc._path(h.path,1) if target=="tournament" else lr._path(h.path,"local-a")
    pin=path.stat();orig=os.fsync;hits=[]
    def sync(fd):
        st=os.fstat(fd);res=orig(fd)
        if (st.st_dev,st.st_ino)==(pin.st_dev,pin.st_ino):
            hits.append(True)
            if len(hits)==2:
                with path.open("ab") as f:f.write(b"x")
        return res
    before=snap(h)
    with monkeypatch.context() as mm:
        mm.setattr(os,"fsync",sync)
        with pytest.raises(ContractError):poll(h,a)
    assert len(hits)==2 and snap(h)==before
    assert h.local().stop(x.ref,"stop-post-sync",authority=h.stop).state=="STOPPING"
