"""Admission v2 acceptance probes; no provider, production DB or training."""
from contextlib import closing, contextmanager
from dataclasses import replace
import fcntl
import json
import multiprocessing as mp
import os
import sqlite3

import pytest

import training_lifecycle as m
from training_backend import ContractError
from test_training_lifecycle import Harness


@pytest.fixture
def h(tmp_path):
    a=Harness(tmp_path)
    a.prepare()
    return a


def records(h):
    return [json.loads(line)[0] for line in h.ledger.guard_path.read_bytes().splitlines()]


def child_exit(target,code):
    p=mp.get_context("fork").Process(target=target)
    p.start()
    try:
        p.join(12)
        assert p.exitcode==code
    finally:
        if p.is_alive():p.terminate();p.join()


def test_at01_06_timeout_dies_before_acceptance(h):
    x=h.reserve()
    ctx=mp.get_context("fork")
    called=ctx.Event()
    def observer():
        h.ledger._source=lambda scope:called.set()
        try:h.ledger.observe_fixture(h.r.scope,authority=h.obs)
        except ContractError as e:
            assert str(e)=="ADMISSION_GUARD_BUSY"
            os._exit(41)
        raise AssertionError("unexpected acceptance")
    before=h.ledger.guard_path.read_bytes()
    with h.ledger.guard_path.open("rb") as fd:
        fcntl.flock(fd,fcntl.LOCK_EX)
        child_exit(observer,41)
    assert not called.is_set()
    assert h.ledger.guard_path.read_bytes()==before
    h.ledger=h.open()
    assert h.claim(x).state=="DISPATCH_PENDING"


@pytest.mark.parametrize("stage",["before-ticket","after-ticket","during-read"])
def test_at02_03_06_crash_acceptance_boundary(h,stage):
    x=h.reserve()
    def observer():
        h.now=101
        old=m._AdmissionGuard._append
        def append(self,event):
            if event[0]=="OBSERVATION_PENDING":
                if stage=="before-ticket":os._exit(42)
                old(self,event)
                if stage=="after-ticket":os._exit(42)
                return
            return old(self,event)
        m._AdmissionGuard._append=append
        h.ledger._source=lambda scope:os._exit(42)
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    child_exit(observer,42)
    h.now=101
    h.ledger=h.open()
    if stage=="before-ticket":
        assert h.claim(x).state=="DISPATCH_PENDING"
    else:
        with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):h.claim(x)
        assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_at04_28_only_configured_post_ticket_source(h):
    h.now=101
    before=h.ledger.guard_path.read_bytes()
    with pytest.raises(TypeError):h.ledger.observe_fixture(h.r.scope,h.q,h.c,authority=h.obs)
    assert h.ledger.guard_path.read_bytes()==before
    def source(scope):
        assert scope==h.r.scope
        assert records(h)[-1][1]=="OBSERVATION_PENDING"
        # Separate SQLite writer can acquire: source holds arbiter, not DB writer.
        with closing(sqlite3.connect(h.ledger.path,timeout=.1)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
        with h.ledger.guard_path.open("rb") as fd:
            with pytest.raises(BlockingIOError):fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(ContractError,match="ARBITER_REENTRY"):
            h.ledger.read(h.r,authority=h.reader)
        return replace(h.q,observed_at=101,observation_id="post-ticket"),replace(h.c,observed_at=101)
    h.ledger=h.open(source=source)
    h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    assert h.rows("SELECT current_observation_id FROM training_account_watermarks")==[("post-ticket",)]


@pytest.mark.parametrize("kind",["coroutine","generator","async-generator"])
def test_at28_async_reader_configuration_rejected(h,kind):
    async def coroutine(scope):return h.pair
    def generator(scope):yield h.pair
    async def async_generator(scope):yield h.pair
    with pytest.raises(ContractError,match="FIXTURE_CONFIGURATION"):
        h.open(source={"coroutine":coroutine,"generator":generator,"async-generator":async_generator}[kind])


def test_at07_09_observer_after_last_check_before_commit(h,monkeypatch):
    x=h.reserve()
    ctx=mp.get_context("fork")
    entered=ctx.Event();finished=ctx.Event();called=ctx.Event()
    def observer():
        assert entered.wait(5)
        h.ledger._source=lambda scope:called.set()
        try:h.ledger.observe_fixture(h.r.scope,authority=h.obs)
        except ContractError as e:assert str(e)=="ADMISSION_GUARD_BUSY"
        else:raise AssertionError("unexpected acceptance")
        finished.set()
    p=ctx.Process(target=observer);p.start()
    old=h.ledger._timed
    @contextmanager
    def paused(*args):
        with old(*args) as now:yield now
        entered.set()
        assert finished.wait(7)
    monkeypatch.setattr(h.ledger,"_timed",paused)
    try:
        assert h.claim(x).state=="DISPATCH_PENDING"
        p.join(5);assert p.exitcode==0
        assert not called.is_set()
        assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(1,)]
        assert h.rows("SELECT dispatch_consumed FROM training_quota_claims")==[(1,)]
    finally:
        if p.is_alive():p.terminate();p.join()
    h.now=101
    h.observe(h.r.scope,replace(h.q,observed_at=101,observation_id="later"),replace(h.c,observed_at=101),authority=h.obs)
    assert h.ledger.read(h.r,authority=h.reader).state=="DISPATCH_PENDING"
    h.ledger=h.open()
    with pytest.raises(ContractError,match="CLAIM_FENCED"):h.claim(x)


