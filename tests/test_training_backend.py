from dataclasses import replace
import pytest
from training_backend import (
    AdmissionPermit, Backend, CheckpointReceipt, ContractError, CostEvidence,
    DatasetReference, DATASET_ID, DATASET_SHA, ModelReference, OfflineFixtureBackend,
    QuotaSnapshot, State, TrainingRequest, capabilities, preflight,
)

NOW = 100
def fixtures():
    m = ModelReference("HuggingFaceTB/SmolLM2-360M-Instruct", "a"*40, "b"*64, "Apache-2.0")
    r = TrainingRequest(1,"task","op","attempt","account",Backend.ZEROGPU,"p1","c"*64,m,m,DatasetReference(DATASET_ID,DATASET_SHA,"train"),"large",90,30,1)
    q = QuotaSnapshot(300,300,None,0,8,0,8,None,NOW,"account","SYNTHETIC_FIXTURE",120,"observation-1")
    c = CostEvidence("account",Backend.ZEROGPU,"FREE","large",0,True,True,NOW,140,"SYNTHETIC_FIXTURE")
    return r,q,c

@pytest.fixture
def f():
    r,q,c = fixtures()
    op,stop,obs = object(),object(),object()
    b = OfflineFixtureBackend(operator_authority=op,stop_authority=stop,observer_authority=obs)
    return r,q,c,b,op,stop,obs

def permit(f, **kw):
    r,q,c,b,op,_,_ = f
    return b.issue_fixture_permit(r,q,c,NOW,authority=op,operation=kw.get("operation","submit"),lease_id="lease",generation=kw.get("generation",1))

def reason(r,q,c,now=NOW):
    d=preflight(r,q,c,now)
    assert not d.live_allowed
    return d.reasons[0]

def test_01_unknown_schema(f):
    r,q,c,*_=f
    assert reason(replace(r,schema=2),q,c)=="INVALID_REQUEST"
def test_02_incomplete_request(f):
    r,q,c,*_=f
    assert reason(replace(r,tokenizer=None),q,c)=="INVALID_REQUEST"
def test_03_digest_mismatch(f):
    r,q,c,b,*_=f
    with pytest.raises(ContractError,match="PERMIT_SCOPE"): b.submit(replace(r,config_sha256="d"*64),permit(f),NOW)
def test_04_disabled_backend(f):
    r,q,c,*_=f
    for backend in (Backend.GRANT,Backend.WINDOWS,Backend.VPS):
        assert reason(replace(r,backend=backend),q,c)=="BACKEND_DISABLED"
        assert not capabilities(backend).live_enabled
def test_05_time_exhausted(f):
    r,q,c,*_=f
    assert reason(r,replace(q,remaining_gpu_seconds=119),c)=="TIME_EXHAUSTED"
def test_06_runs_exhausted(f):
    r,q,c,*_=f
    assert reason(r,replace(q,runs_used=8,runs_remaining=0),c)=="RUNS_EXHAUSTED"
def test_07_missing_runs(f):
    r,q,c,*_=f
    assert reason(r,replace(q,runs_remaining=None),c)=="QUOTA_INVALID"
def test_08_inconsistent_quota(f):
    r,q,c,*_=f
    for bad in (replace(q,runs_used=1),replace(q,remaining_gpu_seconds=301),replace(q,runs_limit=True)):
        assert reason(r,bad,c)=="QUOTA_INVALID"
def test_09_multiplier(f):
    r,q,c,*_=f
    r=replace(r,hardware="xlarge")
    c=replace(c,hardware="xlarge")
    assert reason(r,replace(q,remaining_gpu_seconds=239),c)=="TIME_EXHAUSTED"
    assert preflight(r,replace(q,remaining_gpu_seconds=240),c,NOW).verdict=="MOCK_ELIGIBLE"
def test_10_independent_resets(f):
    r,q,c,*_=f
    for times in ((None,None),(None,700),(500,None),(500,700)):
        assert preflight(r,replace(q,time_resets_at=times[0],runs_resets_at=times[1]),c,NOW).verdict=="MOCK_ELIGIBLE"
def test_11_stale_snapshot(f):
    r,q,c,*_=f
    for obs in (69,101):
        assert reason(r,replace(q,observed_at=obs),c)=="QUOTA_STALE_OR_SCOPE"
def test_12_unknown_per_call(f):
    r,q,c,*_=f
    for limit in (None,119):
        assert reason(r,replace(q,per_call_seconds=limit),c)=="PER_CALL_UNPROVEN_OR_EXCEEDED"
