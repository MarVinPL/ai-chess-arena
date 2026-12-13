"""Synthetic E_TRANSFER: two independent proofs, one SQLite owner."""
from dataclasses import asdict
import json,os,sqlite3
from contextlib import closing
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from remote_worker_stop_observer import observation_bytes
import training_e_transfer as e
import training_e_admission as ea
import training_e_interrupted as intr
import training_inference_fixture as inf
import training_local_resources as lr
import training_tournament_chain as tc
import training_worker_identity as wi
from training_backend import ContractError
from test_training_e_profile import EHarness
from test_training_e_interrupted import opt,intent,q
from test_training_e_admission import params,grant
from test_training_d_operations import pad,idle
from test_training_worker_identity import A,B,C
from test_training_inference_fixture import ready,assign,adapter,origin,checkpoint,advance,poll,result,submit
from test_training_shared_resources import owners
from test_training_tournament_chain import events,path
from test_training_r1_revision_b import busy,inject_append,ioerr
from test_training_checkpoint import child_exit

@pytest.fixture
def h(tmp_path):return EHarness(tmp_path)
def api(h):return h.ledger.control().e_interrupted_fixture(lambda:h.now)
def proof(h,x,stop,**changes):
    v=intent(h,x);r=x.ref.resource;s=(x.ref.namespace,x.ref.worker_id)
    p=dict(schema=1,origin="SYNTHETIC_FIXTURE",ref=asdict(x.ref),intent_sha256=inf.digest(inf.raw(v)),
           incarnation=x.incarnation,expected_rev=stop.revision,producer_id="e-"+r,
           observation_id="e-stop-one",sequence=1,observed_at=h.now,joined=True,execution_ended=True,
           restart_fenced=True,source_job_id=v["job_id"],request_id=v["request_id"],
           lease_sha256=v["lease_sha256"],assignment_sha256=v["assignment_sha256"],
           position_sha256=v["position_sha256"],checkpoint_sha256=v["resume_sha256"],
           stop_receipt_sha256=stop.receipt_sha256,observer_instance_id="a"*32)
    p.update(changes)
    native={"worker_id":x.ref.worker_id,"job_id":p["source_job_id"],"request_id":p["request_id"],
            "lease_sha256":p["lease_sha256"],"instance_id":p["observer_instance_id"]}
    p.setdefault("observer_signature_hex",h.identity_keys[s].sign(observation_bytes("terminated",native),ec.ECDSA(hashes.SHA256())).hex())
    p["signature"]=h.e_keys[r].sign(b"arena-e-stop-v1\x00"+inf.raw(p),ec.ECDSA(hashes.SHA256())).hex()
    return p
def transfer(h,t,p,ttl=300,**kw):
    return api(h).transfer_fixture(p,t,ttl,authority=kw.pop("authority",h.op),reader_authority=kw.pop("reader_authority",h.reader))
def setup(h,rec=False):
    t=ready(h);x=opt(h)
    if rec:h.local().recover(x.ref,authority=h.recovery)
    s=h.local().stop(x.ref,intent(h,x)["request_id"],authority=h.stop)
    return t,x,s,proof(h,x,s)
def slots(h):
    return h.rows("SELECT stop_proof,recovery,resume,transfer_in,transfer_out FROM e_history WHERE subtype='INTERRUPTED'")[0]