def test_at10_two_observers_serialized(h):
    ctx=mp.get_context("fork")
    entered=ctx.Event();release=ctx.Event();started=ctx.Event()
    queue=ctx.Queue()
    def reader(index):
        h.now=101+index
        def source(scope):
            queue.put((index,"begin"))
            if index==0:
                entered.set();assert release.wait(5)
            queue.put((index,"end"))
            return replace(h.q,observed_at=h.now,observation_id="pair"+str(index)),replace(h.c,observed_at=h.now)
        h.ledger._source=source
        if index:started.set()
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    ps=[ctx.Process(target=reader,args=(i,)) for i in range(2)]
    ps[0].start()
    try:
        assert entered.wait(5)
        ps[1].start();assert started.wait(5)
        release.set()
        out=[queue.get(timeout=8) for _ in range(4)]
        for p in ps:p.join(5);assert p.exitcode==0
        assert out==[(0,"begin"),(0,"end"),(1,"begin"),(1,"end")]
        assert h.rows("SELECT current_observation_id FROM training_account_watermarks")==[("pair1",)]
    finally:
        release.set()
        for p in ps:
            if p.pid and p.is_alive():p.terminate();p.join()
        queue.close()


@pytest.mark.parametrize("after_write",[False,True])
def test_at18_25_failed_ticket_fsync(h,monkeypatch,after_write):
    x=h.reserve()
    h.now=101
    calls=h.source_calls
    old=m._AdmissionGuard._append
    def append(self,event):
        if event[0]!="OBSERVATION_PENDING":return old(self,event)
        if not after_write:raise OSError("injected before write")
        with monkeypatch.context() as mm:
            def fail(fd):raise OSError("injected fsync")
            mm.setattr(os,"fsync",fail)
            return old(self,event)
    with monkeypatch.context() as mm:
        mm.setattr(m._AdmissionGuard,"_append",append)
        with pytest.raises(ContractError,match="ADMISSION_GUARD_HOLD"):
            h.observe(h.r.scope,None,None,authority=h.obs)
    assert h.source_calls==calls
    h.ledger=h.open()
    if after_write:
        with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):h.claim(x)
    else:
        assert h.claim(x).state=="DISPATCH_PENDING"


