from dataclasses import replace
import pytest
from training_backend import (
    AdmissionPermit, AttemptRef, Backend, BackendScope, CheckpointReceipt, ContractError, CostEvidence,
    DatasetReference, DATASET_ID, DATASET_SHA, ModelReference, OfflineFixtureBackend,
    GrantPlan, LocalPlan, ProfileEvidence, QuotaSnapshot, State, TrainingRequest, ZeroGpuPlan, capabilities, preflight,
)

NOW = 100
READ = object()
def fixtures():
    m = ModelReference("HuggingFaceTB/SmolLM2-360M-Instruct", "a"*40, "b"*64, "Apache-2.0")
    r = TrainingRequest(1,"task","op","attempt","account",Backend.ZEROGPU,"fixture-p1","c"*64,m,m,DatasetReference(DATASET_ID,DATASET_SHA,"train"),"space1",ZeroGpuPlan("large",90,30,1))
    q = QuotaSnapshot(300,300,None,0,8,0,8,None,NOW,"account","SYNTHETIC_FIXTURE",120,"observation-1","space1","large")
    c = CostEvidence("account",Backend.ZEROGPU,"FREE","large",0,True,True,NOW,140,"SYNTHETIC_FIXTURE","space1")
    return r,q,c

def profile_for(r):
    return ProfileEvidence(r.scope,r.profile_id,r.config_sha256,r.model,r.tokenizer,r.dataset,r.plan,3)

def evaluate(r,q,c,now=NOW):
    # Explicit synthetic fixture profile; no authority or live qualification.
    return preflight(r,q,c,now,profile_for(r))

def fresh(b,r,q,c,obs,now,number,**changes):
    q = replace(q, observed_at=now, observation_id=f"observation-{number}", **changes)
    c = replace(c, observed_at=now, expires_at=now+40)
    b.observe_fixture_quota(r.scope,q,c,now,authority=obs)
    return q,c

@pytest.fixture
def f():
    r,q,c = fixtures()
    op,stop,obs = object(),object(),object()
    b = OfflineFixtureBackend(operator_authority=op,stop_authority=stop,observer_authority=obs,reader_authority=READ,scopes=(r.scope,))
    b.register_fixture_profile(r,profile_for(r),authority=obs)
    b.observe_fixture_quota(r.scope,q,c,NOW,authority=obs)
    return r,q,c,b,op,stop,obs

def permit(f, **kw):
    r,q,c,b,op,_,_ = f
    return b.issue_fixture_permit(r,q,c,NOW,authority=op,operation=kw.get("operation","submit"),lease_id="lease",generation=kw.get("generation",1))

def reason(r,q,c,now=NOW):
    d=evaluate(r,q,c,now)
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
    for backend,plan in ((Backend.GRANT,GrantPlan("grant","t4",90,30)),(Backend.WINDOWS,LocalPlan("cuda",100,100,100)),(Backend.VPS,None)):
        assert reason(replace(r,backend=backend,plan=plan),q,c)=="BACKEND_DISABLED"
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
    r=replace(r,plan=replace(r.plan,hardware="xlarge"))
    c=replace(c,hardware="xlarge")
    q=replace(q,hardware="xlarge")
    assert reason(r,replace(q,remaining_gpu_seconds=239),c)=="TIME_EXHAUSTED"
    assert evaluate(r,replace(q,remaining_gpu_seconds=240),c,NOW).verdict=="MOCK_ELIGIBLE"
def test_10_independent_resets(f):
    r,q,c,*_=f
    for times in ((None,None),(None,700),(500,None),(500,700)):
        assert evaluate(r,replace(q,time_resets_at=times[0],runs_resets_at=times[1]),c,NOW).verdict=="MOCK_ELIGIBLE"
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
    assert reason(replace(r,backend=Backend.JOBS,plan=None),q,c)=="BACKEND_DISABLED"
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
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    with pytest.raises(ContractError,match="EXPIRY"): b.submit(r,p,131)
    with pytest.raises(ContractError,match="UNAUTHORIZED_PERMIT"): b.submit(r,p,131)
    q,c=fresh(b,r,q,c,obs,132,2)
    p=b.issue_fixture_permit(r,q,c,132,authority=op,operation="submit",lease_id="lease",generation=1)
    b.submit(r,p,132)
    with pytest.raises(ContractError,match="UNAUTHORIZED_PERMIT"): b.submit(r,p,132)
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
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    b.lost_response(h,authority=obs)
    assert b.status(h,authority=READ).state is State.UNKNOWN
    assert not b.status(h,authority=READ).release_allowed
    with pytest.raises(ContractError,match="LEASE_CONFLICT"): permit(f,generation=2)
