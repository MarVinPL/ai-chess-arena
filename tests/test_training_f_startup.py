"""B4D.5B.2: bounded inventory, existing restart control, legacy exclusion."""
import ast
from contextlib import closing
from pathlib import Path
import pytest
import training_f_observation as f
import training_local_resources as lr
import training_tournament_chain as tc
import training_lifecycle as lc
from training_backend import ContractError
from test_training_f_observation import Small,api,observe,files,dump,assert_unchanged
from test_training_worker_identity import A,B,C,D
from test_training_inference_fixture import ready,assign,result,submit,checkpoint,advance,adapter,origin
from test_training_d_operations import setup as dsetup
from test_training_e_admission import init
from test_training_e_interrupted import opt
from test_training_e_transfer import setup as transfer_setup,transfer
from test_training_e_resume import stage,resume
from test_training_tournament_chain import finish
from test_training_tournament_requalification import fail_busy
from test_training_shared_resources import owners

@pytest.fixture
def h(tmp_path):return Small(tmp_path)

def inventory(h,scopes=(A,B)):
    return api(h).inventory_fixture(scopes,authority=h.reader)

def stable(h,scopes=(A,B)):
    old=files(h);rows=dump(h);calls=h.source_calls
    obs=inventory(h,scopes)
    assert type(obs) is tuple and len(obs)==len(scopes)
    assert all(type(v) is f.FObservationV1 and v.snapshot_only and not v.live_allowed and len(v.canonical_bytes())<=2048 for v in obs)
    assert files(h)==old and dump(h)==rows and h.source_calls==calls
    return obs

@pytest.mark.parametrize("scopes,role,code",[
    ((),"reader","UNAUTHORIZED"),([A],"reader","UNAUTHORIZED"),
    ((A,)*9,"reader","UNAUTHORIZED"),((A,D),"reader","UNAUTHORIZED"),
    ((A,("foreign","worker")),"reader","UNAUTHORIZED"),
    ((A,[]),"reader","UNAUTHORIZED"),((A,B),"op","UNAUTHORIZED"),
    ((A,B),"stop","UNAUTHORIZED"),((A,B),"recovery","UNAUTHORIZED"),
    ((A,B),"obs","UNAUTHORIZED"),((A,C),"reader","F_INVENTORY_SCOPE"),
    ((A,A),"reader","F_INVENTORY_SCOPE")])
def test_inventory_checks_all_scopes_before_io(h,monkeypatch,scopes,role,code):
    obj=api(h);before=files(h)
    def forbidden(*args,**kw):raise AssertionError("IO before full validation")
    monkeypatch.setattr(obj,"observe_fixture",forbidden)
    monkeypatch.setattr(lr,"_journal",forbidden)
    monkeypatch.setattr(tc,"_anchor",forbidden)
    with pytest.raises(ContractError,match=code):
        obj.inventory_fixture(scopes,authority=getattr(h,role))
    assert files(h)==before

def test_inventory_order_redaction_and_independent_failure(h):
    x=h.grant("LOCAL_TRAINING_PROBE",alias=A)
    y=h.grant("LOCAL_TRAINING_PROBE",op="other",alias=B)
    a,b=stable(h,(B,C))
    assert (a.resource,a.scope,b.resource,b.scope)==("local-b",B,"local-a",C)
    assert a.state==b.state=="RESERVED"
    assert A[0].encode() not in b.canonical_bytes()
    lr._path(h.path,"local-a").unlink()
    a,b=stable(h,(C,B))
    assert a.status=="HOLD" and a.scope is None and a.resource is None
    assert b.status=="OWNER_RETAINED" and b.resource=="local-b"
    assert h.local().stop(x.ref,"stop-a",authority=h.stop).state=="STOPPED"
    assert h.local().stop(y.ref,"stop-b",authority=h.stop).state=="STOPPED"