def test_13_missing_cost(f):
    r,q,c,*_=f
    for bad in (None,replace(c,paid_overquota_blocked=False),replace(c,storage_transport_rebuild_free=False),replace(c,expires_at=100)):
        assert reason(r,q,bad)=="COST_UNPROVEN"
def test_14_overquota(f):
    r,q,c,*_=f
    assert reason(r,replace(q,overquota_used_seconds=1),c)=="OVERQUOTA"
def test_15_jobs_off(f):
    r,q,c,*_=f
    assert reason(replace(r,backend=Backend.JOBS),q,c)=="BACKEND_DISABLED"
    assert not capabilities(Backend.JOBS).live_enabled
def test_16_paid_fallback(f):
    r,q,c,*_=f
    for bad in (replace(c,plan="PRO"),replace(c,max_cost_microusd=1)):
        assert reason(r,q,bad)=="COST_UNPROVEN"
def test_17_unauthorized(f):
    r,q,c,b,op,stop,obs=f
    with pytest.raises(ContractError,match="UNAUTHORIZED"): b.issue_fixture_permit(r,q,c,NOW,authority=stop,operation="submit",lease_id="lease",generation=1)
    p=permit(f)
    with pytest.raises(ContractError,match="UNAUTHORIZED"): b.submit(r,replace(p),NOW)
def test_18_expired_and_replay(f):
    r,q,c,b,*_=f
    p=permit(f)
    with pytest.raises(ContractError,match="EXPIRY"): b.submit(r,p,131)
    with pytest.raises(ContractError,match="UNAUTHORIZED_PERMIT"): b.submit(r,p,NOW)
    p=permit(f)
    b.submit(r,p,NOW)
    with pytest.raises(ContractError,match="UNAUTHORIZED_PERMIT"): b.submit(r,p,NOW)
def test_19_lease_fencing(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    with pytest.raises(ContractError,match="LEASE_CONFLICT"): permit(f,generation=2)
    b.cancel(h,stop)
    b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED)
    with pytest.raises(ContractError,match="LEASE_CONFLICT"): permit(f)
def test_20_duplicate(f):
    r,q,c,b,op,stop,obs=f
    p1,p2=permit(f),permit(f,generation=2)
    h=b.submit(r,p1,NOW).handle
    b.cancel(h,stop)
    b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED)
    with pytest.raises(ContractError,match="DUPLICATE"): b.submit(r,p2,NOW)
def test_21_lost_response(f):
    r,q,c,b,*_=f
    h=b.submit(r,permit(f),NOW).handle
    b.lost_response(h)
    assert b.status(h).state is State.UNKNOWN
    assert not b.status(h).release_allowed
    with pytest.raises(ContractError,match="LEASE_CONFLICT"): permit(f,generation=2)
def test_22_stop_after_loss(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    b.lost_response(h)
    assert b.cancel(h,stop).state is State.STOPPING
    assert b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED).release_allowed
