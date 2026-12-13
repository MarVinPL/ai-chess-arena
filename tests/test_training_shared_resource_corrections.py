"""B4C-R1--R3 regressions: isolated fixture only."""
from contextlib import closing
from dataclasses import replace
import os
import queue
import sqlite3
import threading

import pytest

import training_lifecycle as lc
import training_local_resources as lr
import training_shared_resources as sr
import training_checkpoint as cp
from training_backend import ContractError
from test_training_shared_resources import SharedHarness, owners
from test_training_checkpoint import child_exit
from test_training_resume import ResumeFixture
from test_training_lifecycle_terminal import stop, locks


@pytest.fixture
def h(tmp_path):
    return SharedHarness(tmp_path)


def test_sr35_r1_clock_regression_across_aliases_and_restart(h):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op)
    h.now=200
    h.local().terminal(h.evidence(c))
    y=h.grant(op="next",alias=("enroll-b","worker-a2"))
    h.ledger=h.open()
    h.now=100
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):
        h.local().claim(y.ref,authority=h.op)
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(200,)]
    assert owners(h)[0][4]=="RESERVED"
    h.now=201
    c2=h.local().claim(y.ref,authority=h.op)
    h.now=199
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):
        h.local().terminal(h.sign(replace(h.evidence(c2,seq=2),observed_at=201)))
    assert owners(h)[0][4]=="DISPATCH_PENDING"
    h.now=201
    assert h.local().terminal(h.evidence(c2,seq=2)).state=="STOPPED"


def test_sr35_r1_writer_wait_expiry_and_durable_rejected_sample(h,monkeypatch):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op)
    proof=h.evidence(c)
    h.now=130
    entering=threading.Event();sampled=threading.Event();out=queue.Queue()
    real=sqlite3.connect
    class Watch(sqlite3.Connection):
        def execute(self,sql,*a,**kw):
            if sql=="BEGIN IMMEDIATE":entering.set()
            return super().execute(sql,*a,**kw)
    def clock():
        sampled.set()
        return h.now
    def worker():
        try:out.put(h.ledger.control().local_resources(clock).terminal(proof))
        except BaseException as e:out.put(e)
    with closing(real(h.ledger.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with monkeypatch.context() as mm:
            mm.setattr(sqlite3,"connect",lambda *a,**kw:real(*a,**kw,factory=Watch))
            t=threading.Thread(target=worker);t.start()
            try:
                assert entering.wait(3)
                assert not sampled.is_set()
                h.now=131
            finally:
                writer.commit();t.join(4)
            assert not t.is_alive()
    err=out.get_nowait()
    assert isinstance(err,ContractError) and str(err)=="LOCAL_TERMINAL_BINDING"
    assert owners(h)[0][4]=="DISPATCH_PENDING"
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(131,)]
    h.ledger=h.open()
    h.now=130
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):
        h.local().terminal(h.sign(replace(proof,expected_rev=2)))
    h.now=131
    assert h.local().terminal(h.evidence(c,rev=2)).state=="STOPPED"


@pytest.mark.parametrize("age",[0,30,31])
def test_sr35_r1_exact_terminal_age_at_writer(h,age):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op);proof=h.evidence(c)
    h.now+=age
    if age<=30:
        assert h.local().terminal(proof).state=="STOPPED"
        assert not owners(h)
    else:
        with pytest.raises(ContractError,match="LOCAL_TERMINAL_BINDING"):h.local().terminal(proof)
        assert owners(h)[0][4]=="DISPATCH_PENDING"
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(100+age,)]


@pytest.mark.parametrize("damage",["missing","regressed","clock-error"])
def test_sr28_35_r1_clock_hold_never_prevents_stop(h,damage):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op)
    if damage=="missing":
        h.fixture_sql("DELETE FROM execution_local_clock WHERE resource_id='local-a'")
    elif damage=="regressed":
        h.fixture_sql("UPDATE execution_local_clock SET clock_hi=99 WHERE resource_id='local-a'")
    def broken():raise RuntimeError("unavailable")
    ctl=h.ledger.control().local_resources(broken if damage=="clock-error" else lambda:100)
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):ctl.terminal(h.evidence(c))
    lr._path(h.path,"local-a").unlink()
    assert ctl.stop(x.ref,"stop-a",authority=h.stop).state=="STOPPING"
    assert owners(h)[0][4]=="STOPPING"
    assert h.grant(alias=("enroll-a","worker-b")).state=="RESERVED"


def hot_cloud_rollback(h):
    def crash():
        db=sqlite3.connect(h.ledger.path)
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA cache_size=3")
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE training_attempts SET request_payload=?",(b'x'*2_000_000,))
        db.execute("UPDATE training_account_watermarks SET clock_hi=999")
        os._exit(79)
    child_exit(crash,79)
    p=h.ledger.path.with_name(h.ledger.path.name+"-journal")
    assert p.exists() and p.stat().st_size>512
    with closing(sqlite3.connect(h.ledger.path.as_uri()+"?mode=ro",uri=True)) as db:
        with pytest.raises(sqlite3.Error) as err:db.execute("SELECT * FROM training_schema").fetchall()
        assert err.value.sqlite_errorcode==sqlite3.SQLITE_READONLY_ROLLBACK


