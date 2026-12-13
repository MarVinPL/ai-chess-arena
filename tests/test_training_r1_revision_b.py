"""TC08-R2 versioned R1 expectations; original 78-case evidence stays immutable."""
from contextlib import closing, contextmanager
import errno
import os
import sqlite3

import pytest
import training_tournament_chain as tc
import training_local_resources as lr
import training_worker_identity as wi
from training_backend import ContractError
from test_training_inference_fixture import ready, assign, result, submit, checkpoint, advance, adapter, origin, poll
from test_training_worker_identity import IdentityHarness,A,B
from test_training_shared_resources import owners
from test_training_checkpoint import child_exit

KINDS=("ASSIGN","RESULT","APPLY")
PHASES=("t-PENDING","r-PENDING","r-COMMITTED","t-COMMITTED")
FAULTS=("write-error","short-write","fsync-error")
@pytest.fixture
def h(tmp_path):
    return IdentityHarness(tmp_path)

def setup(h,kind):
    a=ready(h);b=ready(h,B)
    x=assign(h) if kind!="ASSIGN" else None
    if kind=="APPLY":submit(h,a,result(x.ref))
    def op():
        if kind=="ASSIGN":return assign(h)
        if kind=="RESULT":return submit(h,a,result(x.ref))
        return adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
    return a,b,op

def snap(h):
    return (h.rows("SELECT resource_id,generation,lease_id,assignment_sha256,result_sha256,applied_sha256 FROM execution_inference_jobs ORDER BY resource_id,generation"),owners(h),h.rows("SELECT tournament_id,sha256 FROM execution_inference_positions ORDER BY tournament_id"))

def data(h):
    return (tc._path(h.path,1).read_bytes(),lr._path(h.path,"local-a").read_bytes())

def verify_sql(h,kind,before,committed):
    after=snap(h)
    if not committed:
        assert after==before
    elif kind=="ASSIGN":
        assert len(after[0])==len(after[1])==len(after[2])==1
        assert after[1][0][4]=="DISPATCH_PENDING"
    else:
        assert after[1]==before[1] and len(after[0])==1
        idx=4 if kind=="RESULT" else 5
        assert before[0][0][idx] is None and after[0][0][idx] is not None
        if kind=="RESULT":assert after[2]==before[2]
        else:assert after[2]!=before[2]
    return after

def verify_followup(h,a,b,op,kind,committed,expected,case):
    # Explicit caller retry in fixture; never executes a real job.
    # Each helper opens a fresh FixtureStopRecovery control and journal.
    # Reopening IsolatedTrainingLedger itself invokes T6, masking the failure.
    before=snap(h);files=data(h)
    reason="none"
    try:
        retry=op()
    except ContractError as e:
        disposition="HOLD"
        reason=str(e)
        assert snap(h)==before and data(h)==files
    else:
        disposition="EXACT_REPLAY" if committed else "NEW_FIXTURE_EVENT"
        assert not retry.live_allowed
        if committed:assert snap(h)==before and data(h)==files
    egress="not-tested"
    if kind=="ASSIGN" and committed:
        try:obs=poll(h,a)
        except ContractError:egress="HOLD"
        else:egress="PAYLOAD" if obs.job is not None else "NO_PAYLOAD"
    # STOP independently retains any possibly claimed owner; no release.
    c=h.ledger.control()
    with c._connection("ro") as db:
        history,active,last=h.local()._graph(db)
    if "local-a" in active:
        ref=active["local-a"][0]
        assert h.local().stop(ref,"stop-r1",authority=h.stop).state=="STOPPING"
        assert any(o[0]=="local-a" and o[4]=="STOPPING" for o in owners(h))
    other=assign(h,B,cp=checkpoint(2),jid="job-independent",op="op-independent")
    assert poll(h,b,B).job["lease_token"]==other.ref.lease
    assert h.local().stop(other.ref,"stop-other",authority=h.stop).state=="STOPPING"
    print("R1",case,kind,"committed="+str(committed),"followup="+disposition,"expected="+expected,"reason="+reason,"egress="+egress,flush=True)
    assert disposition==expected
    if kind=="ASSIGN" and committed and expected=="HOLD":assert egress!="PAYLOAD"

