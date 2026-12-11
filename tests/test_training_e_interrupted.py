"""Opt-in E_ASSIGN only; all Worker/transfer operations synthetic."""
import json,os,sqlite3
from contextlib import closing
import pytest
import training_e_interrupted as e
import training_e_admission as ea
import training_e_profile as ep
import training_local_resources as lr
import training_inference_fixture as inf
import training_tournament_chain as tc
import training_worker_identity as wi
from training_backend import ContractError
from test_training_e_profile import EHarness
from test_training_d_profile import DIdentityHarness
from test_training_worker_identity import IdentityHarness,A,B,C
from test_training_e_admission import params,grant,init
from test_training_e_completion import proof,seal,consume
from test_training_d_operations import pad,idle
from test_training_shared_resources import owners
from test_training_inference_fixture import ready,assign,adapter,origin,checkpoint,job,poll,result,submit,advance,MODEL
from test_training_tournament_chain import events,path
from test_training_r1_revision_b import busy,inject_append,ioerr
from test_training_checkpoint import child_exit

@pytest.fixture
def h(tmp_path):return EHarness(tmp_path)
def opt(h,s=A,cp=None,jid="job-test-a",op="e-assignment",options=None):
    cp=cp or checkpoint()
    return adapter(h).assign_fixture(s,origin(h,s),op,job(cp,jid),cp,authority=h.op,
         interrupted=params() if options is None else options)
def intent(h,x):
    return ea.unpack(h.rows("SELECT intent FROM e_history WHERE resource_id=? AND source_generation=?",(x.ref.resource,x.ref.generation))[0][0],4096)
def count(h):
    return h.rows("SELECT count(*) FROM e_history WHERE subtype='INTERRUPTED'")[0][0]
def q(h,r="local-a",t=1):
    with h.ledger.control()._connection("ro") as db:
        return e.remaining_successes(db,resource=r),e.remaining_successes(db,tournament=t)
def finish(h,tok,x,cp=None,s=A,jid="job-test-a",seq=1):
    cp=cp or checkpoint()
    assert submit(h,tok,result(x.ref,jid),s).state=="received_not_applied"
    n=advance(cp)
    assert adapter(h).apply_fixture(s,origin(h,s),jid,n,authority=h.op).state=="applied_owner_retained"
    producer="local-"+h.identity_aliases[s]+"-producer"
    p=h.evidence(x,seq=seq,producer=producer)
    assert h.local().terminal(p).state=="STOPPED"
    return n,p

def test_exact_projection_and_both_acks(h):
    from remote_worker_update_pause import WorkerUpdatePause
    from remote_worker_checkpoint_verifier import native_stop_checkpoint_from_arena
    tok=ready(h);cp=advance(checkpoint());cp["white"]="synthetic-α"
    x=opt(h,cp=cp)
    assert x.state=="DISPATCH_PENDING" and not x.live_allowed
    body=intent(h,x)
    assert body["position_sha256"]==inf.digest(inf.raw(cp))
    source=WorkerUpdatePause._canonical_checkpoint(cp).encode()
    assert body["source_position_sha256"]==inf.digest(source)!=body["position_sha256"]
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE tournament_checkpoints(tournament_id INTEGER PRIMARY KEY,schema_version INTEGER,payload_json TEXT,sha256 TEXT,updated_at TEXT)")
        db.execute("INSERT INTO tournament_checkpoints VALUES(1,1,?,?,?)",(source.decode(),inf.digest(source),"synthetic"))
        resume=native_stop_checkpoint_from_arena(db,poll(h,tok).job,tournament_id=1,pairing_id=1,predecessor_sha256=inf.digest(source))
    encoded=WorkerUpdatePause._canonical_checkpoint(resume).encode()
    assert (body["resume_sha256"],body["resume_bytes"])==(inf.digest(encoded),len(encoded))
    ev,pending=events(h);assert pending is None and len(ev)==1
    assert ev[0]["kind"]=="E_ASSIGN" and ev[0]["event_receipt_sha256"]==inf.digest(inf.raw(body))
    assert ev[0]["position_sha256"]==ev[0]["predecessor_sha256"]==body["position_sha256"]
    assert ev[0]["assignment_sha256"]==body["assignment_sha256"]
    with lr._journal(h.ledger.control(),"local-a") as j:
        assert j.committed[ev[0]["resource_sequence"]]==ev[0]["resource_receipt_sha256"]
    assert q(h)==(5,5)
    assert h.rows("SELECT stop_proof,recovery,resume,transfer_in,transfer_out FROM e_history")==[(ea.ZERO4,ea.ZERO4,ea.ZERO4,ea.ZERO3,ea.ZERO3)]
    assert h.rows("SELECT count(*) FROM execution_inference_jobs")==[(1,)]
    assert opt(h,cp=cp)==x and poll(h,tok).job["lease_token"]==x.ref.lease
    assert not hasattr(h.ledger.control(),"e_transfer_fixture")

