"""B2C synthetic STOP/recovery; no external terminal or runtime."""
from contextlib import closing, contextmanager
from dataclasses import replace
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


def control(h,**overrides):
    args=dict(operator=h.op,observer=h.obs,reader=h.reader,stop=h.stop,recovery=h.recovery,resource_map=h.mapping)
    args.update(overrides)
    return m.FixtureStopRecovery(h.path,**args)


def stop(h,x,identifier="stop-a",**kwargs):
    args=dict(ref=x.permit.ref,request_sha256=x.permit.request_sha256,stop_id=identifier,authority=h.stop)
    args.update(kwargs)
    return control(h).stop_fixture(**args)


def locks(h):
    return h.rows("SELECT lock_kind,lock_key,attempt_id,generation FROM training_active_locks ORDER BY lock_kind")


def child_exit(target,code):
    p=mp.get_context("fork").Process(target=target)
    p.start()
    try:
        p.join(12)
        assert p.exitcode==code
    finally:
        if p.is_alive():p.terminate();p.join()


@pytest.mark.parametrize("role",["op","obs","reader","recovery"])
def test_st01_02_nonstop_principals_denied(h,role):
    x=h.reserve()
    before=locks(h)
    with pytest.raises(ContractError,match="UNAUTHORIZED"):stop(h,x,authority=getattr(h,role))
    assert h.rows("SELECT * FROM training_stop_intents")==[]
    assert locks(h)==before


def test_st01_03_role_separation_no_start(h):
    with pytest.raises(ContractError,match="AUTHORITY_SEPARATION"):control(h,stop=h.op)
    with pytest.raises(ContractError,match="AUTHORITY_SEPARATION"):h.open(recovery=h.stop)
    x=h.reserve()
    for f in (lambda:h.reserve(authority=h.stop),lambda:h.claim(x,authority=h.stop)):
        with pytest.raises(ContractError,match="UNAUTHORIZED"):f()
    c=control(h)
    assert not hasattr(c,"reserve") and not hasattr(c,"claim_fixture")
    for a in (h.stop,h.op,h.obs,h.reader):
        with pytest.raises(ContractError,match="UNAUTHORIZED"):c.recover_fixture(authority=a)


@pytest.mark.parametrize("damage",["missing-identity","bad-identity","uuid","inode","schema","mapping"])
def test_st04_05_independent_store_identity(h,damage):
    x=h.reserve()
    anchor=h.ledger.path.with_name(m._IDENTITY_NAME)
    if damage=="missing-identity":anchor.unlink()
    elif damage=="bad-identity":anchor.write_bytes(b"{}")
    elif damage=="uuid":h.fixture_sql("UPDATE training_schema SET store_uuid=?",("a"*32,))
    elif damage=="inode":
        new=h.ledger.path.with_suffix(".replacement")
        new.write_bytes(h.ledger.path.read_bytes());new.chmod(0o600);new.replace(h.ledger.path)
    elif damage=="schema":h.fixture_sql("CREATE TABLE foreign_table(id INTEGER)")
    else:h.fixture_sql("UPDATE training_resource_map SET resource_id='physical-b' WHERE resource_id='physical-a'")
    before=h.ledger.path.read_bytes()
    with pytest.raises(ContractError):stop(h,x)
    assert h.ledger.path.read_bytes()==before
    assert h.rows("SELECT * FROM training_stop_intents")==[]


@pytest.mark.parametrize("field,value",[("task_id","unknown-task"),("operation_id","unknown-op"),
    ("attempt_id","unknown-attempt"),("lease_id","unissued-alias"),("generation",2)])
def test_st06_unknown_ref_never_latches(h,field,value):
    x=h.reserve()
    r=stop(h,x,ref=replace(x.permit.ref,**{field:value}))
    assert r.state=="UNKNOWN" and not r.accepted and not r.release_allowed and not r.live_allowed
    assert h.rows("SELECT * FROM training_stop_intents")==[] and len(locks(h))==3


def test_st06_resource_alias_is_not_attempt_alias(h):
    x=h.reserve()
    alias=replace(x.permit.ref,scope=replace(x.permit.ref.scope,resource_ref="space-alias"))
    r=stop(h,x,ref=alias)
    assert r.state=="UNKNOWN" and not r.accepted
    with pytest.raises(ContractError,match="STOP_BINDING"):stop(h,x,request_sha256="a"*64)
    assert h.rows("SELECT * FROM training_stop_intents")==[]


