"""B1 only: isolated, durable fixture T1/T2, no backend calls."""
from dataclasses import replace
from contextlib import closing
import multiprocessing as mp
import os
import sqlite3

import pytest

from training_backend import (
    Backend, BackendScope, ContractError, CostEvidence, DatasetReference,
    DATASET_ID, DATASET_SHA, ModelReference, ProfileEvidence, QuotaSnapshot,
    TrainingRequest, ZeroGpuPlan,
)
from training_lifecycle import (
    CHECKPOINT_STORE_CAP_BYTES, MAX_GENERATION, IsolatedTrainingLedger,
)


class Harness:
    def __init__(self, path):
        self.path = path
        self.op, self.obs, self.reader = object(), object(), object()
        self.stop,self.recovery=object(),object()
        self.now = 100
        self.r, self.q, self.c, self.p = self.inputs()
        self.mapping = {
            self.r.scope: "physical-a",
            BackendScope("account", Backend.ZEROGPU, "space-alias"): "physical-a",
            BackendScope("account-b", Backend.ZEROGPU, "space-b"): "physical-b",
        }
        self.pair = (self.q,self.c)
        self.source_calls = 0
        self.ledger = self.open(create=True)

    def inputs(self, *, account="account", resource="space", suffix="", hardware="large"):
        m = ModelReference("HuggingFaceTB/SmolLM2-360M-Instruct", "a"*40, "b"*64, "Apache-2.0")
        r = TrainingRequest(1, "task"+suffix, "op"+suffix, "attempt"+suffix, account,
            Backend.ZEROGPU, "fixture-b1", "c"*64, m, m,
            DatasetReference(DATASET_ID, DATASET_SHA, "train"), resource,
            ZeroGpuPlan(hardware,90,30,1))
        q = QuotaSnapshot(300,300,None,0,8,0,8,None,self.now,account,
            "SYNTHETIC_FIXTURE",120,"observation"+suffix,resource,hardware)
        c = CostEvidence(account,Backend.ZEROGPU,"FREE",hardware,0,True,True,self.now,
            self.now+40,"SYNTHETIC_FIXTURE",resource)
        p = ProfileEvidence(r.scope,r.profile_id,r.config_sha256,m,m,r.dataset,r.plan,3)
        return r,q,c,p

    def open(self, create=False, **kwargs):
        config=dict(operator=self.op, observer=self.obs, reader=self.reader,
                    resource_map=self.mapping, clock=lambda:self.now, source=self.source, create=create, stop=self.stop,recovery=self.recovery)
        config.update(kwargs)
        return IsolatedTrainingLedger(self.path, **config)

    def source(self,scope):
        self.source_calls+=1
        return self.pair

    def observe(self,scope,q,c,*,authority):
        self.pair=(q,c)
        return self.ledger.observe_fixture(scope,authority=authority)

    def prepare(self, inputs=None):
        r,q,c,p = inputs or (self.r,self.q,self.c,self.p)
        self.ledger.register_fixture_profile(r,p,authority=self.obs)
        self.observe(r.scope,q,c,authority=self.obs)

    def reserve(self, inputs=None, **kw):
        return self.ledger.reserve(*(inputs or (self.r,self.q,self.c,self.p)),authority=kw.pop("authority",self.op),**kw)

    def claim(self, reservation, inputs=None, **kw):
        r,q,c,p=inputs or (self.r,self.q,self.c,self.p)
        return self.ledger.claim_fixture(r,reservation.permit,q,c,p,
            expected_rev=kw.pop("expected_rev",0),authority=kw.pop("authority",self.op),**kw)

    def rows(self, sql, args=()):
        with closing(sqlite3.connect(self.ledger.path)) as db:
            return db.execute(sql,args).fetchall()

    def fixture_sql(self, sql, args=()):
        # Direct edits solely to disposable test fixtures, not a lifecycle API.
        with closing(sqlite3.connect(self.ledger.path)) as db, db:
            db.execute(sql,args)


@pytest.fixture
def h(tmp_path):
    a=Harness(tmp_path)
    a.prepare()
    return a