def test_at19_partial_ticket_write(h,monkeypatch):
    x=h.reserve()
    h.now=101
    old=m._AdmissionGuard._append
    original=os.write
    def append(self,event):
        if event[0]!="OBSERVATION_PENDING":return old(self,event)
        with monkeypatch.context() as mm:
            mm.setattr(os,"write",lambda fd,raw:original(fd,raw[:len(raw)//2]))
            return old(self,event)
    calls=h.source_calls
    with monkeypatch.context() as mm:
        mm.setattr(m._AdmissionGuard,"_append",append)
        with pytest.raises(ContractError):h.observe(h.r.scope,None,None,authority=h.obs)
    assert h.source_calls==calls
    with pytest.raises(ContractError):h.open()
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


@pytest.mark.parametrize("damage",["missing","digest","payload","orphan","pointer"])
def test_at05_26_cross_receipt_fencing(h,damage):
    x=h.reserve()
    if damage=="missing":h.fixture_sql("DELETE FROM training_observation_receipts")
    elif damage=="digest":h.fixture_sql("UPDATE training_observation_receipts SET sha256=?",("f"*64,))
    elif damage=="payload":h.fixture_sql("UPDATE training_observation_receipts SET payload=x'00'")
    elif damage=="orphan":h.fixture_sql("INSERT INTO training_observation_receipts SELECT ticket+1000,payload,sha256 FROM training_observation_receipts")
    else:h.fixture_sql("UPDATE training_account_watermarks SET current_observation_id='other'")
    with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.open()
    with pytest.raises(ContractError):h.claim(x)


@pytest.mark.parametrize("stale",["none","quota","cost"])
def test_at27_orphan_ticket_recovery_fresh_pair(h,stale):
    x=h.reserve()
    def observer():
        h.now=101
        h.ledger._source=lambda scope:os._exit(43)
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    child_exit(observer,43)
    h.now=102
    def source(scope):
        h.now=103
        return replace(h.q,observed_at=102 if stale=="quota" else 103,observation_id="recovery"),replace(h.c,observed_at=102 if stale=="cost" else 103)
    h.ledger=h.open(source=source)
    if stale=="none":h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    else:
        with pytest.raises(ContractError,match="OBSERVATION_INVALID_OR_REPLAY"):h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    assert h.rows("SELECT current_observation_id FROM training_account_watermarks")==[("recovery" if stale=="none" else None,)]
    assert h.rows("SELECT failed_read_boundary FROM training_account_watermarks")[0][0]>=102
    h.ledger=h.open()
    with pytest.raises(ContractError):h.claim(x)


@pytest.mark.parametrize("stage",["before-sample","after-sample","after-clock-sync"])
def test_at16_29_clock_death(h,stage):
    x=h.reserve()
    def child():
        h.now=120
        old=m._AdmissionGuard._append
        def append(self,event):
            if event[0]=="CLOCK_PENDING" and stage=="before-sample":
                old(self,event);os._exit(44)
            if event[0]=="CLOCK_COMMITTED":
                if stage=="after-sample":os._exit(44)
                old(self,event);os._exit(44)
            return old(self,event)
        m._AdmissionGuard._append=append
        h.claim(x)
    child_exit(child,44)
    h.now=100
    h.ledger=h.open()
    with pytest.raises(ContractError,match="CLOCK_REGRESSION" if stage=="after-clock-sync" else "CLOCK_HOLD"):h.claim(x)


@pytest.mark.parametrize("value",[None,True,-1,2**53])
def test_at29_invalid_clock_holds(h,value):
    x=h.reserve()
    h.ledger=h.open(clock=lambda:value)
    with pytest.raises(ContractError,match="CLOCK_HOLD"):h.claim(x)
    h.ledger=h.open()
    with pytest.raises(ContractError,match="CLOCK_HOLD"):h.claim(x)


def test_at30_real_capacity_budget(h):
    x=h.reserve()
    # Populate valid records only; actual 1 MiB cap, not a restored test limit.
    with h.ledger._guard() as guard:
        while True:
            try:guard.ensure(4)
            except ContractError as e:
                assert str(e)=="ADMISSION_GUARD_FULL";break
            guard.sample(h.r.account_ref,lambda:100)
        assert h.ledger.guard_path.stat().st_size>m._GUARD_LIMIT-4*guard.RECORD_MAX
    before=h.ledger.guard_path.read_bytes()
    h.ledger=h.open(clock=lambda:pytest.fail("clock sampled without completion budget"))
    with pytest.raises(ContractError,match="ADMISSION_GUARD_FULL"):h.claim(x)
    with pytest.raises(ContractError,match="ADMISSION_GUARD_FULL"):h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    assert h.ledger.guard_path.read_bytes()==before


@pytest.mark.parametrize("damage",["guard-replaced","uuid","legacy"])
def test_at31_store_identity(h,damage):
    if damage=="guard-replaced":
        data=h.ledger.guard_path.read_bytes()
        new=h.ledger.guard_path.with_suffix(".replacement")
        new.write_bytes(data);new.chmod(0o600);new.replace(h.ledger.guard_path)
    elif damage=="uuid":h.fixture_sql("UPDATE training_schema SET store_uuid=?",("a"*32,))
    else:h.fixture_sql("PRAGMA user_version=1")
    with pytest.raises(ContractError):h.open()


@pytest.mark.parametrize("op",["T1","T2"])
def test_at32_real_claim_commit_busy(h,op):
    x=h.reserve() if op=="T2" else None
    h.now=120
    with closing(sqlite3.connect(h.ledger.path)) as db:
        db.execute("BEGIN")
        db.execute("SELECT * FROM training_attempts").fetchall()
        with pytest.raises(ContractError,match="DATABASE_HOLD") as err:
            h.claim(x) if x else h.reserve()
        assert err.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
    h.ledger=h.open()
    assert records(h)[-1][1]=="TX_RESOLVED" and records(h)[-1][-1]=="ROLLED_BACK"
    h.now=100
    with pytest.raises(ContractError,match="CLOCK_REGRESSION"):h.claim(x) if x else h.reserve()
    h.now=120
    assert (h.claim(x) if x else h.reserve()).state==("DISPATCH_PENDING" if x else "RESERVED")


@pytest.mark.parametrize("stage",["before-commit","after-commit"])
def test_at14_32_ambiguous_commit_process_death(h,stage):
    x=h.reserve()
    def child():
        old=m._AdmissionGuard._append
        def append(self,event):
            if stage=="before-commit" and event[0]=="TX_PENDING":
                old(self,event);os._exit(45)
            if stage=="after-commit" and event[0]=="TX_RESOLVED":os._exit(45)
            return old(self,event)
        m._AdmissionGuard._append=append
        h.claim(x)
    child_exit(child,45)
    h.ledger=h.open()
    expected=1 if stage=="after-commit" else 0
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(expected,)]
    assert h.rows("SELECT dispatch_consumed FROM training_quota_claims")==[(expected,)]
    with pytest.raises(ContractError,match="COMMIT_HOLD"):h.claim(x)
    assert h.ledger.read(h.r,authority=h.reader).state==("DISPATCH_PENDING" if expected else "RESERVED")


def test_at33_delayed_commit_historical_only(h,monkeypatch):
    x=h.reserve()
    old=m._AdmissionGuard.commit_action
    def delayed(self,*args):
        h.now=131
        return old(self,*args)
    monkeypatch.setattr(m._AdmissionGuard,"commit_action",delayed)
    r=h.claim(x)
    assert r.state=="DISPATCH_PENDING" and r.synthetic and not r.live_allowed
    with pytest.raises(ContractError,match="CLAIM_FENCED"):h.claim(x)


def test_at35_negative_outcome_ack_loss(h,monkeypatch):
    x=h.reserve()
    h.now=101
    def fail(*args):raise OSError("ack lost")
    with monkeypatch.context() as mm:
        mm.setattr(m._AdmissionGuard,"finish_observation",fail)
        with pytest.raises(ContractError,match="ADMISSION_GUARD_HOLD"):
            h.observe(h.r.scope,None,None,authority=h.obs)
    h.ledger=h.open()
    assert h.rows("SELECT current_observation_id FROM training_account_watermarks")==[(None,)]
    with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):h.claim(x)


def test_at23_36_unauthorized_under_contention(h):
    x=h.reserve()
    before=h.ledger.guard_path.read_bytes()
    calls=h.source_calls
    with h.ledger.guard_path.open("rb") as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        with pytest.raises(ContractError,match="UNAUTHORIZED"):h.ledger.observe_fixture(h.r.scope,authority=h.op)
    assert h.source_calls==calls
    assert h.ledger.guard_path.read_bytes()==before
    assert h.claim(x).state=="DISPATCH_PENDING"


def test_at05_obsolete_and_cross_scope_completion(h):
    x=h.reserve()
    h.now=101
    with h.ledger._guard() as guard:
        guard.ensure(6)
        now=guard.sample(h.r.account_ref,lambda:101)
        old=guard.begin_observation(h.ledger._scope_key(h.r.scope),now)
    h.now=102
    with h.ledger._guard() as guard:
        guard.ensure(6)
        now=guard.sample(h.r.account_ref,lambda:102)
        new=guard.begin_observation(h.ledger._scope_key(h.r.scope),now)
        assert new!=old
        before=h.ledger.guard_path.read_bytes()
        for account,ref in [(h.r.account_ref,old),("account-b",new),(h.r.account_ref,True)]:
            with pytest.raises(ContractError,match="OBSERVATION_TICKET_FENCED"):
                guard.finish_observation(account,ref,None,"a"*64)
        assert h.ledger.guard_path.read_bytes()==before
    h.ledger=h.open()
    with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):h.claim(x)


