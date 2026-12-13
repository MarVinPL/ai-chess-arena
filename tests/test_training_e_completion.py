"""Single-operation E fixture completion, no physical operations."""
from dataclasses import asdict
import os,json
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
import training_e_admission as e
import training_e_completion as q
import training_worker_identity as wi
import training_local_resources as lr
from training_backend import ContractError
from test_training_e_profile import EHarness
from test_training_e_admission import init,grant,ji,params,validate,journal
from test_training_d_operations import token,idle,origin
from test_training_worker_identity import A,B,C
from test_training_shared_resources import owners
from test_training_inference_fixture import ready,assign,adapter,MODEL,checkpoint
from test_training_r1_revision_b import busy,inject_append,ioerr
from test_training_checkpoint import child_exit

@pytest.fixture
def h(tmp_path):return EHarness(tmp_path)
def api(h):return h.ledger.control().e_completion_fixture(lambda:h.now)
def slots(h,x):return h.rows("SELECT recovery,transfer_out FROM e_history WHERE resource_id=? AND source_generation=?",(x.ref.resource,x.ref.generation))[0]
def proof(h,x,seq=2,rev=1,terminal=False,**changes):
    body=e.unpack(h.rows("SELECT intent FROM e_history WHERE resource_id=? AND source_generation=?",(x.ref.resource,x.ref.generation))[0][0],4096)
    r=x.ref.resource
    p=dict(schema=1,origin="SYNTHETIC_FIXTURE",ref=asdict(x.ref),intent_sha256=e.digest(e.raw(body)),incarnation=body["incarnation"],
      expected_rev=rev,producer_id="e-"+r,observation_id="completion-"+str(seq),sequence=seq,observed_at=h.now,
      joined=True,partial_absent=True,execution_ended=True,restart_fenced=True)
    if terminal:
        domain="terminal";p["completion_sha256"]=q.seal_digest(e.unpack(slots(h,x)[0],4096))
    elif body["subtype"]=="IDLE_UPDATE":
        domain="recovery";p.update(body["parameters"],installation_receipt_sha256="a"*64,cleanup_receipt_sha256="b"*64)
    else:
        domain="journal-completion";p.update(body["parameters"],pair_marker=body["pair_marker"],coherent_pair=True)
    p.update(changes)
    return dict(p,signature=h.e_keys[r].sign(b"arena-e-"+domain.encode()+b"-v1\x00"+e.raw(p),ec.ECDSA(hashes.SHA256())).hex())
def seal(h,p,t=None):
    return api(h).seal_fixture(p,authority=h.op,token=t,reader_authority=h.reader if t else None)
def consume(h,p):return api(h).consume_fixture(p,authority=h.op)
def lookup(h,p):return api(h).terminal_receipt_fixture(p,authority=h.op)
def setup(h,k):
    t,par,x=init(h,k);return t,par,x,proof(h,x),t if k=="JOURNAL_INIT" else None

@pytest.mark.parametrize("k",list(e.KINDS))
def test_exact_lifecycle(h,k):
    t,par,x,p,auth=setup(h,k);old=owners(h)
    with pytest.raises(ContractError):consume(h,p)
    assert seal(h,p,auth).state=="sealed"
    saved=slots(h,x);raw=journal(h)
    assert old==owners(h) and saved[0]!=e.ZERO4 and saved[1]==e.ZERO3
    assert seal(h,p,auth).state=="historical"
    with pytest.raises(ContractError,match="E_SEAL_IMMUTABLE"):seal(h,proof(h,x,3),auth)
    with pytest.raises(ContractError):validate(h,t,x,par)
    with pytest.raises(ContractError):h.local().terminal(h.evidence(x))
    result=consume(h,p)
    assert result.state=="STOPPED" and not result.live_allowed and not owners(h)
    assert slots(h,x)[0]==saved[0] and slots(h,x)[1]!=e.ZERO3 and journal(h)==raw
    assert lookup(h,p).receipt_sha256==consume(h,p).receipt_sha256==result.receipt_sha256
    assert h.open().control()._identity==h.ledger._identity

@pytest.mark.parametrize("k",list(e.KINDS))
@pytest.mark.parametrize("change",["stop","recover","both","expiry"])
def test_fresh_terminal_required(h,k,change):
    t,par,x,p,auth=setup(h,k);seal(h,p,auth);rev=1
    if change in ("recover","both"):rev=h.local().recover(x.ref,authority=h.recovery).revision
    if change in ("stop","both"):rev=h.local().stop(x.ref,"stop-new",authority=h.stop).revision
    if change=="expiry":h.now+=31
    saved=slots(h,x)
    with pytest.raises(ContractError):consume(h,p)
    assert slots(h,x)==saved and len(owners(h))==1
    assert consume(h,proof(h,x,3,rev,terminal=True)).state=="STOPPED"
    assert slots(h,x)[0]==saved[0]