@pytest.mark.parametrize("version",[8,9])
def test_old_profile_opt_in_denied(tmp_path,version):
    h=(IdentityHarness if version==8 else DIdentityHarness)(tmp_path)
    tok=ready(h)
    with pytest.raises(ContractError,match="E_ADAPTER_NOT_QUALIFIED"):opt(h)
    x=assign(h);assert poll(h,tok).job["lease_token"]==x.ref.lease
    assert events(h)[0][0]["kind"]=="ASSIGN"

def test_no_retrofit_or_changed_opt_in(h):
    ready(h);x=assign(h,op="normal-op")
    with pytest.raises(ContractError,match="ID_CONFLICT"):opt(h,op="normal-op")
    assert h.local().terminal(h.evidence(x)).state=="STOPPED"
    y=opt(h,op="e-op",jid="job-test-b")
    with pytest.raises(ContractError,match="ID_CONFLICT"):assign(h,op="e-op",jid="job-test-b")
    with pytest.raises(ContractError,match="E_REQUEST"):opt(h,op="e-op",jid="job-test-b",options=params()|{"nonce":"bad"})
    # A syntactically valid changed hold digest conflicts with the exact receipt.
    with pytest.raises(ContractError,match="ID_CONFLICT"):opt(h,op="e-op",jid="job-test-b",options=params()|{"hold_sha256":"a"*64})

@pytest.mark.parametrize("bad",[{},{"target":{}},{"request_id":"bad"},{"hold_sha256":"x"*64},{"release_operation_id":"raw-token"}])
def test_invalid_opt_in(h,bad):
    ready(h);p=params();p={} if bad=={} else p|bad
    with pytest.raises(ContractError):opt(h,options=p)
    assert not owners(h) and count(h)==0

def test_unqualified_transfer_and_independent_stop(h):
    tok=ready(h);other=ready(h,B);x=opt(h)
    with pytest.raises(ContractError,match="INFERENCE_POSITION_BUSY"):assign(h,B,jid="job-other",op="other")
    with pytest.raises(ContractError,match="E_TRANSFER_NOT_QUALIFIED"):h.local().terminal(h.evidence(x))
    lr._path(h.path,"local-a").unlink();path(h).unlink()
    h.ledger=h.open()
    assert owners(h)[0][4]=="UNKNOWN"
    assert h.local().stop(x.ref,intent(h,x)["request_id"],authority=h.stop).revision==3
    with pytest.raises(ContractError):poll(h,tok)
    with pytest.raises(ContractError):h.local().terminal(h.evidence(x,rev=3))
    y=assign(h,B,cp=checkpoint(2),jid="job-other",op="other")
    assert poll(h,other,B).job["lease_token"]==y.ref.lease