@pytest.mark.parametrize("action",["reserve","claim","stop","recover","terminal"])
def test_sr18_28_r2_local_hot_rollback_does_not_read_cloud_quota(h,monkeypatch,action):
    h.prepare();cloud=h.reserve()
    x=h.grant() if action!="reserve" else None
    c=h.local().claim(x.ref,authority=h.op) if action in ("recover","terminal") else None
    proof=h.evidence(c) if action=="terminal" else None
    hot_cloud_rollback(h)
    real=sqlite3.connect;reads=[]
    forbidden={"training_seen_observations","training_quota_claims","training_account_watermarks","training_settlements"}
    def connect(*a,**kw):
        db=real(*a,**kw)
        def auth(code,table,column,*args):
            if code==sqlite3.SQLITE_READ and table in forbidden:
                reads.append(table);return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        db.set_authorizer(auth);return db
    with monkeypatch.context() as mm:
        mm.setattr(sqlite3,"connect",connect)
        ctl=h.local()
        if action=="reserve":result=h.grant()
        elif action=="claim":result=ctl.claim(x.ref,authority=h.op)
        elif action=="stop":result=ctl.stop(x.ref,"stop-a",authority=h.stop)
        elif action=="recover":result=ctl.recover(x.ref,authority=h.recovery)
        else:result=ctl.terminal(proof)
    assert reads==[]
    assert result.state=={"reserve":"RESERVED","claim":"DISPATCH_PENDING","stop":"STOPPED","recover":"UNKNOWN","terminal":"STOPPED"}[action]
    assert h.rows("SELECT state FROM training_attempts")==[("RESERVED",)]
    assert stop(h,cloud).release_allowed


def test_sr18_r2_hot_rollback_does_not_skip_local_graph(h):
    h.prepare();h.reserve()
    x=h.grant()
    h.fixture_sql("UPDATE execution_resource_claims SET receipt_sha256=? WHERE resource_id='local-a'",("0"*64,))
    hot_cloud_rollback(h)
    with pytest.raises(ContractError,match="RESERVATION_INCONSISTENT"):
        h.local().claim(x.ref,authority=h.op)
    assert h.rows("SELECT state FROM execution_resource_claims WHERE resource_id='local-a'")==[("RESERVED",)]


@pytest.mark.parametrize("tickets",[0,1,3])
def test_sr37_r3_no_borrowing_checkpoint_ticket_reserve(tmp_path,tickets):
    f=ResumeFixture(tmp_path);h=f.h
    for step in range(1,tickets+1):f.publish(step)
    f.terminal();h.ledger.accept_settlement_fixture(f.settlement())
    n=1
    for i in range(8):
        h.now+=1
        inp=h.inputs(suffix="-budget-r3-"+str(i))
        h.prepare(inp)
        try:x=h.reserve(inp)
        except ContractError as e:
            assert str(e)=="STORAGE_HOLD"
            break
        stop(h,x,"audit-stop-"+str(i));n+=1
    else:pytest.fail("history never exhausted")
    assert n==sr.MAX_TRAINING_ATTEMPTS==3
    with h.ledger._read() as db:
        assert db.execute("SELECT count(*) FROM training_checkpoints").fetchone()==(tickets,)
        assert sr.metadata_reserve(db)==sr.SR_BASE_BYTES
        sr.check_metadata_budget(db,tickets)
        assert sr.CP_ONLY_BASE_BYTES+sr.SR_BASE_BYTES==cp.BASE_BYTES==8388608
        assert h.rows("SELECT count(*) FROM training_attempts")==[(3,)]
    assert h.rows("SELECT count(*) FROM execution_resource_claims")==[(0,)]


def test_sr37_r3_future_checkpoint_receipts_and_resume_at_full_history(tmp_path):
    f=ResumeFixture(tmp_path);h=f.h
    new,_=f.ready();source=f.checkpoint
    x=f.reserve_resume(new);f.claim_resume(new,x)
    f.terminal(x,seq=2);h.ledger.accept_settlement_fixture(f.settlement(x,seq=2))
    next_inputs=f.inputs("-third");h.prepare(next_inputs)
    z=f.reserve_resume(next_inputs,predecessor=x.permit.ref)
    f.claim_resume(next_inputs,z)
    f.x=z;h.r,h.q,h.c,h.p=next_inputs
    # Reserve future STOP/terminal and all checkpoint receipts at full SR.
    with h.ledger._read() as db:assert sr.metadata_reserve(db)==sr.SR_BASE_BYTES
    f.publish(2);f.publish(3)
    with pytest.raises(ContractError,match="CHECKPOINT_PROTECTED"):
        f.store.plan_delete_fixture(source.checkpoint_id)
    assert stop(h,z).state=="STOPPING"
    f.terminal(z,seq=3)
    plan=f.store.plan_delete_fixture(source.checkpoint_id)
    f.store.delete_fixture(f.auth_delete(plan))
    assert f.store.recover_fixture()["checkpoints"][source.checkpoint_id]["state"]=="DELETED"
    assert h.rows("SELECT count(*) FROM training_checkpoint_pins")==[(0,)]
    assert h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("SETTLED",),("UNCERTAIN",)]
    with h.ledger._read() as db:sr.check_metadata_budget(db,3)


