"""Isolated source-derived v4 inference; never dispatch."""
from copy import deepcopy
from dataclasses import replace
import os
import sqlite3

import chess
import pytest
import training_inference_fixture as inf
import training_local_resources as lr
from training_backend import ContractError
from test_training_worker_identity import IdentityHarness,A,B,C
from test_training_shared_resources import owners
from test_training_checkpoint import child_exit

MODEL="a"*64
@pytest.fixture
def h(tmp_path):return IdentityHarness(tmp_path)

def origin(h,s):return h.identity_config[s][0]
def adapter(h):return h.ledger.control().inference_fixture(lambda:h.now)
def checkpoint(t=1):
    return {"schema_version":1,"tournament_id":t,"pairing":{"id":1},"phase":"game",
        "variant":"standard","fen":chess.STARTING_FEN,"moves":[],"move_times":[],
        "white":"a","black":"b","side_to_move":"white","updated_at":100}
def job(cp=None,jid="job-test-a"):
    cp=cp or checkpoint()
    b=chess.Board(cp["fen"])
    return {"version":4,"job_id":jid,"fen":cp["fen"],"model_sha256":MODEL,
        "max_tokens":64,"timeout_seconds":600,"variant":"standard","legal_moves":sorted(m.uci() for m in b.legal_moves)}
def ready(h,s=A):
    token,_,_=h.issue(s,ttl=600)
    assert adapter(h).ready_fixture(s,origin(h,s),token,MODEL,authority=h.reader).state=="ready"
    return token
def assign(h,s=A,cp=None,jid="job-test-a",op="op-a"):
    cp=cp or checkpoint()
    return adapter(h).assign_fixture(s,origin(h,s),op,job(cp,jid),cp,authority=h.op)
def poll(h,token,s=A):
    return adapter(h).poll_fixture(s,origin(h,s),token,authority=h.reader)
def result(ref,jid="job-test-a",move="e2e4"):
    return {"version":2,"job_id":jid,"uci":move,"lease_token":ref.lease}
def submit(h,token,value,s=A):
    return adapter(h).result_fixture(s,origin(h,s),token,value,authority=h.reader)
def advance(cp,move="e2e4"):
    n=deepcopy(cp);b=chess.Board(cp["fen"]);color="white" if b.turn else "black";b.push_uci(move)
    n["moves"].append({"uci":move,"fen":b.fen(),"ply":len(n["moves"])+1,"color":color,"seconds":1})
    n["move_times"].append(1);n["fen"]=b.fen();n["side_to_move"]="white" if b.turn else "black";n["updated_at"]+=1
    return n

def test_atomic_assignment_poll_result_apply_and_independent_terminal(h):
    token=ready(h);x=assign(h)
    assert x.state=="DISPATCH_PENDING" and not x.live_allowed
    assert h.rows("SELECT revision,journal_sequence FROM execution_local_history ORDER BY revision")==[(0,5),(1,None)]
    assert poll(h,token).job["lease_token"]==x.ref.lease
    assert assign(h)==x
    before=owners(h)
    r=submit(h,token,result(x.ref));assert r.state=="received_not_applied"
    assert submit(h,token,result(x.ref)).receipt_sha256==r.receipt_sha256
    assert poll(h,token).state=="awaiting_arena"
    with pytest.raises(ContractError,match="INFERENCE_RESULT_PENDING"):h.local().terminal(h.evidence(x))
    assert owners(h)==before
    n=advance(checkpoint());a=adapter(h).apply_fixture(A,origin(h,A),"job-test-a",n,authority=h.op)
    assert a.state=="applied_owner_retained" and owners(h)==before
    assert adapter(h).apply_fixture(A,origin(h,A),"job-test-a",n,authority=h.op).receipt_sha256==a.receipt_sha256
    assert poll(h,token).state=="awaiting_terminal"
    assert h.local().terminal(h.evidence(x)).state=="STOPPED"
    assert owners(h)==[] and poll(h,token).state=="none"
    assert h.rows("SELECT count(*) FROM execution_inference_jobs")==[(1,)]
    y=assign(h,cp=n,jid="job-test-b",op="op-b")
    assert y.ref.generation==2 and y.ref.lease!=x.ref.lease
    with pytest.raises(ContractError):submit(h,token,result(x.ref))