@pytest.mark.parametrize("event",["OBSERVATION_COMMITTED","TX_RESOLVED"])
def test_at25_32_terminal_fsync_failure_requires_recovery_sync(h,monkeypatch,event):
    x=h.reserve()
    h.now=101
    old=m._AdmissionGuard._append
    def append(self,record):
        if record[0]!=event:return old(self,record)
        with monkeypatch.context() as mm:
            def fail(fd):raise OSError("injected terminal fsync")
            mm.setattr(os,"fsync",fail)
            return old(self,record)
    with monkeypatch.context() as mm:
        mm.setattr(m._AdmissionGuard,"_append",append)
        with pytest.raises(ContractError,match="ADMISSION_GUARD_HOLD"):
            if event=="TX_RESOLVED":h.claim(x)
            else:h.observe(h.r.scope,replace(h.q,observed_at=101,observation_id="new"),replace(h.c,observed_at=101),authority=h.obs)
    assert records(h)[-1][1]==event
    # A cached full terminal record cannot authorize admission while sync fails.
    with monkeypatch.context() as mm:
        def fail(fd):raise OSError("recovery sync failed")
        mm.setattr(os,"fsync",fail)
        with pytest.raises(ContractError,match="ADMISSION_GUARD_HOLD"):h.open()
    h.ledger=h.open()
    with pytest.raises(ContractError,match="CLAIM_FENCED" if event=="TX_RESOLVED" else "OBSERVATION_SUPERSEDED"):h.claim(x)