def test_t1_atomic_and_off(h):
    x=h.reserve()
    assert x.state=="RESERVED" and x.state_rev==0 and x.synthetic and not x.live_allowed
    assert x.permit.synthetic is True and x.permit.ref.generation==1
    assert h.rows("SELECT lock_kind,lock_key,generation FROM training_active_locks ORDER BY lock_kind")==[
        ("account","account",1),("backend","zerogpu",1),("resource","physical-a",1)]
    assert h.rows("SELECT seconds_reserved,runs_reserved,dispatch_consumed,settlement_state FROM training_quota_claims")==[(120,1,0,"RESERVED")]
    assert h.rows("SELECT cap_bytes FROM training_store_policy")==[(CHECKPOINT_STORE_CAP_BYTES,)]
    assert CHECKPOINT_STORE_CAP_BYTES==2_000_000_000


def test_t2_consumed_once_and_restart(h):
    x=h.reserve()
    h.ledger=h.open()
    y=h.claim(x)
    assert y.state=="DISPATCH_PENDING" and y.state_rev==1 and not y.live_allowed
    assert h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims")==[(1,"UNCERTAIN")]
    h.ledger=h.open()
    recovered=replace(y,state="UNKNOWN",state_rev=2)
    assert h.reserve()==recovered
    assert h.ledger.read(h.r,authority=h.reader)==recovered
    with pytest.raises(ContractError,match="CLAIM_FENCED"): h.claim(x)
    assert len(h.rows("SELECT * FROM training_active_locks"))==3


@pytest.mark.parametrize("changes",[
    {"attempt_id":"other-attempt"},{"task_id":"other-task"},{"config_sha256":"d"*64},
])
def test_same_operation_changed_binding(h,changes):
    h.reserve()
    with pytest.raises(ContractError,match="ID_CONFLICT"):
        h.reserve((replace(h.r,**changes),h.q,h.c,h.p))


def test_same_attempt_changed_operation(h):
    h.reserve()
    with pytest.raises(ContractError,match="ID_CONFLICT"):
        h.reserve((replace(h.r,operation_id="other"),h.q,h.c,h.p))


def test_same_task_new_attempt_requires_resume(h):
    h.reserve()
    with pytest.raises(ContractError,match="TASK_REQUIRES_RESUME"):
        h.reserve((replace(h.r,operation_id="other",attempt_id="other"),h.q,h.c,h.p))


def test_global_task_identity_across_accounts(h):
    h.reserve()
    r,q,c,p=h.inputs(account="account-b",resource="space-b",suffix="-b")
    h.prepare((r,q,c,p))
    with pytest.raises(ContractError,match="TASK_REQUIRES_RESUME"):
        h.reserve((replace(r,task_id=h.r.task_id),q,c,p))


def test_global_backend_lock(h):
    h.reserve()
    other=h.inputs(account="account-b",resource="space-b",suffix="-b")
    h.prepare(other)
    with pytest.raises(ContractError,match="RESOURCE_BUSY"): h.reserve(other)


def test_same_account_alias_supersedes_and_cannot_reserve(h):
    x=h.reserve()
    h.now+=1
    other=h.inputs(resource="space-alias",suffix="-alias")
    h.prepare(other)
    with pytest.raises(ContractError,match="RESOURCE_BUSY"): h.reserve(other)
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"): h.claim(x)
    assert h.rows("SELECT lock_key FROM training_active_locks WHERE lock_kind='resource'")==[("physical-a",)]


@pytest.mark.parametrize("role",["reader","obs"])
def test_operator_authorization_even_idempotent(h,role):
    x=h.reserve()
    with pytest.raises(ContractError,match="UNAUTHORIZED"): h.reserve(authority=getattr(h,role))
    with pytest.raises(ContractError,match="UNAUTHORIZED"): h.claim(x,authority=getattr(h,role))


def test_read_and_observe_roles(h):
    with pytest.raises(ContractError,match="UNAUTHORIZED"): h.ledger.read(h.r,authority=h.op)
    with pytest.raises(ContractError,match="UNAUTHORIZED"):
        h.observe(h.r.scope,None,None,authority=h.op)
    assert h.reserve().state=="RESERVED"