@pytest.mark.parametrize("kind",["LOCAL_TRAINING_PROBE","BENCHMARK","PREPARE_GGUF","UPDATE","MAINTENANCE","INFERENCE"])
def test_alias_owner_conflicts_all_kinds(h,kind):
    token=ready(h);other=ready(h,C)
    old=h.grant(kind,alias=C)
    assert poll(h,token).state=="blocked"
    assert adapter(h).ready_fixture(A,origin(h,A),token,MODEL,authority=h.reader).state=="blocked"
    with pytest.raises(ContractError,match="RESOURCE_BUSY"):assign(h)
    h.local().stop(old.ref,"stop-alias",authority=h.stop)
    x=assign(h)
    assert poll(h,other,C).state=="blocked"
    with pytest.raises(ContractError,match="RESOURCE_BUSY"):h.grant(kind,op="conflict",alias=C)
    assert h.local().stop(x.ref,"stop-live",authority=h.stop).state=="STOPPING"

def test_same_worker_id_distinct_namespace_and_position_cas(h):
    a=ready(h);b=ready(h,B);x=assign(h)
    with pytest.raises(ContractError,match="INFERENCE_POSITION_BUSY"):assign(h,B,jid="job-test-b",op="op-b")
    y=assign(h,B,cp=checkpoint(2),jid="job-test-b",op="op-b")
    assert poll(h,a).job["job_id"]=="job-test-a" and poll(h,b,B).job["job_id"]=="job-test-b"
    with pytest.raises(ContractError,match="INFERENCE_RESULT"):submit(h,b,result(x.ref),B)
    with pytest.raises(ContractError,match="UNAUTHORIZED"):poll(h,a,B)
    assert len(owners(h))==2

@pytest.mark.parametrize("bad",["nondict","illegal","wrong-lease","wrong-job","wrong-version"])
def test_exact_domain_denial_keeps_watermark(h,bad):
    token=ready(h);x=assign(h);value=result(x.ref)
    if bad=="nondict":value=[]
    elif bad=="illegal":value["uci"]="e2e5"
    elif bad=="wrong-lease":value["lease_token"]="b"*64
    elif bad=="wrong-job":value["job_id"]="job-wrong"
    else:value["version"]=1
    before=owners(h);h.now=159
    with pytest.raises(ContractError,match="INFERENCE_RESULT"):submit(h,token,value)
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(159,)]
    assert h.rows("SELECT result_json FROM execution_inference_jobs")==[(None,)] and owners(h)==before
    h.now=110
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):poll(h,token)

def test_rotation_does_not_create_new_grant_or_reuse_readiness(h):
    a=ready(h);b,_,_=h.issue(A,g=1,ttl=600)
    with pytest.raises(ContractError,match="INFERENCE_NOT_READY"):assign(h)
    with pytest.raises(ContractError,match="UNAUTHORIZED"):poll(h,a)
    adapter(h).ready_fixture(A,origin(h,A),b,MODEL,authority=h.reader)
    x=assign(h);old=owners(h)
    c,_,_=h.issue(A,g=2,ttl=600)
    with pytest.raises(ContractError,match="UNAUTHORIZED"):submit(h,b,result(x.ref))
    assert submit(h,c,result(x.ref)).state=="received_not_applied"
    assert owners(h)==old

def test_staged_result_keeps_owner_on_stop_and_recovery(h):
    a=ready(h);x=assign(h);submit(h,a,result(x.ref))
    lr._path(h.path,"local-a").unlink()
    h.ledger.guard_path.unlink()
    assert h.local().recover(x.ref,authority=h.recovery).state=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-after-result",authority=h.stop).state=="STOPPING"
    with pytest.raises(ContractError,match="INFERENCE_RESULT_PENDING"):h.local().terminal(h.evidence(x,rev=3))
    assert owners(h)[0][4]=="STOPPING"

@pytest.mark.parametrize("damage",["delete-job","delete-position","result-rehash","ready-loss"])
def test_projection_and_anchor_detect_loss(h,damage):
    a=ready(h);x=assign(h);submit(h,a,result(x.ref))
    if damage=="delete-job":h.fixture_sql("DELETE FROM execution_inference_jobs")
    elif damage=="delete-position":h.fixture_sql("DELETE FROM execution_inference_positions")
    elif damage=="ready-loss":h.fixture_sql("UPDATE execution_inference_readiness SET cursor=x'00',history=? WHERE namespace=? AND worker_id=?",(inf.READY_EMPTY,*A))
    else:h.fixture_sql("UPDATE execution_inference_jobs SET result_json=? WHERE resource_id='local-a'",(inf.raw(result(x.ref,move="d2d4")),))
    with pytest.raises(ContractError):poll(h,a)