def test_at30_pending_budget_not_used_by_unrelated_work(h):
    x=h.reserve()
    with h.ledger._guard() as guard:
        guard.ensure(6)
        now=guard.sample(h.r.account_ref,lambda:101)
        guard.begin_observation(h.ledger._scope_key(h.r.scope),now)
        while True:
            try:guard.ensure(6)
            except ContractError as e:
                assert str(e)=="ADMISSION_GUARD_FULL";break
            guard.sample("account-b",lambda:101)
    h.now=101
    before=h.ledger.guard_path.read_bytes()
    h.ledger=h.open(clock=lambda:pytest.fail("unreserved sample"))
    r,q,c,p=h.inputs(account="account-b",resource="space-b",suffix="-b")
    with pytest.raises(ContractError,match="ADMISSION_GUARD_FULL"):
        h.ledger.observe_fixture(r.scope,authority=h.obs)
    assert h.ledger.guard_path.read_bytes()==before


@pytest.mark.parametrize("boundary,now,allowed",[
    ("age",131,True),("age",132,False),
    ("reset",129,True),("reset",130,False),
    ("cost",129,True),("cost",130,False),
])
def test_at33_exact_freshness_boundaries(h,boundary,now,allowed):
    h.now=101
    q=replace(h.q,observed_at=101,observation_id="new",time_resets_at=130 if boundary=="reset" else None)
    c=replace(h.c,observed_at=101,expires_at=130 if boundary=="cost" else 141)
    h.observe(h.r.scope,q,c,authority=h.obs)
    x=h.reserve((h.r,q,c,h.p))
    h.now=now
    if allowed:assert not h.claim(x,(h.r,q,c,h.p)).live_allowed
    else:
        with pytest.raises(ContractError,match="PERMIT_EXPIRED"):h.claim(x,(h.r,q,c,h.p))
        assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_at25_process_death_before_ticket_fsync(h):
    x=h.reserve()
    ctx=mp.get_context("fork")
    called=ctx.Event()
    def observer():
        h.now=101
        h.ledger._source=lambda scope:called.set()
        old=m._AdmissionGuard._append
        def append(self,event):
            if event[0]=="OBSERVATION_PENDING":
                os.fsync=lambda fd:os._exit(46)
            return old(self,event)
        m._AdmissionGuard._append=append
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    child_exit(observer,46)
    assert not called.is_set()
    # Process death, not physical power loss. A complete visible pending
    # record is conservatively adopted only after recovery synchronization.
    assert records(h)[-1][1]=="OBSERVATION_PENDING"
    h.now=101
    h.ledger=h.open()
    with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):h.claim(x)