def test_sr37_r3_worst_width_future_receipt_page_budget():
    # Size-only scratch DB; these opaque payloads are not valid domain
    # receipts and are never passed to a grant, resume or storage API.
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(lc._DDL)
        root_counts={t:db.execute("SELECT COUNT(*) FROM sqlite_master WHERE tbl_name=? AND type IN ('table','index')",(t,)).fetchone()[0]
                     for t in ("training_checkpoint_store","training_checkpoints","training_storage_charges",
                               "training_checkpoint_receipts","training_checkpoint_heads","training_checkpoint_pins",
                               "training_resume_bindings","training_resume_claim_receipts")}
        assert sum(root_counts.values())==sr.CP_ROOT_PAGES==16
        db.execute("INSERT INTO training_checkpoint_store VALUES (1,?,?)",(b'x'*sr.CP_BASE_ROW_MAX,"f"*64))
        for i in range(1,3):
            db.execute("INSERT INTO training_resume_bindings VALUES (?,?,?,?)",(i+1,i,b'x'*sr.CP_BASE_ROW_MAX,"f"*64))
            db.execute("INSERT INTO training_resume_claim_receipts VALUES (?,?,?)",(i+1,b'x'*sr.CP_BASE_ROW_MAX,"f"*64))
            db.execute("INSERT INTO training_checkpoint_pins VALUES (?,?)",(i+1,"c"*96))
        # Fill retained metadata to all declared manifest and receipt
        # byte limits for distinct tickets (including deleted revisions).
        for i in range(8):
            cid="c"*95+str(i);task="t"*95+str(i);rev=str(i).zfill(32)
            db.execute("INSERT INTO training_checkpoints VALUES (?,?,?,?,?,?,?,?,?,'DELETED')",
                       (cid,task,i+1,2**53-1,rev,b'm'*cp.MANIFEST_MAX,"f"*64,2**53-1,3))
            db.execute("INSERT INTO training_storage_charges VALUES (?,?,?,?,1)",(cid,1,cp.METADATA_BYTES,0))
            db.execute("INSERT INTO training_checkpoint_heads VALUES (?,?,?,?)",(task,cid,2**53-1,"f"*64))
            for kind in ("RESERVED","COMMITTED","DELETE_INTENT","DELETED"):
                db.execute("INSERT INTO training_checkpoint_receipts VALUES (?,?,?,?)",(cid,kind,b'r'*cp.STATE_MAX,"f"*64))
        sr.check_metadata_budget(db,8)
        static=sr.CP_STATIC_PAGES*4096*4+sr.CP_ROOT_BYTES+2*1024*1024+sr.CP_STATE_MAX+sr.CP_ALLOCATION_BYTES
        assert static<=sr.CP_ONLY_BASE_BYTES
        # Explicit overflow page budget including full row overhead,
        # four manifest B-trees and four receipts with two trees each.
        ceil=lambda n,d:(n+d-1)//d
        per_ticket=ceil(cp.MANIFEST_MAX+1024,4092)+8+4*(ceil(cp.STATE_MAX+1024,4092)+4)+4+6
        assert per_ticket==167
        assert per_ticket<=sr.CP_TICKET_PAGES and 4*4096*sr.CP_TICKET_PAGES<=cp.METADATA_BYTES
        db.execute("UPDATE training_resume_claim_receipts SET payload=? WHERE attempt_id=2",(b'x'*(sr.CP_BASE_ROW_MAX+1),))
        with pytest.raises(ContractError,match="STORAGE_HOLD"):sr.check_metadata_budget(db,8)


def test_sr37_r3_all_freelist_pages_charged_and_stop_independent(h):
    h.prepare();x=h.reserve();h.claim(x)
    real=sqlite3.connect
    # Generate actual free pages without changing the pinned final
    # schema; this is a fixture-only allocation accounting fault.
    with closing(real(h.ledger.path)) as db,db:
        db.execute("CREATE TABLE scratch_page_budget(data BLOB)")
        db.execute("INSERT INTO scratch_page_budget VALUES (?)",(b'x'*256*1024,))
        db.execute("DROP TABLE scratch_page_budget")
    with h.ledger._read() as db:
        assert db.execute("PRAGMA freelist_count").fetchone()[0]>22
        with pytest.raises(ContractError,match="STORAGE_HOLD"):sr.check_metadata_budget(db,0)
    assert stop(h,x).state=="STOPPING" and len(locks(h))==3
    assert h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]