def test_result_wins_then_terminal_and_successor(h):
    tok=ready(h);x=opt(h);cp=checkpoint()
    assert submit(h,tok,result(x.ref)).state=="received_not_applied"
    assert q(h)==(4,4)
    with pytest.raises(ContractError):h.local().terminal(h.evidence(x))
    n=advance(cp);assert adapter(h).apply_fixture(A,origin(h,A),"job-test-a",n,authority=h.op).state=="applied_owner_retained"
    assert q(h)==(3,3)
    p=h.evidence(x)
    assert h.local().terminal(p).state=="STOPPED" and q(h)==(0,0)
    assert count(h)==1
    y=assign(h,cp=n,jid="job-next",op="next")
    assert h.local().terminal(p).state=="STOPPED" and owners(h)[0][2]==y.ref.generation
    assert [v["kind"] for v in events(h)[0]]==["E_ASSIGN","RESULT","APPLY","ASSIGN"]

def test_pending_result_after_stop_never_releases(h):
    tok=ready(h);x=opt(h)
    submit(h,tok,result(x.ref));h.local().stop(x.ref,intent(h,x)["request_id"],authority=h.stop)
    with pytest.raises(ContractError):adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
    with pytest.raises(ContractError):h.local().terminal(h.evidence(x,rev=2))
    assert owners(h)[0][4]=="STOPPING" and q(h)==(4,4)

@pytest.mark.parametrize("damage",["intent","row","future-slot","grant","tournament","position"])
def test_full_projection_fault(h,damage):
    tok=ready(h);x=opt(h)
    if damage=="intent":
        b=intent(h,x);b["resume_sha256"]="f"*64
        h.fixture_sql("UPDATE e_history SET intent=?",(ea.pack(b,4096),))
    elif damage=="row":h.fixture_sql("DELETE FROM e_history")
    elif damage=="future-slot":h.fixture_sql("UPDATE e_history SET stop_proof=?",(b"x"*4096,))
    elif damage=="grant":h.fixture_sql("DELETE FROM execution_local_history WHERE revision=0")
    elif damage=="tournament":h.fixture_sql("UPDATE e_history SET tournament_id=2")
    else:h.fixture_sql("UPDATE execution_inference_positions SET sha256='bad'")
    with pytest.raises(ContractError):poll(h,tok)
    with pytest.raises(ContractError):h.local().stop(x.ref,"stop-corrupt",authority=h.stop)

def test_anchor_damage_does_not_block_independent_control(h):
    tok=ready(h);x=opt(h)
    path(h).write_bytes(path(h).read_bytes()[:-1])
    with pytest.raises(ContractError):poll(h,tok)
    assert h.local().recover(x.ref,authority=h.recovery).state=="UNKNOWN"
    assert h.local().stop(x.ref,"stop",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("g",[5,6])
def test_generation_reserve(h,g):
    ready(h)
    for i in range(g):
        v=h.grant("LOCAL_TRAINING_PROBE",op="local-"+str(i))
        assert h.local().stop(v.ref,"stop-"+str(i),authority=h.stop).state=="STOPPED"
    if g==5:assert opt(h).ref.generation==6
    else:
        with pytest.raises(ContractError,match="E_GENERATION_RESERVE"):opt(h)
        assert not owners(h) and count(h)==0

def test_weighted_burn_actual_lifecycles(h):
    ta,tb=ready(h),ready(h,B)
    for i in range(9):
        s,tok=(A,ta) if i<5 else (B,tb)
        cp=checkpoint(i+1);jid="job-cycle-"+str(i)
        x=opt(h,s,cp,jid,"cycle-"+str(i));finish(h,tok,x,cp,s,jid,i+1)
    assert count(h)==9 and not owners(h)
    with pytest.raises(ContractError,match="INFERENCE_STORAGE_HOLD"):opt(h,cp=checkpoint(10),jid="job-extra",op="extra")
    y=assign(h,cp=checkpoint(10),jid="job-normal-extra",op="normal-extra")
    assert poll(h,ta).job["lease_token"]==y.ref.lease
    assert count(h)==9

@pytest.mark.parametrize("offset",[0,4096])
def test_initial_local_reserve(h,offset):
    ready(h);pad(h,lr.JOURNAL_LIMIT-57344+offset)
    old=lr._path(h.path,"local-a").read_bytes()
    if offset:
        with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):opt(h)
        assert not owners(h) and not count(h) and lr._path(h.path,"local-a").read_bytes()==old
    else:assert opt(h).state=="DISPATCH_PENDING"