def test_23_no_false_stopped(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    assert not b.cancel(h,stop).release_allowed
    with pytest.raises(ContractError,match="UNVERIFIED"): b.observe_fixture_terminal(h,authority=op,state=State.STOPPED)
    assert not b.status(h).release_allowed
    assert not b.result(h).verified
def test_24_checkpoint_mismatch(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    cp=CheckpointReceipt(h,"a"*40,"b"*64,1,100,True)
    b.record_fixture_checkpoint(cp,authority=obs)
    assert b.checkpoint(h,1) is cp
    b.cancel(h,stop)
    b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED)
    r2=replace(r,operation_id="op2",attempt_id="attempt2")
    p=b.issue_fixture_permit(r2,replace(q,observation_id="observation-2"),c,NOW,authority=op,operation="resume",lease_id="lease2",generation=2,checkpoint=cp)
    with pytest.raises(ContractError,match="MISMATCH"): b.resume(r2,replace(cp),p,NOW)
    with pytest.raises(ContractError,match="MISMATCH"): b.resume(replace(r2,config_sha256="e"*64),cp,p,NOW)
    assert b.resume(r2,cp,p,NOW).synthetic

def test_extra_profile_is_off_and_separate():
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    profile = json.loads((root / "configs/issue-450/pilot-p1-v1.json").read_text())
    assert profile["schema_version"] == 1
    assert profile["status"] == "DRAFT" and profile["training_enabled"] is False
    assert profile["dataset_sha256"] == DATASET_SHA and profile["split"] == "train"
    assert profile["lora_r"] == 8 and profile["precision"] == "bf16" and profile["load_in_4bit"] is False
    assert profile["work_seconds"] + profile["reserve_seconds"] == 120
    assert all(profile[k] is None for k in ("model_revision","tokenizer_revision","learning_rate","target_modules","subset","seed","runtime_lock"))
    assert len(list((root / "configs/issue-190").glob("*.json"))) == 3

def test_extra_malformed_and_scope(f):
    r,q,c,*_=f
    assert reason(replace(r,model=replace(r.model,repo_id=[])),q,c)=="INVALID_REQUEST"
    assert reason(r,replace(q,account_ref="other"),c)=="QUOTA_STALE_OR_SCOPE"
    assert reason(r,q,replace(c,account_ref="other"))=="COST_UNPROVEN"
    assert reason(r,replace(q,evidence_origin="LIVE"),c)=="QUOTA_INVALID"
    assert reason(r,replace(q,observed_at=True),c)=="QUOTA_INVALID"
    assert reason(r,q,replace(c,max_cost_microusd=False))=="COST_UNPROVEN"

def test_extra_multiple_allocations(f):
    r,q,c,*_=f
    r=replace(r,allocations=2)
    assert reason(r,replace(q,runs_remaining=1,runs_used=7),c)=="RUNS_EXHAUSTED"
    assert reason(r,replace(q,remaining_gpu_seconds=239),c)=="TIME_EXHAUSTED"
    assert preflight(r,q,c,NOW).verdict=="MOCK_ELIGIBLE"

def test_extra_stop_separate_authority(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    with pytest.raises(ContractError,match="UNAUTHORIZED_STOP"): b.cancel(h,op)
    assert not b.cancel(h,stop).release_allowed
    with pytest.raises(ContractError,match="STOP_NOT_CONFIRMED"): b.observe_fixture_terminal(h,authority=obs,state=State.COMPLETED)
    assert b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED).release_allowed

def test_extra_permit_not_before_issue(f):
    r,q,c,b,*_=f
    p=permit(f)
    with pytest.raises(ContractError,match="EXPIRY"): b.submit(r,p,NOW-1)

def test_extra_checkpoint_auth_and_rollback(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    cp=CheckpointReceipt(h,"a"*40,"b"*64,2,100,True)
    with pytest.raises(ContractError,match="UNVERIFIED"): b.record_fixture_checkpoint(cp,authority=op)
    with pytest.raises(ContractError,match="INVALID"): b.record_fixture_checkpoint(replace(cp,size_bytes=2_000_000_001),authority=obs)
    b.record_fixture_checkpoint(cp,authority=obs)
    with pytest.raises(ContractError,match="ROLLBACK"): b.record_fixture_checkpoint(replace(cp,optimizer_step=1),authority=obs)
    with pytest.raises(ContractError,match="UNVERIFIED"): b.checkpoint(h,2)

def test_extra_nested_schema_and_observation_id(f):
    r,q,c,*_=f
    assert reason(replace(r,model=replace(r.model,schema=2)),q,c)=="INVALID_REQUEST"
    assert reason(replace(r,dataset=replace(r.dataset,schema=True)),q,c)=="INVALID_REQUEST"
    assert reason(r,replace(q,schema=2),c)=="QUOTA_INVALID"
    assert reason(r,replace(q,observation_id=""),c)=="QUOTA_INVALID"
    assert reason(r,q,replace(c,schema=2))=="COST_UNPROVEN"

def test_extra_observation_not_reused(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    b.cancel(h,stop)
    b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED)
    r2=replace(r,operation_id="op2",attempt_id="attempt2")
    with pytest.raises(ContractError,match="OBSERVATION_REPLAY"):
        b.issue_fixture_permit(r2,q,c,NOW,authority=op,operation="submit",lease_id="lease2",generation=2)

def test_extra_stop_latch_survives_loss(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    b.cancel(h,stop)
    b.lost_response(h)
    assert b.status(h).state is State.STOPPING
    with pytest.raises(ContractError,match="UNVERIFIED"):
        b.observe_fixture_terminal(h,authority=obs,state="STOPPED")
    with pytest.raises(ContractError,match="STOP_NOT_CONFIRMED"):
        b.observe_fixture_terminal(h,authority=obs,state=State.COMPLETED)
    assert not b.status(h).release_allowed

def test_extra_running_observer_and_malformed_handle(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    with pytest.raises(ContractError,match="UNVERIFIED_STATUS"): b.observe_fixture_running(h,authority=op)
    assert b.observe_fixture_running(h,authority=obs).state is State.RUNNING
    with pytest.raises(ContractError,match="UNKNOWN_HANDLE"): b.status(replace(h,task_id=[]))
    b.cancel(h,stop)
    with pytest.raises(ContractError,match="INVALID_TRANSITION"): b.observe_fixture_running(h,authority=obs)
