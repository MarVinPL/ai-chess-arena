"""B2D: trusted synthetic producer, authenticated terminal facts, no runtime."""
from contextlib import contextmanager, closing
from dataclasses import replace
from hashlib import sha256
import hmac
import multiprocessing as mp
import os
import secrets
import sqlite3

import pytest

import training_lifecycle as m
from training_backend import ContractError
from test_training_lifecycle import Harness


class TerminalHarness(Harness):
    def open(self,create=False,**kw):
        if create:
            # Two independent scopes share one synthetic canonical resource.
            b=next(s for s in self.mapping if s.account_ref=="account-b")
            self.mapping[b]="physical-a"
            self.keys={"terminal-a":secrets.token_bytes(32),"terminal-b":secrets.token_bytes(32)}
            self.producers={"terminal-a":(self.keys["terminal-a"],tuple(self.mapping)),
                            "terminal-b":(self.keys["terminal-b"],(b,))}
        kw.setdefault("terminal_producers",self.producers)
        return super().open(create=create,**kw)


@pytest.fixture
def h(tmp_path):
    a=TerminalHarness(tmp_path)
    a.prepare()
    return a


def locks(h):
    return h.rows("SELECT * FROM training_active_locks ORDER BY lock_kind")


def stop(h,x,identifier="stop-a"):
    return h.ledger.control().stop_fixture(x.permit.ref,x.permit.request_sha256,identifier,authority=h.stop)


def snapshot(h):
    return tuple(tuple(h.rows("SELECT * FROM "+table)) for table in (
        "training_attempts","training_active_locks","training_quota_claims",
        "training_stop_intents","training_recovery_receipts","training_execution_claims","training_terminal_observations"))


def sign(h,proof,key=None):
    """Test-only fault injection / producer signing; never called by ledger."""
    key=h.keys[proof.producer_id] if key is None else key
    body=proof.body()
    return replace(proof,evidence_sha256=sha256(body).hexdigest(),
                   signature=hmac.new(key,b"arena-training-terminal-v1\x00"+body,sha256).hexdigest())


class IndependentFixtureProducer:
    """Independent model: observes one already-issued synthetic execution.

    The test controls this model, not the coordinator. No physical/provider
    observation is claimed. Evidence is not issued until joined and fenced.
    """
    def __init__(self,h,x,producer="terminal-a"):
        self.h=h
        self.x=x
        self.producer=producer
        rows=h.rows("""SELECT e.incarnation,e.claimed_at,a.resource_id FROM training_execution_claims e
                       JOIN training_attempts a ON a.id=e.attempt_id WHERE a.lease_id=?""",(x.permit.ref.lease_id,))
        assert len(rows)==1
        self.incarnation,self.claimed_at,self.resource=rows[0]
        self.running=True
        self.joined=False
        self.fenced=False

    def join_and_fence(self):
        self.running=False
        self.joined=True
        self.fenced=True

    def evidence(self,obs="terminal-observation-a",seq=1,state="STOPPED"):
        assert not self.running and self.joined and self.fenced
        h,x=self.h,self.x
        rev=h.rows("SELECT state_rev FROM training_attempts WHERE lease_id=?",(x.permit.ref.lease_id,))[0][0]
        proof=m.TerminalEvidenceV1(h.ledger._store_uuid,self.producer,obs,x.permit.ref,
            x.permit.request_sha256,self.resource,1,self.incarnation,seq,h.now,rev,state,
            not self.running,self.joined,self.fenced,"0"*64,"0"*64)
        return sign(h,proof)


def issued(h,*,recovered=False,latched=False):
    x=h.reserve()
    h.claim(x)
    if recovered:h.ledger=h.open()
    if latched:stop(h,x)
    producer=IndependentFixtureProducer(h,x)
    producer.join_and_fence()
    return x,producer


def deny(h,proof,code):
    before=snapshot(h)
    with pytest.raises(ContractError,match=code):
        h.ledger.accept_terminal_fixture(proof)
    assert snapshot(h)==before


def child_exit(target,code):
    p=mp.get_context("fork").Process(target=target)
    p.start()
    try:
        p.join(10)
        assert p.exitcode==code
    finally:
        if p.is_alive():p.terminate();p.join()


