"""E-R4: exact pre/post pair reserves, including last APPLY."""
import pytest
import training_e_interrupted as intr
import training_local_resources as lr
import training_tournament_chain as tc
from training_backend import ContractError
from test_training_e_profile import EHarness
from test_training_e_resume import stage,resume
from test_training_e_interrupted import opt,q
from test_training_d_operations import pad
from test_training_inference_fixture import ready,assign,submit,result,adapter,origin,checkpoint,advance,poll
from test_training_r1_revision_b import busy
from test_training_worker_identity import A,B,C
from test_training_shared_resources import owners

@pytest.fixture
def h(tmp_path):return EHarness(tmp_path)

def pending(h,kind):
    if kind=="resumed":
        t,x,y,p,draft,rp=stage(h);z=resume(h,t,rp,draft);jid=draft["job_id"];remaining=1
    elif kind=="source":
        t=ready(h);z=opt(h);jid="job-test-a";remaining=4
    else:
        t=ready(h);z=assign(h);jid="job-test-a";remaining=0
    assert submit(h,t,result(z.ref,jid)).state=="received_not_applied"
    assert q(h)==(remaining,remaining)
    return z,lambda:adapter(h).apply_fixture(A,origin(h,A),jid,advance(checkpoint()),authority=h.op),remaining

def path(h,side):
    return lr._path(h.path,"local-a") if side=="local" else tc._path(h.path,1)
def cap(side):
    return (lr,"JOURNAL_LIMIT",lr.RECORD_MAX) if side=="local" else (tc,"CAP",tc.RECORD_MAX)
def snapshot(h):
    return tuple(tuple(sorted(h.rows("SELECT * FROM "+t),key=repr)) for t in
      ("execution_resource_claims","execution_local_history","execution_inference_jobs",
       "execution_inference_positions","e_history","training_resources"))
def both(h):
    return tuple(path(h,s).read_bytes() for s in ("local","tournament"))

@pytest.mark.parametrize("kind",["resumed","source","ordinary"])
@pytest.mark.parametrize("side",["local","tournament"])
@pytest.mark.parametrize("offset",[0,-1])
def test_apply_exact_boundary(h,monkeypatch,kind,side,offset):
    z,apply,remaining=pending(h,kind);old=snapshot(h);files=both(h)
    m,a,n=cap(side);required=(remaining+1)*2*n
    with monkeypatch.context() as mm:
        mm.setattr(m,a,path(h,side).stat().st_size+required+offset)
        if offset:
            with pytest.raises(ContractError,match="E_JOURNAL_RESERVE|LOCAL_JOURNAL_FULL|TOURNAMENT_CHAIN_FULL"):apply()
            assert snapshot(h)==old and both(h)==files and q(h)==(remaining,remaining)
        else:
            assert apply().state=="applied_owner_retained"
            assert q(h)==(max(remaining-1,0),)*2
    if not offset:
        saved=both(h);assert apply().state=="already_applied" and both(h)==saved
    assert owners(h)[0][2]==z.ref.generation

@pytest.mark.parametrize("side",["local","tournament"])
@pytest.mark.parametrize("kind",["resumed","source"])
def test_busy_spends_bytes_not_q(h,monkeypatch,side,kind):
    z,apply,remaining=pending(h,kind);m,a,n=cap(side)
    old=snapshot(h);need=(remaining+1)*2*n;hit=[]
    with monkeypatch.context() as mm:
        mm.setattr(m,a,path(h,side).stat().st_size+need)
        with pytest.MonkeyPatch.context() as fm:
            with busy(h,fm,hit):
                with pytest.raises(ContractError):apply()
        assert hit==["SQLITE_BUSY"] and snapshot(h)==old and q(h)==(remaining,remaining)
        assert getattr(m,a)-path(h,side).stat().st_size<need
        files=both(h)
        with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):apply()
        assert both(h)==files and snapshot(h)==old and q(h)==(remaining,remaining)
        h.now=-1
        assert h.local().recover(z.ref,authority=h.recovery).state=="UNKNOWN"
        assert h.local().stop(z.ref,"stop-r4",authority=h.stop).state=="STOPPING"
        assert both(h)==files and q(h)==(remaining,remaining)

