"""B3D fixture-only accounting and resume. No provider or ML dependencies."""
from contextlib import closing, contextmanager
from dataclasses import replace
from hashlib import sha256
import hmac
import json
import multiprocessing as mp
import os
import secrets
import sqlite3

import pytest

import training_checkpoint as cp
import training_lifecycle as lc
from training_backend import ContractError, digest
from test_training_checkpoint import Fixture, child_exit, deny
from test_training_lifecycle_terminal import TerminalHarness, IndependentFixtureProducer, locks, stop


class SettlementHarness(TerminalHarness):
    def open(self,create=False,**kw):
        if create:
            self.accounting_key=secrets.token_bytes(32)
            self.accounting_other=secrets.token_bytes(32)
            other=next(s for s in self.mapping if s.account_ref=="account-b")
            self.accounting={"accounting-a":(self.accounting_key,tuple(self.mapping)),
                             "accounting-b":(self.accounting_other,(other,))}
        kw.setdefault("settlement_producers",self.accounting)
        return super().open(create=create,**kw)


class ResumeFixture(Fixture):
    def __init__(self,path,hardware="large"):
        self.h=SettlementHarness(path)
        if hardware!="large":
            self.h.r,self.h.q,self.h.c,self.h.p=self.h.inputs(hardware=hardware)
        self.h.prepare()
        self.x=self.h.reserve()
        self.h.claim(self.x)
        self.keys={k:secrets.token_bytes(32) for k in ("producer","readback","inventory","delete")}
        self.profile=self.make_profile(self.h.r,self.h.p)
        self.profiles=(self.profile,)
        self.store=self.open(create=True)
        self.resume=cp.FixtureResumeAdmission(self.store)
        self.root=self.x
        self.checkpoint=None

    def sign_settlement(self,proof,key=None):
        raw=proof.body()
        if key is None:key=self.h.accounting[proof.producer_id][0]
        return replace(proof,evidence_sha256=sha256(raw).hexdigest(),
            signature=hmac.new(key,b"arena-training-settlement-v1\x00"+raw,sha256).hexdigest())

    def terminal(self,x=None,seq=1,state="STOPPED"):
        h=self.h;x=x or self.x
        # A separate synthetic model ends and fences the execution.
        if state=="COMPLETED":h.ledger=h.open()
        producer=IndependentFixtureProducer(h,x);producer.join_and_fence()
        return h.ledger.accept_terminal_fixture(producer.evidence(obs="terminal-"+str(seq),seq=seq,state=state))

    def settlement(self,x=None,seq=1,producer="accounting-a"):
        h=self.h;x=x or self.x
        claim=h.rows("""SELECT q.* FROM training_quota_claims q JOIN training_attempts a ON a.id=q.attempt_id
            WHERE a.lease_id=?""",(x.permit.ref.lease_id,))[0]
        incarnation,td=h.rows("""SELECT e.incarnation,t.receipt_sha256 FROM training_execution_claims e
            JOIN training_terminal_observations t ON t.attempt_id=e.attempt_id WHERE e.attempt_id=?""",(claim[2],))[0]
        q,c=map(json.loads,h.rows("""SELECT quota_payload,cost_payload FROM training_seen_observations
            WHERE account_ref=? AND observation_id=?""",(claim[0],claim[1]))[0])
        proof=lc.SettlementEvidenceV1(h.ledger._store_uuid,producer,"settlement-"+str(seq),seq,h.now,x.permit.ref,
            incarnation,x.permit.request_sha256,h.mapping[x.permit.ref.scope],1,claim[2],claim[1],claim[3],
            sha256(lc._guard_bytes([*claim[:7],"UNCERTAIN"])).hexdigest(),td,q["hardware"],c["plan"],
            claim[4],claim[5],claim[4]-1,1,q["time_resets_at"],q["runs_resets_at"],
            True,True,True,True,0,0,"0"*64,"0"*64)
        return self.sign_settlement(proof)

    def inputs(self,suffix="-resume",advance=True):
        h=self.h
        if advance:h.now+=1
        r=replace(h.r,operation_id="op"+suffix,attempt_id="attempt"+suffix)
        q=replace(h.q,observation_id="observation"+suffix,observed_at=h.now)
        c=replace(h.c,observed_at=h.now,expires_at=h.now+40)
        return r,q,c,h.p

    def ready(self):
        _,self.checkpoint=self.publish()
        self.terminal()
        proof=self.settlement()
        self.h.ledger.accept_settlement_fixture(proof)
        new=self.inputs()
        self.h.prepare(new)
        return new,proof

    def reserve_resume(self,inputs,predecessor=None,checkpoint=None,authority=None):
        r,q,c,p=inputs
        return self.resume.resume_fixture(r,predecessor or self.x.permit.ref,checkpoint or self.checkpoint,
            q,c,p,authority=self.h.op if authority is None else authority)

    def claim_resume(self,inputs,receipt,authority=None):
        return self.resume.claim_fixture(*[inputs[0],receipt.permit,*inputs[1:]],expected_rev=0,
            authority=self.h.op if authority is None else authority)

    def reopen(self):
        self.h.ledger=self.h.open()
        self.store=self.open()
        self.resume=cp.FixtureResumeAdmission(self.store)