@pytest.mark.parametrize("kind",["unknown-producer","other-scope","wrong-key","foreign-store","unsigned"])
def test_st25_26_terminal_authentication(h,kind):
    x,producer=issued(h)
    p=producer.evidence()
    if kind=="unknown-producer":p=sign(h,replace(p,producer_id="unknown"),h.keys["terminal-a"])
    elif kind=="other-scope":p=sign(h,replace(p,producer_id="terminal-b"))
    elif kind=="wrong-key":p=sign(h,p,h.keys["terminal-b"])
    elif kind=="foreign-store":p=sign(h,replace(p,store_uuid="f"*32))
    else:p=replace(p,signature="0"*64)
    before=h.ledger.guard_path.read_bytes()
    deny(h,p,"TERMINAL_UNAUTHORIZED|TERMINAL_SIGNATURE")
    assert h.ledger.guard_path.read_bytes()==before


@pytest.mark.parametrize("kind",["digest","signature","mutated-body","origin","boolean-schema","boolean-sequence"])
def test_st26_canonical_strict_evidence(h,kind):
    x,producer=issued(h)
    p=producer.evidence()
    if kind=="digest":p=replace(p,evidence_sha256="f"*64)
    elif kind=="signature":p=replace(p,signature="f"*64)
    elif kind=="mutated-body":p=replace(p,observed_at=p.observed_at+1)
    elif kind=="origin":p=sign(h,replace(p,origin="LIVE"))
    elif kind=="boolean-schema":p=sign(h,replace(p,schema=True))
    else:p=sign(h,replace(p,sequence=True))
    deny(h,p,"TERMINAL_DIGEST|TERMINAL_SIGNATURE|TERMINAL_EVIDENCE")


@pytest.mark.parametrize("field,value",[("task_id","other-task"),("operation_id","other-op"),("attempt_id","other-attempt"),
    ("lease_id","other-lease"),("generation",2)])
def test_st27_exact_attempt_ref(h,field,value):
    x,producer=issued(h)
    p=producer.evidence()
    deny(h,sign(h,replace(p,ref=replace(p.ref,**{field:value}))),"TERMINAL_BINDING")


@pytest.mark.parametrize("field,value",[("resource_id","physical-b"),("request_sha256","b"*64),
    ("execution_incarnation","b"*64),("expected_rev",2)])
def test_st27_28_exact_execution_binding(h,field,value):
    x,producer=issued(h)
    p=producer.evidence()
    deny(h,sign(h,replace(p,**{field:value})),"TERMINAL_BINDING")


def test_st28_incarnation_is_created_atomically_by_claim(h):
    x=h.reserve()
    assert h.rows("SELECT * FROM training_execution_claims")==[]
    h.claim(x)
    rows=h.rows("SELECT incarnation,claimed_at,nonce FROM training_execution_claims")
    assert len(rows)==1
    incarnation,claimed_at,nonce=rows[0]
    assert m._hex(nonce,64) and claimed_at==h.now
    assert incarnation==m._incarnation(h.ledger._store_uuid,x.permit.ref,x.permit.request_sha256,h.now,nonce)
    h.ledger=h.open()
    assert h.rows("SELECT incarnation,claimed_at,nonce FROM training_execution_claims")==rows
    h.fixture_sql("DELETE FROM training_execution_claims")
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):h.open()
    assert len(locks(h))==3


@pytest.mark.parametrize("age,accepted",[(-1,False),(0,True),(30,True),(31,False)])
def test_st30_freshness_exact_boundaries(h,age,accepted):
    x,producer=issued(h)
    h.now=101
    p=producer.evidence()
    h.now=101+age
    if accepted:
        r=h.ledger.accept_terminal_fixture(p)
        assert r.release_allowed and not r.live_allowed
    else:deny(h,p,"TERMINAL_STALE")


def test_st30_evidence_cannot_precede_claim(h):
    x=h.reserve()
    h.now=101
    h.claim(x)
    producer=IndependentFixtureProducer(h,x);producer.join_and_fence()
    p=sign(h,replace(producer.evidence(),observed_at=100))
    deny(h,p,"TERMINAL_STALE")