def test_st07_08_14_33_38_predispatch_stop_replay_no_refund(h):
    x=h.reserve()
    r=stop(h,x)
    assert r.state=="STOPPED" and r.state_rev==1 and r.accepted and r.release_allowed and r.synthetic and not r.live_allowed
    assert locks(h)==[]
    assert h.rows("SELECT dispatch_claim FROM training_attempts")==[(0,)]
    assert h.rows("SELECT seconds_reserved,runs_reserved,dispatch_consumed,settlement_state FROM training_quota_claims")==[(120,1,0,"CANCELLED_UNCONSUMED")]
    before=h.rows("SELECT * FROM training_stop_intents")
    h.ledger=h.open()
    assert stop(h,x)==r and h.rows("SELECT * FROM training_stop_intents")==before
    with pytest.raises(ContractError,match="STOP_ID_CONFLICT"):stop(h,x,"other-stop")
    with pytest.raises(ContractError,match="STOP_LATCHED"):h.claim(x)
    new=replace(h.r,task_id="new-task",operation_id="new-op",attempt_id="new-attempt")
    with pytest.raises(ContractError,match="QUOTA_OBSERVATION_REPLAY"):h.reserve((new,h.q,h.c,h.p))
    h.now=101
    inputs=h.inputs(suffix="-next")
    h.prepare(inputs)
    y=h.reserve(inputs)
    assert y.permit.ref.generation>x.permit.ref.generation
    before=locks(h)
    assert stop(h,x)==r and locks(h)==before
    with pytest.raises(ContractError,match="STOP_ID_CONFLICT"):stop(h,y)
    assert h.claim(y,inputs).state=="DISPATCH_PENDING"


def test_st09_observer_owns_arbiter_stop_bypasses(h):
    x=h.reserve()
    ctx=mp.get_context("fork");entered=ctx.Event();release=ctx.Event()
    def observer():
        h.now=101
        def source(scope):
            entered.set();assert release.wait(8)
            return replace(h.q,observed_at=101,observation_id="later"),replace(h.c,observed_at=101)
        h.ledger._source=source
        h.ledger.observe_fixture(h.r.scope,authority=h.obs)
    p=ctx.Process(target=observer);p.start()
    try:
        assert entered.wait(5)
        r=stop(h,x)
        assert r.release_allowed and p.is_alive() and not release.is_set()
        release.set();p.join(5);assert p.exitcode==0
        h.now=101;h.ledger=h.open()
        with pytest.raises(ContractError,match="STOP_LATCHED"):h.claim(x)
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()


@pytest.mark.parametrize("claimed",[False,True])
def test_st10_clock_hold_does_not_block_stop(h,claimed):
    x=h.reserve()
    if claimed:h.claim(x)
    # A true durable CLOCK_PENDING must coexist with a previously claimed or
    # unclaimed attempt. Sampling on a denied operation is deliberately tested.
    h.ledger._clock=lambda:None
    with pytest.raises(ContractError,match="CLOCK_HOLD"):h.claim(x)
    h.ledger=h.open(clock=lambda:pytest.fail("STOP/recovery sampled admission clock"))
    before=h.ledger.guard_path.read_bytes()
    r=stop(h,x)
    assert r.state==("STOPPING" if claimed else "STOPPED")
    assert len(locks(h))==(3 if claimed else 0)
    assert h.ledger.guard_path.read_bytes()==before
    with pytest.raises(ContractError,match="CLOCK_HOLD"):h.claim(x)


@pytest.mark.parametrize("stage",["before-commit","after-commit"])
def test_st11_12_commit_hold_does_not_block_stop(h,stage):
    x=h.reserve()
    def child():
        old=m._AdmissionGuard._append
        def append(self,event):
            if stage=="before-commit" and event[0]=="TX_PENDING":
                old(self,event);os._exit(81)
            if stage=="after-commit" and event[0]=="TX_RESOLVED":os._exit(81)
            return old(self,event)
        m._AdmissionGuard._append=append
        h.claim(x)
    child_exit(child,81)
    before=h.ledger.guard_path.read_bytes()
    claimed=stage=="after-commit"
    r=stop(h,x)
    assert r.state==("STOPPING" if claimed else "STOPPED")
    assert r.release_allowed is (not claimed)
    assert len(locks(h))==(3 if claimed else 0)
    assert h.ledger.guard_path.read_bytes()==before
    h.ledger=h.open()
    with pytest.raises(ContractError,match="COMMIT_HOLD"):h.claim(x)