def test_immutable_profile(h):
    with pytest.raises(ContractError,match="PROFILE_IMMUTABLE"):
        h.ledger.register_fixture_profile(h.r,replace(h.p,max_optimizer_steps=4),authority=h.obs)


@pytest.mark.parametrize("changed",[
    {"remaining_gpu_seconds":119},{"runs_remaining":0,"runs_used":8},{"overquota_used_seconds":1},
    {"per_call_seconds":None},{"evidence_origin":"LIVE"},
])
def test_negative_or_invalid_quota(h,changed):
    h.now=101
    q=replace(h.q,observed_at=101,observation_id="negative",**changed)
    c=replace(h.c,observed_at=101)
    try: h.observe(h.r.scope,q,c,authority=h.obs)
    except ContractError: pass
    with pytest.raises(ContractError): h.reserve((h.r,q,c,h.p))
    assert h.rows("SELECT * FROM training_attempts")==[]


@pytest.mark.parametrize("change",[{"max_cost_microusd":1},{"paid_overquota_blocked":False},{"storage_transport_rebuild_free":False}])
def test_negative_cost(h,change):
    h.now=101
    q=replace(h.q,observed_at=101,observation_id="negative")
    c=replace(h.c,observed_at=101,**change)
    h.observe(h.r.scope,q,c,authority=h.obs)
    with pytest.raises(ContractError,match="PREFLIGHT_HOLD"): h.reserve((h.r,q,c,h.p))


def test_supersession_and_failed_read_survive_restart(h):
    x=h.reserve()
    h.now=101
    with pytest.raises(ContractError):
        h.observe(h.r.scope,None,None,authority=h.obs)
    h.ledger=h.open()
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"): h.claim(x)
    q=replace(h.q,observed_at=101,observation_id="same-boundary")
    c=replace(h.c,observed_at=101)
    with pytest.raises(ContractError): h.observe(h.r.scope,q,c,authority=h.obs)
    assert h.rows("SELECT failed_read_boundary FROM training_account_watermarks")==[(101,)]


def test_replayed_observation_revokes_current(h):
    x=h.reserve()
    with pytest.raises(ContractError):
        h.observe(h.r.scope,h.q,h.c,authority=h.obs)
    with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"): h.claim(x)


def test_clock_rejection_persists_highwater(h):
    x=h.reserve()
    h.now=131
    with pytest.raises(ContractError,match="PERMIT_EXPIRED"): h.claim(x)
    h.now=100
    h.ledger=h.open()
    with pytest.raises(ContractError,match="CLOCK_REGRESSION"): h.claim(x)
    assert h.rows("SELECT clock_hi FROM training_account_watermarks")==[(131,)]


@pytest.mark.parametrize("variant",["generation","lease","revision","live","missing-ref"])
def test_wrong_permit_or_revision(h,variant):
    x=h.reserve()
    permit=x.permit
    revision=0
    if variant=="generation": permit=replace(permit,ref=replace(permit.ref,generation=2))
    if variant=="lease": permit=replace(permit,ref=replace(permit.ref,lease_id="other"))
    if variant=="revision": revision=True
    if variant=="live": permit=replace(permit,synthetic=False)
    if variant=="missing-ref": permit=replace(permit,ref=None)
    with pytest.raises(ContractError,match="CLAIM_FENCED"):
        h.claim(replace(x,permit=permit),expected_rev=revision)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_generation_uses_both_highwaters(h):
    h.fixture_sql("UPDATE training_account_watermarks SET generation_hi=9")
    h.fixture_sql("UPDATE training_resources SET generation_hi=14 WHERE resource_id='physical-a'")
    assert h.reserve().permit.ref.generation==15
    assert h.rows("SELECT generation_hi FROM training_account_watermarks")==[(15,)]


def test_generation_overflow_holds(h):
    h.fixture_sql("UPDATE training_resources SET generation_hi=? WHERE resource_id='physical-a'",(MAX_GENERATION,))
    with pytest.raises(ContractError,match="GENERATION_EXHAUSTED"): h.reserve()
    assert not h.rows("SELECT * FROM training_attempts")


