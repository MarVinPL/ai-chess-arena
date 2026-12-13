"""Synthetic schema10 single-operation admission, no real Worker execution."""
import json
from hashlib import sha256
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
import training_e_admission as e
import training_local_resources as lr
import training_worker_identity as wi
import training_d_operations as d
from training_backend import ContractError
from test_training_e_profile import EHarness
from test_training_worker_identity import A,B,C
from test_training_d_operations import token,idle,origin,reserve as dreserve
from test_training_inference_fixture import ready,assign,checkpoint
from test_training_shared_resources import owners
from test_training_r1_revision_b import busy,inject_append,ioerr

@pytest.fixture
def h(tmp_path):return EHarness(tmp_path)
def api(h):return h.ledger.control().e_admission_fixture(lambda:h.now)
def proof(h,s=A,**changes):
    r="local-"+h.identity_aliases[s]
    p=dict(schema=1,origin="SYNTHETIC_FIXTURE",store_uuid=h.ledger._store_uuid,scope=list(s),resource=r,
      worker_origin=origin(h,s),mapping_rev=1,credential_generation=1,version_code=123,
      producer_id="e-"+r,observation_id="baseline-one",sequence=1,observed_at=h.now,
      owner_generation=h.rows("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,))[0][0],nonce="a"*32)
    p.update(changes)
    return dict(p,signature=h.e_keys[r].sign(b"arena-e-baseline-v1\x00"+e.raw(p),ec.ECDSA(hashes.SHA256())).hex())
def baseline(h,t,p=None,s=A):
    return api(h).approve_baseline_fixture(s,origin(h,s),t,p or proof(h,s),authority=h.op,reader_authority=h.reader)
def params():
    return dict(target=dict(package="org.example.arena",version_code=123,apk_sha256="b"*64,
      signer_sha256="c"*64,candidate_id="fixture-release",channel="PRERELEASE"),request_id="d"*32,
      release_operation_id="e"*64,hold_sha256="f"*64)
def grant(h,t,k="IDLE_UPDATE",par=None,s=A,op="e-op",ttl=300):
    if k=="JOURNAL_INIT":ttl=None
    return api(h).reserve_fixture(s,origin(h,s),t,k,op,par or params(),ttl,authority=h.op,reader_authority=h.reader)
def ji(h,t,p=None,s=A):
    p=p or proof(h,s);b=baseline(h,t,p,s)
    return dict(baseline_sha256=b.receipt_sha256,version_code=p["version_code"],nonce=p["nonce"])
def init(h,k):
    t=token(h);idle(h,t)
    p=ji(h,t) if k=="JOURNAL_INIT" else params()
    return t,p,grant(h,t,k,p)
def journal(h,r="local-a"):return lr._path(h.path,r).read_bytes()

@pytest.mark.parametrize("kind",list(e.KINDS))
def test_grant_atomic_replay_stop(h,kind):
    t,p,x=init(h,kind)
    assert x.state=="DISPATCH_PENDING" and not x.live_allowed
    assert len(owners(h))==1 and owners(h)[0][1]==e.KINDS[kind]
    assert h.rows("SELECT revision,journal_sequence FROM execution_local_history")==[(0,7 if kind=="JOURNAL_INIT" else 5),(1,None)]
    r=h.rows("SELECT intent,stop_proof,recovery,resume,transfer_in,transfer_out FROM e_history")[0]
    assert r[1:]==(e.ZERO4,e.ZERO4,e.ZERO4,e.ZERO3,e.ZERO3)
    body=e.unpack(r[0],4096)
    assert body["parameters"]==p and t.encode() not in r[0]
    assert body["pair_marker"]==(e.pair_marker(origin(h,A),A[1],sha256(t.encode()).digest(),p["nonce"]) if kind=="JOURNAL_INIT" else None)
    old=owners(h);raw=journal(h)
    assert grant(h,t,kind,p).state=="historical"
    assert owners(h)==old and journal(h)==raw
    with pytest.raises(ContractError):h.local().claim(x.ref,authority=h.op)
    with pytest.raises(ContractError):h.local().terminal(h.evidence(x))
    with pytest.raises(ContractError):dreserve(h,t,op="other-d")
    assert h.local().recover(x.ref,authority=h.recovery).state=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-e",authority=h.stop).revision==3
    assert journal(h)==raw and owners(h)[0][4]=="STOPPING"
    assert h.open().control()._identity==h.ledger._identity

def test_baseline_exact_replay_and_binding(h):
    t=token(h);p=proof(h);b=baseline(h,t,p);old=journal(h)
    assert b.state=="approved" and baseline(h,t,p).state=="historical"
    assert journal(h)==old and not owners(h)
    with pytest.raises(ContractError,match="E_BASELINE_IMMUTABLE"):baseline(h,t,proof(h,version_code=124))
    idle(h,t);par=dict(baseline_sha256=b.receipt_sha256,version_code=123,nonce="a"*32)
    for k,v in [("nonce","b"*32),("version_code",124),("baseline_sha256","b"*64)]:
        with pytest.raises(ContractError,match="E_BASELINE_HOLD"):grant(h,t,"JOURNAL_INIT",par|{k:v})
    assert grant(h,t,"JOURNAL_INIT",par).state=="DISPATCH_PENDING"

@pytest.mark.parametrize("changes",[
 {"schema":True},{"origin":"LIVE"},{"store_uuid":"f"*32},{"scope":list(B)},{"resource":"local-b"},
 {"worker_origin":"https://other.example"},{"mapping_rev":True},{"credential_generation":2},{"version_code":0},
 {"producer_id":"d-producer-a"},{"observation_id":""},{"sequence":0},{"observed_at":69},{"observed_at":101},
 {"owner_generation":1},{"nonce":"not-hex"}])
def test_bad_baseline(h,changes):
    t=token(h);raw=journal(h)
    with pytest.raises(ContractError):baseline(h,t,proof(h,**changes))
    assert not h.rows("SELECT * FROM e_baseline") and journal(h)==raw

@pytest.mark.parametrize("kind",list(e.KINDS))
def test_freshness_and_alias(h,kind):
    t=token(h);other=token(h,C);idle(h,other,C)
    p=ji(h,t) if kind=="JOURNAL_INIT" else params()
    with pytest.raises(ContractError,match="E_IDLE_HOLD"):grant(h,t,kind,p)
    idle(h,t,sequence=2);h.now+=30
    with pytest.raises(ContractError,match="E_IDLE_HOLD"):grant(h,t,kind,p)
    assert not owners(h)

def test_revoke_rotate_denies_old_baseline(h):
    t=token(h);p=ji(h,t);idle(h,t);h.revoke(A)
    with pytest.raises(ContractError):grant(h,t,"JOURNAL_INIT",p)
    new=h.issue(A,g=1,ttl=600)[0];idle(h,new,sequence=2,credential_generation=2)
    with pytest.raises(ContractError,match="E_BASELINE_HOLD"):grant(h,new,"JOURNAL_INIT",p)
    assert not owners(h)

def test_independent_stop_missing_journal_and_expiry(h):
    t,p,x=init(h,"JOURNAL_INIT");h.revoke(A);h.now+=10000
    lr._path(h.path,"local-a").unlink()
    h.ledger=h.open()
    assert owners(h)[0][4]=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-ji",authority=h.stop).state=="STOPPING"
    assert len(owners(h))==1

@pytest.mark.parametrize("kind",list(e.KINDS))
def test_alias_conflicts_disjoint_resource(h,kind):
    t,p,x=init(h,kind);tc=token(h,C)
    with pytest.raises(ContractError):grant(h,tc,s=C,op="alias-conflict")
    with pytest.raises(ContractError):idle(h,tc,C,sequence=2)
    tb=token(h,B);idle(h,tb,B)
    y=grant(h,tb,s=B,op="other-e")
    assert y.ref.resource=="local-b" and len(owners(h))==2

@pytest.mark.parametrize("field",["intent","baseline","owner","grant"])
def test_projection_missing_side_holds(h,field):
    t,p,x=init(h,"JOURNAL_INIT")
    if field=="intent":h.fixture_sql("DELETE FROM e_history")
    elif field=="baseline":h.fixture_sql("DELETE FROM e_baseline")
    elif field=="owner":h.fixture_sql("DELETE FROM execution_resource_claims")
    else:h.fixture_sql("DELETE FROM execution_local_history")
    with pytest.raises(ContractError):h.local().stop(x.ref,"stop",authority=h.stop)
    with pytest.raises(ContractError):grant(h,t,"JOURNAL_INIT",p)
    with pytest.raises(ContractError):h.open()

def test_unknown_baseline_without_idle(h):
    t=token(h);p=ji(h,t)
    with pytest.raises(ContractError):grant(h,t,"JOURNAL_INIT",p)
    assert not owners(h)

def test_cas_zero_rows(h,monkeypatch):
    t,p,x=init(h,"JOURNAL_INIT");old=owners(h)
    orig=wi._AuthorizationWriter.execute
    class NoRow:rowcount=0
    def execute(db,sql,*a,**kw):
        if sql.startswith("UPDATE execution_resource_claims SET state="):return NoRow()
        return orig(db,sql,*a,**kw)
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"execute",execute)
        with pytest.raises(ContractError,match="LOCAL_FENCED"):h.local().stop(x.ref,"stop",authority=h.stop)
    assert owners(h)==old and h.rows("SELECT revision FROM execution_local_history")==[(0,),(1,)]
    assert h.local().stop(x.ref,"stop",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("kind",list(e.KINDS))
def test_busy_grant_atomic(h,kind,monkeypatch):
    t=token(h);idle(h,t);p=ji(h,t) if kind=="JOURNAL_INIT" else params();hit=[]
    with monkeypatch.context() as mm:
        with busy(h,mm,hit):
            with pytest.raises(ContractError):grant(h,t,kind,p)
    assert hit==["SQLITE_BUSY"] and not owners(h) and not h.rows("SELECT * FROM e_history")
    assert grant(h,t,kind,p).state=="DISPATCH_PENDING"

def test_no_completion_or_transfer_facade(h):
    a=api(h)
    assert not any(hasattr(a,k) for k in ("complete_fixture","consume_fixture","transfer_fixture","resume_fixture"))

def validate(h,t,x,p,s=A):
    return api(h).validate_fixture(s,origin(h,s),t,x.ref,p,authority=h.reader,operator_authority=h.op)

@pytest.mark.parametrize("kind",list(e.KINDS))
def test_exact_revalidation_and_expiry(h,kind):
    t,p,x=init(h,kind)
    assert validate(h,t,x,p).state=="qualified"
    with pytest.raises(ContractError):validate(h,t,x,{**p,"extra":True})
    before=owners(h);h.now+=301
    if kind=="IDLE_UPDATE":
        with pytest.raises(ContractError,match="E_FENCED"):validate(h,t,x,p)
    else:assert validate(h,t,x,p).state=="qualified"
    assert owners(h)==before
    h.revoke(A)
    with pytest.raises(ContractError):validate(h,t,x,p)
    assert owners(h)==before

@pytest.mark.parametrize("kind",list(e.KINDS))
def test_future_pairs_and_other_writer(h,kind):
    from test_training_d_operations import pad
    t=token(h);idle(h,t);p=ji(h,t) if kind=="JOURNAL_INIT" else params()
    pad(h,lr.JOURNAL_LIMIT-6*lr.RECORD_MAX)
    x=grant(h,t,kind,p)
    pad(h,lr.JOURNAL_LIMIT-5*lr.RECORD_MAX)
    old=journal(h);before=owners(h)
    with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):h.revoke(A)
    assert owners(h)==before and journal(h)==old
    assert h.local().stop(x.ref,"stop-reserve",authority=h.stop).state=="STOPPING"

def test_grant_rejects_insufficient_future_pairs(h):
    from test_training_d_operations import pad
    t=token(h);idle(h,t);pad(h,lr.JOURNAL_LIMIT-5*lr.RECORD_MAX);old=journal(h)
    with pytest.raises(ContractError,match="E_JOURNAL_RESERVE"):grant(h,t)
    assert not owners(h) and not h.rows("SELECT * FROM e_history") and journal(h)==old

@pytest.mark.parametrize("after",[False,True])
def test_ambiguous_commit(h,monkeypatch,after):
    t=token(h);idle(h,t);p=ji(h,t);orig=wi._AuthorizationWriter.commit;hit=[]
    def commit(db):
        hit.append(db.in_transaction)
        if after:orig(db)
        raise ioerr()
    with monkeypatch.context() as mm:
        mm.setattr(wi._AuthorizationWriter,"commit",commit)
        with pytest.raises(ContractError,match="DATABASE_HOLD"):grant(h,t,"JOURNAL_INIT",p)
    assert hit==[True] and bool(owners(h))==after
    assert h.rows("SELECT count(*) FROM e_history")==[(int(after),)]
    with pytest.raises(ContractError):grant(h,t,"JOURNAL_INIT",p)
    if after:
        with h.ledger.control()._connection("ro") as db:_,a,_=h.local()._graph(db)
        assert h.local().stop(a["local-a"][0],"stop-uncertain",authority=h.stop).state=="STOPPING"

@pytest.mark.parametrize("phase",["r-PENDING","r-COMMITTED"])
@pytest.mark.parametrize("fault",["write-error","short-write","fsync-error"])
def test_ack_fault(h,monkeypatch,phase,fault):
    t=token(h);idle(h,t);p=ji(h,t);hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,fault,hit)
        with pytest.raises(ContractError):grant(h,t,"JOURNAL_INIT",p)
    assert hit==[(phase,fault)]
    if phase=="r-PENDING" and fault=="write-error":
        assert not owners(h) and grant(h,t,"JOURNAL_INIT",p).state=="DISPATCH_PENDING"
    elif phase=="r-COMMITTED":
        assert len(owners(h))==1
        if fault=="fsync-error":assert grant(h,t,"JOURNAL_INIT",p).state=="historical"
        else:
            with pytest.raises(ContractError):grant(h,t,"JOURNAL_INIT",p)
        with h.ledger.control()._connection("ro") as db:_,a,_=h.local()._graph(db)
        assert h.local().stop(a["local-a"][0],"stop-ack",authority=h.stop).state=="STOPPING"
    else:
        assert not owners(h)
        with pytest.raises(ContractError):grant(h,t,"JOURNAL_INIT",p)

