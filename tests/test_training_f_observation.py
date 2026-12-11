"""FObservationV1 — bounded synthetic diagnostics, no execution authority."""
from dataclasses import FrozenInstanceError,asdict
import json
import os
import sqlite3
from contextlib import closing
import pytest
import training_f_observation as f
import training_local_resources as lr
import training_tournament_chain as tc
import training_lifecycle as lc
from training_backend import ContractError
from test_training_e_profile import EHarness
from test_training_worker_identity import IdentityHarness,A,B,C,D
from test_training_d_profile import DIdentityHarness
from test_training_d_operations import setup as dsetup
from test_training_e_admission import init
from test_training_e_interrupted import opt
from test_training_e_transfer import setup as transfer_setup,transfer
from test_training_e_resume import stage,resume
from test_training_inference_fixture import ready,assign,result,submit,checkpoint,advance,adapter,origin
from test_training_tournament_chain import finish
from test_training_tournament_requalification import fail_busy
from test_training_r1_revision_b import inject_append
from test_training_shared_resources import owners

class Small(EHarness):
    def open(self,create=False,**kw):
        kw.setdefault("tournaments",(1,2,3))
        return super().open(create=create,**kw)

@pytest.fixture
def h(tmp_path):return Small(tmp_path)

def api(h):return h.ledger.control().f_observation_fixture()
def observe(h,s=A):return api(h).observe_fixture(s,authority=h.reader)
def files(h):
    return {p.name:(p.stat().st_ino,p.read_bytes()) for p in h.path.iterdir() if p.is_file()}
def dump(h):
    with closing(sqlite3.connect(h.ledger.path.as_uri()+"?mode=ro",uri=True)) as db:
        return "\n".join(db.iterdump())
def assert_unchanged(h,action):
    before=files(h);rows=dump(h);calls=h.source_calls
    result=action()
    assert files(h)==before and dump(h)==rows and h.source_calls==calls
    assert len(result.canonical_bytes())<=f.MAX_RESPONSE and not result.live_allowed and result.snapshot_only
    assert result.schema==1 and result.qualification=="SEQUENTIAL_RESOURCE"
    assert set(asdict(result))=={"schema","status","scope","resource","kind","state","generation","state_rev","reasons","snapshot_only","live_allowed","qualification"}
    return result

def test_empty_no_authority(h,monkeypatch):
    h.now=-1
    def forbidden(*a,**kw):raise AssertionError("diagnostic invoked writer or recovery")
    c=api(h)
    old=lc.FixtureStopRecovery._connection
    def connection(self,mode,*a,**kw):
        assert mode=="ro"
        return old(self,mode,*a,**kw)
    with monkeypatch.context() as mm:
        mm.setattr(lc.FixtureStopRecovery,"_connection",connection)
        mm.setattr(lc.FixtureStopRecovery,"_prepare_control_db",forbidden)
        mm.setattr(lr._Journal,"append",forbidden)
        mm.setattr(tc._Anchor,"append",forbidden)
        v=assert_unchanged(h,lambda:c.observe_fixture(A,authority=h.reader))
    assert v.status=="NO_OWNER_OBSERVED" and v.scope==A and v.resource=="local-a"
    assert v.kind is None and v.generation is None and v.reasons==()
    with pytest.raises(FrozenInstanceError):v.status="FREE"
    assert not hasattr(c,"assign_fixture") and not hasattr(c,"recover_fixture")

@pytest.mark.parametrize("scope,role",[(A,"op"),(A,"stop"),(A,"recovery"),(A,"observe"),(D,"reader"),(("unknown","same-worker"),"reader"),(list(A),"reader"),(([],A[1]),"reader"),(None,"reader")])
def test_auth_before_files(h,scope,role,monkeypatch):
    c=api(h)
    def forbidden(*a,**kw):raise AssertionError("unauthorized IO")
    with monkeypatch.context() as mm:
        mm.setattr(lr,"_journal",forbidden);mm.setattr(tc,"_anchor",forbidden)
        with pytest.raises(ContractError,match="UNAUTHORIZED"):c.observe_fixture(scope,authority=c._control._observer if role=="observe" else getattr(h,role))