@pytest.mark.parametrize("sql,reason",[
    ("UPDATE training_resources SET generation_hi=2 WHERE resource_id='physical-a'","CLAIM_FENCED"),
    ("DELETE FROM training_active_locks WHERE lock_kind='resource'","CLAIM_FENCED"),
    ("UPDATE training_quota_claims SET seconds_reserved=1","QUOTA_CLAIM_FENCED"),
    ("UPDATE training_tasks SET current_attempt_id=NULL","CLAIM_FENCED"),
])
def test_inconsistent_fixture_state_denies_claim(h,sql,reason):
    x=h.reserve()
    h.fixture_sql(sql)
    with pytest.raises(ContractError,match=reason): h.claim(x)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_existing_stop_barrier_blocks_t2_without_implementing_stop(h):
    x=h.reserve()
    receipt=h.ledger.control().stop_fixture(x.permit.ref,x.permit.request_sha256,"fixture-stop",authority=h.stop)
    assert receipt.state=="STOPPED" and receipt.release_allowed
    with pytest.raises(ContractError,match="STOP_LATCHED"): h.claim(x)


def test_t1_failure_rolls_back_all_writes(h,monkeypatch):
    def fail(*a): raise ContractError("INJECTED")
    monkeypatch.setattr(h.ledger,"_receipt",fail)
    with pytest.raises(ContractError,match="INJECTED"): h.reserve()
    for table in ("training_attempts","training_tasks","training_active_locks","training_quota_claims"):
        assert not h.rows("SELECT * FROM "+table)
    assert h.rows("SELECT generation_hi FROM training_account_watermarks")==[(0,)]


def test_t2_failure_rolls_back_both_claims(h,monkeypatch):
    x=h.reserve()
    orig=h.ledger._receipt
    count=0
    def fail(*a):
        nonlocal count
        count+=1
        if count==2: raise ContractError("INJECTED")
        return orig(*a)
    monkeypatch.setattr(h.ledger,"_receipt",fail)
    with pytest.raises(ContractError,match="INJECTED"): h.claim(x)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]
    assert h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims")==[(0,"RESERVED")]


def test_foreign_db_not_migrated(tmp_path):
    path=tmp_path/"training-lifecycle-fixture.sqlite3"
    with closing(sqlite3.connect(path)) as db,db: db.execute("CREATE TABLE production(id INTEGER)")
    before=path.read_bytes()
    with pytest.raises(ContractError):
        IsolatedTrainingLedger(tmp_path,operator=object(),observer=object(),reader=object(),
            resource_map={BackendScope("account",Backend.ZEROGPU,"space"):"device"},clock=lambda:100,source=lambda scope:(None,None),stop=object(),recovery=object())
    assert path.read_bytes()==before


def test_existing_file_create_denied(h):
    with pytest.raises(FileExistsError): h.open(create=True)


def test_changed_mapping_denied(h):
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):
        h.open(resource_map={h.r.scope:"physical-other"})


def test_schema_version_denied(h):
    h.fixture_sql("PRAGMA user_version=3")
    with pytest.raises(ContractError): h.open()


@pytest.mark.parametrize("mode",["same","different","claim"])
def test_real_multiprocess_race(h,mode):
    ctx=mp.get_context("fork")
    start=ctx.Barrier(2)
    result=ctx.Queue()
    x=h.reserve() if mode=="claim" else None
    other=h.inputs(account="account-b",resource="space-b",suffix="-b") if mode=="different" else None
    if other: h.prepare(other)
    def contender(index):
        try:
            h.ledger=h.open()
            start.wait(timeout=5)
            v=h.claim(x) if mode=="claim" else h.reserve(other if index and other else None)
            result.put(("ok",v.permit.ref.lease_id))
        except ContractError as e: result.put(("deny",str(e)))
    ps=[ctx.Process(target=contender,args=(i,)) for i in range(2)]
    for p in ps:p.start()
    try:
        replies=[result.get(timeout=10) for _ in ps]
        for p in ps:p.join(5); assert p.exitcode==0
        if mode=="same": assert replies[0]==replies[1] and replies[0][0]=="ok"
        else: assert sorted(x[0] for x in replies)==["deny","ok"]
        assert len(h.rows("SELECT * FROM training_attempts"))==1
        assert len(h.rows("SELECT * FROM training_active_locks"))==3
    finally:
        for p in ps:
            if p.is_alive():p.terminate();p.join()
        result.close()


