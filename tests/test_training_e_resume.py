"""Synthetic complete interrupted E lane, including independent recovery and resume."""
from dataclasses import asdict
import os,json,sqlite3
from contextlib import closing
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
import training_e_resume as e
import training_e_admission as ea
import training_e_transfer as tr
import training_e_interrupted as intr
import training_inference_fixture as inf
import training_local_resources as lr
import training_tournament_chain as tc
import training_worker_identity as wi
from training_backend import ContractError
from test_training_e_profile import EHarness
from test_training_e_transfer import setup as transfer_setup,transfer,slots
from test_training_e_interrupted import opt,intent,q
from test_training_d_operations import pad
from test_training_worker_identity import A,B,C
from test_training_inference_fixture import ready,assign,adapter,origin,checkpoint,advance,poll,result,submit,job,MODEL
from test_training_shared_resources import owners
from test_training_tournament_chain import events,path
from test_training_r1_revision_b import busy,inject_append,ioerr
from test_training_checkpoint import child_exit

@pytest.fixture
def h(tmp_path):return EHarness(tmp_path)
def api(h):return h.ledger.control().e_resume_fixture(lambda:h.now)
def setup(h,rec=False):
    t,x,s,p=transfer_setup(h,rec);y=transfer(h,t,p)
    return t,x,y
def recovery_proof(h,x,y,rev=1,seq=2,**changes):
    v=intent(h,x);r=y.ref.resource
    p=dict(schema=1,origin="SYNTHETIC_FIXTURE",ref=asdict(y.ref),intent_sha256=inf.digest(inf.raw(v)),
        incarnation=y.incarnation,expected_rev=rev,producer_id="e-"+r,observation_id="e-recovery-"+str(seq),
        sequence=seq,observed_at=h.now,joined=True,partial_absent=True,execution_ended=True,restart_fenced=True,
        source_job_id=v["job_id"],position_sha256=v["position_sha256"],checkpoint_sha256=v["resume_sha256"],
        target=v["target"],request_id=v["request_id"],hold_sha256=v["hold_sha256"],release_operation_id=v["release_operation_id"],
        transfer_sha256=tr.transfer_digest(ea.unpack(slots(h)[3],3072)),installation_receipt_sha256="a"*64,cleanup_receipt_sha256="b"*64)
    p.update(changes)
    return signed(h,r,"recovery",p)
def signed(h,r,domain,p):
    p=dict(p);p.pop("signature",None)
    return dict(p,signature=h.e_keys[r].sign(b"arena-e-"+domain.encode()+b"-v1\x00"+inf.raw(p),ec.ECDSA(hashes.SHA256())).hex())
def resume_proof(h,x,y,draft,rev=1,seq=3,**changes):
    rec=ea.unpack(slots(h)[1],4096);p=dict(rec["proof"])
    p.update(expected_rev=rev,sequence=seq,observation_id="e-resume-"+str(seq),observed_at=h.now,
             recovery_sha256=e.recovery_digest(rec),new_job_id=draft["job_id"],draft_sha256=inf.digest(inf.raw(draft)),
             credential_generation=1,model_sha256=draft["model_sha256"],liveness=True)
    p.update(changes);return signed(h,y.ref.resource,"resume",p)
def recovery(h,p):return api(h).record_recovery_fixture(p,authority=h.op)
def resume(h,t,p,draft):
    return api(h).resume_assignment_fixture(p,t,draft,authority=h.op,reader_authority=h.reader)
def stage(h):
    t,x,y=setup(h);p=recovery_proof(h,x,y);recovery(h,p)
    draft=job(jid="job-resumed-a");rp=resume_proof(h,x,y,draft)
    return t,x,y,p,draft,rp

