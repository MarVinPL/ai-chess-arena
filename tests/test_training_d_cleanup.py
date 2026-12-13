"""Group-D cleanup fixture tests; no physical cleanup, no runtime."""
from dataclasses import asdict,replace
from hashlib import sha256
import hmac
import json
import os
import sqlite3

import pytest
import training_d_operations as d
import training_d_profile as dp
import training_local_resources as lr
import training_worker_identity as wi
import training_inference_fixture as inf
from training_backend import ContractError
from test_training_d_profile import DIdentityHarness
from test_training_d_operations import api,setup,token,idle,reserve,validate,origin,pad,proof
from test_training_worker_identity import A,B,C
from test_training_shared_resources import owners
from test_training_inference_fixture import ready,assign,poll,checkpoint,adapter,MODEL
from test_training_r1_revision_b import busy,inject_append,ioerr
from test_training_checkpoint import child_exit

@pytest.fixture
def h(tmp_path):return DIdentityHarness(tmp_path)

def cleanup(h,x,sequence=2,rev=1,**changes):
    pid,key=next((pid,key) for r,pid,key in h.profile.producers if r==x.ref.resource)
    row=h.rows("SELECT request FROM d_history WHERE resource_id=? AND generation=?",(x.ref.resource,x.ref.generation))[0]
    b=d._unpack(row[0],d.REQUEST_MAX)
    p=dict(schema=1,origin="SYNTHETIC_FIXTURE",ref=asdict(x.ref),worker_origin=b["worker_origin"],
           admission_sha256=d.admission_digest(b["admission"]),credential_generation=b["credential_generation"],
           issued_at=b["issued_at"],expires_at=b["expires_at"],incarnation=b["incarnation"],expected_rev=rev,
           producer_id=pid,observation_id="cleanup-"+str(sequence),sequence=sequence,observed_at=h.now,
           joined=True,partial_absent=True,execution_ended=True,restart_fenced=True,observation_sha256="e"*64)
    p.update(changes)
    return dict(p,signature=hmac.new(key,d.CLEANUP_DOMAIN+d.raw(p),sha256).hexdigest())

def seal(h,p):return api(h).seal_fixture(p,authority=h.op)
def consume(h,p):return api(h).consume_fixture(p,authority=h.op)
def slots(h,x):return h.rows("SELECT seal,terminal FROM d_history WHERE resource_id=? AND generation=?",(x.ref.resource,x.ref.generation))[0]
def journal(h,r="local-a"):return lr._path(h.path,r).read_bytes()

@pytest.mark.parametrize("kind",sorted(dp.D_KINDS))
def test_exact_two_step(h,kind):
    t,x=setup(h,kind);p=cleanup(h,x);before=owners(h);old=journal(h)
    with pytest.raises(ContractError):consume(h,p)
    assert seal(h,p).state=="sealed"
    sealed=slots(h,x)
    assert sealed[0]!=d.EMPTY_PROOF and sealed[1]==d.EMPTY_PROOF
    assert owners(h)==before and journal(h)!=old
    saved=journal(h)
    assert seal(h,p).state=="historical" and journal(h)==saved
    with pytest.raises(ContractError,match="D_SEAL_IMMUTABLE"):seal(h,cleanup(h,x,3))
    with pytest.raises(ContractError):validate(h,t,x)
    with pytest.raises(ContractError):h.local().terminal(h.evidence(x))
    out=consume(h,p)
    assert out.state=="STOPPED" and not out.live_allowed and not owners(h)
    assert slots(h,x)[0]==sealed[0] and slots(h,x)[1]!=d.EMPTY_PROOF and journal(h)==saved
    assert consume(h,p).state=="historical" and consume(h,p).receipt_sha256==out.receipt_sha256
    assert h.rows("SELECT revision FROM execution_local_history ORDER BY revision")==[(0,),(1,),(2,)]
    with pytest.raises(ContractError,match="D_IDLE_HOLD"):reserve(h,t,kind,op="next-op")

@pytest.mark.parametrize("transition",["stop","recover","both","expired"])
def test_seal_then_fresh_proof_after_revision_or_expiry(h,transition):
    t,x=setup(h);p=cleanup(h,x);seal(h,p);before=slots(h,x)
    rev=1
    if transition in ("recover","both"):
        assert h.local().recover(x.ref,authority=h.recovery).state=="UNKNOWN";rev=2
    if transition in ("stop","both"):
        v=h.local().stop(x.ref,"stop-d",authority=h.stop);rev=v.revision
    if transition=="expired":h.now+=31
    with pytest.raises(ContractError):consume(h,p)
    assert slots(h,x)==before and len(owners(h))==1
    q=cleanup(h,x,3,rev)
    assert consume(h,q).state=="STOPPED" and not owners(h)
    assert slots(h,x)[0]==before[0]