def test_process_death_after_claim_no_replay(h):
    x=h.reserve()
    ctx=mp.get_context("fork")
    def child():
        h.ledger=h.open()
        h.claim(x)
        os._exit(17)
    proc=ctx.Process(target=child);proc.start();proc.join(10)
    if proc.is_alive():proc.terminate();proc.join();pytest.fail("child timeout")
    assert proc.exitcode==17
    h.ledger=h.open()
    assert h.reserve().state=="UNKNOWN"
    with pytest.raises(ContractError,match="CLAIM_FENCED"):h.claim(x)
    assert len(h.rows("SELECT * FROM training_active_locks"))==3


def test_persisted_evidence_exact_and_no_substitution(h):
    x=h.reserve()
    h.ledger=h.open()
    h.fixture_sql("UPDATE training_seen_observations SET quota_payload=x'00'")
    with pytest.raises(ContractError,match="OBSERVATION_LEDGER_MISMATCH"): h.claim(x)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_observation_counter_saturation_invalidates_prior(h):
    x=h.reserve()
    h.fixture_sql("UPDATE training_account_watermarks SET observation_generation=?",(MAX_GENERATION,))
    h.now=101
    with pytest.raises(ContractError):
        h.observe(h.r.scope,replace(h.q,observed_at=101,observation_id="new"),replace(h.c,observed_at=101),authority=h.obs)
    assert h.rows("SELECT observation_generation,current_observation_id FROM training_account_watermarks")==[(MAX_GENERATION,None)]
    with pytest.raises(ContractError):h.claim(x)


@pytest.mark.parametrize("stage",["reserve","claim"])
def test_process_death_before_commit_rolls_back(h,stage):
    x=h.reserve() if stage=="claim" else None
    ctx=mp.get_context("fork")
    def child():
        h.ledger=h.open()
        orig=h.ledger._receipt
        count=0
        def die(*args):
            nonlocal count
            count+=1
            if stage=="reserve" or count==2: os._exit(18)
            return orig(*args)
        h.ledger._receipt=die
        if stage=="reserve":h.reserve()
        else:h.claim(x)
    proc=ctx.Process(target=child);proc.start();proc.join(10)
    if proc.is_alive():proc.terminate();proc.join();pytest.fail("child timeout")
    assert proc.exitcode==18
    h.ledger=h.open()
    if stage=="reserve":
        for table in ("training_attempts","training_tasks","training_active_locks","training_quota_claims"):
            assert not h.rows("SELECT * FROM "+table)
        assert h.reserve().state=="RESERVED"
    else:
        assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]
        assert h.rows("SELECT dispatch_consumed FROM training_quota_claims")==[(0,)]
        assert h.claim(x).state=="DISPATCH_PENDING"


def test_multiplier_and_two_budgets(h):
    # Fresh fixture account and immutable distinct profile on same store.
    h.now=101
    r,q,c,p=h.inputs(account="account-b",resource="space-b",suffix="-x",hardware="xlarge")
    h.prepare((r,q,c,p))
    x=h.reserve((r,q,c,p))
    assert h.rows("SELECT seconds_reserved,runs_reserved FROM training_quota_claims")==[(240,1)]
    assert h.claim(x,(r,q,c,p)).state=="DISPATCH_PENDING"