@pytest.mark.parametrize("damage",["missing","partial","full"])
@pytest.mark.parametrize("claimed",[False,True])
def test_st13_stop_independent_of_journal(h,damage,claimed):
    x=h.reserve()
    if claimed:h.claim(x)
    if damage=="missing":h.ledger.guard_path.unlink()
    elif damage=="partial":h.ledger.guard_path.write_bytes(b'["broken"')
    else:h.ledger.guard_path.write_bytes(b"x"*(m._GUARD_LIMIT+1))
    with pytest.raises(ContractError):h.open()
    r=stop(h,x)
    assert r.state==("STOPPING" if claimed else "STOPPED")
    assert len(locks(h))==(3 if claimed else 0)
    with pytest.raises(ContractError):h.open()


def test_st15_21_22_consumed_claim_latched_no_release(h):
    x=h.reserve()
    y=h.claim(x);assert y.state=="DISPATCH_PENDING"
    before=locks(h)
    r=stop(h,x)
    assert r.state=="STOPPING" and r.state_rev==2 and not r.release_allowed
    assert locks(h)==before
    assert h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims")==[(1,"UNCERTAIN")]
    h.ledger=h.open()
    assert stop(h,x)==r and locks(h)==before
    assert control(h).recover_fixture(authority=h.recovery)==0


@pytest.mark.parametrize("block",["writer","reader"])
def test_st16_sqlite_busy_no_ack(h,block):
    x=h.reserve()
    before=locks(h)
    with closing(sqlite3.connect(h.ledger.path)) as db:
        db.execute("BEGIN IMMEDIATE" if block=="writer" else "BEGIN")
        db.execute("SELECT * FROM training_attempts").fetchall()
        with pytest.raises(ContractError,match="DATABASE_HOLD") as e:stop(h,x)
        assert e.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
    assert locks(h)==before and h.rows("SELECT * FROM training_stop_intents")==[]
    assert stop(h,x).release_allowed


@pytest.mark.parametrize("stage",["before","after"])
def test_st17_18_19_stop_process_death_at_commit(h,stage):
    x=h.reserve()
    def child():
        original=m.FixtureStopRecovery._connection
        @contextmanager
        def connection(self,*args,**kwargs):
            with original(self,*args,**kwargs) as db:
                yield db
                if args[0]=="rw" and stage=="before":os._exit(82)
            if args[0]=="rw":os._exit(82)
        m.FixtureStopRecovery._connection=connection
        stop(h,x)
    child_exit(child,82)
    assert h.rows("SELECT state FROM training_attempts")==[("STOPPED" if stage=="after" else "RESERVED",)]
    assert len(locks(h))==(0 if stage=="after" else 3)
    r=stop(h,x)
    assert r.release_allowed and r.state=="STOPPED"
    assert stop(h,x)==r
    assert len(h.rows("SELECT * FROM training_stop_intents"))==1


def test_st20_23_24_recovery_idempotent_clock_free(h):
    x=h.reserve();h.claim(x)
    before=locks(h);j=h.ledger.guard_path.read_bytes()
    h.ledger.guard_path.unlink()
    c=control(h)
    assert c.recover_fixture(authority=h.recovery)==1
    assert c.recover_fixture(authority=h.recovery)==0
    assert h.rows("SELECT state,state_rev,dispatch_claim FROM training_attempts")==[("UNKNOWN",2,1)]
    assert len(h.rows("SELECT * FROM training_recovery_receipts"))==1 and locks(h)==before
    r=stop(h,x)
    assert r.state=="STOPPING" and r.state_rev==3 and not r.release_allowed
    assert c.recover_fixture(authority=h.recovery)==0
    assert not h.ledger.guard_path.exists()
    # Restoring intact journal in an isolated test is not a production recovery API.
    # Do not recreate it: old inode identity cannot be re-established this way.
    assert j