@pytest.fixture
def f(tmp_path):
    return ResumeFixture(tmp_path)


def test_cp33_34_41_44_resume_requires_real_settlement_and_fresh_preflight(f):
    h=f.h
    _,f.checkpoint=f.publish()
    f.terminal()
    new=f.inputs()
    h.prepare(new)
    deny(lambda:f.reserve_resume(new),"QUOTA_SETTLEMENT_HOLD")
    proof=f.settlement()
    before=h.rows("SELECT * FROM training_quota_claims")
    receipt=h.ledger.accept_settlement_fixture(proof)
    assert receipt.state=="SETTLED" and receipt.synthetic and not receipt.live_allowed
    assert h.ledger.accept_settlement_fixture(proof)==receipt
    assert h.rows("SELECT * FROM training_quota_claims")==[(*before[0][:7],"SETTLED")]
    deny(lambda:f.reserve_resume(new),"QUOTA_POST_SETTLEMENT_HOLD")
    # Same-second new ID does not meet the post-settlement causal boundary.
    same=f.inputs("-same-second",advance=False)
    deny(lambda:h.prepare(same),"OBSERVATION_INVALID_OR_REPLAY")
    new=f.inputs("-fresh")
    h.prepare(new)
    x=f.reserve_resume(new)
    assert x.state=="RESERVED" and x.permit.operation=="resume"
    assert x.permit.predecessor==f.root.permit.ref
    assert x.permit.checkpoint_sha256==f.checkpoint.manifest_sha256
    assert x.permit.ref.generation==2 and x.permit.ref.lease_id!=f.root.permit.ref.lease_id
    assert f.reserve_resume(new)==x
    assert h.rows("SELECT COUNT(*) FROM training_tasks")==[(1,)]
    assert h.rows("SELECT state FROM training_attempts ORDER BY id")==[("STOPPED",),("RESERVED",)]
    assert len(locks(h))==3
    assert h.rows("SELECT checkpoint_id FROM training_checkpoint_pins")==[(f.checkpoint.checkpoint_id,)]
    deny(lambda:h.ledger.claim_fixture(new[0],x.permit,*new[1:],expected_rev=0,authority=h.op),"RESUME_STORAGE_REQUIRED")
    y=f.claim_resume(new,x)
    assert y.state=="DISPATCH_PENDING" and not y.live_allowed
    assert h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("UNCERTAIN",)]
    assert len(h.rows("SELECT incarnation FROM training_execution_claims"))==2
    deny(lambda:f.claim_resume(new,x),"CLAIM_FENCED")
    f.reopen()
    assert h.ledger.read(new[0],authority=h.reader).state=="UNKNOWN"
    assert h.rows("SELECT checkpoint_id FROM training_checkpoint_pins")==[(f.checkpoint.checkpoint_id,)]
    deny(lambda:stop(h,f.root),"STOP_FENCED")
    assert len(locks(h))==3


@pytest.mark.parametrize("kind",["unknown-producer","other-scope","terminal-key","producer-key","foreign-store",
    "wrong-digest","wrong-signature","bool-seq","wrong-origin"])
def test_cp42_independent_accounting_authentication(f,kind):
    f.terminal();p=f.settlement();h=f.h
    if kind=="unknown-producer":p=f.sign_settlement(replace(p,producer_id="unknown"),h.accounting_key)
    elif kind=="other-scope":p=f.sign_settlement(replace(p,producer_id="accounting-b"))
    elif kind=="terminal-key":p=f.sign_settlement(p,h.keys["terminal-a"])
    elif kind=="producer-key":p=f.sign_settlement(p,f.keys["producer"])
    elif kind=="foreign-store":p=f.sign_settlement(replace(p,store_uuid="f"*32))
    elif kind=="wrong-digest":p=replace(p,evidence_sha256="0"*64)
    elif kind=="wrong-signature":p=replace(p,signature="0"*64)
    elif kind=="bool-seq":p=f.sign_settlement(replace(p,sequence=True))
    else:p=f.sign_settlement(replace(p,origin="LIVE"))
    old=h.ledger.guard_path.read_bytes()
    deny(lambda:h.ledger.accept_settlement_fixture(p),"SETTLEMENT_")
    assert h.ledger.guard_path.read_bytes()==old
    assert h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]


@pytest.mark.parametrize("field,value",[
    ("execution_incarnation","f"*64),("terminal_receipt_sha256","f"*64),("original_claim_sha256","f"*64),
    ("request_sha256","f"*64),("claim_id",2),("quota_observation_id","other"),("observation_generation",2),
    ("resource_id","foreign"),("mapping_rev",2),("hardware","xlarge"),("time_resets_at",999),
    ("runs_resets_at",999),("seconds_reserved",119),("runs_reserved",2),("observed_at",99)])
def test_cp42_exact_terminal_claim_binding(f,field,value):
    f.terminal();p=f.sign_settlement(replace(f.settlement(),**{field:value}))
    deny(lambda:f.h.ledger.accept_settlement_fixture(p),"SETTLEMENT_")
    assert f.h.rows("SELECT * FROM training_settlements")==[]
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]