@pytest.mark.parametrize("recovered",[False,True])
def test_exact_transfer(h,recovered):
    t,x,s,p=setup(h,recovered);tb=ready(h,B)
    old=owners(h);old_tip=h.rows("SELECT * FROM execution_inference_positions")
    assert q(h)==(5,5)
    y=transfer(h,t,p)
    assert y.ref.kind=="UPDATE" and y.ref.generation==x.ref.generation+1 and y.ref.lease!=x.ref.lease
    assert y.state=="DISPATCH_PENDING" and y.live_allowed is False
    assert owners(h)==[("local-a","UPDATE",2,y.ref.lease,"DISPATCH_PENDING",1)]
    assert h.rows("SELECT * FROM execution_inference_positions")==old_tip
    st,rec,res,ti,to=slots(h);assert st!=ea.ZERO4 and ti!=ea.ZERO3 and (rec,res,to)==(ea.ZERO4,ea.ZERO4,ea.ZERO3)
    record=ea.unpack(st,4096);tr=ea.unpack(ti,3072)
    assert record["proof"]==p and record["expires_at"]==h.now+300
    assert tr["source_ref"]==asdict(x.ref) and tr["successor_ref"]==asdict(y.ref)
    assert q(h)==(4,4)
    ev,pending=events(h);assert pending is None and [z["kind"] for z in ev]==["E_ASSIGN","E_TRANSFER"]
    assert ev[1]["event_receipt_sha256"]==e.transfer_digest(tr)
    assert ev[1]["resource_receipt_sha256"]==e.composite(tr)
    assert ev[0]["assignment_sha256"]==ev[1]["assignment_sha256"]
    assert ev[0]["position_sha256"]==ev[1]["position_sha256"]
    with lr._journal(h.ledger.control(),"local-a") as j:
        assert j.committed[ev[1]["resource_sequence"]]==ev[1]["resource_receipt_sha256"]
    before=owners(h)
    assert transfer(h,t,p).state=="historical"
    assert owners(h)==before and len(events(h)[0])==2
    with pytest.raises(ContractError):transfer(h,t,p,ttl=301)
    with pytest.raises(ContractError,match="INFERENCE_POSITION_BUSY"):assign(h,B,jid="job-other",op="other")
    assert poll(h,t).job is None
    with pytest.raises(ContractError):submit(h,t,result(x.ref))
    with pytest.raises(ContractError):h.local().terminal(h.evidence(x,rev=s.revision))
    with pytest.raises(ContractError):h.local().terminal(h.evidence(y))
    assert h.local().stop(x.ref,intent(h,x)["request_id"],authority=h.stop)==s
    assert owners(h)==before
    z=assign(h,B,cp=checkpoint(2),jid="job-other",op="other")
    assert poll(h,tb,B).job["lease_token"]==z.ref.lease
    assert not hasattr(api(h),"recover_fixture") and not hasattr(api(h),"resume_fixture")

@pytest.mark.parametrize("bad",[
    {"origin":"LIVE"},{"expected_rev":1},{"sequence":0},{"observed_at":69},{"observed_at":101},
    {"incarnation":"b"*64},{"intent_sha256":"b"*64},{"assignment_sha256":"b"*64},
    {"position_sha256":"b"*64},{"checkpoint_sha256":"b"*64},{"stop_receipt_sha256":"b"*64},
    {"source_job_id":"job-other"},{"request_id":"b"*32},{"lease_sha256":"b"*64},
    {"observer_signature_hex":"a"*144},{"joined":False},{"execution_ended":False},{"restart_fenced":False},
    {"producer_id":"untrusted"}])
def test_bad_proof(h,bad):
    t,x,s,p=setup(h);before=owners(h)
    with pytest.raises(ContractError):transfer(h,t,proof(h,x,s,**bad))
    assert owners(h)==before and slots(h)==(ea.ZERO4,ea.ZERO4,ea.ZERO4,ea.ZERO3,ea.ZERO3)

def test_wrong_role_token_ttl(h):
    t,x,s,p=setup(h)
    for kwargs in ({"authority":h.reader},{"reader_authority":h.op}):
        with pytest.raises(ContractError):transfer(h,t,p,**kwargs)
    with pytest.raises(ContractError):transfer(h,"invalid",p)
    for ttl in (29,901,True):
        with pytest.raises(ContractError):transfer(h,t,p,ttl=ttl)
    assert owners(h)[0][1]=="INFERENCE"

def test_wrong_latch(h):
    t=ready(h);x=opt(h);s=h.local().stop(x.ref,"other-stop",authority=h.stop)
    with pytest.raises(ContractError):transfer(h,t,proof(h,x,s))
    assert owners(h)[0][4]=="STOPPING"