@pytest.mark.parametrize("phase",["before-pending","after-pending","before-ack","after-ack"])
def test_real_process_exit(h,phase):
    import os
    from test_training_checkpoint import child_exit
    t=token(h);idle(h,t);p=ji(h,t)
    orig=lr._Journal.append;k="PENDING" if phase.endswith("pending") else "COMMITTED"
    def append(j,kind,v):
        if kind==k and phase.startswith("before"):os._exit(76)
        orig(j,kind,v)
        if kind==k and phase.startswith("after"):os._exit(76)
    def child():
        with pytest.MonkeyPatch.context() as mm:
            mm.setattr(lr._Journal,"append",append)
            grant(h,t,"JOURNAL_INIT",p)
        os._exit(77)
    child_exit(child,76)
    assert bool(owners(h))==phase.endswith("ack")
    if phase=="before-pending":assert grant(h,t,"JOURNAL_INIT",p).state=="DISPATCH_PENDING"
    elif phase=="after-ack":assert grant(h,t,"JOURNAL_INIT",p).state=="historical"
    else:
        with pytest.raises(ContractError):grant(h,t,"JOURNAL_INIT",p)
    if phase.endswith("ack"):
        with h.ledger.control()._connection("ro") as db:_,a,_=h.local()._graph(db)
        assert h.local().stop(a["local-a"][0],"stop-exit",authority=h.stop).state=="STOPPING"