def test_at34_unrelated_account_eligible_while_other_observation_pending(h):
    def observer():
        h.now=101
        h.ledger._source=lambda scope:os._exit(47)
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    child_exit(observer,47)
    h.now=102
    h.ledger=h.open()
    r,q,c,p=h.inputs(account="account-b",resource="space-b",suffix="-b")
    h.prepare((r,q,c,p))
    with pytest.raises(ContractError,match="OBSERVATION_UNCERTAIN"):h.reserve()
    x=h.reserve((r,q,c,p))
    assert h.claim(x,(r,q,c,p)).state=="DISPATCH_PENDING"
    assert h.rows("SELECT account_ref FROM training_attempts")==[("account-b",)]


def test_at05_cross_scope_ticket_cannot_write_receipt(h):
    h.now=101
    with h.ledger._guard() as guard:
        guard.ensure(6)
        now=guard.sample(h.r.account_ref,lambda:101)
        ticket=guard.begin_observation(h.ledger._scope_key(h.r.scope),now)
        r,q,c,p=h.inputs(account="account-b",resource="space-b",suffix="-b")
        before=h.rows("SELECT * FROM training_observation_receipts")
        with pytest.raises(ContractError,match="OBSERVATION_TICKET_FENCED"):
            h.ledger._observe_transaction(r.scope,q,c,guard,now,ticket)
        assert h.rows("SELECT * FROM training_observation_receipts")==before


def test_at08_10_source_holds_arbiter_until_observation_commit(h):
    x=h.reserve()
    ctx=mp.get_context("fork")
    entered=ctx.Event()
    release=ctx.Event()
    def observer():
        h.now=101
        def source(scope):
            entered.set()
            assert release.wait(7)
            return replace(h.q,observed_at=101,observation_id="new"),replace(h.c,observed_at=101)
        h.ledger._source=source
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    p=ctx.Process(target=observer);p.start()
    try:
        assert entered.wait(5)
        h.now=101
        with pytest.raises(ContractError,match="ADMISSION_GUARD_BUSY"):h.claim(x)
        assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]
        release.set()
        p.join(5);assert p.exitcode==0
        h.ledger=h.open()
        with pytest.raises(ContractError,match="OBSERVATION_SUPERSEDED"):h.claim(x)
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()


# B1.3: R7 / AT26-AT27. Preserve all original 53 cases above.
def _r7_lost_ack(h,monkeypatch,negative=True):
    h.now+=1
    def fail(*args):raise OSError("isolated lost ACK")
    with monkeypatch.context() as mm:
        mm.setattr(m._AdmissionGuard,"finish_observation",fail)
        with pytest.raises(ContractError,match="ADMISSION_GUARD_HOLD"):
            if negative:h.observe(h.r.scope,None,None,authority=h.obs)
            else:
                h.observe(h.r.scope,replace(h.q,observed_at=h.now,observation_id="lost-positive"),
                          replace(h.c,observed_at=h.now),authority=h.obs)
    ticket,payload,rd=h.rows("SELECT ticket,payload,sha256 FROM training_observation_receipts ORDER BY ticket DESC LIMIT 1")[0]
    assert json.loads(payload)["error"]==("REJECTED" if negative else None)
    return ticket,payload,rd


def _r7_recover(h,observation_id):
    h.now+=1
    def source(scope):
        assert scope==h.r.scope
        h.now+=1
        return replace(h.q,observed_at=h.now,observation_id=observation_id),replace(h.c,observed_at=h.now)
    h.ledger=h.open(source=source)
    h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    return h.r,replace(h.q,observed_at=h.now,observation_id=observation_id),replace(h.c,observed_at=h.now),h.p