def test_checkpoint_profile_and_metadata_rewrite_denied(h):
    a=ready(h)
    cp=checkpoint();cp["white"]="x"*inf.CHECKPOINT_MAX
    with pytest.raises(ContractError,match="INFERENCE_PROFILE"):assign(h,cp=cp)
    x=assign(h);submit(h,a,result(x.ref))
    n=advance(checkpoint());n["white"]="foreign"
    with pytest.raises(ContractError,match="INFERENCE_CHECKPOINT"):adapter(h).apply_fixture(A,origin(h,A),"job-test-a",n,authority=h.op)
    assert h.rows("SELECT applied_checkpoint FROM execution_inference_jobs")==[(None,)]
    assert owners(h)[0][4]=="DISPATCH_PENDING"

@pytest.mark.parametrize("phase",["pending","commit"])
def test_actual_death_atomic_grant_claim(h,monkeypatch,phase):
    a=ready(h);original=lr._Journal.append
    def crash(j,kind,value):
        if phase=="commit" and kind=="COMMITTED":os._exit(74)
        original(j,kind,value)
        if phase=="pending" and kind=="PENDING":os._exit(74)
    def child():
        with monkeypatch.context() as mm:
            mm.setattr(lr._Journal,"append",crash);assign(h)
    child_exit(child,74)
    if phase=="pending":
        assert owners(h)==[] and h.rows("SELECT count(*) FROM execution_inference_jobs")==[(0,)]
    else:
        assert owners(h)[0][4]=="DISPATCH_PENDING"
        assert h.rows("SELECT count(*) FROM execution_inference_jobs")==[(1,)]
    with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):poll(h,a)

def test_v1_2_3_and_caller_supplied_lease_excluded(h):
    a=ready(h)
    for v in (1,2,3,4):
        draft=job();draft["version"]=v
        if v==4:draft["lease_token"]="a"*64
        with pytest.raises(ContractError):adapter(h).assign_fixture(A,origin(h,A),"op-a",draft,checkpoint(),authority=h.op)
    assert owners(h)==[]

def test_domain_time_history_fences_rollback(h):
    a=ready(h);x=assign(h)
    h.now=159;submit(h,a,result(x.ref))
    h.fixture_sql("UPDATE execution_local_clock SET clock_hi=100 WHERE resource_id='local-a'")
    h.now=110
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):poll(h,a)
    assert h.local().stop(x.ref,"stop-time",authority=h.stop).state=="STOPPING"


@pytest.mark.parametrize("event",["RESULT","APPLY"])
@pytest.mark.parametrize("phase",["pending","commit"])
def test_domain_pending_commit_death_keeps_owner(h,monkeypatch,event,phase):
    a=ready(h);x=assign(h)
    if event=="APPLY":submit(h,a,result(x.ref))
    before=owners(h);original=lr._Journal.append
    def crash(j,kind,value):
        if phase=="commit" and kind=="COMMITTED":os._exit(75)
        original(j,kind,value)
        if phase=="pending" and kind=="PENDING":os._exit(75)
    def child():
        with monkeypatch.context() as mm:
            mm.setattr(lr._Journal,"append",crash)
            if event=="RESULT":submit(h,a,result(x.ref))
            else:adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
    child_exit(child,75)
    assert owners(h)==before
    col="result_json" if event=="RESULT" else "applied_checkpoint"
    assert (h.rows("SELECT "+col+" FROM execution_inference_jobs")[0][0] is not None)==(phase=="commit")
    with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):poll(h,a)
    assert h.local().stop(x.ref,"stop-pending",authority=h.stop).state=="STOPPING"


def test_result_sql_fault_not_classified_as_domain_denial(h,monkeypatch):
    a=ready(h);x=assign(h);h.now=159
    original=inf._move
    def fail(value,job):
        # The real SQLite error remains distinct from ProtocolError.
        if value.get("uci")=="e2e4":raise sqlite3.OperationalError("isolated SQL fault")
        return original(value,job)
    with monkeypatch.context() as mm:
        mm.setattr(inf,"_move",fail)
        with pytest.raises(ContractError,match="DATABASE_HOLD"):submit(h,a,result(x.ref))
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(100,)]
    assert h.rows("SELECT result_json FROM execution_inference_jobs")==[(None,)]