@pytest.mark.parametrize("bad",[
    {"joined":False},{"execution_ended":False},{"partial_absent":False},{"restart_fenced":False},
    {"origin":"LIVE"},{"expected_rev":True},{"expected_rev":2},{"credential_generation":2},
    {"issued_at":99},{"expires_at":401},{"incarnation":"a"*64},{"admission_sha256":"a"*64},
    {"observation_sha256":"invalid"},{"producer_id":"untrusted"},{"worker_origin":"https://other.example"},
    {"sequence":1},{"observation_id":"idle-1"},{"observed_at":99},{"observed_at":101}])
def test_bad_proof_no_seal(h,bad):
    t,x=setup(h);p=cleanup(h,x,**bad) if "sequence" not in bad else cleanup(h,x,sequence=bad["sequence"])
    before=owners(h);old=journal(h)
    with pytest.raises(ContractError):seal(h,p)
    assert slots(h,x)==(d.EMPTY_PROOF,d.EMPTY_PROOF) and owners(h)==before and journal(h)==old

def test_domain_signature_and_roles(h):
    t,x=setup(h);p=cleanup(h,x)
    key=h.profile.producers[0][2]
    q={k:v for k,v in p.items() if k!="signature"}
    q["signature"]=hmac.new(key,d.IDLE_DOMAIN+d.raw(q),sha256).hexdigest()
    with pytest.raises(ContractError):seal(h,q)
    with pytest.raises(ContractError):api(h).seal_fixture(p,authority=h.reader)
    seal(h,p)
    with pytest.raises(ContractError):api(h).consume_fixture(p,authority=h.reader)
    assert len(owners(h))==1

@pytest.mark.parametrize("age,ok",[(30,True),(31,False)])
def test_cleanup_freshness(h,age,ok):
    t,x=setup(h);p=cleanup(h,x);h.now+=age
    if ok:seal(h,p);assert consume(h,p).state=="STOPPED"
    else:
        with pytest.raises(ContractError):seal(h,p)

def test_revoke_catalogue_fault_does_not_prevent_cleanup(h):
    t,x=setup(h);h.revoke(A)
    h.fixture_sql("UPDATE model_admission_decisions SET status='revoked'")
    p=cleanup(h,x)
    assert seal(h,p).state=="sealed"
    assert consume(h,p).state=="STOPPED" and not owners(h)

def test_successor_needs_new_idle_and_old_proof_is_history(h):
    t,x=setup(h);p=cleanup(h,x);seal(h,p);consume(h,p)
    with pytest.raises(ContractError):idle(h,t,sequence=2)
    assert idle(h,t,sequence=3).state=="idle"
    y=reserve(h,t,op="next-op")
    before=owners(h);assert consume(h,p).state=="historical"
    assert owners(h)==before and y.ref.generation==2 and y.ref.lease!=x.ref.lease
    q=cleanup(h,y,4);seal(h,q);consume(h,q)
    assert not owners(h)

def test_fresh_inference_readiness_even_same_timestamp(h):
    t=ready(h);idle(h,t);x=reserve(h,t)
    p=cleanup(h,x);seal(h,p);consume(h,p)
    with pytest.raises(ContractError,match="INFERENCE_NOT_READY"):assign(h)
    assert adapter(h).ready_fixture(A,origin(h,A),t,MODEL,authority=h.reader).state=="ready"
    y=assign(h)
    assert poll(h,t).job["lease_token"]==y.ref.lease
    # Generic historical terminal lookup must not interpret D terminal marker as V1 proof.
    assert h.local().terminal(h.evidence(y)).state=="STOPPED"

def test_alias_and_cloud_independence(h):
    t,x=setup(h);b=ready(h,B);y=assign(h,B,cp=checkpoint(2),jid="job-cleanup-other",op="other-inference")
    h.prepare();cloud=h.reserve()
    old=h.rows("SELECT * FROM execution_resource_claims WHERE resource_id!='local-a' ORDER BY resource_id")
    p=cleanup(h,x);seal(h,p);consume(h,p)
    assert h.rows("SELECT * FROM execution_resource_claims WHERE resource_id!='local-a' ORDER BY resource_id")==old
    assert poll(h,b,B).job["lease_token"]==y.ref.lease

@pytest.mark.parametrize("field",["seal","terminal"])
def test_corrupt_projection_holds(h,field):
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    if field=="terminal":consume(h,p)
    h.fixture_sql("UPDATE d_history SET "+field+"=zeroblob(3072)")
    with pytest.raises(ContractError):consume(h,p)
    if field=="seal":assert len(owners(h))==1

@pytest.mark.parametrize("table",["worker_update_holds","worker_update_pause_requests","worker_update_resume",
    "worker_idle_update_recovery","worker_inference_assignments","worker_journal_init_fences",
    "worker_resource_reservations","worker_model_maintenance_holds","worker_result_journal"])