# B1.1 independent review regressions. All original 52 cases remain unchanged.
@pytest.mark.parametrize("sql", [
    "DELETE FROM training_active_locks",
    "DELETE FROM training_active_locks WHERE lock_kind='account'",
    "DELETE FROM training_quota_claims",
    "UPDATE training_quota_claims SET seconds_reserved=1",
    "UPDATE training_quota_claims SET settlement_state='RESERVED' WHERE dispatch_consumed=1",
    "UPDATE training_tasks SET current_attempt_id=NULL",
    "UPDATE training_resources SET generation_hi=0 WHERE resource_id='physical-a'",
])
def test_review_r1_reopen_and_t1_deny_incomplete_reservations(h,sql):
    x=h.reserve()
    h.claim(x)
    h.fixture_sql(sql)
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):
        h.open()
    h.now+=1
    second=h.inputs(suffix="-second")
    h.prepare(second)
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):
        h.reserve(second)
    assert h.rows("SELECT state FROM training_attempts")==[("DISPATCH_PENDING",)]


def test_review_r2_real_hot_journal_recovery(h):
    x=h.reserve()
    ctx=mp.get_context("fork")
    def crash():
        db=sqlite3.connect(h.ledger.path)
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA cache_size=3")
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE training_attempts SET request_payload=?",(b'x'*2000000,))
        db.execute("UPDATE training_account_watermarks SET clock_hi=999")
        db.execute("UPDATE training_quota_claims SET seconds_reserved=999")
        db.execute("UPDATE training_active_locks SET generation=999")
        os._exit(23)
    proc=ctx.Process(target=crash)
    proc.start();proc.join(10)
    if proc.is_alive():proc.terminate();proc.join();pytest.fail("child timeout")
    assert proc.exitcode==23
    journal=h.ledger.path.with_name(h.ledger.path.name+"-journal")
    assert journal.read_bytes()[:8]==bytes.fromhex("d9d505f920a163d7")
    # Prove this is a genuine hot journal, not just an empty leftover file.
    with closing(sqlite3.connect(h.ledger.path.as_uri()+"?mode=ro",uri=True)) as db:
        with pytest.raises(sqlite3.OperationalError) as err:
            db.execute("SELECT * FROM training_attempts").fetchall()
        assert err.value.sqlite_errorcode==sqlite3.SQLITE_READONLY_ROLLBACK
    h.ledger=h.open()
    assert h.ledger.read(h.r,authority=h.reader)==x
    assert h.rows("SELECT clock_hi FROM training_account_watermarks")==[(100,)]
    assert h.rows("SELECT seconds_reserved FROM training_quota_claims")==[(120,)]
    assert h.claim(x).state=="DISPATCH_PENDING"


@pytest.mark.parametrize("failure_point",["_eligible","_account"])
def test_review_r3_clock_survives_sqlite_error(h,monkeypatch,failure_point):
    x=h.reserve()
    h.now=120
    def fail(*a): raise sqlite3.OperationalError("isolated injected I/O failure")
    monkeypatch.setattr(h.ledger,failure_point,fail)
    with pytest.raises(ContractError,match="DATABASE_HOLD"):h.claim(x)
    assert h.rows("SELECT clock_hi FROM training_account_watermarks")==[(100,)]
    h.now=100
    h.ledger=h.open()
    with pytest.raises(ContractError,match="CLOCK_REGRESSION"):h.claim(x)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]
    h.now=120
    # Synthetic transaction provably rolled back. No stale clock, no live retry.
    assert h.claim(x).state=="DISPATCH_PENDING"