@pytest.mark.parametrize("cls",[IdentityHarness,DIdentityHarness])
def test_old_profiles_unchanged(tmp_path,cls):
    h=cls(tmp_path);before=files(h)
    with pytest.raises(ContractError,match="F_PROFILE_HOLD"):api(h)
    assert files(h)==before

@pytest.mark.parametrize("state",["RESERVED","DISPATCH_PENDING","UNKNOWN","STOPPING"])
def test_all_owner_states_and_alias(h,state):
    x=h.grant("LOCAL_TRAINING_PROBE",alias=C)
    if state!="RESERVED":x=h.local().claim(x.ref,authority=h.op)
    if state in ("UNKNOWN","STOPPING"):x=h.local().recover(x.ref,authority=h.recovery)
    if state=="STOPPING":x=h.local().stop(x.ref,"stop-private",authority=h.stop)
    v=assert_unchanged(h,lambda:observe(h))
    assert (v.status,v.scope,v.resource,v.kind,v.state,v.generation,v.state_rev)==("OWNER_RETAINED",A,"local-a","LOCAL_TRAINING_PROBE",state,x.ref.generation,x.revision)
    assert C[0].encode() not in v.canonical_bytes() and C[1].encode() not in v.canonical_bytes()
    assert x.ref.lease.encode() not in v.canonical_bytes() and b"stop-private" not in v.canonical_bytes()
    assert observe(h,C).resource==v.resource and observe(h,B).status=="NO_OWNER_OBSERVED"
    if state=="RESERVED":
        h.local().stop(x.ref,"stop-unclaimed",authority=h.stop)
        assert observe(h).status=="NO_OWNER_OBSERVED"

@pytest.mark.parametrize("kind",["PREPARE_GGUF","BENCHMARK","MAINTENANCE","IDLE_UPDATE","JOURNAL_INIT","E_ASSIGN","E_TRANSFER","E_RESUME","INFERENCE"])
def test_owner_kinds_and_barriers(h,kind):
    if kind in ("PREPARE_GGUF","BENCHMARK","MAINTENANCE"):
        _,x=dsetup(h,kind);flags=("D_BARRIER",)
    elif kind in ("IDLE_UPDATE","JOURNAL_INIT"):
        _,_,x=init(h,kind);flags=("E_BARRIER",)
    elif kind=="E_ASSIGN":
        ready(h);x=opt(h);flags=("E_BARRIER",)
    elif kind=="E_TRANSFER":
        t,x,s,p=transfer_setup(h);x=transfer(h,t,p);flags=("E_BARRIER",)
    elif kind=="E_RESUME":
        t,x,y,p,draft,rp=stage(h);x=resume(h,t,rp,draft);flags=("E_BARRIER",)
    else:
        ready(h);x=assign(h);flags=()
    v=assert_unchanged(h,lambda:observe(h))
    assert (v.status,v.kind,v.state,v.generation,v.reasons)==("OWNER_RETAINED",x.ref.kind,"DISPATCH_PENDING",x.ref.generation,flags)
    assert x.ref.lease.encode() not in v.canonical_bytes() and x.ref.operation_id.encode() not in v.canonical_bytes()

def test_q2_and_redaction(h):
    t=ready(h);x=assign(h,jid="job-private-sensitive",op="private-operation")
    submit(h,t,result(x.ref,"job-private-sensitive"))
    h.now=701
    v=assert_unchanged(h,lambda:observe(h))
    assert v.status=="OWNER_RETAINED" and v.reasons==("PENDING_RESULT",)
    for secret in (t,x.ref.lease,"job-private-sensitive","private-operation",origin(h,A),checkpoint()["fen"]):
        assert secret.encode() not in v.canonical_bytes()
    with pytest.raises(ContractError,match="INFERENCE_FENCED"):
        adapter(h).apply_fixture(A,origin(h,A),"job-private-sensitive",advance(checkpoint()),authority=h.op)
    s=h.local().stop(x.ref,"stop-q2",authority=h.stop)
    v=observe(h);assert v.state=="STOPPING" and v.reasons==("PENDING_RESULT",)
    with pytest.raises(ContractError,match="INFERENCE_RESULT_PENDING"):h.local().terminal(h.evidence(x,rev=s.revision))