def test_foreign_barrier_schema_denied(h,table):
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    before=owners(h);h.fixture_sql("CREATE TABLE "+table+"(worker_id TEXT)")
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):consume(h,p)
    assert owners(h)==before

def test_cross_domain_conflict_hold(h):
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    h.prepare();h.reserve()
    h.fixture_sql("UPDATE training_attempts SET resource_id='local-a'")
    before=owners(h)
    with pytest.raises(ContractError,match="D_CONFLICT_HOLD"):consume(h,p)
    assert owners(h)==before and slots(h,x)[1]==d.EMPTY_PROOF

def test_owner_cas_zero_rows_rolls_back(h,monkeypatch):
    t,x=setup(h);p=cleanup(h,x);seal(h,p);before=slots(h,x);old=owners(h)
    real=wi._AuthorizationWriter.execute
    class NoRow:rowcount=0
    def execute(db,sql,*a,**kw):
        if sql.startswith("DELETE FROM execution_resource_claims"):return NoRow()
        return real(db,sql,*a,**kw)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"execute",execute)
        with pytest.raises(ContractError,match="LOCAL_FENCED"):consume(h,p)
    assert slots(h,x)==before and owners(h)==old
    assert consume(h,p).state=="STOPPED"

def test_seal_uses_protected_last_pair(h):
    t,x=setup(h)
    pad(h,lr.JOURNAL_LIMIT-2*lr.RECORD_MAX)
    p=cleanup(h,x);assert seal(h,p).state=="sealed"
    assert consume(h,p).state=="STOPPED"

def test_real_busy_seal_rollback(h,monkeypatch):
    t,x=setup(h);p=cleanup(h,x);hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):seal(h,p)
    assert hit==["SQLITE_BUSY"] and slots(h,x)==(d.EMPTY_PROOF,d.EMPTY_PROOF)
    assert len(owners(h))==1 and seal(h,p).state=="sealed"

@pytest.mark.parametrize("after",[False,True])
def test_ambiguous_consume_sql_commit(h,monkeypatch,after):
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    # sqlite Connection.__exit__ may use C commit rather than virtual
    # commit method. Explicit domain commit in consume is tested below.
    orig=wi._AuthorizationWriter.commit;hit=[]
    def commit(db):
        hit.append(db.in_transaction)
        if after:orig(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        with pytest.raises(ContractError):consume(h,p)
    assert hit==[True]
    assert bool(owners(h))!=after
    if after:assert api(h).terminal_receipt_fixture(p,authority=h.op).state=="historical"
    else:
        with pytest.raises(ContractError,match="D_TERMINAL_UNKNOWN"):api(h).terminal_receipt_fixture(p,authority=h.op)
        assert len(owners(h))==1
        assert consume(h,cleanup(h,x,3)).state=="STOPPED"

@pytest.mark.parametrize("phase",["r-PENDING","r-COMMITTED"])
@pytest.mark.parametrize("fault",["write-error","short-write","fsync-error"])
def test_seal_journal_fault_retains_owner(h,monkeypatch,phase,fault):
    t,x=setup(h);p=cleanup(h,x);hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,fault,hit)
        with pytest.raises(ContractError):seal(h,p)
    assert hit==[(phase,fault)] and len(owners(h))==1
    if phase=="r-PENDING" and fault=="write-error":assert seal(h,p).state=="sealed"
    elif phase=="r-COMMITTED" and fault=="fsync-error":assert seal(h,p).state=="historical"
    else:
        with pytest.raises(ContractError):consume(h,p)
    assert h.local().stop(x.ref,"stop-fault",authority=h.stop).state=="STOPPING"

def test_stop_after_seal_with_missing_journal(h):
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    lr._path(h.path,"local-a").unlink()
    h.ledger=h.open()
    assert owners(h)[0][4]=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-d",authority=h.stop).state=="STOPPING"
    with pytest.raises(ContractError):consume(h,cleanup(h,x,3,3))

def test_same_proof_reuse_observation_id_or_sequence_denied(h):
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    h.local().stop(x.ref,"stop-d",authority=h.stop)
    for q in (cleanup(h,x,2,2),cleanup(h,x,3,2,observation_id=p["observation_id"])):
        with pytest.raises(ContractError):consume(h,q)
    assert slots(h,x)[1]==d.EMPTY_PROOF
    assert consume(h,cleanup(h,x,3,2)).state=="STOPPED"

def test_consume_real_busy_retains_exact_owner(h,monkeypatch):
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    before=slots(h,x);old=owners(h);hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):consume(h,p)
    assert hit==["SQLITE_BUSY"] and slots(h,x)==before and owners(h)==old
    with pytest.raises(ContractError,match="D_TERMINAL_UNKNOWN"):api(h).terminal_receipt_fixture(p,authority=h.op)
    assert consume(h,cleanup(h,x,3)).state=="STOPPED"