@pytest.mark.parametrize("bad",[{"joined":False},{"partial_absent":False},{"execution_ended":False},{"restart_fenced":False},
 {"origin":"LIVE"},{"expected_rev":True},{"expected_rev":2},{"intent_sha256":"a"*64},{"incarnation":"a"*64},
 {"observed_at":99},{"observed_at":101},{"producer_id":"untrusted"},{"sequence":0}])
def test_bad_proof(h,bad):
    t,par,x,p,auth=setup(h,"IDLE_UPDATE")
    before=owners(h)
    with pytest.raises(ContractError):seal(h,proof(h,x,**bad) if "sequence" not in bad else proof(h,x,seq=bad["sequence"]))
    assert slots(h,x)==(e.ZERO4,e.ZERO3) and owners(h)==before

@pytest.mark.parametrize("k,field,value",[("JOURNAL_INIT","nonce","b"*32),("JOURNAL_INIT","coherent_pair",False),
 ("JOURNAL_INIT","pair_marker","b"*64),("JOURNAL_INIT","version_code",124),
 ("IDLE_UPDATE","hold_sha256","b"*64),("IDLE_UPDATE","release_operation_id","b"*64)])
def test_subtype_binding(h,k,field,value):
    t,par,x,p,auth=setup(h,k)
    with pytest.raises(ContractError):seal(h,proof(h,x,**{field:value}),auth)
    assert slots(h,x)==(e.ZERO4,e.ZERO3)

def test_ji_completion_current_auth_and_terminal_after_revoke(h):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT")
    with pytest.raises(ContractError):seal(h,p)
    with pytest.raises(ContractError):seal(h,p,"invalid-token")
    assert seal(h,p,t).state=="sealed";h.revoke(A)
    assert consume(h,p).state=="STOPPED"

def test_ji_revoked_before_seal_retains_owner(h):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT");h.revoke(A)
    with pytest.raises(ContractError):seal(h,p,t)
    assert len(owners(h))==1 and slots(h,x)==(e.ZERO4,e.ZERO3)

def test_producer_order(h):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT")
    with pytest.raises(ContractError):seal(h,proof(h,x,seq=1),auth)
    seal(h,p,auth);h.local().stop(x.ref,"stop",authority=h.stop)
    for pp in (proof(h,x,seq=2,rev=2,terminal=True),proof(h,x,seq=3,rev=2,terminal=True,observation_id=p["observation_id"])):
        with pytest.raises(ContractError):consume(h,pp)
    assert consume(h,proof(h,x,3,2,terminal=True)).state=="STOPPED"

@pytest.mark.parametrize("k",list(e.KINDS))
def test_new_idle_readiness_and_historical_successor(h,k):
    t=ready(h);idle(h,t);par=ji(h,t) if k=="JOURNAL_INIT" else params()
    x=grant(h,t,k,par);p=proof(h,x);seal(h,p,t if k=="JOURNAL_INIT" else None);consume(h,p)
    with pytest.raises(ContractError,match="INFERENCE_NOT_READY"):assign(h)
    with pytest.raises(ContractError):grant(h,t,op="next-no-idle")
    assert adapter(h).ready_fixture(A,origin(h,A),t,MODEL,authority=h.reader).state=="ready"
    y=assign(h);before=owners(h)
    assert consume(h,p).state=="historical" and owners(h)==before
    assert h.local().terminal(h.evidence(y)).state=="STOPPED"
    assert idle(h,t,sequence=2).state=="idle"
    if k=="JOURNAL_INIT":
        with pytest.raises(ContractError):grant(h,t,k,par,op="second-ji")
    else:
        z=grant(h,t,op="next-e");assert z.ref.generation==3

@pytest.mark.parametrize("k",list(e.KINDS))
def test_reserved_pair(h,k):
    from test_training_d_operations import pad
    t,par,x,p,auth=setup(h,k)
    pad(h,lr.JOURNAL_LIMIT-4*lr.RECORD_MAX)
    assert seal(h,p,auth).state=="sealed"
    assert consume(h,p).state=="STOPPED"