@pytest.mark.parametrize("prior_reservation",[False,True])
def test_review_r4_real_busy_persists_supersession(h,prior_reservation):
    x=h.reserve() if prior_reservation else None
    h.now=101
    q=replace(h.q,observed_at=101,observation_id="new-negative",remaining_gpu_seconds=0)
    c=replace(h.c,observed_at=101)
    with closing(sqlite3.connect(h.ledger.path)) as db:
        db.execute("BEGIN")
        db.execute("SELECT * FROM training_account_watermarks").fetchall()
        with pytest.raises(ContractError,match="DATABASE_HOLD") as err:
            h.observe(h.r.scope,q,c,authority=h.obs)
        assert err.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
    h.ledger=h.open()
    assert h.rows("SELECT observation_generation,current_observation_id FROM training_account_watermarks")==[(1,h.q.observation_id)]
    with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):
        h.claim(x) if x else h.reserve()
    if x:
        assert h.reserve()==x  # historical receipt is not a new claim
        assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]
    # A same-boundary pair must not resolve the uncertainty.
    with pytest.raises(ContractError,match="OBSERVATION_INVALID_OR_REPLAY"):
        h.observe(h.r.scope,replace(q,remaining_gpu_seconds=300),c,authority=h.obs)
    assert h.rows("SELECT current_observation_id,failed_read_boundary FROM training_account_watermarks")==[(None,101)]
    h.now=102
    q=replace(h.q,observed_at=102,observation_id="fresh")
    c=replace(h.c,observed_at=102)
    h.observe(h.r.scope,q,c,authority=h.obs)
    h.ledger=h.open()
    if x:
        with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"):
            h.claim(x,(h.r,q,c,h.p))
        assert len(h.rows("SELECT * FROM training_active_locks"))==3
    else:
        assert h.reserve((h.r,q,c,h.p)).state=="RESERVED"


def test_review_observer_death_before_commit_leaves_intent(h):
    x=h.reserve()
    h.now=101
    ctx=mp.get_context("fork")
    def child():
        h.ledger=h.open()
        orig=h.ledger._time
        def die(*args):
            orig(*args)
            os._exit(24)
        h.ledger._time=die
        h.observe(h.r.scope,replace(h.q,observed_at=101,observation_id="new"),replace(h.c,observed_at=101),authority=h.obs)
    proc=ctx.Process(target=child);proc.start();proc.join(10)
    if proc.is_alive():proc.terminate();proc.join();pytest.fail("child timeout")
    assert proc.exitcode==24
    h.ledger=h.open()
    with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"): h.claim(x)


@pytest.mark.parametrize("damage",["missing","partial","foreign"])
def test_review_guard_missing_partial_foreign_denied(h,damage):
    x=h.reserve()
    guard=h.ledger.guard_path
    if damage=="missing":guard.unlink()
    elif damage=="partial":
        with guard.open("ab") as stream:stream.write(b'{"truncated"')
    else:
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            other=Harness(Path(d))
            guard.write_bytes(other.ledger.guard_path.read_bytes())
    with pytest.raises(ContractError):h.open()
    with pytest.raises(ContractError):h.claim(x)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_review_guard_contention_authorized_observation_latches_hold(h):
    # v2: contention before admission is NOT_ACCEPTED; no source or clock sample.
    import fcntl
    x=h.reserve()
    before=h.ledger.guard_path.read_bytes()
    calls=h.source_calls
    with h.ledger.guard_path.open("rb") as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        h.now=101
        with pytest.raises(ContractError,match="ADMISSION_GUARD_BUSY"):
            h.observe(h.r.scope,None,None,authority=h.obs)
    assert h.source_calls==calls
    assert h.ledger.guard_path.read_bytes()==before
    h.ledger=h.open()
    assert h.claim(x).state=="DISPATCH_PENDING"

def test_review_unauthorized_observation_does_not_poison_guard(h):
    x=h.reserve()
    before=h.ledger.guard_path.read_bytes()
    with pytest.raises(ContractError,match="UNAUTHORIZED"):
        h.observe(h.r.scope,None,None,authority=h.op)
    assert h.ledger.guard_path.read_bytes()==before
    assert not h.ledger.path.with_name("training-lifecycle-fixture.hold").exists()
    assert h.claim(x).state=="DISPATCH_PENDING"


def test_review_r1_orphan_task_denies_t2(h):
    x=h.reserve()
    h.fixture_sql("INSERT INTO training_tasks VALUES ('orphan','account','zerogpu','space',?,NULL,100)",("a"*64,))
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):h.claim(x)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_review_r4_busy_before_observation_writer_acquired(h):
    x=h.reserve()
    h.now=101
    with closing(sqlite3.connect(h.ledger.path)) as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ContractError,match="DATABASE_HOLD") as err:
            h.observe(h.r.scope,None,None,authority=h.obs)
        assert err.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
    h.ledger=h.open()
    with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):h.claim(x)