@pytest.mark.parametrize("phase",["before-pending","after-pending","before-ack","after-ack"])
def test_real_process_exit_seal(h,phase):
    t,x=setup(h);p=cleanup(h,x)
    orig=lr._Journal.append;k="PENDING" if phase.endswith("pending") else "COMMITTED"
    def append(j,kind,v):
        if kind==k and phase.startswith("before"):os._exit(76)
        orig(j,kind,v)
        if kind==k and phase.startswith("after"):os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(lr._Journal,"append",append)
            seal(h,p)
        os._exit(77)
    child_exit(child,76)
    assert len(owners(h))==1 and (slots(h,x)[0]!=d.EMPTY_PROOF)==phase.endswith("ack")
    if phase=="before-pending":assert seal(h,p).state=="sealed"
    elif phase=="after-ack":assert seal(h,p).state=="historical"
    else:
        with pytest.raises(ContractError):consume(h,p)
    assert h.local().stop(x.ref,"stop-crash-seal",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("after",[False,True])
def test_real_process_exit_consume(h,after):
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    orig=wi._AuthorizationWriter.commit
    def commit(db):
        if after:orig(db)
        os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(wi._AuthorizationWriter,"commit",commit)
            consume(h,p)
        os._exit(77)
    child_exit(child,76)
    assert bool(owners(h))!=after
    assert (slots(h,x)[1]!=d.EMPTY_PROOF)==after
    if after:assert api(h).terminal_receipt_fixture(p,authority=h.op).state=="historical"
    else:
        with pytest.raises(ContractError,match="D_TERMINAL_UNKNOWN"):api(h).terminal_receipt_fixture(p,authority=h.op)
        assert consume(h,cleanup(h,x,3)).state=="STOPPED"

def test_stop_concurrent_consume_one_serialized_outcome(h):
    import multiprocessing as mp
    t,x=setup(h);p=cleanup(h,x);seal(h,p)
    ctx=mp.get_context("fork");barrier=ctx.Barrier(2);out=ctx.Queue()
    def worker(which):
        barrier.wait(5)
        try:
            v=(consume(h,p) if which==0 else h.local().stop(x.ref,"stop-race",authority=h.stop)).state
        except ContractError as e:v=str(e)
        out.put((which,v))
    ps=[ctx.Process(target=worker,args=(i,)) for i in range(2)]
    for p_ in ps:p_.start()
    try:
        for p_ in ps:p_.join(10);assert p_.exitcode==0
        result=dict(out.get(timeout=2) for _ in ps)
        if result[0]=="STOPPED":
            assert result[1]=="LOCAL_FENCED" and not owners(h)
        else:
            assert result[0]=="D_FENCED" and result[1]=="STOPPING"
            assert len(owners(h))==1 and owners(h)[0][5]==2
            assert consume(h,cleanup(h,x,3,2)).state=="STOPPED"
    finally:
        for p_ in ps:
            if p_.is_alive():p_.terminate();p_.join()

def test_lifetime_eight_valid_d_cycles_fixed_slots(h):
    t=token(h);seq=0
    for g in range(1,9):
        seq+=1;assert idle(h,t,sequence=seq).state=="idle"
        x=reserve(h,t,op="cycle-"+str(g));assert x.ref.generation==g
        seq+=1;p=cleanup(h,x,seq);seal(h,p)
        assert h.local().recover(x.ref,authority=h.recovery).state=="UNKNOWN"
        assert h.local().stop(x.ref,"stop-"+str(g),authority=h.stop).revision==3
        seq+=1;assert consume(h,cleanup(h,x,seq,3)).state=="STOPPED"
        assert not owners(h)
    seq+=1;idle(h,t,sequence=seq)
    with pytest.raises(ContractError,match="LOCAL_HISTORY_FULL"):reserve(h,t,op="cycle-nine")
    assert h.rows("SELECT count(*),sum(length(request)),sum(length(seal)),sum(length(terminal)) FROM d_history")==[(8,16384,24576,24576)]
    assert h.rows("SELECT count(*) FROM execution_local_history")==[(40,)]
    c=h.ledger.control()
    with c._connection("ro") as db:
        assert dp.domain_budget(db)[0]==8;inf.budget(db)

def test_seal_commit_once_consume_commit_once_no_second_journal(h,monkeypatch):
    t,x=setup(h);p=cleanup(h,x);calls=[]
    orig=wi._AuthorizationWriter.commit
    def commit(db):
        calls.append(db.in_transaction);return orig(db)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        assert seal(h,p).state=="sealed"
        raw=journal(h)
        assert consume(h,p).state=="STOPPED"
    assert calls==[True,True] and journal(h)==raw