@pytest.mark.parametrize("field,value",[
    ("final_time",False),("final_runs",False),("no_outstanding_execution",False),("no_outstanding_liability",False),
    ("seconds_charged",121),("runs_charged",2),("overquota_seconds",1),("cost_microusd",1),
    ("seconds_charged",-1),("runs_charged",True),("plan","PRO")])
def test_cp43_no_partial_overrun_paid_or_refund(f,field,value):
    f.terminal();p=f.sign_settlement(replace(f.settlement(),**{field:value}))
    deny(lambda:f.h.ledger.accept_settlement_fixture(p),"SETTLEMENT_EVIDENCE")
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]


def test_cp42_stale_conflicting_replay(f):
    f.terminal();p=f.settlement();h=f.h
    h.now+=31
    deny(lambda:h.ledger.accept_settlement_fixture(p),"SETTLEMENT_STALE")
    p=f.sign_settlement(replace(p,observed_at=h.now))
    receipt=h.ledger.accept_settlement_fixture(p)
    h.now+=31
    assert h.ledger.accept_settlement_fixture(p)==receipt
    deny(lambda:h.ledger.accept_settlement_fixture(f.sign_settlement(replace(p,seconds_charged=0))),"SETTLEMENT_CONFLICT")
    deny(lambda:h.ledger.accept_settlement_fixture(f.sign_settlement(replace(p,observation_id="new-proof",sequence=2,observed_at=h.now))),"SETTLEMENT_FENCED")


def test_cp42_accounting_config_separate_and_pinned(f):
    h=f.h
    wrong={"new-accounting":(h.accounting_key,tuple(h.mapping))}
    deny(lambda:h.open(settlement_producers=wrong),"FIXTURE_SCHEMA_OR_MAPPING")
    colliding={"accounting-a":(h.keys["terminal-a"],tuple(h.mapping))}
    deny(lambda:h.open(settlement_producers=colliding),"SETTLEMENT_CONFIGURATION")
    keys=dict(f.keys);keys["producer"]=h.accounting_key
    deny(lambda:f.open(keys=keys),"CHECKPOINT_CONFIGURATION")


def test_cp34_35_historical_resume_and_changed_binding(f):
    new,_=f.ready();x=f.reserve_resume(new)
    deny(lambda:f.reserve_resume(new,authority=f.h.reader),"UNAUTHORIZED")
    deny(lambda:f.reserve_resume(new,checkpoint=replace(f.checkpoint,revision="f"*32)),"ID_CONFLICT")
    deny(lambda:f.reserve_resume(new,predecessor=replace(f.root.permit.ref,generation=99)),"ID_CONFLICT")
    deny(lambda:f.h.ledger.reserve(*new,authority=f.h.op),"ID_CONFLICT")
    r,q,c,p=f.inputs("-other")
    deny(lambda:f.h.ledger.reserve(r,q,c,p,authority=f.h.op),"TASK_REQUIRES_RESUME")
    assert f.reserve_resume(new)==x


@pytest.mark.parametrize("kind",["wrong-ref","wrong-checkpoint","stale-head","changed-plan","changed-config"])
def test_cp36_37_38_resume_exact_lineage(f,kind):
    if kind=="stale-head":
        _,old=f.publish(1);_,f.checkpoint=f.publish(2)
        f.terminal();f.h.ledger.accept_settlement_fixture(f.settlement())
        new=f.inputs();f.h.prepare(new)
    else:new,_=f.ready()
    r,q,c,p=new
    predecessor=f.root.permit.ref
    checkpoint=f.checkpoint
    if kind=="wrong-ref":predecessor=replace(predecessor,lease_id="other")
    elif kind=="wrong-checkpoint":checkpoint=replace(checkpoint,manifest_sha256="f"*64)
    elif kind=="stale-head":checkpoint=old
    elif kind=="changed-plan":r=replace(r,plan=replace(r.plan,work_seconds=r.plan.work_seconds+1))
    else:r=replace(r,config_sha256="f"*64)
    deny(lambda:f.reserve_resume((r,q,c,p),predecessor=predecessor,checkpoint=checkpoint),"RESUME_")
    assert len(f.h.rows("SELECT * FROM training_attempts"))==1


def test_cp39_final_step_cannot_resume(f):
    _,f.checkpoint=f.publish(3)
    f.terminal();f.h.ledger.accept_settlement_fixture(f.settlement())
    new=f.inputs();f.h.prepare(new)
    deny(lambda:f.reserve_resume(new),"RESUME_CHECKPOINT")


@pytest.mark.parametrize("state",["UNKNOWN","STOPPING","COMPLETED"])
def test_cp40_nonstopped_predecessor_denied(f,state):
    _,f.checkpoint=f.publish()
    if state=="UNKNOWN":f.reopen()
    elif state=="STOPPING":stop(f.h,f.x)
    else:
        f.terminal(state="COMPLETED")
        f.h.ledger.accept_settlement_fixture(f.settlement())
    new=f.inputs();f.h.prepare(new)
    deny(lambda:f.reserve_resume(new),"RESUME_FENCED")