@pytest.mark.parametrize("offset",[0,-1])
def test_initial_tournament_reserve(h,monkeypatch,offset):
    ready(h);old=path(h).read_bytes()
    with monkeypatch.context() as mm:
        mm.setattr(tc,"CAP",len(old)+14336+offset)
        if offset:
            with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):opt(h)
            assert not owners(h) and not count(h) and path(h).read_bytes()==old
        else:assert opt(h).state=="DISPATCH_PENDING"

def test_other_writer_reserve_and_designated_result_apply(h):
    tok=ready(h);x=opt(h)
    pad(h,lr.JOURNAL_LIMIT-49152)
    with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):h.revoke(A)
    assert submit(h,tok,result(x.ref)).state=="received_not_applied"
    pad(h,lr.JOURNAL_LIMIT-40960)
    with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):h.revoke(A)
    assert adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op).state=="applied_owner_retained"
    assert h.local().terminal(h.evidence(x)).state=="STOPPED"
    h.revoke(A)

def test_profile_parser_new_kind_only(h):
    ready(h);opt(h);ev=events(h)[0][0]
    assert not tc._valid(ev,{"local-a"}) and tc._valid(ev,{"local-a"},True)
    for kind in ("E_TRANSFER","E_RECOVERY","E_RESUME"):
        assert not tc._valid(ev|{"kind":kind},{"local-a"},True)

@pytest.mark.parametrize("phase",["t-PENDING","r-PENDING","r-COMMITTED","t-COMMITTED"])
@pytest.mark.parametrize("fault",["write-error","short-write","fsync-error"])
def test_e_assign_dual_ack(h,monkeypatch,phase,fault):
    tok=ready(h);hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,fault,hit)
        with pytest.raises(ContractError):opt(h)
    committed=phase.endswith("COMMITTED")
    assert hit==[(phase,fault)] and bool(owners(h))==committed and count(h)==int(committed)
    if phase=="t-PENDING" and fault=="write-error":assert opt(h).state=="DISPATCH_PENDING"
    elif phase=="t-COMMITTED" and fault=="fsync-error":assert opt(h).state=="DISPATCH_PENDING"
    else:
        with pytest.raises(ContractError):opt(h)
        if committed:
            with pytest.raises(ContractError):poll(h,tok)
            with h.ledger.control()._connection("ro") as db:_,a,_=h.local()._graph(db)
            assert h.local().stop(a["local-a"][0],"stop",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("after",[False,True])
def test_ambiguous_e_assign(h,monkeypatch,after):
    ready(h);original=wi._AuthorizationWriter.commit;hit=[]
    def commit(db):
        hit.append(db.in_transaction)
        if after:original(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        with pytest.raises(ContractError):opt(h)
    assert hit==[True] and count(h)==int(after) and bool(owners(h))==after
    with pytest.raises(ContractError):opt(h)

def test_real_busy_e_assign(h,monkeypatch):
    ready(h);hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):opt(h)
    assert hit==["SQLITE_BUSY"] and count(h)==0 and not owners(h)
    assert opt(h).state=="DISPATCH_PENDING"

@pytest.mark.parametrize("phase",["t-before-PENDING","t-after-PENDING","r-before-PENDING","r-after-PENDING","r-before-COMMITTED","r-after-COMMITTED","t-before-COMMITTED","t-after-COMMITTED"])
def test_process_exit_e_assign(h,phase):
    ready(h);side,where,kind=phase.split("-")
    cls=tc._Anchor if side=="t" else lr._Journal;orig=cls.append
    def append(j,k,v):
        if k==kind and where=="before":os._exit(76)
        orig(j,k,v)
        if k==kind and where=="after":os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(cls,"append",append);opt(h)
        os._exit(77)
    child_exit(child,76)
    assert bool(owners(h))==(kind=="COMMITTED")
    if phase in ("t-before-PENDING","t-after-COMMITTED"):assert opt(h).state=="DISPATCH_PENDING"
    else:
        with pytest.raises(ContractError):opt(h)