def inject_append(mm,phase,fault,hit):
    cls=tc._Anchor if phase.startswith("t-") else lr._Journal
    target=phase[2:];original=cls.append
    real_write=os.write;real_sync=os.fsync
    def append(j,k,v):
        if k!=target:return original(j,k,v)
        hit.append((phase,fault))
        def write(fd,buf):
            if fd!=j.fd:return real_write(fd,buf)
            if fault=="write-error":raise OSError(errno.EIO,"R1 injected write")
            if fault=="short-write":return real_write(fd,buf[:max(1,len(buf)//2)])
            return real_write(fd,buf)
        def sync(fd):
            if fd==j.fd and fault=="fsync-error":raise OSError(errno.EIO,"R1 injected fsync")
            return real_sync(fd)
        with pytest.MonkeyPatch.context() as scoped:
            scoped.setattr(os,"write",write);scoped.setattr(os,"fsync",sync)
            return original(j,k,v)
    mm.setattr(cls,"append",append)

@pytest.mark.parametrize("kind",KINDS)
@pytest.mark.parametrize("phase",PHASES)
@pytest.mark.parametrize("fault",FAULTS)
def test_r1_append_fault(h,monkeypatch,kind,phase,fault):
    a,b,op=setup(h,kind);before=snap(h);hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,fault,hit)
        with pytest.raises(ContractError):op()
    assert hit==[(phase,fault)]
    committed=phase.endswith("COMMITTED")
    verify_sql(h,kind,before,committed)
    expected=("EXACT_REPLAY" if phase=="t-COMMITTED" and fault=="fsync-error" else "NEW_FIXTURE_EVENT" if phase=="t-PENDING" and fault=="write-error" else "HOLD")
    verify_followup(h,a,b,op,kind,committed,expected,phase+"/"+fault)

def ioerr():
    e=sqlite3.OperationalError("R1 injected ambiguous driver outcome")
    e.sqlite_errorcode=sqlite3.SQLITE_IOERR
    return e

@pytest.mark.parametrize("kind",KINDS)
@pytest.mark.parametrize("after_commit",[False,True])
def test_r1_ambiguous_commit(h,monkeypatch,kind,after_commit):
    a,b,op=setup(h,kind);before=snap(h);hit=[]
    orig=wi._AuthorizationWriter.commit
    def commit(db):
        hit.append(db.in_transaction)
        if after_commit:orig(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        with pytest.raises(ContractError,match="DATABASE_HOLD"):op()
    assert hit==[True]
    verify_sql(h,kind,before,after_commit)
    verify_followup(h,a,b,op,kind,after_commit,"HOLD","ambiguous-commit")

@contextmanager
def busy(h,mm,hit):
    # Real SQLite BUSY, with the waiting time shortened only in the test.
    orig=wi._AuthorizationWriter.commit
    def commit(db):
        db.execute("PRAGMA busy_timeout=1")
        try:return orig(db)
        except sqlite3.Error as e:
            assert e.sqlite_errorcode==sqlite3.SQLITE_BUSY and db.in_transaction
            hit.append("SQLITE_BUSY")
            raise
    mm.setattr(wi._AuthorizationWriter,"commit",commit)
    with closing(sqlite3.connect(h.ledger.path,timeout=.1)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM execution_inference_jobs").fetchall()
        yield
        reader.rollback()

@pytest.mark.parametrize("kind",KINDS)
@pytest.mark.parametrize("phase",("r-ROLLED_BACK","t-ROLLED_BACK"))
@pytest.mark.parametrize("fault",FAULTS)
def test_r1_rollback_append_fault(h,monkeypatch,kind,phase,fault):
    a,b,op=setup(h,kind);before=snap(h);hit=[];busyhit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,fault,hit)
        with busy(h,mm,busyhit):
            with pytest.raises(ContractError):op()
    assert hit==[(phase,fault)] and busyhit==["SQLITE_BUSY"]
    verify_sql(h,kind,before,False)
    verify_followup(h,a,b,op,kind,False,"NEW_FIXTURE_EVENT" if phase=="t-ROLLED_BACK" and fault=="fsync-error" else "HOLD",phase+"/"+fault)

@pytest.mark.parametrize("kind",KINDS)
@pytest.mark.parametrize("after_rollback",[False,True])
def test_r1_ambiguous_rollback(h,monkeypatch,kind,after_rollback):
    a,b,op=setup(h,kind);before=snap(h);hit=[];busyhit=[]
    orig=wi._AuthorizationWriter.rollback
    def rollback(db):
        hit.append(db.in_transaction)
        if after_rollback:orig(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"rollback",rollback)
        with busy(h,mm,busyhit):
            with pytest.raises(ContractError,match="DATABASE_HOLD"):op()
    assert hit==[True] and busyhit==["SQLITE_BUSY"]
    verify_sql(h,kind,before,False)
    verify_followup(h,a,b,op,kind,False,"HOLD","ambiguous-rollback")

@pytest.mark.parametrize("kind",KINDS)
@pytest.mark.parametrize("phase",("r-before","r-after","t-before","t-after"))
def test_r1_rollback_process_death(h,kind,phase):
    a,b,op=setup(h,kind);before=snap(h)
    cls=tc._Anchor if phase.startswith("t-") else lr._Journal
    original=cls.append
    def append(j,k,v):
        if k=="ROLLED_BACK" and phase.endswith("before"):os._exit(76)
        original(j,k,v)
        if k=="ROLLED_BACK" and phase.endswith("after"):os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(cls,"append",append)
            with busy(h,mm,[]):
                op()
        os._exit(77)
    child_exit(child,76)
    verify_sql(h,kind,before,False)
    expected="NEW_FIXTURE_EVENT" if phase=="t-after" else "HOLD"
    verify_followup(h,a,b,op,kind,False,expected,"rollback-death/"+phase)