@pytest.mark.parametrize("phase",["before-t1","before-t2"])
def test_cp37_readback_required_at_both_admission_boundaries(f,phase):
    new,_=f.ready()
    x=f.reserve_resume(new) if phase=="before-t2" else None
    target=f.store.root/("r-"+f.checkpoint.revision)/"adapter.bin"
    target.write_bytes(b"x"*target.stat().st_size)
    deny(lambda:f.reserve_resume(new) if x is None else f.claim_resume(new,x),"CHECKPOINT_READBACK")
    if x is not None:
        assert stop(f.h,x).release_allowed
        assert f.h.rows("SELECT * FROM training_checkpoint_pins")==[]
    else:assert len(f.h.rows("SELECT * FROM training_attempts"))==1


def test_cp33_36_46_linear_third_attempt_from_ancestor(f):
    new,p=f.ready();x=f.reserve_resume(new);f.claim_resume(new,x)
    f.terminal(x,seq=2);f.h.ledger.accept_settlement_fixture(f.settlement(x,seq=2))
    assert f.h.rows("SELECT * FROM training_checkpoint_pins")==[]
    next_inputs=f.inputs("-third");f.h.prepare(next_inputs)
    deny(lambda:f.reserve_resume(next_inputs,predecessor=f.root.permit.ref),"RESUME_FENCED")
    z=f.reserve_resume(next_inputs,predecessor=x.permit.ref)
    assert z.permit.ref.generation==3 and z.permit.predecessor==x.permit.ref
    assert z.permit.checkpoint_sha256==f.checkpoint.manifest_sha256
    assert f.reserve_resume(new,predecessor=f.root.permit.ref).state=="STOPPED"
    assert len(locks(f.h))==3
    f.claim_resume(next_inputs,z)
    f.reopen()
    assert f.h.rows("SELECT state FROM training_attempts ORDER BY id")==[("STOPPED",),("STOPPED",),("UNKNOWN",)]
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("SETTLED",),("UNCERTAIN",)]


@pytest.mark.parametrize("damage",["missing-proof","reverted-state","missing-whole-set","rewritten-receipt"])
def test_cp42_settlement_history_loss_denies_admission(f,damage):
    new,p=f.ready();h=f.h
    if damage=="missing-proof":h.fixture_sql("DELETE FROM training_settlements")
    elif damage=="reverted-state":h.fixture_sql("UPDATE training_quota_claims SET settlement_state='UNCERTAIN'")
    elif damage=="missing-whole-set":
        with closing(sqlite3.connect(h.ledger.path)) as db,db:
            db.execute("DELETE FROM training_settlements")
            db.execute("UPDATE training_quota_claims SET settlement_state='UNCERTAIN'")
    else:
        raw=h.rows("SELECT receipt_payload FROM training_settlements")[0][0]
        body=json.loads(raw);body["accepted_at"]+=1
        raw=lc._guard_bytes(body)
        h.fixture_sql("UPDATE training_settlements SET receipt_payload=?,receipt_sha256=?",(raw,sha256(raw).hexdigest()))
    deny(lambda:f.reserve_resume(new),"RESUME_SETTLEMENT_HISTORY|SETTLEMENT_LEDGER")
    deny(h.open,"RESUME_SETTLEMENT_HISTORY|SETTLEMENT_LEDGER")


def test_cp44_post_settlement_freshness_account_wide_alias(f):
    h=f.h;f.terminal()
    h.now+=1
    other=h.inputs(resource="space-alias",suffix="-alias")
    h.prepare(other)
    h.ledger.accept_settlement_fixture(f.settlement())
    deny(lambda:h.reserve(other),"QUOTA_POST_SETTLEMENT_HOLD")
    h.now+=1
    other=h.inputs(resource="space-alias",suffix="-alias-fresh")
    h.prepare(other)
    assert h.reserve(other).state=="RESERVED"


def test_cp45_stop_during_resume_t2_readback(f):
    new,_=f.ready();x=f.reserve_resume(new);h=f.h
    def source(challenge,scan):
        proof=f.source("readback",challenge,scan)
        assert stop(h,x).release_allowed
        return proof
    f.store._readback_source=source
    deny(lambda:f.claim_resume(new,x),"STOP_LATCHED")
    assert h.rows("SELECT state FROM training_attempts ORDER BY id")==[("STOPPED",),("STOPPED",)]
    assert h.rows("SELECT * FROM training_checkpoint_pins")==[]
    assert h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("CANCELLED_UNCONSUMED",)]
    assert locks(h)==[]


def test_cp45_storage_loss_does_not_prevent_resume_stop(f):
    new,_=f.ready();x=f.reserve_resume(new)
    f.store.root.rename(f.store.root.with_name("lost-store"))
    assert stop(f.h,x).release_allowed
    assert locks(f.h)==[] and f.h.rows("SELECT * FROM training_checkpoint_pins")==[]