def test_source_profile_exact_width_and_no_extra_cap(h):
    a=ready(h)
    # Valid trusted fixture predecessor with bounded non-move metadata
    # near the full CP envelope. Actual move progression remains valid.
    cp=checkpoint();cp["white"]="x"*7500
    assert len(inf.raw(cp))<inf.CHECKPOINT_MAX
    x=assign(h,cp=cp)
    submit(h,a,result(x.ref))
    n=advance(cp);assert len(inf.raw(n))<inf.CHECKPOINT_MAX
    adapter(h).apply_fixture(A,origin(h,A),"job-test-a",n,authority=h.op)
    with h.ledger._read() as db:
        assert inf.budget(db)*4<=3*lr.HISTORY_BYTES
        assert db.execute("SELECT cap_bytes FROM training_store_policy").fetchone()==(2_000_000_000,)
    assert h.local().terminal(h.evidence(x)).state=="STOPPED"


def test_budget_partition_full_width_future_and_rewrite(tmp_path):
    """Sizing-only maximal rows; no artificial data admitted as a job."""
    import sqlite3,struct
    from contextlib import closing
    from hashlib import sha256
    from cryptography.hazmat.primitives.asymmetric import ec
    from test_training_worker_identity import der
    from training_backend import Backend,BackendScope
    import training_lifecycle as lc
    import training_shared_resources as sr
    scopes=[("n"*94+str(i).zfill(2),"w"*94+str(i).zfill(2)) for i in range(64)]
    aliases={s:"r"*89+str(i%8) for i,s in enumerate(scopes)}
    origin="https://"+("a"*63+".")*3+"b"*60
    cfg={s:(origin,der(ec.generate_private_key(ec.SECP256R1()))) for s in scopes}
    roles=[object() for _ in range(5)]
    m={BackendScope("a"*92+str(i).zfill(4),Backend.ZEROGPU,"r"*92+str(i).zfill(4)):"c"*92+str(i).zfill(4) for i in range(256)}
    ledger=lc.IsolatedTrainingLedger(tmp_path,operator=roles[0],observer=roles[1],reader=roles[2],stop=roles[3],
        recovery=roles[4],resource_map=m,local_aliases=aliases,worker_identities=cfg,
        clock=lambda:100,source=lambda s:None,create=True)
    with closing(sqlite3.connect(":memory:")) as db:
        with closing(sqlite3.connect(ledger.path)) as source:source.backup(db)
        def pages(names):
            return db.execute("SELECT coalesce(sum(pgsize),0)/4096 FROM dbstat WHERE name IN (SELECT name FROM sqlite_master WHERE tbl_name IN ("+",".join("?" for _ in names)+"))",names).fetchone()[0]
        ready_pages=pages(["execution_inference_readiness"])
        count=db.execute("PRAGMA page_count").fetchone()[0]
        for g in range(1,inf.READY_SLOTS+1):
            for i,s in enumerate(scopes):
                previous=db.execute("SELECT history FROM execution_inference_readiness WHERE namespace=? AND worker_id=?",s).fetchone()[0]
                slot=inf._READY.pack(sha256(str(i).encode()).digest(),100+g,2*g-1,g)
                b=previous[:(g-1)*inf._READY.size]+slot+previous[g*inf._READY.size:]
                db.execute("UPDATE execution_inference_readiness SET cursor=?,history=? WHERE namespace=? AND worker_id=?",(bytes([g]),b,*s))
                assert db.execute("PRAGMA page_count").fetchone()[0]==count
        assert pages(["execution_inference_readiness"])==ready_pages
        assert db.execute("PRAGMA freelist_count").fetchone()==(0,)
        assert inf.budget(db)*4<=lr.HISTORY_BYTES
        # Max weighted lifetime: 32 domain grants, each 5 full local history
        # receipts, full job, predecessor, result, applied checkpoint and
        # independent current position. All widths overestimate valid input.
        for i in range(32):
            ns,w=scopes[i];r="local-"+aliases[scopes[i]];g=i//8+1
            for rev in range(5):
                db.execute("INSERT INTO execution_local_history VALUES (?,?,?,?,?,?)",(r,g,rev,b'h'*lr.MAX_LOCAL_PAYLOAD,"f"*64,2*(g*5+rev)+1 if rev<2 else None))
            db.execute("""INSERT INTO execution_inference_jobs VALUES
             (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
             (r,g,ns,w,"j"*94+str(i).zfill(2),str(i).zfill(64),2**53-1,8,2**53-32+i,2**53-1,b'j'*inf.JOB_MAX,
              b'p'*inf.CHECKPOINT_MAX,"f"*64,None,None,None,None,None,None,None,None,None))
            db.execute("INSERT INTO execution_inference_positions VALUES (?,?,?)",(2**53-32+i,b'p'*inf.CHECKPOINT_MAX,"f"*64))
        inf.budget(db)
        max_free=0
        # Real SQLite growing UPDATEs, not just fully-filled insertions;
        # verify reservation after each intermediate write.
        for i in reversed(range(32)):
            t=2**53-32+i
            db.execute("UPDATE execution_inference_jobs SET result_json=?,result_at=?,result_credential=8,result_sequence=?,result_sha256=? WHERE tournament_id=?",
                       (b'r'*inf.RESULT_MAX,2**53-1,2**32-3,"e"*64,t))
            inf.budget(db)
            max_free=max(max_free,db.execute("PRAGMA freelist_count").fetchone()[0])
        for i in range(32):
            t=2**53-32+i
            db.execute("UPDATE execution_inference_jobs SET applied_checkpoint=?,applied_at=?,applied_sequence=?,applied_sha256=? WHERE tournament_id=?",
                       (b'a'*inf.CHECKPOINT_MAX,2**53-1,2**32-1,"d"*64,t))
            db.execute("UPDATE execution_inference_positions SET payload=?,sha256=? WHERE tournament_id=?",
                       (b'a'*inf.CHECKPOINT_MAX,"d"*64,t))
            inf.budget(db)
            max_free=max(max_free,db.execute("PRAGMA freelist_count").fetchone()[0])
        used=inf.budget(db)
        hp=pages(["execution_local_history"]);dp=pages(["execution_inference_jobs","execution_inference_positions"])
        assert 4*used<=lr.HISTORY_CAP==65*lr.HISTORY_BYTES
        assert hp<=3+32*32 and dp<=5+32*32
        # Exact theoretical upper bound per added domain grant:
        # max four variable payloads + 1024 B fixed row, one row and
        # 3 indexes, one position payload + 1024 B and its table.
        ceil=lambda n,d:(n+d-1)//d
        per_domain=ceil(inf.JOB_MAX+2*inf.CHECKPOINT_MAX+inf.RESULT_MAX+1024,4092)+2+6+ceil(inf.CHECKPOINT_MAX+1024,4092)+2
        assert per_domain==19 and per_domain<=32
        # All 64 enrollments concentrated on one resource, 8 issue+revoke
        # and 8 readiness commits each, plus 8 domain grant/result/apply.
        maximum=64*(8*2+inf.READY_SLOTS)+lr.MAX_GRANTS*3
        largest=max(len(lr._line([2**32-1,k,v],"f"*64))
                    for k,v in (("PENDING","f"*64),("COMMITTED",2**32-1),("ROLLED_BACK",2**32-1)))
        bound=2*maximum*largest+lr.RECORD_MAX*3
        assert bound<lr.JOURNAL_LIMIT
        print("budget: readiness",ready_pages,"pages; 32 max-width retained domain grants; local history",hp,"pages; domain",dp,"pages; fourfold bytes",4*used,"/",lr.HISTORY_CAP,"; journal bound",bound,"; max freelist",max_free)
        # One more unbound historical ticket cannot borrow CP/identity.
        db.execute("INSERT INTO execution_local_history VALUES (?,?,?,?,?,?)",("local-"+aliases[scopes[0]],5,0,b'h',"f"*64,None))
        with pytest.raises(ContractError,match="INFERENCE_STORAGE_HOLD"):inf.budget(db)
        assert db.execute("SELECT cap_bytes FROM training_store_policy").fetchone()==(2_000_000_000,)


def test_source_receipt_conflict_and_replay_no_clock_regression(h):
    a=ready(h);x=assign(h);h.now=120
    first=submit(h,a,result(x.ref))
    h.now=159
    with pytest.raises(ContractError,match="INFERENCE_RESULT_CONFLICT"):submit(h,a,result(x.ref,move="d2d4"))
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(159,)]
    assert submit(h,a,result(x.ref)).receipt_sha256==first.receipt_sha256
    assert owners(h)[0][4]=="DISPATCH_PENDING"

def test_coordinator_result_read_exact_scope_and_no_grant(h):
    a=ready(h);x=assign(h)
    before=owners(h)
    api=adapter(h)
    assert api.read_result_fixture(A,origin(h,A),"job-test-a",authority=h.op) is None
    submit(h,a,result(x.ref))
    assert api.read_result_fixture(A,origin(h,A),"job-test-a",authority=h.op)=="e2e4"
    with pytest.raises(ContractError,match="UNAUTHORIZED"):api.read_result_fixture(A,origin(h,A),"job-test-a",authority=h.reader)
    with pytest.raises(ContractError,match="INFERENCE_FENCED"):api.read_result_fixture(C,origin(h,C),"job-test-a",authority=h.op)
    with pytest.raises(ContractError,match="INFERENCE_FENCED"):api.read_result_fixture(A,origin(h,A),"job-other",authority=h.op)
    assert owners(h)==before


def test_actual_rotation_wins_queued_result(h,monkeypatch):
    import threading,queue
    a=ready(h);x=assign(h)
    before=owners(h)
    pending=threading.Event();release=threading.Event();out=queue.Queue();entered=threading.Event()
    original=lr._Journal.append
    def pause(j,kind,value):
        original(j,kind,value)
        if threading.current_thread().name=="rotate" and kind=="PENDING":
            pending.set();assert release.wait(2)
    def rotate():
        try:out.put(("ROTATED",h.issue(A,g=1,ttl=600)[0]))
        except BaseException as e:out.put(("ERROR",repr(e)))
    def old_result():
        entered.set()
        try:out.put(("UNEXPECTED",submit(h,a,result(x.ref))))
        except ContractError as e:out.put(("DENIED",str(e)))
        except BaseException as e:out.put(("ERROR",repr(e)))
    with monkeypatch.context() as mm:
        mm.setattr(lr._Journal,"append",pause)
        t=threading.Thread(target=rotate,name="rotate");t.start()
        assert pending.wait(1)
        u=threading.Thread(target=old_result);u.start()
        assert entered.wait(1);release.set()
        t.join(4);u.join(4);assert not t.is_alive() and not u.is_alive()
    rows=dict(out.get_nowait() for _ in range(2))
    assert set(rows)=={"ROTATED","DENIED"} and rows["DENIED"]=="UNAUTHORIZED"
    assert h.rows("SELECT result_json FROM execution_inference_jobs")==[(None,)]
    assert submit(h,rows["ROTATED"],result(x.ref)).state=="received_not_applied"
    assert owners(h)==before

def test_result_metadata_loss_fences_terminal_but_not_stop(h):
    a=ready(h);x=assign(h);submit(h,a,result(x.ref))
    # Coherent loss of the staged row's nullable result fields would look
    # like no result in the SQL-only graph. The original journal retains it.
    h.fixture_sql("UPDATE execution_inference_jobs SET result_json=NULL,result_at=NULL,result_credential=NULL,result_sequence=NULL,result_sha256=NULL")
    with pytest.raises(ContractError,match="SHARED_RESOURCE_HISTORY"):
        h.local().terminal(h.evidence(x))
    assert owners(h)[0][4]=="DISPATCH_PENDING"
    lr._path(h.path,"local-a").unlink()
    assert h.local().stop(x.ref,"stop-lost-result",authority=h.stop).state=="STOPPING"


def test_inference_terminal_holds_without_anchor_even_after_apply(h):
    a=ready(h);x=assign(h);submit(h,a,result(x.ref))
    adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
    lr._path(h.path,"local-a").unlink()
    with pytest.raises(ContractError,match="LOCAL_JOURNAL_HOLD"):
        h.local().terminal(h.evidence(x))
    assert owners(h)[0][4]=="DISPATCH_PENDING"
    assert h.local().stop(x.ref,"stop-anchor",authority=h.stop).state=="STOPPING"