def test_st30_clock_hold_blocks_new_terminal_not_stop(h):
    x,producer=issued(h)
    p=producer.evidence()
    h.ledger._clock=lambda:None
    deny(h,p,"CLOCK_HOLD")
    h.ledger=h.open()
    # Independent STOP cannot sample admission clock or remove its barrier.
    before=h.ledger.guard_path.read_bytes()
    r=stop(h,x)
    assert r.state=="STOPPING" and not r.release_allowed
    assert h.ledger.guard_path.read_bytes()==before
    deny(h,producer.evidence(),"CLOCK_HOLD")


@pytest.mark.parametrize("field",["execution_ended","joined","restart_fenced"])
def test_st31_signed_ack_without_complete_proof_is_denied(h,field):
    x,producer=issued(h,latched=True)
    p=sign(h,replace(producer.evidence(),**{field:False}))
    deny(h,p,"TERMINAL_EVIDENCE")
    assert len(locks(h))==3


def test_st31_producer_does_not_issue_before_join_and_fence(h):
    x=h.reserve();h.claim(x)
    producer=IndependentFixtureProducer(h,x)
    with pytest.raises(AssertionError):producer.evidence()
    producer.running=False
    producer.joined=True
    with pytest.raises(AssertionError):producer.evidence()
    assert len(locks(h))==3


@pytest.mark.parametrize("recovered",[False,True])
def test_st32_stop_dominates_completed(h,recovered):
    x,producer=issued(h,recovered=recovered,latched=True)
    deny(h,producer.evidence(state="COMPLETED"),"TERMINAL_FENCED")
    assert h.ledger.read(h.r,authority=h.reader).state=="STOPPING"
    assert h.ledger.accept_terminal_fixture(producer.evidence()).state=="STOPPED"
    assert locks(h)==[]


def test_st32_pending_cannot_complete_without_recovery(h):
    x,producer=issued(h)
    deny(h,producer.evidence(state="COMPLETED"),"TERMINAL_FENCED")
    h.ledger=h.open()
    r=h.ledger.accept_terminal_fixture(producer.evidence(state="COMPLETED"))
    assert r.state=="COMPLETED" and r.state_rev==3 and locks(h)==[]


@pytest.mark.parametrize("recovered,latched,state",[(False,False,"STOPPED"),(True,False,"COMPLETED"),
    (True,False,"STOPPED"),(False,True,"STOPPED"),(True,True,"STOPPED")])
def test_st34_terminal_release_and_history(h,recovered,latched,state):
    x,producer=issued(h,recovered=recovered,latched=latched)
    p=producer.evidence(state=state)
    quota=h.rows("SELECT * FROM training_quota_claims")
    receipts=h.rows("SELECT * FROM training_stop_intents")
    recovery=h.rows("SELECT * FROM training_recovery_receipts")
    r=h.ledger.accept_terminal_fixture(p)
    assert r.state==state and r.state_rev==p.expected_rev+1 and r.release_allowed and r.synthetic and not r.live_allowed
    assert locks(h)==[]
    assert h.rows("SELECT * FROM training_quota_claims")==quota
    assert h.rows("SELECT * FROM training_stop_intents")==receipts
    assert h.rows("SELECT * FROM training_recovery_receipts")==recovery
    assert h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims")==[(1,"UNCERTAIN")]
    h.now+=100
    h.ledger=h.open()
    assert h.ledger.accept_terminal_fixture(p)==r
    assert h.ledger.read(h.r,authority=h.reader).state==state
    assert h.ledger.control().recover_fixture(authority=h.recovery)==0
    if latched:assert stop(h,x).state=="STOPPING"  # original historical ACK
    else:
        with pytest.raises(ContractError,match="STOP_FENCED"):stop(h,x)
    deny(h,sign(h,replace(p,sequence=2)),"TERMINAL_CONFLICT")


def test_st34_actual_writer_rollback_on_busy(h):
    x,producer=issued(h)
    p=producer.evidence()
    before=snapshot(h)
    with closing(sqlite3.connect(h.ledger.path)) as db:
        db.execute("BEGIN")
        db.execute("SELECT * FROM training_attempts").fetchall()
        with pytest.raises(ContractError,match="DATABASE_HOLD") as err:h.ledger.accept_terminal_fixture(p)
        assert err.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
    assert snapshot(h)==before
    assert h.ledger.accept_terminal_fixture(p).release_allowed