@pytest.mark.parametrize("change",["none","stop","recover","both"])
def test_full_cycle(h,change):
    t,x,y=setup(h);before=owners(h);old_tip=h.rows("SELECT * FROM execution_inference_positions")
    p=recovery_proof(h,x,y);assert recovery(h,p).state=="recovered"
    assert owners(h)==before and q(h)==(3,3)
    assert recovery(h,p).state=="historical"
    with pytest.raises(ContractError):recovery(h,recovery_proof(h,x,y,seq=3))
    draft=job(jid="job-resumed-a");stale=resume_proof(h,x,y,draft);rev=1
    if change in ("recover","both"):rev=h.local().recover(y.ref,authority=h.recovery).revision
    if change in ("stop","both"):rev=h.local().stop(y.ref,"stop-update",authority=h.stop).revision
    if change!="none":
        with pytest.raises(ContractError):resume(h,t,stale,draft)
    p2=stale if change=="none" else resume_proof(h,x,y,draft,rev,4)
    readiness=h.rows("SELECT * FROM execution_inference_readiness")
    z=resume(h,t,p2,draft)
    assert z.ref.generation==3 and z.ref.lease not in (x.ref.lease,y.ref.lease) and z.live_allowed is False
    assert owners(h)==[("local-a","INFERENCE",3,z.ref.lease,"DISPATCH_PENDING",1)]
    assert h.rows("SELECT * FROM execution_inference_positions")==old_tip
    assert h.rows("SELECT * FROM execution_inference_readiness")==readiness and q(h)==(2,2)
    assert resume(h,t,p2,draft).state=="historical"
    assert recovery(h,p).state=="historical"
    assert poll(h,t).job["job_id"]=="job-resumed-a" and poll(h,t).job["lease_token"]==z.ref.lease
    with pytest.raises(ContractError):submit(h,t,result(x.ref))
    with pytest.raises(ContractError):h.local().terminal(h.evidence(y))
    tb=ready(h,B)
    with pytest.raises(ContractError,match="INFERENCE_POSITION_BUSY"):assign(h,B,jid="job-other",op="other")
    assert submit(h,t,result(z.ref,"job-resumed-a")).state=="received_not_applied" and q(h)==(1,1)
    n=advance(checkpoint());assert adapter(h).apply_fixture(A,origin(h,A),"job-resumed-a",n,authority=h.op).state=="applied_owner_retained"
    assert q(h)==(0,0)
    p3=h.evidence(z);assert h.local().terminal(p3).state=="STOPPED"
    assert not owners(h)
    assert [a["kind"] for a in events(h)[0]]==["E_ASSIGN","E_TRANSFER","E_RECOVERY","E_RESUME","RESULT","APPLY"]
    with pytest.raises(ContractError,match="INFERENCE_NOT_READY"):assign(h,cp=n,jid="job-next",op="next")
    assert adapter(h).ready_fixture(A,origin(h,A),t,MODEL,authority=h.reader).state=="ready"
    w=assign(h,cp=n,jid="job-next",op="next");assert w.ref.generation==4
    before=owners(h);assert h.local().terminal(p3).state=="STOPPED" and owners(h)==before
    assert resume(h,t,p2,draft).state=="historical"

def test_resume_terminal_before_result(h):
    t,x,y,p,draft,rp=stage(h);z=resume(h,t,rp,draft)
    assert q(h)==(2,2)
    assert h.local().terminal(h.evidence(z)).state=="STOPPED"
    assert q(h)==(0,0) and not owners(h)

@pytest.mark.parametrize("bad",[{"partial_absent":False},{"joined":False},{"execution_ended":False},{"restart_fenced":False},
 {"origin":"LIVE"},{"expected_rev":2},{"sequence":1},{"observed_at":69},{"observed_at":101},
 {"checkpoint_sha256":"a"*64},{"transfer_sha256":"b"*64},{"hold_sha256":"c"*64},{"request_id":"b"*32},
 {"installation_receipt_sha256":"invalid"},{"target":{}}])
def test_bad_recovery(h,bad):
    t,x,y=setup(h);before=owners(h)
    with pytest.raises(ContractError):recovery(h,recovery_proof(h,x,y,**bad))
    assert owners(h)==before and slots(h)[1]==ea.ZERO4

@pytest.mark.parametrize("bad",[{"liveness":False},{"credential_generation":2},{"sequence":2},{"expected_rev":2},
 {"recovery_sha256":"f"*64},{"draft_sha256":"f"*64},{"new_job_id":"job-other"},
 {"model_sha256":"f"*64},{"installation_receipt_sha256":"c"*64},{"observed_at":69},{"observed_at":101},
 {"observation_id":"e-recovery-2"}])