def test_result_wins(h):
    t=ready(h);x=opt(h);submit(h,t,result(x.ref))
    s=h.local().stop(x.ref,intent(h,x)["request_id"],authority=h.stop)
    with pytest.raises(ContractError):transfer(h,t,proof(h,x,s))
    assert owners(h)[0][4]=="STOPPING"

def test_revoked_before_transfer(h):
    t,x,s,p=setup(h);h.revoke(A)
    with pytest.raises(ContractError):transfer(h,t,p)
    assert owners(h)[0][1]=="INFERENCE"

def test_expiry_never_releases_and_missing_journals(h):
    t,x,s,p=setup(h);y=transfer(h,t,p);h.now+=10000
    path(h).unlink();lr._path(h.path,"local-a").unlink()
    h.ledger=h.open()
    assert owners(h)[0][1:]==("UPDATE",2,y.ref.lease,"UNKNOWN",2)
    assert h.local().stop(y.ref,"stop-update",authority=h.stop).state=="STOPPING"
    assert q(h)==(4,4)

@pytest.mark.parametrize("damage",["stop-proof","transfer-in","owner","source-terminal","successor-grant"])
def test_projection_missing_side(h,damage):
    t,x,s,p=setup(h);y=transfer(h,t,p)
    if damage=="stop-proof":h.fixture_sql("UPDATE e_history SET stop_proof=zeroblob(4096)")
    elif damage=="transfer-in":h.fixture_sql("UPDATE e_history SET transfer_in=zeroblob(3072)")
    elif damage=="owner":h.fixture_sql("DELETE FROM execution_resource_claims")
    elif damage=="source-terminal":h.fixture_sql("DELETE FROM execution_local_history WHERE generation=1 AND revision=?",(s.revision+1,))
    else:h.fixture_sql("DELETE FROM execution_local_history WHERE generation=2 AND revision=0")
    with pytest.raises(ContractError):h.local().stop(y.ref,"stop-corrupt",authority=h.stop)
    with pytest.raises(ContractError):transfer(h,t,p)

def test_exact_cas_rollback(h,monkeypatch):
    t,x,s,p=setup(h);old=owners(h);original=wi._AuthorizationWriter.execute
    class NoRow:rowcount=0
    def execute(db,sql,*a,**kw):
        if sql.startswith("DELETE FROM execution_resource_claims"):return NoRow()
        return original(db,sql,*a,**kw)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"execute",execute)
        with pytest.raises(ContractError,match="LOCAL_FENCED"):transfer(h,t,p)
    assert owners(h)==old and slots(h)==(ea.ZERO4,ea.ZERO4,ea.ZERO4,ea.ZERO3,ea.ZERO3)
    assert transfer(h,t,p).ref.kind=="UPDATE"

def test_reader_sees_old_until_commit(h,monkeypatch):
    t,x,s,p=setup(h);old=owners(h);orig=wi._AuthorizationWriter.commit;seen=[]
    def commit(db):
        with closing(sqlite3.connect(h.ledger.path)) as ro:
            seen.append(ro.execute("SELECT resource_id,kind,generation,lease_id,state,state_rev FROM execution_resource_claims").fetchall())
        return orig(db)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit);y=transfer(h,t,p)
    assert seen==[old] and owners(h)[0][1]=="UPDATE" and y.ref.generation==2

@pytest.mark.parametrize("offset",[0,4096])
def test_transfer_local_reserve(h,offset):
    t,x,s,p=setup(h);pad(h,lr.JOURNAL_LIMIT-49152+offset)
    old=owners(h)
    if offset:
        with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):transfer(h,t,p)
        assert owners(h)==old
    else:
        y=transfer(h,t,p);assert q(h)==(4,4)
        pad(h,lr.JOURNAL_LIMIT-40960)
        with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):h.revoke(A)
        assert h.local().stop(y.ref,"stop-reserve",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("offset",[0,-1])
def test_transfer_tournament_reserve(h,offset,monkeypatch):
    t,x,s,p=setup(h);before=path(h).read_bytes()
    with monkeypatch.context() as mm:
        mm.setattr(tc,"CAP",len(before)+12288+offset)
        if offset:
            with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):transfer(h,t,p)
            assert owners(h)[0][1]=="INFERENCE" and path(h).read_bytes()==before
        else:assert transfer(h,t,p).ref.kind=="UPDATE"