@pytest.mark.parametrize("order",["stop-first","claim-first"])
def test_st14_15_real_process_serialization(h,order):
    x=h.reserve()
    ctx=mp.get_context("fork");entered=ctx.Event();release=ctx.Event()
    done=ctx.Queue()
    def child():
        if order=="claim-first":
            original=h.ledger._receipt
            n=0
            def pause(*args):
                nonlocal n
                n+=1
                r=original(*args)
                if n==2:entered.set();assert release.wait(8)
                return r
            h.ledger._receipt=pause
            done.put(h.claim(x).state)
        else:
            original=m.FixtureStopRecovery._connection
            @contextmanager
            def connection(self,*args,**kwargs):
                with original(self,*args,**kwargs) as db:
                    yield db
                    entered.set();assert release.wait(8)
            m.FixtureStopRecovery._connection=connection
            done.put(stop(h,x).state)
    p=ctx.Process(target=child);p.start()
    try:
        assert entered.wait(5)
        # During the other writer, neither T2 nor T4 may be acknowledged.
        with pytest.raises(ContractError,match="DATABASE_HOLD"):
            stop(h,x) if order=="claim-first" else h.claim(x)
        release.set();p.join(5);assert p.exitcode==0
        assert done.get(timeout=2)==("DISPATCH_PENDING" if order=="claim-first" else "STOPPED")
        if order=="claim-first":
            assert stop(h,x).state=="STOPPING" and len(locks(h))==3
        else:
            with pytest.raises(ContractError,match="STOP_LATCHED"):h.claim(x)
            assert locks(h)==[]
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()
        done.close()


@pytest.mark.parametrize("damage",["missing-lock","quota","missing-recovery","stop-payload","stop-receipt"])
def test_st22_39_inconsistent_control_graph_fails_closed(h,damage):
    x=h.reserve()
    if damage=="missing-lock":h.fixture_sql("DELETE FROM training_active_locks WHERE lock_kind='resource'")
    elif damage=="quota":h.fixture_sql("UPDATE training_quota_claims SET seconds_reserved=1")
    elif damage=="missing-recovery":
        h.claim(x);control(h).recover_fixture(authority=h.recovery)
        h.fixture_sql("DELETE FROM training_recovery_receipts")
    else:
        stop(h,x)
        if damage=="stop-payload":h.fixture_sql("UPDATE training_stop_intents SET payload=x'00'")
        else:h.fixture_sql("DELETE FROM training_stop_intents")
    before=locks(h)
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):stop(h,x)
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):control(h).recover_fixture(authority=h.recovery)
    assert locks(h)==before


def test_st13_real_hot_journal_independent_of_missing_guard(h):
    x=h.reserve()
    h.ledger.guard_path.unlink()
    def crash():
        db=sqlite3.connect(h.ledger.path)
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA cache_size=3")
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE training_attempts SET request_payload=?",(b'x'*2000000,))
        db.execute("UPDATE training_quota_claims SET seconds_reserved=999")
        os._exit(83)
    child_exit(crash,83)
    journal=h.ledger.path.with_name(h.ledger.path.name+"-journal")
    assert journal.read_bytes()[:8]==bytes.fromhex("d9d505f920a163d7")
    r=stop(h,x)
    assert r.state=="STOPPED" and r.release_allowed and locks(h)==[]
    assert h.rows("SELECT seconds_reserved FROM training_quota_claims")==[(120,)]
    assert not h.ledger.guard_path.exists()


@pytest.mark.parametrize("stage",["before","after"])
def test_st19_ambiguous_stop_commit_error_exact_readback(h,monkeypatch,stage):
    x=h.reserve()
    real=sqlite3.connect
    class Fault(sqlite3.Connection):
        def __exit__(self,typ,value,trace):
            if typ is None and self.total_changes:
                if stage=="before":raise sqlite3.OperationalError("isolated unknown commit")
                super().__exit__(typ,value,trace)
                raise sqlite3.OperationalError("isolated lost commit result")
            return super().__exit__(typ,value,trace)
    def connect(*args,**kwargs):return real(*args,**kwargs,factory=Fault)
    with monkeypatch.context() as mm:
        mm.setattr(sqlite3,"connect",connect)
        with pytest.raises(ContractError,match="DATABASE_HOLD"):stop(h,x)
    assert h.rows("SELECT state FROM training_attempts")==[("STOPPED" if stage=="after" else "RESERVED",)]
    r=stop(h,x)
    assert r.state=="STOPPED" and r.release_allowed and stop(h,x)==r
    assert len(h.rows("SELECT * FROM training_stop_intents"))==1