def test_22_stop_after_loss(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    b.lost_response(h,authority=obs)
    assert b.cancel(h,stop).state is State.STOPPING
    assert b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED).release_allowed
def test_23_no_false_stopped(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    assert not b.cancel(h,stop).release_allowed
    with pytest.raises(ContractError,match="UNVERIFIED"): b.observe_fixture_terminal(h,authority=op,state=State.STOPPED)
    assert not b.status(h,authority=READ).release_allowed
    assert not b.result(h,authority=READ).verified
def test_24_checkpoint_mismatch(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    cp=CheckpointReceipt(h,"a"*40,"b"*64,1,100,True)
    b.record_fixture_checkpoint(cp,authority=obs)
    assert b.checkpoint(h,1,authority=READ) is cp
    b.cancel(h,stop)
    b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED)
    r2=replace(r,operation_id="op2",attempt_id="attempt2")
    q,c=fresh(b,r2,q,c,obs,NOW+1,2)
    p=b.issue_fixture_permit(r2,q,c,NOW+1,authority=op,operation="resume",lease_id="lease2",generation=2,checkpoint=cp,predecessor=h.ref)
    with pytest.raises(ContractError,match="MISMATCH"): b.resume(r2,replace(cp),p,NOW+1)
    with pytest.raises(ContractError,match="MISMATCH"): b.resume(replace(r2,config_sha256="e"*64),cp,p,NOW+1)
    assert b.resume(r2,cp,p,NOW+1).synthetic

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
    r=replace(r,plan=replace(r.plan,allocations=2))
    assert reason(r,replace(q,runs_remaining=1,runs_used=7),c)=="RUNS_EXHAUSTED"
    assert reason(r,replace(q,remaining_gpu_seconds=239),c)=="TIME_EXHAUSTED"
    assert evaluate(r,q,c,NOW).verdict=="MOCK_ELIGIBLE"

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
    with pytest.raises(ContractError,match="UNVERIFIED"): b.checkpoint(h,2,authority=READ)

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
    b.lost_response(h,authority=obs)
    assert b.status(h,authority=READ).state is State.STOPPING
    with pytest.raises(ContractError,match="UNVERIFIED"):
        b.observe_fixture_terminal(h,authority=obs,state="STOPPED")
    with pytest.raises(ContractError,match="STOP_NOT_CONFIRMED"):
        b.observe_fixture_terminal(h,authority=obs,state=State.COMPLETED)
    assert not b.status(h,authority=READ).release_allowed

def test_extra_running_observer_and_malformed_handle(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    with pytest.raises(ContractError,match="UNVERIFIED_STATUS"): b.observe_fixture_running(h,authority=op)
    assert b.observe_fixture_running(h,authority=obs).state is State.RUNNING
    with pytest.raises(ContractError,match="UNKNOWN_HANDLE"): b.status(replace(h,task_id=[]),authority=READ)
    b.cancel(h,stop)
    with pytest.raises(ContractError,match="INVALID_TRANSITION"): b.observe_fixture_running(h,authority=obs)

# B2.1: exact counterexamples from REV-01–05, with synthetic authority only.
def test_rev01_new_negative_observation_revokes_unused_permit(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    q2,c2=fresh(b,r,q,c,obs,NOW+1,2,runs_used=8,runs_remaining=0)
    assert evaluate(r,q2,c2,NOW+1).reasons == ("RUNS_EXHAUSTED",)
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"):
        b.submit(r,p,NOW+1)
    with pytest.raises(ContractError,match="OBSERVATION_NOT_CURRENT"):
        b.issue_fixture_permit(r,q,c,NOW+1,authority=op,operation="submit",lease_id="new",generation=2)
    with pytest.raises(ContractError,match="PREFLIGHT_HOLD"):
        b.issue_fixture_permit(r,q2,c2,NOW+1,authority=op,operation="submit",lease_id="new",generation=2)


def test_rev01_failed_observation_invalidates_and_scope_is_authoritative(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    with pytest.raises(ContractError,match="UNAUTHORIZED_OBSERVATION"):
        b.observe_fixture_quota(r.scope,None,None,NOW+1,authority=op)
    # Untrusted caller cannot revoke a valid generation. Trusted failed read can.
    assert permit(f,generation=2).observation_generation == p.observation_generation
    with pytest.raises(ContractError,match="OBSERVATION_INVALID"):
        b.observe_fixture_quota(r.scope,None,None,NOW+1,authority=obs)
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"):
        b.submit(r,p,NOW+1)


@pytest.mark.parametrize("times",[(102,None),(None,102),(105,102),(102,105)])
def test_rev01_earliest_reset_bounds_permit(f,times):
    r,q,c,b,op,stop,obs=f
    q2,c2=fresh(b,r,q,c,obs,101,2,time_resets_at=times[0],runs_resets_at=times[1])
    p=b.issue_fixture_permit(r,q2,c2,101,authority=op,operation="submit",lease_id="lease2",generation=1)
    assert p.expires_at == 101
    assert evaluate(r,q2,c2,102).reasons == ("QUOTA_RESET_BOUNDARY",)
    with pytest.raises(ContractError,match="EXPIRY"):
        b.submit(r,p,102)


def test_rev01_new_cost_failure_and_replay_watermark(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    q2=replace(q,observed_at=101,observation_id="observation-2")
    c2=replace(c,observed_at=101,paid_overquota_blocked=False)
    b.observe_fixture_quota(r.scope,q2,c2,101,authority=obs)
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"):
        b.submit(r,p,101)
    with pytest.raises(ContractError,match="PREFLIGHT_HOLD"):
        b.issue_fixture_permit(r,q2,c2,101,authority=op,operation="submit",lease_id="lease2",generation=1)
    for replay in (replace(q,observation_id="renamed"),replace(q2,observed_at=102)):
        with pytest.raises(ContractError,match="OBSERVATION_INVALID"):
            b.observe_fixture_quota(r.scope,replay,c,102,authority=obs)
    with pytest.raises(ContractError,match="OBSERVATION_NOT_CURRENT"):
        b.issue_fixture_permit(r,q2,c2,102,authority=op,operation="submit",lease_id="lease2",generation=1)


def test_rev01_account_generation_shared_across_resources():
    r,q,c=fixtures()
    r2=replace(r,resource_ref="space2",task_id="task2",operation_id="op2",attempt_id="attempt2")
    op,stop,obs,reader=object(),object(),object(),object()
    b=OfflineFixtureBackend(operator_authority=op,stop_authority=stop,observer_authority=obs,reader_authority=reader,scopes=(r.scope,r2.scope))
    b.register_fixture_profile(r,profile_for(r),authority=obs)
    b.register_fixture_profile(r2,profile_for(r2),authority=obs)
    b.observe_fixture_quota(r.scope,q,c,NOW,authority=obs)
    p=b.issue_fixture_permit(r,q,c,NOW,authority=op,operation="submit",lease_id="lease",generation=1)
    q2=replace(q,resource_ref="space2",observed_at=101,observation_id="observation-2")
    c2=replace(c,resource_ref="space2",observed_at=101)
    b.observe_fixture_quota(r2.scope,q2,c2,101,authority=obs)
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"): b.submit(r,p,101)
    p2=b.issue_fixture_permit(r2,q2,c2,101,authority=op,operation="submit",lease_id="lease2",generation=1)
    b.submit(r2,p2,101)
    with pytest.raises(ContractError,match="LEASE_CONFLICT"):
        b.issue_fixture_permit(r,q,c,101,authority=op,operation="submit",lease_id="lease",generation=2)


def test_rev01_fresh_clock_no_regression(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    b.issue_fixture_permit(r,q,c,NOW+2,authority=op,operation="submit",lease_id="other",generation=2)
    with pytest.raises(ContractError,match="CLOCK_REGRESSION"): b.submit(r,p,NOW+1)


def test_rev01_multiple_allocations_plan_is_not_multi_dispatch(f):
    r,q,c,b,op,stop,obs=f
    r=replace(r,profile_id="fixture-multi",plan=replace(r.plan,allocations=2))
    b.register_fixture_profile(r,profile_for(r),authority=obs)
    assert evaluate(r,q,c).verdict=="MOCK_ELIGIBLE"
    with pytest.raises(ContractError,match="ONE_ALLOCATION_PER_PERMIT"):
        b.issue_fixture_permit(r,q,c,NOW,authority=op,operation="submit",lease_id="lease",generation=1)


def test_rev02_response_lost_before_handle_stop_by_attempt(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    ref=p.ref
    with pytest.raises(ContractError,match="RESPONSE_UNKNOWN"):
        b.submit_fixture_response_lost(r,p,NOW)
    # Caller knows ref from permit but has no receipt/handle.
    s=b.reconcile(ref,authority=READ)
    assert s.state is State.UNKNOWN and not s.release_allowed and s.synthetic
    stopped=b.cancel_attempt(ref,authority=stop)
    assert stopped.state is State.STOPPING and not stopped.release_allowed
    with pytest.raises(ContractError,match="LEASE_CONFLICT"): permit(f,generation=2)
    b.observe_fixture_terminal(stopped.handle,authority=obs,state=State.STOPPED)
    assert b.reconcile(ref,authority=READ).release_allowed


def test_rev02_pre_submit_stop_latches_across_reissued_lease(f):
    r,q,c,b,op,stop,obs=f
    p,p2=permit(f),permit(f,generation=2)
    assert b.reconcile(p.ref,authority=READ).state is State.UNKNOWN
    stop_result=b.cancel_attempt(p.ref,authority=stop)
    assert stop_result.handle is None and not stop_result.release_allowed
    assert stop_result.state is State.STOPPING
    for candidate in (p,p2):
        with pytest.raises(ContractError,match="STOP_LATCHED"): b.submit(r,candidate,NOW)
    with pytest.raises(ContractError,match="STOP_LATCHED"): permit(f,generation=3)


def test_rev02_unknown_mismatch_not_terminal(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    h=b.submit(r,p,NOW).handle
    wrong=replace(p.ref,operation_id="wrong")
    assert b.reconcile(wrong,authority=READ).state is State.UNKNOWN
    assert not b.cancel_attempt(wrong,authority=stop).release_allowed
    assert b.status(h,authority=READ).state is State.SUBMITTED
    with pytest.raises(ContractError,match="UNAUTHORIZED_STOP"):
        b.cancel_attempt(p.ref,authority=READ)


def test_rev02_unknown_running_requires_observer_and_stop_wins(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    with pytest.raises(ContractError,match="RESPONSE_UNKNOWN"): b.submit_fixture_response_lost(r,p,NOW)
    h=b.reconcile(p.ref,authority=READ).handle
    with pytest.raises(ContractError,match="UNVERIFIED_STATUS"): b.observe_fixture_running(h,authority=op)
    assert b.observe_fixture_running(h,authority=obs).state is State.RUNNING
    b.cancel_attempt(p.ref,authority=stop)
    with pytest.raises(ContractError,match="INVALID_TRANSITION"): b.observe_fixture_running(h,authority=obs)


def test_rev03_profile_exact_binding_not_caller_self_approval(f):
    r,q,c,b,op,stop,obs=f
    assert preflight(r,q,c,NOW).reasons == ("PROFILE_UNQUALIFIED",)
    for bad in (replace(r,config_sha256="e"*64),replace(r,profile_id="fixture-other"),
                replace(r,model=replace(r.model,revision="d"*40)),
                replace(r,plan=replace(r.plan,work_seconds=80))):
        assert preflight(bad,q,c,NOW,profile_for(r)).reasons == ("PROFILE_UNQUALIFIED",)
        with pytest.raises(ContractError,match="PREFLIGHT_HOLD"):
            b.issue_fixture_permit(bad,q,c,NOW,authority=op,operation="submit",lease_id="lease",generation=1)
    with pytest.raises(ContractError,match="UNAUTHORIZED_PROFILE"):
        b.register_fixture_profile(r,profile_for(r),authority=op)
    with pytest.raises(ContractError,match="PROFILE_IMMUTABLE"):
        b.register_fixture_profile(r,replace(profile_for(r),max_optimizer_steps=4),authority=obs)


def test_rev03_draft_p1_never_qualified_as_fixture(f):
    r,q,c,b,op,stop,obs=f
    draft=replace(r,profile_id="smollm2-uci-zerogpu-p1-v1")
    assert preflight(draft,q,c,NOW,profile_for(draft)).reasons == ("PROFILE_UNQUALIFIED",)
    with pytest.raises(ContractError,match="PROFILE_UNQUALIFIED"):
        b.register_fixture_profile(draft,profile_for(draft),authority=obs)


def test_rev03_scoped_reads_and_resource_bound_per_call(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    h=b.submit(r,p,NOW).handle
    for action in (lambda: b.status(h,authority=op),lambda: b.result(h,authority=stop),
                   lambda: b.checkpoint(h,1,authority=obs),lambda: b.reconcile(p.ref,authority=op)):
        with pytest.raises(ContractError,match="UNAUTHORIZED_READ"): action()
    other=replace(p.ref,scope=replace(p.ref.scope,resource_ref="other"))
    with pytest.raises(ContractError,match="UNAUTHORIZED_READ"): b.reconcile(other,authority=READ)
    with pytest.raises(ContractError,match="UNAUTHORIZED_STOP"): b.cancel_attempt(other,authority=stop)
    assert reason(r,replace(q,hardware="xlarge"),c)=="QUOTA_STALE_OR_SCOPE"
    assert reason(r,replace(q,resource_ref="other"),c)=="QUOTA_STALE_OR_SCOPE"
    assert reason(r,q,replace(c,resource_ref="other"))=="COST_UNPROVEN"


def test_rev04_task_cannot_restart_without_resume(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    cp=CheckpointReceipt(h,"a"*40,"b"*64,1,100,True)
    b.record_fixture_checkpoint(cp,authority=obs)
    b.cancel(h,stop)
    b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED)
    r2=replace(r,operation_id="op2",attempt_id="attempt2")
    q,c=fresh(b,r2,q,c,obs,101,2)
    with pytest.raises(ContractError,match="TASK_REQUIRES_RESUME"):
        b.issue_fixture_permit(r2,q,c,101,authority=op,operation="submit",lease_id="lease2",generation=2)
    with pytest.raises(ContractError,match="CHECKPOINT_MISMATCH"):
        b.issue_fixture_permit(r2,q,c,101,authority=op,operation="resume",lease_id="lease2",generation=2,checkpoint=cp)


def test_rev04_recover_old_confirmed_checkpoint_only_from_latest_stopped_attempt(f):
    r,q,c,b,op,stop,obs=f
    h1=b.submit(r,permit(f),NOW).handle
    cp=CheckpointReceipt(h1,"a"*40,"b"*64,1,100,True)
    b.record_fixture_checkpoint(cp,authority=obs)
    b.cancel(h1,stop); b.observe_fixture_terminal(h1,authority=obs,state=State.STOPPED)
    r2=replace(r,operation_id="op2",attempt_id="attempt2")
    q,c=fresh(b,r2,q,c,obs,101,2)
    p2=b.issue_fixture_permit(r2,q,c,101,authority=op,operation="resume",lease_id="lease2",generation=2,checkpoint=cp,predecessor=h1.ref)
    with pytest.raises(ContractError,match="RESPONSE_UNKNOWN"):
        b.resume_fixture_response_lost(r2,cp,p2,101)
    h2=b.cancel_attempt(p2.ref,authority=stop).handle
    b.observe_fixture_terminal(h2,authority=obs,state=State.STOPPED)
    r3=replace(r,operation_id="op3",attempt_id="attempt3")
    q,c=fresh(b,r3,q,c,obs,102,3)
    with pytest.raises(ContractError,match="CHECKPOINT_MISMATCH"):
        b.issue_fixture_permit(r3,q,c,102,authority=op,operation="resume",lease_id="lease3",generation=3,checkpoint=cp,predecessor=h1.ref)
    p3=b.issue_fixture_permit(r3,q,c,102,authority=op,operation="resume",lease_id="lease3",generation=3,checkpoint=cp,predecessor=h2.ref)
    h3=b.resume(r3,cp,p3,102).handle
    cp2=CheckpointReceipt(h3,"c"*40,"d"*64,2,100,True)
    b.record_fixture_checkpoint(cp2,authority=obs)
    b.cancel(h3,stop); b.observe_fixture_terminal(h3,authority=obs,state=State.STOPPED)
    r4=replace(r,operation_id="op4",attempt_id="attempt4")
    q,c=fresh(b,r4,q,c,obs,103,4)
    with pytest.raises(ContractError,match="CHECKPOINT_MISMATCH"):
        b.issue_fixture_permit(r4,q,c,103,authority=op,operation="resume",lease_id="lease4",generation=4,checkpoint=cp,predecessor=h3.ref)
    p4=b.issue_fixture_permit(r4,q,c,103,authority=op,operation="resume",lease_id="lease4",generation=4,checkpoint=cp2,predecessor=h3.ref)
    assert b.resume(r4,cp2,p4,103).synthetic


def test_rev04_step_limit_and_completed_not_resumable(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    cp=CheckpointReceipt(h,"a"*40,"b"*64,3,100,True)
    with pytest.raises(ContractError,match="INVALID_CHECKPOINT"):
        b.record_fixture_checkpoint(replace(cp,optimizer_step=4),authority=obs)
    b.record_fixture_checkpoint(cp,authority=obs)
    b.cancel(h,stop); b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED)
    r2=replace(r,operation_id="op2",attempt_id="attempt2")
    q,c=fresh(b,r2,q,c,obs,101,2)
    with pytest.raises(ContractError,match="CHECKPOINT_STEP_LIMIT"):
        b.issue_fixture_permit(r2,q,c,101,authority=op,operation="resume",lease_id="lease2",generation=2,checkpoint=cp,predecessor=h.ref)


def test_rev04_completed_predecessor_denied(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    cp=CheckpointReceipt(h,"a"*40,"b"*64,1,100,True)
    b.record_fixture_checkpoint(cp,authority=obs)
    b.observe_fixture_terminal(h,authority=obs,state=State.COMPLETED)
    r2=replace(r,operation_id="op2",attempt_id="attempt2")
    q,c=fresh(b,r2,q,c,obs,101,2)
    with pytest.raises(ContractError,match="CHECKPOINT_MISMATCH"):
        b.issue_fixture_permit(r2,q,c,101,authority=op,operation="resume",lease_id="lease2",generation=2,checkpoint=cp,predecessor=h.ref)


def test_rev05_backend_specific_plans_are_disjoint_and_disabled(f):
    r,q,c,*_=f
    for backend,plan in ((Backend.WINDOWS,LocalPlan("cpu",8,0,4)),
                         (Backend.WINDOWS,LocalPlan("cuda",8,6,4)),
                         (Backend.GRANT,GrantPlan("grant","t4",90,30))):
        req=replace(r,backend=backend,plan=plan)
        assert req.valid() and reason(req,q,c)=="BACKEND_DISABLED"
        assert not capabilities(backend).live_enabled
    assert not replace(r,backend=Backend.WINDOWS).valid()
    assert not replace(r,backend=Backend.WINDOWS,plan=LocalPlan("cpu",8,1,4)).valid()
    assert not replace(r,plan=GrantPlan("grant","t4",90,30)).valid()


def test_rev05_all_receipts_are_explicitly_synthetic(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    d=evaluate(r,q,c)
    submitted=b.submit(r,p,NOW)
    h=submitted.handle
    cp=CheckpointReceipt(h,"a"*40,"b"*64,1,100,True)
    with pytest.raises(ContractError,match="INVALID_CHECKPOINT"):
        b.record_fixture_checkpoint(replace(cp,synthetic=False),authority=obs)
    b.record_fixture_checkpoint(cp,authority=obs)
    for receipt in (capabilities(Backend.ZEROGPU),d,p,submitted,h,b.status(h,authority=READ),
                    b.reconcile(p.ref,authority=READ),b.checkpoint(h,1,authority=READ),
                    b.result(h,authority=READ),b.cancel(h,stop)):
        assert receipt.synthetic is True and receipt.schema==1
    assert not d.live_allowed and not b.result(h,authority=READ).verified

def test_rev05_non_synthetic_handle_rejected(f):
    r,q,c,b,op,stop,obs=f
    h=b.submit(r,permit(f),NOW).handle
    bad=replace(h,synthetic=False)
    with pytest.raises(ContractError,match="UNKNOWN_HANDLE"): b.status(bad,authority=READ)
    with pytest.raises(ContractError,match="UNKNOWN_HANDLE"): b.cancel(bad,stop)
    assert b.status(h,authority=READ).state is State.SUBMITTED


# B2.2: three independently reproduced review cases. All existing tests retained.
def test_rev01a_superseded_cost_cannot_be_repaired_with_new_quota(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    q2=replace(q,observed_at=101,observation_id="observation-2")
    bad=replace(c,observed_at=101,paid_overquota_blocked=False)
    b.observe_fixture_quota(r.scope,q2,bad,101,authority=obs)
    with pytest.raises(ContractError,match="PREFLIGHT_HOLD"):
        b.issue_fixture_permit(r,q2,bad,101,authority=op,operation="submit",lease_id="lease2",generation=1)
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"):
        b.submit(r,p,101)
    q3=replace(q,observed_at=102,observation_id="observation-3")
    with pytest.raises(ContractError,match="OBSERVATION_INVALID_OR_REPLAY"):
        b.observe_fixture_quota(r.scope,q3,c,102,authority=obs)
    with pytest.raises(ContractError,match="OBSERVATION_NOT_CURRENT"):
        b.issue_fixture_permit(r,q3,c,102,authority=op,operation="submit",lease_id="lease3",generation=1)
    # Equal-time contradictory cost evidence is not a newer observation.
    q4=replace(q,observed_at=103,observation_id="observation-4")
    with pytest.raises(ContractError,match="OBSERVATION_INVALID_OR_REPLAY"):
        b.observe_fixture_quota(r.scope,q4,replace(c,observed_at=101),103,authority=obs)
    q5,c5=fresh(b,r,q,c,obs,104,5)
    recovered=b.issue_fixture_permit(r,q5,c5,104,authority=op,operation="submit",lease_id="lease5",generation=1)
    assert b.submit(r,recovered,104).state is State.SUBMITTED


def test_rev01b_failed_read_rejects_delayed_samples_and_equal_boundary(f):
    r,q,c,b,op,stop,obs=f
    p=permit(f)
    with pytest.raises(ContractError,match="OBSERVATION_INVALID_OR_REPLAY"):
        b.observe_fixture_quota(r.scope,None,None,105,authority=obs)
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"):
        b.submit(r,p,105)
    delayed=replace(q,observed_at=104,observation_id="delayed")
    delayed_cost=replace(c,observed_at=104)
    with pytest.raises(ContractError,match="OBSERVATION_INVALID_OR_REPLAY"):
        b.observe_fixture_quota(r.scope,delayed,delayed_cost,106,authority=obs)
    boundary=replace(q,observed_at=106,observation_id="boundary")
    with pytest.raises(ContractError,match="OBSERVATION_INVALID_OR_REPLAY"):
        b.observe_fixture_quota(r.scope,boundary,replace(c,observed_at=106),107,authority=obs)
    # A fresh quota paired with a pre-boundary cost cannot reopen admission.
    with pytest.raises(ContractError,match="OBSERVATION_INVALID_OR_REPLAY"):
        b.observe_fixture_quota(r.scope,replace(q,observed_at=108,observation_id="fresh-q"),
                                replace(c,observed_at=107),108,authority=obs)
    q2,c2=fresh(b,r,q,c,obs,109,2)
    recovered=b.issue_fixture_permit(r,q2,c2,109,authority=op,operation="submit",lease_id="lease2",generation=1)
    assert b.submit(r,recovered,109).state is State.SUBMITTED


@pytest.mark.parametrize("initial",["SUBMITTED","UNKNOWN","RUNNING"])
def test_rev02a_known_lease_alias_stops_canonical_attempt_only(f,initial):
    r,q,c,b,op,stop,obs=f
    old,new=permit(f),permit(f,generation=2)
    if initial=="UNKNOWN":
        with pytest.raises(ContractError,match="RESPONSE_UNKNOWN"):
            b.submit_fixture_response_lost(r,new,NOW)
        h=b.reconcile(new.ref,authority=READ).handle
    else:
        h=b.submit(r,new,NOW).handle
        if initial=="RUNNING":
            b.observe_fixture_running(h,authority=obs)
    assert b.status(h,authority=READ).state.value==initial
    forged=replace(old.ref,generation=99)
    assert b.cancel_attempt(forged,authority=stop).state is State.UNKNOWN
    assert b.status(h,authority=READ).state.value==initial
    result=b.cancel_attempt(old.ref,authority=stop)
    assert result.ref==h.ref and result.handle==h and result.state is State.STOPPING
    assert not result.release_allowed
    for ref in (old.ref,new.ref):
        current=b.reconcile(ref,authority=READ)
        assert current.ref==h.ref and current.state is State.STOPPING and not current.release_allowed
    b.lost_response(h,authority=obs)
    assert b.status(h,authority=READ).state is State.STOPPING
    with pytest.raises(ContractError,match="STOP_NOT_CONFIRMED"):
        b.observe_fixture_terminal(h,authority=obs,state=State.COMPLETED)
    assert not b.status(h,authority=READ).release_allowed
    b.observe_fixture_terminal(h,authority=obs,state=State.STOPPED)
    assert b.reconcile(old.ref,authority=READ).release_allowed
    # Delayed old STOP cannot affect a separate new task.
    r2=replace(r,task_id="task2",operation_id="op2",attempt_id="attempt2")
    q2,c2=fresh(b,r2,q,c,obs,101,2)
    p2=b.issue_fixture_permit(r2,q2,c2,101,authority=op,operation="submit",lease_id="new-task",generation=3)
    h2=b.submit(r2,p2,101).handle
    assert b.cancel_attempt(old.ref,authority=stop).state is State.STOPPED
    assert b.status(h2,authority=READ).state is State.SUBMITTED


def test_rev02a_alias_binding_and_pre_submit_stop_are_exact(f):
    r,q,c,b,op,stop,obs=f
    old,new=permit(f),permit(f,generation=2)
    for conflict in (replace(r,task_id="other"),replace(r,operation_id="other"),
                     replace(r,attempt_id="other")):
        with pytest.raises(ContractError,match="ATTEMPT_ID_CONFLICT"):
            b.issue_fixture_permit(conflict,q,c,NOW,authority=op,operation="submit",lease_id="other",generation=3)
    other_profile=replace(r,profile_id="fixture-other",config_sha256="e"*64)
    b.register_fixture_profile(other_profile,profile_for(other_profile),authority=obs)
    with pytest.raises(ContractError,match="ATTEMPT_ID_CONFLICT"):
        b.issue_fixture_permit(other_profile,q,c,NOW,authority=op,operation="submit",lease_id="other",generation=3)
    assert b.cancel_attempt(old.ref,authority=stop).state is State.STOPPING
    assert b.reconcile(new.ref,authority=READ).state is State.STOPPING
    assert not b.reconcile(new.ref,authority=READ).release_allowed
    for p in (old,new):
        with pytest.raises(ContractError,match="STOP_LATCHED"):
            b.submit(r,p,NOW)