@pytest.mark.parametrize("phase",["before","after"])
def test_cp42_46_settlement_commit_death(f,phase):
    f.terminal();proof=f.settlement()
    def child():
        old=lc._AdmissionGuard._append
        def append(self,event):
            if phase=="before" and event[0]=="TX_PENDING" and event[2]=="QS_SETTLE":
                old(self,event);os._exit(71)
            if phase=="after" and event[0]=="TX_RESOLVED":os._exit(71)
            return old(self,event)
        lc._AdmissionGuard._append=append
        f.h.ledger.accept_settlement_fixture(proof)
    child_exit(child,71);f.h.ledger=f.h.open()
    if phase=="after":assert f.h.ledger.accept_settlement_fixture(proof).state=="SETTLED"
    else:deny(lambda:f.h.ledger.accept_settlement_fixture(proof),"COMMIT_HOLD")
    new=f.inputs()
    deny(lambda:f.h.prepare(new),"COMMIT_HOLD")
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("SETTLED" if phase=="after" else "UNCERTAIN",)]


@pytest.mark.parametrize("op",["RESUME_T1","RESUME_T2"])
@pytest.mark.parametrize("phase",["before","after"])
def test_cp46_resume_commit_death(f,op,phase):
    new,_=f.ready()
    x=f.reserve_resume(new) if op=="RESUME_T2" else None
    def child():
        old=lc._AdmissionGuard._append
        def append(self,event):
            if phase=="before" and event[0]=="TX_PENDING" and event[2]==op:
                old(self,event);os._exit(72)
            if phase=="after" and event[0]=="TX_RESOLVED":os._exit(72)
            return old(self,event)
        lc._AdmissionGuard._append=append
        f.reserve_resume(new) if x is None else f.claim_resume(new,x)
    child_exit(child,72)
    f.reopen()
    h=f.h
    assert len(h.rows("SELECT * FROM training_tasks"))==1
    expected=("UNKNOWN" if phase=="after" else "RESERVED") if op=="RESUME_T2" else ("RESERVED" if phase=="after" else None)
    if expected is None:
        assert len(h.rows("SELECT * FROM training_attempts"))==1
        deny(lambda:f.reserve_resume(new),"COMMIT_HOLD")
    else:
        hist=h.ledger.read(new[0],authority=h.reader)
        assert hist.state==expected
        assert len(h.rows("SELECT * FROM training_checkpoint_pins"))==1
        assert len(locks(h))==3
        assert stop(h,hist).release_allowed==(expected=="RESERVED")
        assert h.rows("SELECT state FROM training_attempts ORDER BY id")[-1][0]==("STOPPED" if expected=="RESERVED" else "STOPPING")


def test_cp33_39_45_pin_lifetime_historical_payload_can_be_retired(f):
    new,_=f.ready();source=f.checkpoint
    x=f.reserve_resume(new);f.claim_resume(new,x)
    assert json.loads(f.h.rows("SELECT payload FROM training_resume_bindings")[0][0])["next_optimizer_step"]==2
    # The current resumed execution produces newer checkpoints while its
    # source remains protected even after it falls out of the newest two.
    f.x=x
    f.h.r,f.h.q,f.h.c,f.h.p=new
    old,_=f.statement(1,identifier="rollback-step")
    deny(lambda:f.store.reserve_fixture(old),"CHECKPOINT_FENCED|CHECKPOINT_STEP_CONFLICT")
    f.publish(2);f.publish(3)
    deny(lambda:f.store.plan_delete_fixture(source.checkpoint_id),"CHECKPOINT_PROTECTED")
    f.reopen()
    deny(lambda:f.store.plan_delete_fixture(source.checkpoint_id),"CHECKPOINT_PROTECTED")
    assert stop(f.h,x).state=="STOPPING"
    deny(lambda:f.store.plan_delete_fixture(source.checkpoint_id),"CHECKPOINT_PROTECTED")
    # Terminal is independently observed; only its own pin can be released.
    f.terminal(x,seq=2)
    assert not f.h.rows("SELECT * FROM training_checkpoint_pins")
    plan=f.store.plan_delete_fixture(source.checkpoint_id)
    f.store.delete_fixture(f.auth_delete(plan))
    assert f.store.recover_fixture()["checkpoints"][source.checkpoint_id]["state"]=="DELETED"
    assert f.reserve_resume(new,predecessor=f.root.permit.ref,checkpoint=source).state=="STOPPED"
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("UNCERTAIN",)]
    assert not locks(f.h)


def test_cp33_36_44_resume_after_unconsumed_predecessor(f):
    new,_=f.ready();x=f.reserve_resume(new)
    assert stop(f.h,x).release_allowed
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("CANCELLED_UNCONSUMED",)]
    next_inputs=f.inputs("-third")
    f.h.prepare(next_inputs)
    z=f.reserve_resume(next_inputs,predecessor=x.permit.ref)
    assert z.permit.ref.generation==3
    assert z.permit.checkpoint_sha256==f.checkpoint.manifest_sha256
    assert len(f.h.rows("SELECT * FROM training_settlements"))==1
    assert len(f.h.rows("SELECT * FROM training_tasks"))==1
    assert f.claim_resume(next_inputs,z).state=="DISPATCH_PENDING"