@pytest.mark.parametrize("stage",["before","after"])
def test_st35_36_terminal_death_at_commit(h,stage):
    x,producer=issued(h,latched=True)
    p=producer.evidence()
    before=snapshot(h)
    def child():
        old=m._AdmissionGuard._append
        def append(self,event):
            if stage=="before" and event[0]=="TX_PENDING":
                old(self,event);os._exit(91)
            if stage=="after" and event[0]=="TX_RESOLVED":os._exit(91)
            return old(self,event)
        m._AdmissionGuard._append=append
        h.ledger.accept_terminal_fixture(p)
    child_exit(child,91)
    h.ledger=h.open()
    if stage=="before":
        assert snapshot(h)==before
        deny(h,p,"COMMIT_HOLD")
        assert stop(h,x).state=="STOPPING"
    else:
        assert locks(h)==[]
        assert h.ledger.accept_terminal_fixture(p).state=="STOPPED"
        assert h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims")==[(1,"UNCERTAIN")]
    assert len(h.rows("SELECT * FROM training_terminal_observations"))==(1 if stage=="after" else 0)


def test_st29_37_38_history_replay_no_new_release_or_quota_refund(h):
    x,producer=issued(h,recovered=True)
    p=producer.evidence(seq=2,state="COMPLETED")
    receipt=h.ledger.accept_terminal_fixture(p)
    h.now=101
    same=h.inputs(suffix="-same")
    h.prepare(same)
    with pytest.raises(ContractError,match="QUOTA_SETTLEMENT_HOLD"):h.reserve(same)
    other=h.inputs(account="account-b",resource="space-b",suffix="-other")
    h.prepare(other)
    y=h.reserve(other)
    assert y.permit.ref.generation>x.permit.ref.generation
    h.claim(y,other)
    before=snapshot(h)
    assert h.ledger.accept_terminal_fixture(p)==receipt
    assert snapshot(h)==before
    second=IndependentFixtureProducer(h,y)
    second.join_and_fence()
    deny(h,second.evidence(obs="new-terminal",seq=1),"TERMINAL_REPLAY")
    deny(h,second.evidence(obs=p.observation_id,seq=3),"TERMINAL_CONFLICT")
    assert h.ledger.accept_terminal_fixture(second.evidence(obs="new-terminal",seq=3)).release_allowed
    assert locks(h)==[]
    assert h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims ORDER BY attempt_id")==[(1,"UNCERTAIN"),(1,"UNCERTAIN")]


@pytest.mark.parametrize("damage",["missing-proof","bad-hash","bad-signature","missing-execution"])
def test_st26_37_historical_terminal_integrity(h,damage):
    x,producer=issued(h)
    p=producer.evidence()
    h.ledger.accept_terminal_fixture(p)
    if damage=="missing-proof":h.fixture_sql("DELETE FROM training_terminal_observations")
    elif damage=="bad-hash":h.fixture_sql("UPDATE training_terminal_observations SET sha256=?",("f"*64,))
    elif damage=="bad-signature":
        raw=m._guard_bytes(m.asdict(replace(p,signature="f"*64)))
        h.fixture_sql("UPDATE training_terminal_observations SET payload=?,sha256=?",(raw,sha256(raw).hexdigest()))
    else:h.fixture_sql("DELETE FROM training_execution_claims")
    with pytest.raises(ContractError):h.open()
    with pytest.raises(ContractError):h.ledger.accept_terminal_fixture(p)


def test_st25_producer_key_and_scope_pinned_on_reopen(h):
    x,producer=issued(h)
    p=producer.evidence()
    bad=dict(h.producers);bad["terminal-a"]=(secrets.token_bytes(32),tuple(h.mapping))
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):h.open(terminal_producers=bad)
    bad=dict(h.producers);bad["terminal-a"]=(h.keys["terminal-a"],(h.r.scope,))
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):h.open(terminal_producers=bad)
    assert h.ledger.accept_terminal_fixture(p).release_allowed