@pytest.mark.parametrize("fault",["resource-missing","anchor-missing","resource-truncated","anchor-truncated","schema","owner","identity"])
def test_hold_no_details(h,fault):
    t=ready(h);x=assign(h)
    rp=lr._path(h.path,"local-a");tp=tc._path(h.path,1)
    if fault=="resource-missing":rp.unlink()
    elif fault=="anchor-missing":tp.unlink()
    elif fault=="resource-truncated":rp.write_bytes(rp.read_bytes()[:-1])
    elif fault=="anchor-truncated":tp.write_bytes(tp.read_bytes()[:-1])
    elif fault=="schema":h.fixture_sql("CREATE TABLE unrelated(x)")
    elif fault=="owner":h.fixture_sql("DELETE FROM execution_resource_claims")
    c=api(h)
    if fault=="identity":
        p=h.ledger.path.with_name(lc._IDENTITY_NAME);p.write_bytes(p.read_bytes()+b" ")
    # Reuse pre-existing control for identity pin fault.
    before=files(h)
    v=c.observe_fixture(A,authority=h.reader)
    assert v.status=="HOLD" and v.scope is None and v.resource is None and v.state is None
    assert v.reasons in (("GRAPH_HOLD",),("JOURNAL_HOLD",))
    assert files(h)==before and x.ref.lease.encode() not in v.canonical_bytes()

@pytest.mark.parametrize("phase",["t-PENDING","r-PENDING","r-COMMITTED","t-COMMITTED"])
def test_pending_and_complete_ack(h,monkeypatch,phase):
    ready(h);hit=[]
    with monkeypatch.context() as mm:
        inject_append(mm,phase,"fsync-error",hit)
        with pytest.raises(ContractError):assign(h)
    assert hit==[(phase,"fsync-error")]
    v=assert_unchanged(h,lambda:observe(h))
    if phase=="t-COMMITTED":assert v.status=="OWNER_RETAINED"
    else:assert v.status=="HOLD"

def test_rollback_only_and_disjoint(h,monkeypatch):
    ready(h);ready(h,B)
    fail_busy(h,lambda:assign(h),monkeypatch)
    assert assert_unchanged(h,lambda:observe(h)).status=="NO_OWNER_OBSERVED"
    b=assign(h,B,cp=checkpoint(1),jid="job-test-b",op="op-b")
    assert observe(h,B).status=="OWNER_RETAINED"
    lr._path(h.path,"local-a").unlink()
    assert observe(h,B).status=="HOLD"
    assert h.local().stop(b.ref,"stop-b",authority=h.stop).state=="STOPPING"
    # The affected shared tournament cannot qualify B, but a resource with
    # no membership in the damaged resource's tournament stays independent.

def test_disjoint_resource_history(h):
    ready(h);assign(h);ready(h,B)
    b=assign(h,B,cp=checkpoint(2),jid="job-test-b",op="op-b")
    lr._path(h.path,"local-a").unlink()
    assert observe(h).status=="HOLD"
    assert assert_unchanged(h,lambda:observe(h,B)).status=="OWNER_RETAINED"
    assert h.local().stop(b.ref,"stop-b",authority=h.stop).state=="STOPPING"

def test_sequential_resource_change_detected(h,monkeypatch):
    x=h.grant("LOCAL_TRAINING_PROBE");c=api(h);original=c._snapshot;hit=[]
    def snapshot(*a,**kw):
        out=original(*a,**kw)
        if not hit:
            hit.append(True)
            h.local().stop(x.ref,"stop-between",authority=h.stop)
        return out
    monkeypatch.setattr(c,"_snapshot",snapshot)
    v=c.observe_fixture(A,authority=h.reader)
    assert hit and v.status=="HOLD" and v.reasons==("OBSERVATION_CHANGED",)
    assert observe(h).status=="NO_OWNER_OBSERVED"