def test_cp33_35_45_two_concurrent_resume_t1_only_one(f):
    new,_=f.ready()
    r,q,c,p=new
    other=(replace(r,operation_id="other-resume",attempt_id="other-attempt"),q,c,p)
    ctx=mp.get_context("fork");barrier=ctx.Barrier(2);out=ctx.Queue()
    def writer(inputs):
        barrier.wait(5)
        try:out.put(f.reserve_resume(inputs).state)
        except ContractError as e:out.put(str(e))
    ps=[ctx.Process(target=writer,args=(inputs,)) for inputs in (new,other)]
    for p in ps:p.start()
    try:
        results=[out.get(timeout=8) for _ in ps]
        for p in ps:p.join(5);assert p.exitcode==0
        assert sorted(results)==["RESERVED","RESUME_FENCED"]
        assert len(f.h.rows("SELECT * FROM training_resume_bindings"))==1
        assert len(f.h.rows("SELECT * FROM training_checkpoint_pins"))==1
        assert len(locks(f.h))==3
    finally:
        for p in ps:
            if p.is_alive():p.terminate();p.join()
        out.close()


@pytest.mark.parametrize("event",["stop","retention"])
def test_cp45_multiprocess_stop_and_retention_during_t2_readback(f,event):
    new,_=f.ready();x=f.reserve_resume(new)
    ctx=mp.get_context("fork");entered=ctx.Event();release=ctx.Event();out=ctx.Queue()
    def child():
        def source(challenge,scan):
            proof=f.source("readback",challenge,scan)
            entered.set();assert release.wait(8)
            return proof
        f.store._readback_source=source
        try:out.put(f.claim_resume(new,x).state)
        except ContractError as e:out.put(str(e))
    p=ctx.Process(target=child);p.start()
    try:
        assert entered.wait(4)
        if event=="stop":
            assert stop(f.h,x).release_allowed
        else:
            deny(lambda:f.store.plan_delete_fixture(f.checkpoint.checkpoint_id),"STORAGE_BUSY")
            assert f.h.rows("SELECT checkpoint_id FROM training_checkpoint_pins")==[(f.checkpoint.checkpoint_id,)]
        assert p.is_alive()
        release.set();p.join(5);assert p.exitcode==0
        assert out.get(timeout=2)==("STOP_LATCHED" if event=="stop" else "DISPATCH_PENDING")
        assert len(locks(f.h))==(0 if event=="stop" else 3)
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()
        out.close()


def test_cp42_accounting_producer_sequence_across_attempts(f):
    new,_=f.ready();x=f.reserve_resume(new);f.claim_resume(new,x)
    f.terminal(x,seq=2)
    stale=f.sign_settlement(replace(f.settlement(x,seq=2),sequence=1))
    deny(lambda:f.h.ledger.accept_settlement_fixture(stale),"SETTLEMENT_REPLAY")
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("UNCERTAIN",)]
    f.h.ledger.accept_settlement_fixture(f.settlement(x,seq=2))
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("SETTLED",)]


@pytest.mark.parametrize("kind",["quota","cost"])
def test_cp44_both_source_timestamps_must_follow_settlement(f,kind):
    h=f.h;f.terminal()
    h.now+=1
    h.ledger.accept_settlement_fixture(f.settlement())
    new=f.inputs()
    r,q,c,p=new
    if kind=="quota":q=replace(q,observed_at=h.now-1)
    else:c=replace(c,observed_at=h.now-1)
    deny(lambda:h.prepare((r,q,c,p)),"OBSERVATION_INVALID_OR_REPLAY")
    assert h.rows("SELECT current_observation_id FROM training_account_watermarks WHERE account_ref='account'")==[(None,)]
    newer=f.inputs("-newer")
    h.prepare(newer)
    assert h.rows("SELECT current_observation_id FROM training_account_watermarks WHERE account_ref='account'")==[(newer[1].observation_id,)]


def test_cp44_other_account_not_bound_to_unrelated_settlement(f):
    h=f.h;f.terminal()
    h.ledger.accept_settlement_fixture(f.settlement())
    # Same time on another account is permitted by its own fresh source.
    other=h.inputs(account="account-b",resource="space-b",suffix="-other")
    h.prepare(other)
    assert h.reserve(other).state=="RESERVED"


@pytest.mark.parametrize("damage",["missing-binding","missing-pin","changed-revision","missing-t2-receipt"])
def test_cp37_42_46_resume_metadata_loss_denies_new_claim(f,damage):
    new,_=f.ready();x=f.reserve_resume(new);h=f.h
    if damage=="missing-t2-receipt":
        f.claim_resume(new,x)
        h.fixture_sql("DELETE FROM training_resume_claim_receipts")
    elif damage=="missing-binding":h.fixture_sql("DELETE FROM training_resume_bindings")
    elif damage=="missing-pin":h.fixture_sql("DELETE FROM training_checkpoint_pins")
    else:
        body=json.loads(h.rows("SELECT payload FROM training_resume_bindings")[0][0]);body["revision"]="f"*32
        raw=lc._guard_bytes(body)
        h.fixture_sql("UPDATE training_resume_bindings SET payload=?,sha256=?",(raw,sha256(raw).hexdigest()))
    deny(lambda:f.claim_resume(new,x),"RESUME_SETTLEMENT_HISTORY|STORAGE_LEDGER")
    if damage=="missing-pin":
        assert stop(h,x).release_allowed
    else:
        deny(h.open,"RESUME_SETTLEMENT_HISTORY")