@pytest.mark.parametrize("order",["terminal-first","stop-first"])
def test_st32_34_real_t3_t4_writer_serialization(h,order):
    x,producer=issued(h,recovered=True)
    p=producer.evidence(state="COMPLETED")
    ctx=mp.get_context("fork")
    entered=ctx.Event();release=ctx.Event();out=ctx.Queue()
    def child():
        if order=="terminal-first":
            original=m._AdmissionGuard.commit_action
            def pause(self,*args):
                assert args[2]=="T3"
                entered.set();assert release.wait(8)
                return original(self,*args)
            m._AdmissionGuard.commit_action=pause
            out.put(h.ledger.accept_terminal_fixture(p).state)
        else:
            original=m.FixtureStopRecovery._connection
            @contextmanager
            def pause(self,*args,**kw):
                with original(self,*args,**kw) as db:
                    yield db
                    if args[0]=="rw":
                        entered.set();assert release.wait(8)
            m.FixtureStopRecovery._connection=pause
            out.put(stop(h,x).state)
    proc=ctx.Process(target=child);proc.start()
    try:
        assert entered.wait(5)
        with pytest.raises(ContractError,match="DATABASE_HOLD"):
            stop(h,x) if order=="terminal-first" else h.ledger.accept_terminal_fixture(p)
        assert len(locks(h))==3
        release.set();proc.join(5);assert proc.exitcode==0
        assert out.get(timeout=2)==("COMPLETED" if order=="terminal-first" else "STOPPING")
        h.ledger=h.open()
        if order=="terminal-first":
            assert locks(h)==[]
            with pytest.raises(ContractError,match="STOP_FENCED"):stop(h,x)
            assert h.ledger.accept_terminal_fixture(p).state=="COMPLETED"
        else:
            deny(h,p,"TERMINAL_BINDING")
            deny(h,producer.evidence(state="COMPLETED"),"TERMINAL_FENCED")
            assert h.ledger.accept_terminal_fixture(producer.evidence()).state=="STOPPED"
        assert locks(h)==[]
    finally:
        release.set()
        if proc.is_alive():proc.terminate();proc.join()
        out.close()


def test_st28_unclaimed_attempt_cannot_accept_even_signed_terminal(h):
    x=h.reserve()
    proof=m.TerminalEvidenceV1(h.ledger._store_uuid,"terminal-a","forged",x.permit.ref,
        x.permit.request_sha256,"physical-a",1,"a"*64,1,h.now,1,"STOPPED",
        True,True,True,"0"*64,"0"*64)
    deny(h,sign(h,proof),"TERMINAL_BINDING")
    assert len(locks(h))==3 and not h.rows("SELECT * FROM training_execution_claims")


def test_st30_commit_hold_blocks_new_terminal_but_not_stop(h):
    x=h.reserve()
    def child():
        old=m._AdmissionGuard._append
        def append(self,event):
            if event[0]=="TX_RESOLVED":os._exit(92)
            return old(self,event)
        m._AdmissionGuard._append=append
        h.claim(x)
    child_exit(child,92)
    h.ledger=h.open()
    producer=IndependentFixtureProducer(h,x);producer.join_and_fence()
    deny(h,producer.evidence(),"COMMIT_HOLD")
    j=h.ledger.guard_path.read_bytes()
    assert stop(h,x).state=="STOPPING" and len(locks(h))==3
    assert h.ledger.guard_path.read_bytes()==j
    deny(h,producer.evidence(),"COMMIT_HOLD")


def test_st29_producer_sequences_independent(h):
    x,producer=issued(h)
    assert h.ledger.accept_terminal_fixture(producer.evidence(seq=12)).release_allowed
    h.now=101
    inputs=h.inputs(account="account-b",resource="space-b",suffix="-other")
    h.prepare(inputs)
    y=h.reserve(inputs);h.claim(y,inputs)
    other=IndependentFixtureProducer(h,y,producer="terminal-b")
    other.join_and_fence()
    assert h.ledger.accept_terminal_fixture(other.evidence(obs="other-terminal",seq=1)).release_allowed
    assert h.rows("SELECT producer_id,sequence FROM training_terminal_observations ORDER BY id")==[("terminal-a",12),("terminal-b",1)]