def test_historical_successor_and_all_pins(tmp_path):
    h=EHarness(tmp_path)
    _,x,n=finish(h)
    v=assert_unchanged(h,lambda:observe(h));assert v.status=="NO_OWNER_OBSERVED"
    y=assign(h,cp=n,jid="next-job",op="next")
    v=assert_unchanged(h,lambda:observe(h));assert v.status=="OWNER_RETAINED" and v.generation==y.ref.generation==2
    assert len(h.ledger.control()._tournaments)==32
    # Missing even an unused anchor is unknown historical membership.
    tc._path(h.path,32).unlink();assert observe(h).status=="HOLD"

@pytest.mark.parametrize("kwargs",[{"status":"FREE"},{"status":"NO_OWNER_OBSERVED","scope":A,"resource":"local-a","kind":"UPDATE"},{"status":"HOLD","reasons":("UNTRUSTED",)},{"status":"HOLD","scope":A,"reasons":("GRAPH_HOLD",)}])
def test_closed_output(kwargs):
    with pytest.raises(ContractError,match="F_OBSERVATION"):f.FObservationV1(**kwargs)


def test_rollback_only_lost_anchor_prefix(h,monkeypatch):
    ready(h);p=tc._path(h.path,1);prior=p.read_bytes()
    fail_busy(h,lambda:assign(h),monkeypatch)
    assert observe(h).status=="NO_OWNER_OBSERVED"
    # Disposable fixture: lose exactly the T rollback pair but keep the
    # local pair and valid pinned header. No reconstruction or repair.
    p.write_bytes(prior)
    v=assert_unchanged(h,lambda:observe(h))
    assert v.status=="HOLD" and v.reasons==("JOURNAL_HOLD",)

def test_local_only_rollback_ambiguous_membership(h,monkeypatch):
    fail_busy(h,lambda:h.grant("LOCAL_TRAINING_PROBE"),monkeypatch)
    assert not owners(h)
    v=assert_unchanged(h,lambda:observe(h))
    assert v.status=="HOLD" and v.reasons==("JOURNAL_HOLD",)
    # Diagnostic HOLD does not restrict independent qualified grant.
    x=h.grant("LOCAL_TRAINING_PROBE")
    assert h.local().stop(x.ref,"stop-new",authority=h.stop).state=="STOPPED"

def test_no_admission_capacity_requirement(h,monkeypatch):
    ready(h);x=assign(h)
    p=lr._path(h.path,"local-a")
    # Existing bytes fit; there is not room for another PENDING/ACK.
    with monkeypatch.context() as mm:
        mm.setattr(lr,"JOURNAL_LIMIT",p.stat().st_size)
        assert assert_unchanged(h,lambda:observe(h)).state=="DISPATCH_PENDING"
    assert h.local().stop(x.ref,"stop-full",authority=h.stop).state=="STOPPING"

def test_fresh_sync_failure_is_redacted(h,monkeypatch):
    ready(h);x=assign(h)
    def denied(fd):raise OSError("private-path-credential")
    with monkeypatch.context() as mm:
        mm.setattr(os,"fsync",denied)
        v=assert_unchanged(h,lambda:observe(h))
    assert v.status=="HOLD" and b"private-path" not in v.canonical_bytes()
    assert h.local().stop(x.ref,"stop-sync",authority=h.stop).state=="STOPPING"

def test_observation_is_not_local_ref(h):
    x=h.grant("LOCAL_TRAINING_PROBE");v=observe(h)
    with pytest.raises(ContractError):h.local().claim(v,authority=h.op)
    with pytest.raises(ContractError):h.local().stop(v,"stop-fake",authority=h.stop)
    assert owners(h)[0][2]==x.ref.generation

def test_anchor_lock_contention(h):
    c=h.ledger.control()
    with tc._anchor(c,1,tc.time.monotonic()+2):
        before=files(h);start=tc.time.monotonic()
        v=observe(h)
        elapsed=tc.time.monotonic()-start
        assert v.status=="HOLD" and elapsed<4 and files(h)==before