@pytest.mark.parametrize("negative",[False,True])
def test_at26_27_r7_supersession_binds_unacknowledged_outcome(h,monkeypatch,negative):
    ticket,payload,rd=_r7_lost_ack(h,monkeypatch,negative)
    inputs=_r7_recover(h,"recovered")
    binding=next(event for event in records(h) if type(event) is list and event[1]=="OBSERVATION_PENDING" and event[7]==ticket)
    assert binding[-1]==["OBSERVATION_REJECTED" if negative else "OBSERVATION_COMMITTED",rd]
    h.ledger=h.open()
    assert h.rows("SELECT ticket,payload,sha256 FROM training_observation_receipts WHERE ticket=?",(ticket,))==[(ticket,payload,rd)]
    generations=[json.loads(b)["state"][0] for b, in h.rows("SELECT payload FROM training_observation_receipts ORDER BY ticket")]
    assert generations==[1,2,3]
    assert h.claim(h.reserve(inputs),inputs).state=="DISPATCH_PENDING"


@pytest.mark.parametrize("damage",["missing","rehashed","generation-gap"])
@pytest.mark.parametrize("phase",["before-supersession","after-supersession"])
def test_at26_r7_lost_ack_history_damage_denies(h,monkeypatch,damage,phase):
    ticket,payload,rd=_r7_lost_ack(h,monkeypatch)
    inputs=_r7_recover(h,"recovered") if phase=="after-supersession" else None
    if damage=="missing":
        h.fixture_sql("DELETE FROM training_observation_receipts WHERE ticket=?",(ticket,))
    else:
        body=json.loads(payload)
        if damage=="rehashed":
            # A changed historical rejection with a recomputed hash. Before
            # supersession the DB watermark still binds it; afterwards the
            # successor's durable predecessor commitment binds it.
            body["state"][6]-=1
        else:body["state"][0]+=1
        changed=m._guard_bytes(body)
        h.fixture_sql("UPDATE training_observation_receipts SET payload=?,sha256=? WHERE ticket=?",
                      (changed,m.sha256(changed).hexdigest(),ticket))
    before=h.ledger.guard_path.read_bytes()
    with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.open()
    if inputs:
        with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.reserve(inputs)
    else:
        with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):
            h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    assert h.ledger.guard_path.read_bytes()==before
    assert h.rows("SELECT * FROM training_attempts")==[]


def test_at26_r7_claim_denied_after_historical_loss(h,monkeypatch):
    ticket,_,_=_r7_lost_ack(h,monkeypatch)
    inputs=_r7_recover(h,"recovered")
    x=h.reserve(inputs)
    h.fixture_sql("DELETE FROM training_observation_receipts WHERE ticket=?",(ticket,))
    with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.claim(x,inputs)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]
    assert h.rows("SELECT dispatch_consumed FROM training_quota_claims")==[(0,)]
    assert len(h.rows("SELECT * FROM training_active_locks"))==3


def test_at27_r7_explicit_absent_predecessor_and_late_receipt(h):
    h.now=101
    def die(scope):os._exit(61)
    def observer():
        h.ledger._source=die
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    child_exit(observer,61)
    pending=records(h)[-1]
    assert pending[1]=="OBSERVATION_PENDING"
    ticket=pending[0]
    assert not h.rows("SELECT * FROM training_observation_receipts WHERE ticket=?",(ticket,))
    inputs=_r7_recover(h,"recovered")
    binding=next(event for event in records(h) if type(event) is list and event[1]=="OBSERVATION_PENDING" and event[7]==ticket)
    assert binding[-1] is None
    assert [json.loads(b)["state"][0] for b, in h.rows("SELECT payload FROM training_observation_receipts ORDER BY ticket")]==[1,2]
    h.ledger=h.open()
    assert h.reserve(inputs).state=="RESERVED"
    # A late receipt for a conclusively absent predecessor is inconsistent.
    # This is isolated fault injection, not a supported completion API.
    with h.ledger._guard() as guard:accepted=guard.tickets[ticket]
    body={"ticket":ticket,"acceptance":accepted[3],"scope":accepted[0],
          "state":[2,None,None,None,100,100,101],"error":"REJECTED"}
    payload=m._guard_bytes(body)
    h.fixture_sql("INSERT INTO training_observation_receipts VALUES (?,?,?)",(ticket,payload,m.sha256(payload).hexdigest()))
    with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.open()