@pytest.mark.parametrize("kind",["LOCAL","D_PREPARE","D_BENCHMARK","D_MAINTENANCE","IDLE_UPDATE","JOURNAL_INIT","E_ASSIGN","E_TRANSFER","E_RECOVERY","E_RESUME","INFERENCE"])
def test_restart_existing_t6_then_diagnostic(h,monkeypatch,kind):
    if kind=="LOCAL":
        x=h.grant("LOCAL_TRAINING_PROBE");x=h.local().claim(x.ref,authority=h.op)
    elif kind.startswith("D_"):
        _,x=dsetup(h,{"D_PREPARE":"PREPARE_GGUF","D_BENCHMARK":"BENCHMARK","D_MAINTENANCE":"MAINTENANCE"}[kind])
    elif kind in ("IDLE_UPDATE","JOURNAL_INIT"):
        _,_,x=init(h,kind)
    elif kind=="E_ASSIGN":
        ready(h);x=opt(h)
    elif kind=="E_TRANSFER":
        t,x,s,p=transfer_setup(h);x=transfer(h,t,p)
    elif kind=="E_RECOVERY":
        from test_training_e_resume import setup,recovery_proof,recovery
        t,x,y=setup(h);recovery(h,recovery_proof(h,x,y));x=y
    elif kind=="E_RESUME":
        t,x,y,p,draft,rp=stage(h);x=resume(h,t,rp,draft)
    else:
        ready(h);x=assign(h)
    before=owners(h);old=files(h);calls=h.source_calls
    h.now=-1
    # Recovery is owned by existing startup, not by the diagnostic reader.
    def forbidden(*a,**kw):raise AssertionError("diagnostic in startup")
    with monkeypatch.context() as mm:
        mm.setattr(f.FObservationFixture,"observe_fixture",forbidden)
        mm.setattr(f.FObservationFixture,"inventory_fixture",forbidden)
        mm.setattr(lr,"_journal",forbidden)
        mm.setattr(tc,"_anchor",forbidden)
        h.ledger=h.open()
    after=owners(h)
    assert len(before)==len(after)==1 and before[0][:4]==after[0][:4]
    assert after[0][4:]==("UNKNOWN",2)
    assert all(files(h)[k]==v for k,v in old.items() if k!=h.ledger.path.name)
    assert h.source_calls==calls
    a,b=stable(h)
    assert a.status=="OWNER_RETAINED" and a.state=="UNKNOWN" and a.generation==x.ref.generation
    assert b.status=="NO_OWNER_OBSERVED"
    assert h.ledger.control().recover_fixture(authority=h.recovery)==0
    assert h.local().stop(x.ref,"stop-recovered",authority=h.stop).state=="STOPPING"
    assert stable(h)[0].state=="STOPPING"
    h.ledger=h.open()
    assert stable(h)[0].state=="STOPPING" and h.source_calls==calls

@pytest.mark.parametrize("damage",["resource","anchor","both","cloud_guard"])
def test_startup_fault_does_not_create_new_authority(h,damage):
    token=ready(h);x=assign(h)
    y=h.grant("LOCAL_TRAINING_PROBE",op="reserved",alias=B)
    c=h.ledger.control();obs=c.f_observation_fixture()
    before=owners(h)
    if damage in ("resource","both"):lr._path(h.path,"local-a").unlink()
    if damage in ("anchor","both"):tc._path(h.path,1).unlink()
    if damage=="cloud_guard":
        h.ledger.guard_path.unlink()
        with pytest.raises(ContractError):h.open()
        assert owners(h)==before
        assert c.local_resources(lambda:h.now).recover(x.ref,authority=h.recovery).state=="UNKNOWN"
    else:
        h.ledger=h.open()
        assert owners(h)[0][4]=="UNKNOWN"
        assert obs.inventory_fixture((A,B),authority=h.reader)[0].status=="HOLD"
    assert owners(h)[0][:4]==before[0][:4] and owners(h)[1]==before[1]
    assert c.local_resources(lambda:h.now).stop(x.ref,"stop-fault",authority=h.stop).state=="STOPPING"
    assert c.local_resources(lambda:h.now).stop(y.ref,"stop-reserved",authority=h.stop).state=="STOPPED"
    # Admission and control never consume the diagnostic's result.