def test_st24_recovery_process_death_before_commit(h):
    x=h.reserve();h.claim(x)
    before=locks(h)
    def child():
        original=m.FixtureStopRecovery._connection
        @contextmanager
        def connection(self,*args,**kwargs):
            with original(self,*args,**kwargs) as db:
                yield db
                if args[0]=="rw":os._exit(84)
        m.FixtureStopRecovery._connection=connection
        control(h).recover_fixture(authority=h.recovery)
    child_exit(child,84)
    assert h.rows("SELECT state FROM training_attempts")==[("DISPATCH_PENDING",)]
    assert not h.rows("SELECT * FROM training_recovery_receipts")
    assert locks(h)==before
    h.ledger=h.open()
    assert h.reserve().state=="UNKNOWN" and locks(h)==before


def test_st04_16_identity_probe_never_drops_sqlite_writer_lock(h):
    # Reproduce regression from first B2C implementation: closing a raw
    # descriptor to SQLite's inode drops POSIX process locks.
    x=h.reserve()
    ctx=mp.get_context("fork");entered=ctx.Event();release=ctx.Event()
    def child():
        with h.ledger._connection("rw") as db:
            assert db.in_transaction
            h.ledger._check_store_file()
            # Admission's header identity probe is also required to be stat-only.
            h.ledger._guard_header(os.stat(h.ledger.guard_path))
            entered.set();assert release.wait(8)
    p=ctx.Process(target=child);p.start()
    try:
        assert entered.wait(5)
        with closing(sqlite3.connect(h.ledger.path,timeout=.1)) as db:
            with pytest.raises(sqlite3.OperationalError) as err:db.execute("BEGIN IMMEDIATE")
            assert err.value.sqlite_errorcode==sqlite3.SQLITE_BUSY
        release.set();p.join(5);assert p.exitcode==0
        assert stop(h,x).release_allowed
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()


def test_st22_39_read_cannot_project_unverified_local_terminal(h):
    x=h.reserve()
    r=stop(h,x)
    assert r.release_allowed and h.ledger.read(h.r,authority=h.reader).state=="STOPPED"
    h.fixture_sql("DELETE FROM training_stop_intents")
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):h.ledger.read(h.r,authority=h.reader)


def test_st05_foreign_application_id_denied(h):
    x=h.reserve()
    h.fixture_sql("PRAGMA application_id=123")
    before=h.ledger.path.read_bytes()
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):stop(h,x)
    assert h.ledger.path.read_bytes()==before
    assert h.rows("SELECT * FROM training_stop_intents")==[]


def test_st07_10_expired_permit_without_clock_or_profile_read(h):
    x=h.reserve()
    h.now=x.permit.expires_at+100
    h.ledger._clock=lambda:pytest.fail("STOP sampled clock")
    h.ledger._source=lambda scope:pytest.fail("STOP requested quota")
    before=h.ledger.guard_path.read_bytes()
    r=stop(h,x)
    assert r.release_allowed and r.state=="STOPPED"
    assert h.ledger.guard_path.read_bytes()==before


def test_st08_duplicate_stop_from_two_processes(h):
    x=h.reserve()
    ctx=mp.get_context("fork");barrier=ctx.Barrier(2);out=ctx.Queue()
    def child():
        barrier.wait(timeout=5)
        r=stop(h,x)
        out.put((r.stop_id,r.state,r.state_rev,r.release_allowed))
    ps=[ctx.Process(target=child) for _ in range(2)]
    for p in ps:p.start()
    try:
        replies=[out.get(timeout=10) for _ in ps]
        for p in ps:p.join(5);assert p.exitcode==0
        assert replies==[("stop-a","STOPPED",1,True)]*2
        assert len(h.rows("SELECT * FROM training_stop_intents"))==1
        assert locks(h)==[]
    finally:
        for p in ps:
            if p.is_alive():p.terminate();p.join()
        out.close()