def test_at27_r7_successor_death_preserves_predecessor_commitment(h,monkeypatch):
    ticket,_,rd=_r7_lost_ack(h,monkeypatch)
    h.now+=1
    def observer():
        h.ledger._source=lambda scope:os._exit(62)
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    child_exit(observer,62)
    pending=records(h)[-1]
    assert pending[1]=="OBSERVATION_PENDING" and pending[7]==ticket
    assert pending[-1]==["OBSERVATION_REJECTED",rd]
    h.ledger=h.open()
    h.fixture_sql("DELETE FROM training_observation_receipts WHERE ticket=?",(ticket,))
    with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.open()


def test_at27_r7_multiple_supersessions_keep_all_history(h,monkeypatch):
    first,_,rd=_r7_lost_ack(h,monkeypatch)
    # First replacement also commits a rejection with lost ACK.
    h.now+=1
    def fail(*args):raise OSError("second lost ACK")
    with monkeypatch.context() as mm:
        mm.setattr(m._AdmissionGuard,"finish_observation",fail)
        with pytest.raises(ContractError,match="ADMISSION_GUARD_HOLD"):
            h.observe(h.r.scope,None,None,authority=h.obs)
    second,_,rd2=h.rows("SELECT ticket,payload,sha256 FROM training_observation_receipts ORDER BY ticket DESC LIMIT 1")[0]
    inputs=_r7_recover(h,"third-recovery")
    bindings={e[7]:e[-1] for e in records(h) if type(e) is list and e[1]=="OBSERVATION_PENDING"}
    assert bindings[first]==["OBSERVATION_REJECTED",rd]
    assert bindings[second]==["OBSERVATION_REJECTED",rd2]
    assert [json.loads(b)["state"][0] for b, in h.rows("SELECT payload FROM training_observation_receipts ORDER BY ticket")]==[1,2,3,4]
    h.ledger=h.open()
    assert h.reserve(inputs).state=="RESERVED"
    h.fixture_sql("DELETE FROM training_observation_receipts WHERE ticket=?",(first,))
    with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.open()


def test_at26_r7_generation_continuity_is_per_account(h):
    h.now=101
    other=h.inputs(account="account-b",resource="space-b",suffix="-b")
    h.prepare(other)
    h.now=102
    h.observe(h.r.scope,replace(h.q,observed_at=102,observation_id="next"),replace(h.c,observed_at=102),authority=h.obs)
    h.ledger=h.open()
    rows=[(json.loads(b)["scope"][0],json.loads(b)["state"][0]) for b, in h.rows("SELECT payload FROM training_observation_receipts ORDER BY ticket")]
    assert rows==[("account",1),("account-b",1),("account",2)]


def test_at26_r7_artificial_saturation_cannot_hide_generation_gap(h):
    x=h.reserve()
    h.fixture_sql("UPDATE training_account_watermarks SET observation_generation=?",(m.MAX_GENERATION,))
    h.now=101
    with pytest.raises(ContractError):
        h.observe(h.r.scope,replace(h.q,observed_at=101,observation_id="saturated"),replace(h.c,observed_at=101),authority=h.obs)
    assert h.rows("SELECT observation_generation,current_observation_id FROM training_account_watermarks")==[(m.MAX_GENERATION,None)]
    with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.open()
    with pytest.raises(ContractError,match="OBSERVATION_RECEIPT_MISMATCH"):h.claim(x)
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]


def test_at27_r7_old_v2_history_format_not_reconstructed(h):
    raw=h.ledger.guard_path.read_bytes()
    events=[json.loads(line)[0] for line in raw.splitlines()]
    del events[0]["receipt_history"]
    previous="0"*64
    lines=[]
    for event in events:
        if type(event) is list and event[1]=="OBSERVATION_PENDING":event=event[:-1]
        previous=m.sha256(previous.encode()+m._guard_bytes(event)).hexdigest()
        lines.append(m._guard_bytes([event,previous])+b"\n")
    prior_format=b"".join(lines)
    h.ledger.guard_path.write_bytes(prior_format)
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):h.open()
    assert h.ledger.guard_path.read_bytes()==prior_format