@pytest.mark.parametrize("op",["QS_SETTLE","RESUME_T1","RESUME_T2"])
def test_cp42_46_real_busy_commit_retries_only_after_definite_rollback(f,op):
    if op=="QS_SETTLE":
        f.terminal();proof=f.settlement()
        action=lambda:f.h.ledger.accept_settlement_fixture(proof)
    else:
        new,_=f.ready()
        x=f.reserve_resume(new) if op=="RESUME_T2" else None
        action=lambda:f.reserve_resume(new) if x is None else f.claim_resume(new,x)
    h=f.h
    with closing(sqlite3.connect(h.ledger.path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM training_attempts").fetchall()
        with pytest.raises(ContractError,match="DATABASE_HOLD") as err:action()
        assert err.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
    with h.ledger._guard() as g:
        assert [x[3] for x in g.extension_transactions.values() if x[1]==op]==["ROLLED_BACK"]
    result=action()
    assert result.state=={"QS_SETTLE":"SETTLED","RESUME_T1":"RESERVED","RESUME_T2":"DISPATCH_PENDING"}[op]
    with h.ledger._guard() as g:
        assert [x[3] for x in g.extension_transactions.values() if x[1]==op]==["ROLLED_BACK","COMMITTED"]


@pytest.mark.parametrize("op",["QS_SETTLE","RESUME_T1","RESUME_T2"])
@pytest.mark.parametrize("phase",["before","after"])
def test_cp42_46_ambiguous_commit_never_grants_new_action(f,op,phase,monkeypatch):
    if op=="QS_SETTLE":
        f.terminal();proof=f.settlement()
        action=lambda:f.h.ledger.accept_settlement_fixture(proof)
    else:
        new,_=f.ready()
        x=f.reserve_resume(new) if op=="RESUME_T2" else None
        action=lambda:f.reserve_resume(new) if x is None else f.claim_resume(new,x)
    real=sqlite3.connect
    class Fault(sqlite3.Connection):
        def commit(self):
            if phase=="after":super().commit()
            raise sqlite3.OperationalError("isolated ambiguous extension COMMIT")
    with monkeypatch.context() as mm:
        mm.setattr(sqlite3,"connect",lambda *a,**kw:real(*a,**kw,factory=Fault))
        deny(action,"DATABASE_HOLD")
    f.reopen();h=f.h
    with h.ledger._guard() as g:
        assert g.tx_pending is not None and [x[3] for x in g.extension_transactions.values() if x[1]==op]==[None]
    if op=="QS_SETTLE" and phase=="after":
        assert h.ledger.accept_settlement_fixture(proof).state=="SETTLED"
    elif op=="RESUME_T1" and phase=="after":
        assert f.reserve_resume(new).state=="RESERVED"
    elif op=="RESUME_T2" and phase=="after":
        deny(lambda:f.claim_resume(new,x),"CLAIM_FENCED")
    else:
        if op=="QS_SETTLE":deny(lambda:h.ledger.accept_settlement_fixture(proof),"COMMIT_HOLD")
        elif op=="RESUME_T1":deny(lambda:f.reserve_resume(new),"COMMIT_HOLD")
        else:deny(lambda:f.claim_resume(new,x),"COMMIT_HOLD")
    newer=f.inputs("-after-hold")
    deny(lambda:h.prepare(newer),"COMMIT_HOLD")
    if op=="RESUME_T2" or op=="RESUME_T1" and phase=="after":
        receipt=h.ledger.read(new[0],authority=h.reader)
        stop(h,receipt)


def test_cp42_settlement_cannot_precede_terminal(f):
    h=f.h
    claim=h.rows("SELECT * FROM training_quota_claims")[0]
    inc=h.rows("SELECT incarnation FROM training_execution_claims")[0][0]
    proof=lc.SettlementEvidenceV1(h.ledger._store_uuid,"accounting-a","settlement-preterminal",1,h.now,f.x.permit.ref,
        inc,f.x.permit.request_sha256,h.mapping[f.x.permit.ref.scope],1,claim[2],claim[1],claim[3],
        sha256(lc._guard_bytes(claim)).hexdigest(),"0"*64,h.q.hardware,h.c.plan,
        claim[4],claim[5],claim[4],1,h.q.time_resets_at,h.q.runs_resets_at,True,True,True,True,0,0,"0"*64,"0"*64)
    deny(lambda:h.ledger.accept_settlement_fixture(f.sign_settlement(proof)),"SETTLEMENT_BINDING")
    assert h.rows("SELECT * FROM training_settlements")==[]
    assert len(locks(h))==3
    assert h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]


def test_cp41_44_pending_observation_cannot_qualify_post_settlement(f):
    h=f.h
    _,f.checkpoint=f.publish()
    f.terminal()
    new=f.inputs("-failed")
    old=h.ledger._source
    def unavailable(scope):
        raise ContractError("FIXTURE_SOURCE_UNAVAILABLE")
    h.ledger._source=unavailable
    deny(lambda:h.prepare(new),"OBSERVATION_SOURCE")
    h.ledger._source=old
    h.ledger.accept_settlement_fixture(f.settlement())
    with h.ledger._guard() as g:
        assert h.r.account_ref in g.pending
    deny(lambda:f.reserve_resume(new),"OBSERVATION_UNCERTAIN")
    fresh=f.inputs("-new-ticket")
    def recovered(scope):
        # AD05/R7: recovery sample is a strict lower bound.
        h.now+=1
        h.pair=(replace(fresh[1],observed_at=h.now),
                replace(fresh[2],observed_at=h.now,expires_at=h.now+40))
        return h.pair
    h.ledger._source=recovered
    h.prepare(fresh)
    h.ledger._source=old
    fresh=(fresh[0],*h.pair,fresh[3])
    assert f.reserve_resume(fresh).state=="RESERVED"


def test_cp42_46_whole_resume_t1_metadata_loss_is_not_new_reservation(f):
    new,_=f.ready();x=f.reserve_resume(new);h=f.h
    aid=h.rows("SELECT id FROM training_attempts WHERE lease_id=?",(x.permit.ref.lease_id,))[0][0]
    old=h.rows("SELECT id FROM training_attempts WHERE lease_id=?",(f.root.permit.ref.lease_id,))[0][0]
    with closing(sqlite3.connect(h.ledger.path)) as db,db:
        db.execute("UPDATE training_tasks SET current_attempt_id=?",(old,))
        for table in ("training_checkpoint_pins","training_active_locks","training_quota_claims","training_resume_bindings"):
            db.execute("DELETE FROM "+table+" WHERE attempt_id=?",(aid,))
        db.execute("DELETE FROM training_attempts WHERE id=?",(aid,))
    deny(lambda:f.reserve_resume(new),"RESUME_SETTLEMENT_HISTORY")
    deny(h.open,"RESUME_SETTLEMENT_HISTORY")


def test_cp34_45_historical_stop_terminal_and_settlement_do_not_touch_new_attempt(f):
    _,f.checkpoint=f.publish()
    h=f.h;old=f.root
    stop_receipt=stop(h,old)
    producer=IndependentFixtureProducer(h,old);producer.join_and_fence()
    terminal=producer.evidence()
    terminal_receipt=h.ledger.accept_terminal_fixture(terminal)
    settlement=f.settlement(old)
    settlement_receipt=h.ledger.accept_settlement_fixture(settlement)
    new=f.inputs()
    h.prepare(new)
    x=f.reserve_resume(new)
    f.claim_resume(new,x)
    before=f.snapshot()
    assert h.ledger.accept_terminal_fixture(terminal)==terminal_receipt
    assert h.ledger.accept_settlement_fixture(settlement)==settlement_receipt
    assert stop(h,old)==stop_receipt
    assert f.snapshot()==before
    assert len(locks(h))==3


def test_cp37_45_unavailable_checkpoint_profile_does_not_prevent_stop(f):
    new,_=f.ready();x=f.reserve_resume(new)
    f.h.fixture_sql("DELETE FROM training_fixture_profiles")
    deny(lambda:f.claim_resume(new,x),"CHECKPOINT_PROFILE")
    assert stop(f.h,x).release_allowed
    assert locks(f.h)==[]


def test_cp42_48_accounting_key_not_in_persisted_evidence(f):
    f.ready()
    h=f.h
    for table in ("training_settlements","training_resume_bindings"):
        for row in h.rows("SELECT * FROM "+table):
            assert h.accounting_key.hex() not in repr(row)
    for name in (lc._IDENTITY_NAME,lc._GUARD_NAME):
        raw=(h.path/name).read_bytes()
        assert h.accounting_key not in raw and h.accounting_key.hex().encode() not in raw


@pytest.mark.parametrize("kind",["model","tokenizer","dataset","scope","runtime-profile","missing-profile"])
def test_cp38_exact_model_tokenizer_dataset_scope_profile(f,kind):
    new,_=f.ready();r,q,c,p=new
    if kind=="model":r=replace(r,model=replace(r.model,revision="d"*40))
    elif kind=="tokenizer":r=replace(r,tokenizer=replace(r.tokenizer,manifest_sha256="d"*64))
    elif kind=="dataset":r=replace(r,dataset=replace(r.dataset,split="test"))
    elif kind=="scope":r=replace(r,resource_ref="space-alias")
    elif kind=="runtime-profile":p=replace(p,max_optimizer_steps=4)
    else:p=None
    deny(lambda:f.reserve_resume((r,q,c,p)),"RESUME_|INVALID_REQUEST")
    assert len(f.h.rows("SELECT * FROM training_attempts"))==1


def test_cp43_charged_xlarge_seconds_not_work_seconds(tmp_path):
    f=ResumeFixture(tmp_path,hardware="xlarge")
    f.terminal()
    proof=f.settlement()
    assert proof.seconds_reserved==240
    bad=f.sign_settlement(replace(proof,seconds_reserved=120,seconds_charged=120))
    deny(lambda:f.h.ledger.accept_settlement_fixture(bad),"SETTLEMENT_BINDING")
    before=f.h.rows("SELECT * FROM training_quota_claims")[0]
    f.h.ledger.accept_settlement_fixture(proof)
    assert f.h.rows("SELECT * FROM training_quota_claims")==[(*before[:7],"SETTLED")]