@pytest.mark.parametrize("phase",["t-PENDING","r-PENDING","r-COMMITTED","t-COMMITTED"])
@pytest.mark.parametrize("fault",["write-error","short-write","fsync-error"])
def test_dual_ack(h,monkeypatch,phase,fault):
    t,x,s,p=setup(h);hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,fault,hit)
        with pytest.raises(ContractError):transfer(h,t,p)
    assert hit==[(phase,fault)]
    committed=phase.endswith("COMMITTED")
    assert owners(h)[0][1]==("UPDATE" if committed else "INFERENCE")
    assert (slots(h)[0]!=ea.ZERO4)==committed
    if phase=="t-PENDING" and fault=="write-error":assert transfer(h,t,p).ref.kind=="UPDATE"
    elif phase=="t-COMMITTED" and fault=="fsync-error":assert transfer(h,t,p).state=="historical"
    else:
        with pytest.raises(ContractError):transfer(h,t,p)
    if committed:
        with h.ledger.control()._connection("ro") as db:_,active,_=h.local()._graph(db)
        assert h.local().stop(active["local-a"][0],"stop-ack",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("after",[False,True])
def test_ambiguous_commit(h,monkeypatch,after):
    t,x,s,p=setup(h);orig=wi._AuthorizationWriter.commit;hit=[]
    def commit(db):
        hit.append(db.in_transaction)
        if after:orig(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        with pytest.raises(ContractError):transfer(h,t,p)
    assert hit==[True] and owners(h)[0][1]==("UPDATE" if after else "INFERENCE")
    with pytest.raises(ContractError):transfer(h,t,p)

def test_busy_transfer(h,monkeypatch):
    t,x,s,p=setup(h);old=owners(h);hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):transfer(h,t,p)
    assert hit==["SQLITE_BUSY"] and owners(h)==old
    assert transfer(h,t,p).ref.kind=="UPDATE"

@pytest.mark.parametrize("phase",["t-before-PENDING","t-after-PENDING","r-before-PENDING","r-after-PENDING","r-before-COMMITTED","r-after-COMMITTED","t-before-COMMITTED","t-after-COMMITTED"])
def test_process_exit_transfer(h,phase):
    t,x,s,p=setup(h);side,where,kind=phase.split("-")
    cls=tc._Anchor if side=="t" else lr._Journal;orig=cls.append
    def append(j,k,v):
        if k==kind and where=="before":os._exit(76)
        orig(j,k,v)
        if k==kind and where=="after":os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(cls,"append",append);transfer(h,t,p)
        os._exit(77)
    child_exit(child,76)
    assert owners(h)[0][1]==("UPDATE" if kind=="COMMITTED" else "INFERENCE")
    if phase=="t-before-PENDING":assert transfer(h,t,p).ref.kind=="UPDATE"
    elif phase=="t-after-COMMITTED":assert transfer(h,t,p).state=="historical"
    else:
        with pytest.raises(ContractError):transfer(h,t,p)

def test_parser_and_derived_binding(h):
    t,x,s,p=setup(h);y=transfer(h,t,p);ev=events(h)[0][-1]
    assert not tc._valid(ev,{"local-a"})
    assert not tc._valid(ev,{"local-a"},True)
    assert tc._valid(ev,{"local-a"},True,transfer_enabled=True)
    for kind in ("E_RECOVERY","E_RESUME"):
        assert not tc._valid(ev|{"kind":kind},{"local-a"},True,transfer_enabled=True)
    with h.ledger.control()._connection("ro") as db:
        assert tc._active_binding(db,"local-a")== (1,2,y.ref.lease)
        assert intr.counts(db)==(0,1,1)