def test_bad_resume(h,bad):
    t,x,y,p,draft,rp=stage(h);before=owners(h)
    with pytest.raises(ContractError):resume(h,t,resume_proof(h,x,y,draft,**bad),draft)
    assert owners(h)==before and slots(h)[2]==ea.ZERO4 and slots(h)[4]==ea.ZERO3

def test_expiry_revoke_and_current_credential(h):
    t,x,y=setup(h);h.revoke(A)
    p=recovery_proof(h,x,y);assert recovery(h,p).state=="recovered"
    draft=job(jid="job-resumed-a");rp=resume_proof(h,x,y,draft)
    with pytest.raises(ContractError):resume(h,t,rp,draft)
    new=h.issue(A,g=1,ttl=600)[0];h.now+=31
    with pytest.raises(ContractError):resume(h,new,rp,draft)
    fresh=resume_proof(h,x,y,draft,seq=4,credential_generation=2)
    assert resume(h,new,fresh,draft).ref.generation==3

@pytest.mark.parametrize("phase",["recovery","resume"])
@pytest.mark.parametrize("side",["t-PENDING","r-PENDING","r-COMMITTED","t-COMMITTED"])
@pytest.mark.parametrize("fault",["write-error","short-write","fsync-error"])
def test_dual_ack(h,monkeypatch,phase,side,fault):
    t,x,y=setup(h);p=recovery_proof(h,x,y);draft=job(jid="job-resumed-a")
    if phase=="resume":recovery(h,p);rp=resume_proof(h,x,y,draft)
    action=lambda:recovery(h,p) if phase=="recovery" else resume(h,t,rp,draft)
    hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,side,fault,hit)
        with pytest.raises(ContractError):action()
    assert hit==[(side,fault)]
    committed=side.endswith("COMMITTED")
    assert (slots(h)[1 if phase=="recovery" else 4]!=(ea.ZERO4 if phase=="recovery" else ea.ZERO3))==committed
    assert owners(h)[0][1]==("INFERENCE" if committed and phase=="resume" else "UPDATE")
    if side=="t-PENDING" and fault=="write-error":assert action().state in ("recovered","DISPATCH_PENDING")
    elif side=="t-COMMITTED" and fault=="fsync-error":assert action().state=="historical"
    else:
        with pytest.raises(ContractError):action()

@pytest.mark.parametrize("phase",["recovery","resume"])
def test_busy(h,phase,monkeypatch):
    t,x,y=setup(h);p=recovery_proof(h,x,y);draft=job(jid="job-resumed-a")
    if phase=="resume":recovery(h,p);rp=resume_proof(h,x,y,draft)
    action=lambda:recovery(h,p) if phase=="recovery" else resume(h,t,rp,draft)
    before=owners(h);old=slots(h);hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):action()
    assert hit==["SQLITE_BUSY"] and owners(h)==before and slots(h)==old
    assert action().state in ("recovered","DISPATCH_PENDING")