def test_review_observer_death_after_commit_before_guard_ack(h):
    x=h.reserve()
    h.now=101
    ctx=mp.get_context("fork")
    def child():
        import training_lifecycle as module
        h.ledger=h.open()
        module._AdmissionGuard.finish_observation=lambda *_:os._exit(25)
        h.observe(h.r.scope,replace(h.q,observed_at=101,observation_id="new"),replace(h.c,observed_at=101),authority=h.obs)
    proc=ctx.Process(target=child);proc.start();proc.join(10)
    if proc.is_alive():proc.terminate();proc.join();pytest.fail("child timeout")
    assert proc.exitcode==25
    h.ledger=h.open()
    assert h.rows("SELECT current_observation_id FROM training_account_watermarks")==[("new",)]
    with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):h.claim(x)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_review_guard_full_clock_permanently_holds(h,monkeypatch):
    import training_lifecycle as module
    x=h.reserve()
    h.now=120
    before=h.ledger.guard_path.read_bytes()
    monkeypatch.setattr(module,"_GUARD_LIMIT",len(before))
    with pytest.raises(ContractError,match="ADMISSION_GUARD_FULL"):h.claim(x)
    h.now=100
    h.ledger=h.open()
    with pytest.raises(ContractError,match="ADMISSION_GUARD_FULL"):h.claim(x)
    assert h.ledger.guard_path.read_bytes()==before
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]

def test_review_guard_write_error_before_clock_persist_holds(h,monkeypatch):
    import training_lifecycle as module
    x=h.reserve()
    h.now=120
    old=module._AdmissionGuard._append
    def fail(self,event):
        if event[0]=="CLOCK_COMMITTED":raise OSError("fixture guard write failure")
        return old(self,event)
    with monkeypatch.context() as m:
        m.setattr(module._AdmissionGuard,"_append",fail)
        with pytest.raises(ContractError,match="ADMISSION_GUARD_HOLD"):h.claim(x)
    h.now=100
    h.ledger=h.open()
    with pytest.raises(ContractError,match="CLOCK_HOLD"):h.claim(x)

def test_review_guard_observation_intent_write_error_holds(h,monkeypatch):
    import training_lifecycle as module
    x=h.reserve()
    h.now=101
    old=module._AdmissionGuard._append
    calls=h.source_calls
    def fail(self,event):
        if event[0]=="OBSERVATION_PENDING":raise OSError("fixture guard write failure")
        return old(self,event)
    with monkeypatch.context() as m:
        m.setattr(module._AdmissionGuard,"_append",fail)
        with pytest.raises(ContractError,match="ADMISSION_GUARD_HOLD"):
            h.observe(h.r.scope,None,None,authority=h.obs)
    assert h.source_calls==calls
    h.ledger=h.open()
    assert h.claim(x).state=="DISPATCH_PENDING"

def test_review_r4_contending_observer_holds_inflight_t2(h,monkeypatch):
    x=h.reserve()
    ctx=mp.get_context("fork")
    entered=ctx.Event()
    finished=ctx.Event()
    def observer():
        assert entered.wait(5)
        h.now=101
        calls=h.source_calls
        try:
            h.observe(h.r.scope,None,None,authority=h.obs)
        except ContractError as e:
            assert str(e)=="ADMISSION_GUARD_BUSY"
        else:
            raise AssertionError("observation unexpectedly acquired guard")
        assert h.source_calls==calls
        finished.set()
    proc=ctx.Process(target=observer)
    proc.start()
    original=h.ledger._receipt
    count=0
    def pause_last(*args):
        nonlocal count
        count+=1
        receipt=original(*args)
        if count==2:
            entered.set()
            assert finished.wait(7)
        return receipt
    monkeypatch.setattr(h.ledger,"_receipt",pause_last)
    try:
        assert h.claim(x).state=="DISPATCH_PENDING"
        proc.join(5)
        assert proc.exitcode==0
        assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(1,)]
        assert h.rows("SELECT dispatch_consumed FROM training_quota_claims")==[(1,)]
        h.ledger=h.open()
        assert h.reserve().state=="UNKNOWN"
    finally:
        if proc.is_alive():proc.terminate();proc.join()