def test_actual_local_cap_busy_last_apply(h,monkeypatch):
    z,apply,remaining=pending(h,"resumed");p=path(h,"local")
    pad(h,lr.JOURNAL_LIMIT-4*lr.RECORD_MAX)
    assert lr.JOURNAL_LIMIT-p.stat().st_size>=4*lr.RECORD_MAX
    old=snapshot(h);hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):apply()
    assert hit==["SQLITE_BUSY"] and snapshot(h)==old
    assert 2*lr.RECORD_MAX<=lr.JOURNAL_LIMIT-p.stat().st_size<4*lr.RECORD_MAX
    files=both(h)
    with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):apply()
    assert snapshot(h)==old and both(h)==files and q(h)==(1,1)

@pytest.mark.parametrize("remaining_kind",["resumed","source"])
def test_unrelated_writer_reserves_own_pair(h,monkeypatch,remaining_kind):
    z,apply,remaining=pending(h,remaining_kind);m,a,n=cap("local");p=path(h,"local");old=snapshot(h);files=both(h)
    with monkeypatch.context() as mm:
        mm.setattr(m,a,p.stat().st_size+(remaining+2)*2*n-1)
        with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):h.issue(C)
        assert snapshot(h)==old and both(h)==files
    with monkeypatch.context() as mm:
        mm.setattr(m,a,p.stat().st_size+(remaining+2)*2*n)
        h.issue(C)
        assert snapshot(h)==old and q(h)==(remaining,remaining)
    assert apply().state=="applied_owner_retained"

def test_disjoint_tournament_and_alias(h):
    z,apply,remaining=pending(h,"resumed")
    t=ready(h,B)
    with pytest.raises(ContractError,match="INFERENCE_POSITION_BUSY"):assign(h,B,jid="job-other",op="other")
    x=assign(h,B,cp=checkpoint(2),jid="job-other",op="other")
    assert poll(h,t,B).job["lease_token"]==x.ref.lease
    assert q(h)==(1,1)
    assert apply().state=="applied_owner_retained"
    assert len(owners(h))==2

@pytest.mark.parametrize("before,after,kind,g,expected",[
 (None,("r",1,1,5),"E_ASSIGN",1,7),
 (("r",1,1,5),("r",1,1,4),"E_TRANSFER",2,6),
 (("r",1,1,4),("r",1,1,3),"E_RECOVERY",2,5),
 (("r",1,1,3),("r",1,1,2),"E_RESUME",3,4),
 (("r",1,1,2),("r",1,1,1),"RESULT",3,3),
 (("r",1,1,1),("r",1,1,0),"APPLY",3,2),
 (("r",1,1,4),("r",1,1,3),"APPLY",1,5),
 (None,None,"APPLY",1,1),
 (("r",1,1,1),("r",1,1,1),None,1,3),
 (("r",1,1,0),("r",1,1,0),None,1,1),
 (("r",1,1,1),("r",1,1,0),None,1,None),
 (("r",1,1,1),("r",1,1,0),"APPLY",2,None),
 (("r",1,1,1),("r",2,1,0),"APPLY",3,None),
 (("r",1,1,1),None,"APPLY",3,None),
 (("r",1,1,1),("r",1,1,1),"APPLY",3,None),
 (None,("r",1,1,4),"E_ASSIGN",1,None)])
def test_reservation_transition(before,after,kind,g,expected):
    event=None if kind is None else {"kind":kind,"resource":"r","generation":g}
    if expected is None:
        with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):intr._required_pairs(before,after,event)
    else:assert intr._required_pairs(before,after,event)==expected