@pytest.mark.parametrize("phase",["recovery","resume"])
@pytest.mark.parametrize("after",[False,True])
def test_ambiguous_commit(h,phase,after,monkeypatch):
    t,x,y=setup(h);p=recovery_proof(h,x,y);draft=job(jid="job-resumed-a")
    if phase=="resume":recovery(h,p);rp=resume_proof(h,x,y,draft)
    action=lambda:recovery(h,p) if phase=="recovery" else resume(h,t,rp,draft)
    orig=wi._AuthorizationWriter.commit;hit=[]
    def commit(db):
        hit.append(db.in_transaction)
        if after:orig(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        with pytest.raises(ContractError):action()
    assert hit==[True] and owners(h)[0][1]==("INFERENCE" if after and phase=="resume" else "UPDATE")
    with pytest.raises(ContractError):action()

@pytest.mark.parametrize("phase",["recovery","resume"])
@pytest.mark.parametrize("window",["t-before-PENDING","t-after-PENDING","r-before-PENDING","r-after-PENDING","r-before-COMMITTED","r-after-COMMITTED","t-before-COMMITTED","t-after-COMMITTED"])
def test_process_exit(h,phase,window):
    t,x,y=setup(h);p=recovery_proof(h,x,y);draft=job(jid="job-resumed-a")
    if phase=="resume":recovery(h,p);rp=resume_proof(h,x,y,draft)
    action=lambda:recovery(h,p) if phase=="recovery" else resume(h,t,rp,draft)
    side,when,kind=window.split("-");cls=tc._Anchor if side=="t" else lr._Journal;orig=cls.append
    def append(j,k,v):
        if k==kind and when=="before":os._exit(76)
        orig(j,k,v)
        if k==kind and when=="after":os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(cls,"append",append);action()
        os._exit(77)
    child_exit(child,76)
    assert owners(h)[0][1]==("INFERENCE" if kind=="COMMITTED" and phase=="resume" else "UPDATE")
    if window=="t-before-PENDING":assert action().state in ("recovered","DISPATCH_PENDING")
    elif window=="t-after-COMMITTED":assert action().state=="historical"
    else:
        with pytest.raises(ContractError):action()

def test_stop_independent_after_recovery(h):
    t,x,y,p,draft,rp=stage(h)
    path(h).unlink();lr._path(h.path,"local-a").unlink()
    h.ledger=h.open()
    assert owners(h)[0][4]=="UNKNOWN"
    assert h.local().stop(y.ref,"stop-missing",authority=h.stop).state=="STOPPING"
    with pytest.raises(ContractError):resume(h,t,resume_proof(h,x,y,draft,rev=3),draft)

@pytest.mark.parametrize("offset",[0,4096])
def test_recovery_and_resume_reserve(h,offset):
    t,x,y=setup(h);p=recovery_proof(h,x,y)
    pad(h,lr.JOURNAL_LIMIT-40960+offset)
    if offset:
        with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):recovery(h,p)
        assert slots(h)[1]==ea.ZERO4
    else:
        recovery(h,p);assert q(h)==(3,3)
        pad(h,lr.JOURNAL_LIMIT-32768)
        with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):h.revoke(A)
        draft=job(jid="job-resumed-a");z=resume(h,t,resume_proof(h,x,y,draft),draft)
        assert z.ref.generation==3 and q(h)==(2,2)

def test_resume_cas_and_reader(h,monkeypatch):
    t,x,y,p,draft,rp=stage(h);before=owners(h);old=slots(h)
    original=wi._AuthorizationWriter.execute
    class NoRow:rowcount=0
    def execute(db,sql,*a,**kw):
        if sql.startswith("DELETE FROM execution_resource_claims"):return NoRow()
        return original(db,sql,*a,**kw)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"execute",execute)
        with pytest.raises(ContractError,match="LOCAL_FENCED"):resume(h,t,rp,draft)
    assert owners(h)==before and slots(h)==old
    original_commit=wi._AuthorizationWriter.commit;seen=[]
    def commit(db):
        with closing(sqlite3.connect(h.ledger.path)) as ro:
            seen.append(ro.execute("SELECT resource_id,kind,generation,lease_id,state,state_rev FROM execution_resource_claims").fetchall())
        return original_commit(db)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit);z=resume(h,t,rp,draft)
    assert seen==[before] and owners(h)[0][1]=="INFERENCE" and z.ref.generation==3

@pytest.mark.parametrize("damage",["recovery","resume","transfer-out","resumed-job","owner","update-terminal"])
def test_resume_projection_fault(h,damage):
    t,x,y,p,draft,rp=stage(h);z=resume(h,t,rp,draft)
    if damage=="recovery":h.fixture_sql("UPDATE e_history SET recovery=zeroblob(4096)")
    elif damage=="resume":h.fixture_sql("UPDATE e_history SET resume=zeroblob(4096)")
    elif damage=="transfer-out":h.fixture_sql("UPDATE e_history SET transfer_out=zeroblob(3072)")
    elif damage=="resumed-job":h.fixture_sql("DELETE FROM execution_inference_jobs WHERE generation=3")
    elif damage=="owner":h.fixture_sql("DELETE FROM execution_resource_claims")
    else:h.fixture_sql("DELETE FROM execution_local_history WHERE generation=2 AND revision=2")
    with pytest.raises(ContractError):poll(h,t)
    with pytest.raises(ContractError):h.local().stop(z.ref,"stop-corrupt",authority=h.stop)