@pytest.mark.parametrize("field,value",[("mapping_rev",2),("mapping_rev",True),("joined",1),("expected_rev",True)])
def test_st26_exact_types_and_mapping_revision(h,field,value):
    x,producer=issued(h)
    deny(h,sign(h,replace(producer.evidence(),**{field:value})),"TERMINAL_EVIDENCE")


def test_st35_rejected_release_rolls_back_proof_and_terminal(h,monkeypatch):
    x,producer=issued(h,latched=True)
    p=producer.evidence()
    original=h.ledger._check_reservations
    count=0
    def fail(db):
        nonlocal count
        count+=1
        original(db)
        if count==2:raise ContractError("INJECTED_AFTER_RELEASE")
    with monkeypatch.context() as mm:
        mm.setattr(h.ledger,"_check_reservations",fail)
        deny(h,p,"INJECTED_AFTER_RELEASE")
    assert len(locks(h))==3 and h.ledger.read(h.r,authority=h.reader).state=="STOPPING"
    assert h.ledger.accept_terminal_fixture(p).release_allowed


@pytest.mark.parametrize("damage",["time","receipt-hash","receipt-payload"])
def test_st26_36_immutable_terminal_receipt(h,damage):
    x,producer=issued(h)
    p=producer.evidence()
    h.ledger.accept_terminal_fixture(p)
    if damage=="time":h.fixture_sql("UPDATE training_terminal_observations SET accepted_at=accepted_at+1")
    elif damage=="receipt-hash":h.fixture_sql("UPDATE training_terminal_observations SET receipt_sha256=?",("f"*64,))
    else:h.fixture_sql("UPDATE training_terminal_observations SET receipt_payload=x'00'")
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):h.open()
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):h.ledger.accept_terminal_fixture(p)


@pytest.mark.parametrize("stage",["before","after"])
def test_st35_36_ambiguous_sqlite_commit(h,monkeypatch,stage):
    x,producer=issued(h,latched=True)
    p=producer.evidence()
    before=snapshot(h)
    real=sqlite3.connect
    class Fault(sqlite3.Connection):
        def commit(self):
            if stage=="after":super().commit()
            raise sqlite3.OperationalError("isolated ambiguous T3 result")
    def connect(*args,**kwargs):return real(*args,**kwargs,factory=Fault)
    with monkeypatch.context() as mm:
        mm.setattr(sqlite3,"connect",connect)
        with pytest.raises(ContractError,match="DATABASE_HOLD"):h.ledger.accept_terminal_fixture(p)
    h.ledger=h.open()
    if stage=="before":
        assert snapshot(h)==before
        deny(h,p,"COMMIT_HOLD")
    else:
        r=h.ledger.accept_terminal_fixture(p)
        assert r.state=="STOPPED" and locks(h)==[]
        assert h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims")==[(1,"UNCERTAIN")]


def test_st30_pending_quota_observation_not_cleared_by_terminal(h):
    x,producer=issued(h)
    h.now=101
    def child():
        h.ledger._source=lambda scope:os._exit(93)
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    child_exit(child,93)
    h.ledger=h.open()
    p=producer.evidence()
    assert h.ledger.accept_terminal_fixture(p).state=="STOPPED"
    with h.ledger._guard() as guard:assert h.r.account_ref in guard.pending
    assert h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims")==[(1,"UNCERTAIN")]


def test_st28_preclaim_guessed_incarnation_never_authorizes_later_release(h):
    x=h.reserve()
    guessed=m._incarnation(h.ledger._store_uuid,x.permit.ref,x.permit.request_sha256,h.now,"0"*64)
    proof=m.TerminalEvidenceV1(h.ledger._store_uuid,"terminal-a","preclaim",x.permit.ref,
        x.permit.request_sha256,"physical-a",1,guessed,1,h.now,1,"STOPPED",
        True,True,True,"0"*64,"0"*64)
    proof=sign(h,proof)
    h.claim(x)
    assert h.rows("SELECT incarnation FROM training_execution_claims")!=[(guessed,)]
    deny(h,proof,"TERMINAL_BINDING")
    assert len(locks(h))==3