def test_cloud_and_local_restart_without_diagnostic_latch(h,monkeypatch):
    h.prepare();x=h.reserve();h.claim(x)
    a=h.grant("LOCAL_TRAINING_PROBE");h.local().claim(a.ref,authority=h.op)
    b=h.grant("LOCAL_TRAINING_PROBE",op="reserved-b",alias=B)
    before=owners(h);calls=h.source_calls
    h.now=-1
    h.ledger=h.open()
    after=owners(h)
    assert [v[:4] for v in after]==[v[:4] for v in before]
    assert [v[4] for v in after]==["UNKNOWN","RESERVED","UNKNOWN"]
    assert h.source_calls==calls
    v=stable(h);assert [x.state for x in v]==["UNKNOWN","RESERVED"]
    assert all(x.resource.startswith("local-") for x in v)
    assert h.ledger.control().recover_fixture(authority=h.recovery)==0

def test_q2_pending_result_across_restart_inventory(h):
    t=ready(h);x=assign(h);submit(h,t,result(x.ref))
    h.now=701;before=owners(h)
    h.ledger=h.open()
    assert owners(h)[0][:4]==before[0][:4]
    v=stable(h)[0]
    assert v.state=="UNKNOWN" and v.reasons==("PENDING_RESULT",)
    with pytest.raises(ContractError,match="INFERENCE_FENCED"):
        adapter(h).apply_fixture(A,origin(h,A),"job-test-a",advance(checkpoint()),authority=h.op)
    s=h.local().stop(x.ref,"stop-q2",authority=h.stop)
    assert stable(h)[0].reasons==("PENDING_RESULT",)
    with pytest.raises(ContractError,match="INFERENCE_RESULT_PENDING"):
        h.local().terminal(h.evidence(x,rev=s.revision))

def test_historical_participants_and_rollback_only(h,monkeypatch):
    _,x,n=finish(h)
    ready(h,B)
    fail_busy(h,lambda:assign(h,B,cp=n,jid="job-test-b",op="op-b"),monkeypatch)
    assert [v.status for v in stable(h)]==["NO_OWNER_OBSERVED","NO_OWNER_OBSERVED"]
    y=assign(h,B,cp=n,jid="job-test-b",op="op-b")
    h.ledger=h.open()
    a,b=stable(h);assert a.status=="NO_OWNER_OBSERVED" and b.state=="UNKNOWN"
    lr._path(h.path,"local-a").unlink()
    assert [v.status for v in stable(h)]==["HOLD","HOLD"]
    assert h.local().stop(y.ref,"stop-shared",authority=h.stop).state=="STOPPING"

def test_legacy_not_called_by_startup_or_inventory(h,monkeypatch):
    import remote_worker_jobs as jobs
    import remote_worker_update_pause as pause
    import remote_worker_heartbeat as heartbeat
    import remote_worker_resource_reservations as reservations
    import remote_worker_readiness as readiness
    ready(h);x=assign(h)
    def forbidden(*a,**kw):raise AssertionError("legacy route")
    for cls in (jobs.DurableWorkerJobs,pause.WorkerUpdatePause,heartbeat.WorkerHeartbeatStore,reservations.WorkerResourceReservations):
        monkeypatch.setattr(cls,"__init__",forbidden)
    for name in ("recover_after_restart","invalidate","state","update_safety_snapshot"):
        monkeypatch.setattr(jobs.DurableWorkerJobs,name,forbidden)
    monkeypatch.setattr(readiness,"assert_worker_eligible",forbidden)
    h.ledger=h.open()
    assert stable(h)[0].state=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-legacy",authority=h.stop).state=="STOPPING"

def test_static_facade_boundary():
    root=Path(__file__).resolve().parents[1]
    tree=ast.parse((root/"training_f_observation.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node,ast.ImportFrom):
            assert node.module in {"contextlib","dataclasses","training_backend","training_lifecycle"}
        if isinstance(node,ast.Import):
            assert {a.name for a in node.names}<={"sqlite3","time","training_local_resources","training_tournament_chain"}
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute):
            assert node.func.attr not in {"recover_fixture","recover_all","_prepare_control_db","commit","rollback","connect","executemany","executescript","ensure"}
    for path in (root/"server.py",root/"worker_backend.py",root/"remote_worker_jobs.py",root/"remote_worker_update_pause.py",root/"remote_worker_readiness.py"):
        src=path.read_text()
        assert "training_f_observation" not in src and "f_observation_fixture" not in src and "FObservationV1" not in src