@pytest.mark.parametrize("offset",[0,-1])
def test_tournament_reserved_pairs(h,monkeypatch,offset):
    t,x,y=setup(h);p=recovery_proof(h,x,y);old=path(h).read_bytes()
    with monkeypatch.context() as mm:
        mm.setattr(tc,"CAP",len(old)+10240+offset)
        if offset:
            with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):recovery(h,p)
            assert slots(h)[1]==ea.ZERO4 and path(h).read_bytes()==old
        else:assert recovery(h,p).state=="recovered"
    if not offset:
        draft=job(jid="job-resumed-a");rp=resume_proof(h,x,y,draft);old=path(h).read_bytes()
        with monkeypatch.context() as mm:
            mm.setattr(tc,"CAP",len(old)+8191)
            with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):resume(h,t,rp,draft)
        with monkeypatch.context() as mm:
            mm.setattr(tc,"CAP",len(old)+8192)
            assert resume(h,t,rp,draft).ref.generation==3

def test_explicit_readiness_after_prior_D_and_E(h):
    from test_training_d_operations import setup as dsetup,idle
    from test_training_d_cleanup import cleanup,seal as dseal,consume as dconsume
    from test_training_e_admission import grant
    from test_training_e_completion import proof as single_proof,seal,consume
    from test_training_e_transfer import proof as stop_proof
    t,dv=dsetup(h);dp=cleanup(h,dv);dseal(h,dp);dconsume(h,dp)
    h.now+=1;idle(h,t,sequence=3)
    v=grant(h,t);sp=single_proof(h,v);seal(h,sp);consume(h,sp)
    h.now+=1;assert adapter(h).ready_fixture(A,origin(h,A),t,MODEL,authority=h.reader).state=="ready"
    x=opt(h);s=h.local().stop(x.ref,intent(h,x)["request_id"],authority=h.stop)
    y=transfer(h,t,stop_proof(h,x,s,sequence=3,observation_id="e-stop-three"))
    p=recovery_proof(h,x,y,seq=4);recovery(h,p)
    draft=job(jid="job-resumed-a");rp=resume_proof(h,x,y,draft,seq=5)
    assert resume(h,t,rp,draft).ref.generation==5

def test_generation_eight_and_pending_result(h):
    t=ready(h)
    for i in range(5):
        a=h.grant("LOCAL_TRAINING_PROBE",op="local-"+str(i))
        h.local().stop(a.ref,"stop-"+str(i),authority=h.stop)
    from test_training_e_transfer import proof as stop_proof
    x=opt(h);s=h.local().stop(x.ref,intent(h,x)["request_id"],authority=h.stop)
    y=transfer(h,t,stop_proof(h,x,s));p=recovery_proof(h,x,y);recovery(h,p)
    draft=job(jid="job-resumed-a");z=resume(h,t,resume_proof(h,x,y,draft),draft)
    assert (x.ref.generation,y.ref.generation,z.ref.generation)==(6,7,8)
    submit(h,t,result(z.ref,"job-resumed-a"))
    with pytest.raises(ContractError,match="INFERENCE_RESULT_PENDING"):h.local().terminal(h.evidence(z))
    h.local().stop(z.ref,"stop-resumed",authority=h.stop)
    assert owners(h)[0][4]=="STOPPING"

def test_recovery_after_independent_stop_and_t6(h):
    t,x,y=setup(h);h.local().recover(y.ref,authority=h.recovery)
    h.local().stop(y.ref,"stop-update",authority=h.stop)
    p=recovery_proof(h,x,y,rev=3);assert recovery(h,p).state=="recovered"
    draft=job(jid="job-resumed-a");rp=resume_proof(h,x,y,draft,rev=3)
    assert resume(h,t,rp,draft).ref.generation==3

def test_parser_exact_profile_revision(h):
    t,x,y,p,draft,rp=stage(h);resume(h,t,rp,draft)
    for ev in events(h)[0][-2:]:
        assert not tc._valid(ev,{"local-a"})
        assert not tc._valid(ev,{"local-a"},True,transfer_enabled=True)
        assert tc._valid(ev,{"local-a"},True,transfer_enabled=True,resume_enabled=True)