@pytest.mark.parametrize("k",list(e.KINDS))
def test_spare_required(h,k):
    from test_training_d_operations import pad
    t,par,x,p,auth=setup(h,k)
    pad(h,lr.JOURNAL_LIMIT-3*lr.RECORD_MAX)
    with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):seal(h,p,auth)
    assert slots(h,x)==(e.ZERO4,e.ZERO3)
    assert h.local().stop(x.ref,"stop-cap",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("after",[False,True])
def test_ambiguous_consume(h,monkeypatch,after):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT");seal(h,p,auth);orig=wi._AuthorizationWriter.commit;hit=[]
    def commit(db):
        hit.append(db.in_transaction)
        if after:orig(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        with pytest.raises(ContractError):consume(h,p)
    assert hit==[True] and bool(owners(h))!=after
    if after:assert lookup(h,p).state=="historical" and consume(h,p).state=="historical"
    else:
        with pytest.raises(ContractError,match="E_TERMINAL_UNKNOWN"):lookup(h,p)
        assert consume(h,p).state=="STOPPED"

@pytest.mark.parametrize("phase",["r-PENDING","r-COMMITTED"])
@pytest.mark.parametrize("fault",["write-error","short-write","fsync-error"])
def test_seal_faults(h,monkeypatch,phase,fault):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT");hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,fault,hit)
        with pytest.raises(ContractError):seal(h,p,auth)
    assert hit==[(phase,fault)] and len(owners(h))==1
    if phase=="r-PENDING" and fault=="write-error":assert seal(h,p,auth).state=="sealed"
    elif phase=="r-COMMITTED" and fault=="fsync-error":assert seal(h,p,auth).state=="historical"
    else:
        with pytest.raises(ContractError):consume(h,p)
    assert h.local().stop(x.ref,"stop-ack",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("phase",["before-pending","after-pending","before-ack","after-ack"])
def test_exit_seal(h,phase):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT");orig=lr._Journal.append;kind="PENDING" if phase.endswith("pending") else "COMMITTED"
    def append(j,k,v):
        if k==kind and phase.startswith("before"):os._exit(76)
        orig(j,k,v)
        if k==kind and phase.startswith("after"):os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(lr._Journal,"append",append);seal(h,p,auth)
        os._exit(77)
    child_exit(child,76)
    assert len(owners(h))==1 and (slots(h,x)[0]!=e.ZERO4)==phase.endswith("ack")
    if phase=="before-pending":assert seal(h,p,auth).state=="sealed"
    elif phase=="after-ack":assert seal(h,p,auth).state=="historical"
    else:
        with pytest.raises(ContractError):consume(h,p)
    assert h.local().stop(x.ref,"stop-exit",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("after",[False,True])
def test_exit_consume(h,after):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT");seal(h,p,auth);orig=wi._AuthorizationWriter.commit
    def commit(db):
        if after:orig(db)
        os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(wi._AuthorizationWriter,"commit",commit);consume(h,p)
        os._exit(77)
    child_exit(child,76)
    assert bool(owners(h))!=after
    if after:assert lookup(h,p).state=="historical"
    else:
        with pytest.raises(ContractError,match="E_TERMINAL_UNKNOWN"):lookup(h,p)
        assert consume(h,proof(h,x,3,terminal=True)).state=="STOPPED"

@pytest.mark.parametrize("which",["seal","consume"])
def test_busy(h,which,monkeypatch):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT")
    if which=="consume":seal(h,p,auth)
    old=slots(h,x);before=owners(h);hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):seal(h,p,auth) if which=="seal" else consume(h,p)
    assert hit==["SQLITE_BUSY"] and slots(h,x)==old and owners(h)==before

def test_missing_journal_after_seal(h):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT");seal(h,p,auth)
    lr._path(h.path,"local-a").unlink()
    h.ledger=h.open()
    assert owners(h)[0][4]=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-missing",authority=h.stop).revision==3
    with pytest.raises(ContractError):consume(h,proof(h,x,3,3,terminal=True))

def test_exact_cas_rollback(h,monkeypatch):
    t,par,x,p,auth=setup(h,"JOURNAL_INIT");seal(h,p,auth);old=slots(h,x);before=owners(h);orig=wi._AuthorizationWriter.execute
    class NoRow:rowcount=0
    def execute(db,sql,*a,**kw):
        if sql.startswith("DELETE FROM execution_resource_claims"):return NoRow()
        return orig(db,sql,*a,**kw)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"execute",execute)
        with pytest.raises(ContractError,match="LOCAL_FENCED"):consume(h,p)
    assert slots(h,x)==old and owners(h)==before
    assert consume(h,p).state=="STOPPED"
