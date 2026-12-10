"""B4C.2: local clock rejection and CP metadata envelope qualification."""
from contextlib import closing
from dataclasses import replace
import sqlite3

import pytest

import training_local_resources as lr
import training_shared_resources as sr
from training_backend import ContractError
from test_training_shared_resources import SharedHarness, owners


@pytest.fixture
def h(tmp_path):
    return SharedHarness(tmp_path)


def test_sr35_r1_rejected_sequence_replay_retains_sample(h):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op)
    h.local().terminal(h.evidence(c,seq=1))
    y=h.grant(op="second");c2=h.local().claim(y.ref,authority=h.op)
    valid=h.evidence(c2,seq=2)
    h.now=200
    replay=h.sign(replace(h.evidence(c2,seq=1),observation_id="different-obs"))
    before=owners(h),h.rows("SELECT * FROM execution_local_history")
    with pytest.raises(ContractError,match="SHARED_RESOURCE_HISTORY"):
        h.local().terminal(replay)
    assert (owners(h),h.rows("SELECT * FROM execution_local_history"))==before
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(200,)]
    h.ledger=h.open()
    h.now=110
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):
        h.local().terminal(h.sign(replace(valid,expected_rev=2)))
    assert owners(h)[0][4]=="UNKNOWN"
    lr._path(h.path,"local-a").unlink()
    assert h.local().stop(y.ref,"stop-after-replay",authority=h.stop).state=="STOPPING"


def test_sr35_r1_claim_budget_rejection_retains_sample_without_claim(h):
    x=h.grant()
    before=owners(h),h.rows("SELECT * FROM execution_local_history")
    guard=lr._path(h.path,"local-a");journal=guard.read_bytes()
    # Actual accounting fault in this disposable fixture. No schema change
    # remains and the grant history itself is not edited.
    with closing(sqlite3.connect(h.ledger.path)) as db,db:
        db.execute("CREATE TABLE scratch_page_budget(data BLOB)")
        db.execute("INSERT INTO scratch_page_budget VALUES (?)",(b'x'*256*1024,))
        db.execute("DROP TABLE scratch_page_budget")
    h.now=200
    with pytest.raises(ContractError,match="STORAGE_HOLD"):
        h.local().claim(x.ref,authority=h.op)
    assert (owners(h),h.rows("SELECT * FROM execution_local_history"))==before
    assert guard.read_bytes()==journal
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(200,)]
    h.now=110
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):
        h.local().claim(x.ref,authority=h.op)
    assert h.local().stop(x.ref,"stop-rejected-claim",authority=h.stop).state=="STOPPED"


@pytest.mark.parametrize("operation",["terminal","claim"])
def test_sr35_r1_no_clock_only_commit_on_unexpected_sqlite_fault(h,monkeypatch,operation):
    x=h.grant()
    if operation=="terminal":
        c=h.local().claim(x.ref,authority=h.op)
        action=lambda:h.local().terminal(h.evidence(c))
    else:action=lambda:h.local().claim(x.ref,authority=h.op)
    before=owners(h),h.rows("SELECT * FROM execution_local_history")
    h.now=200
    original=lr._append
    def fail(*a,**kw):
        original(*a,**kw)
        raise sqlite3.OperationalError("isolated unexpected SQLite failure")
    with monkeypatch.context() as mm:
        mm.setattr(lr,"_append",fail)
        with pytest.raises(ContractError,match="DATABASE_HOLD"):action()
    assert (owners(h),h.rows("SELECT * FROM execution_local_history"))==before
    # Only deterministic ContractError in the action savepoint commits a
    # clock-only outcome. SQL failure/unknown commit is not such evidence.
    expected=100 if operation=="terminal" else 0
    assert h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'")==[(expected,)]
    assert h.local().stop(x.ref,"stop-after-error",authority=h.stop).state==("STOPPING" if operation=="terminal" else "STOPPED")


def test_sr37_r3_closed_manifest_and_incremental_wide_lifecycle(tmp_path,monkeypatch):
    from dataclasses import replace
    import training_checkpoint as cp
    import training_lifecycle as lc
    import test_training_checkpoint as tc
    from test_training_lifecycle import Harness

    # This is an upper bound over the actual closed grammar, not a padded
    # producer statement accepted by the API. All names/formats/roles are
    # fixed; eight 10-digit dimensions safely overestimate valid products.
    roles=(*cp._BASE_ROLES,"rng-gpu","scaler")
    assert len(roles)==10 and len(set(roles))==10
    for role in roles:
        for tensor in (False,True):
            entry=dict(role=role,name=role+(".bin" if tensor else ".json"),
                       format="canonical-json-v1",size=lc.CHECKPOINT_STORE_CAP_BYTES,
                       sha256="f"*64,dtype="bf16" if tensor else None,
                       shape=[lc.CHECKPOINT_STORE_CAP_BYTES]*8 if tensor else None,
                       tensor_id=role if tensor else None)
            assert len(lc._guard_bytes(entry))<=512
    wrapper=len(lc._guard_bytes(dict(revision="f"*32,producer_payload={},producer_signature="f"*64)))-2
    assert wrapper+len(b',"files":[')+len(roles)+1<=512
    assert sr.CP_BOUND_MANIFEST_BYTES==cp.STATE_MAX+len(roles)*512+512
    ceil=lambda n,d:(n+d-1)//d
    overflow=ceil(sr.CP_BOUND_MANIFEST_BYTES+1024,4092)
    receipt=ceil(cp.STATE_MAX+1024,4092)
    live=overflow+8+4*(receipt+4)+4+6
    assert (overflow,receipt,live)==(18,17,120)
    assert live<=sr.CP_TICKET_FUTURE_PAGES
    assert live<=sr.CP_TICKET_REWRITE_PAGES
    assert 4*4096*(sr.CP_TICKET_FUTURE_PAGES+sr.CP_TICKET_REWRITE_PAGES)==cp.METADATA_BYTES

    class WideHarness(Harness):
        def inputs(self,**kw):
            r,q,c,p=super().inputs(account="a"*96,resource="r"*96)
            r=replace(r,task_id="t"*96,operation_id="o"*96,attempt_id="a"*96,
                      profile_id="fixture-"+"p"*88)
            return r,q,c,replace(p,profile_id=r.profile_id,max_optimizer_steps=12)
        def open(self,create=False,**kw):
            if create:self.mapping={k:("r"*96 if v=="physical-a" else v) for k,v in self.mapping.items()}
            return super().open(create=create,**kw)

    class WideFixture(tc.Fixture):
        @staticmethod
        def make_profile(r,p):
            profile=tc.Fixture.make_profile(r,p)
            return replace(profile,abi="a"*96,platform="p"*96,
                           target_modules=tuple("m"*94+str(i).zfill(2) for i in range(64)),
                           tensors=tuple((role,dtype,(2,2,1,1,1,1,1,1)) for role,dtype,_ in profile.tensors))

    monkeypatch.setattr(tc,"Harness",WideHarness)
    f=WideFixture(tmp_path)
    assert f.profile.valid()
    max_free=0
    for i in range(1,13):
        m,files=f.statement(i,identifier="c"*94+str(i).zfill(2))
        f.store.reserve_fixture(m)
        f.store.stage_fixture(m,files)
        f.store.promote_fixture(m)
        with f.h.ledger._read() as db:
            max_free=max(max_free,db.execute("PRAGMA freelist_count").fetchone()[0])
            sr.check_metadata_budget(db,i)
    for i in range(1,11):
        plan=f.store.plan_delete_fixture("c"*94+str(i).zfill(2))
        f.store.delete_fixture(f.auth_delete(plan,identifier="d"*94+str(i).zfill(2)))
        with f.h.ledger._read() as db:
            max_free=max(max_free,db.execute("PRAGMA freelist_count").fetchone()[0])
            sr.check_metadata_budget(db,12)
    with f.h.ledger._read() as db:
        width=db.execute("SELECT max(length(manifest)) FROM training_checkpoints").fetchone()[0]
        receipt_width=db.execute("SELECT max(length(payload)) FROM training_checkpoint_receipts").fetchone()[0]
        assert width<=sr.CP_BOUND_MANIFEST_BYTES and receipt_width<=cp.STATE_MAX
        assert db.execute("SELECT count(*) FROM training_checkpoint_receipts").fetchone()==(44,)
        print("valid wide fixture:",width,"manifest B;",receipt_width,"receipt B; max freelist",max_free,"pages")
    assert f.store.recover_fixture()["cap_bytes"]==lc.CHECKPOINT_STORE_CAP_BYTES==2_000_000_000


def test_sr37_r3_incremental_parser_ceiling_sizing_with_real_freelist():
    # Scratch sizing superset, not valid signed manifests. Reproduce the
    # independent Q3 (actual SQLite page reuse/rewrite at parser ceiling).
    import random
    import training_checkpoint as cp
    import training_lifecycle as lc
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(lc._DDL)
        db.execute("INSERT INTO training_checkpoint_store VALUES (1,?,?)",(b'x'*sr.CP_BASE_ROW_MAX,"f"*64))
        for i in range(1,3):
            db.execute("INSERT INTO training_resume_bindings VALUES (?,?,?,?)",(i+1,i,b'x'*sr.CP_BASE_ROW_MAX,"f"*64))
            db.execute("INSERT INTO training_resume_claim_receipts VALUES (?,?,?)",(i+1,b'x'*sr.CP_BASE_ROW_MAX,"f"*64))
            db.execute("INSERT INTO training_checkpoint_pins VALUES (?,?)",(i+1,"c"*96))
        n=32;order=list(range(n));random.Random(451).shuffle(order)
        for i in order:
            cid="c"*94+str(i).zfill(2);task="t"*94+str(i).zfill(2)
            db.execute("INSERT INTO training_checkpoints VALUES (?,?,?,?,?,?,?,?,?,'STAGING')",
                       (cid,task,i+1,2**53-1,str(i).zfill(32),b'm'*cp.MANIFEST_MAX,"f"*64,2**53-1,3))
            db.execute("INSERT INTO training_storage_charges VALUES (?,?,?,?,0)",(cid,1,cp.METADATA_BYTES,0))
            db.execute("INSERT INTO training_checkpoint_receipts VALUES (?,?,?,?)",(cid,"RESERVED",b'r'*cp.STATE_MAX,"f"*64))
        sr.check_metadata_budget(db,n)
        base_fixed=4*sr.CP_STATIC_PAGES*4096+sr.CP_ROOT_BYTES+2*1024*1024+sr.CP_STATE_MAX+sr.CP_ALLOCATION_BYTES
        base_free=(sr.CP_ONLY_BASE_BYTES-base_fixed)//(4*4096)
        max_free=0
        for kind in ("COMMITTED","DELETE_INTENT","DELETED"):
            for i in reversed(order):
                cid="c"*94+str(i).zfill(2);task="t"*94+str(i).zfill(2)
                db.execute("INSERT INTO training_checkpoint_receipts VALUES (?,?,?,?)",(cid,kind,b'r'*cp.STATE_MAX,"f"*64))
                if kind=="COMMITTED":
                    db.execute("INSERT INTO training_checkpoint_heads VALUES (?,?,?,?)",(task,cid,2**53-1,"f"*64))
                    db.execute("UPDATE training_checkpoints SET state='COMMITTED' WHERE checkpoint_id=?",(cid,))
                elif kind=="DELETED":
                    db.execute("UPDATE training_checkpoints SET state='DELETED' WHERE checkpoint_id=?",(cid,))
                    db.execute("UPDATE training_storage_charges SET released=1 WHERE checkpoint_id=?",(cid,))
                max_free=max(max_free,db.execute("PRAGMA freelist_count").fetchone()[0])
                sr.check_metadata_budget(db,n)
        assert max_free>base_free==22
        assert db.execute("SELECT count(*) FROM training_checkpoint_receipts").fetchone()==(4*n,)
        print("parser-ceiling sizing superset:",n,"tickets, 4 receipt types; max freelist",max_free,"pages")


def test_sr37_r3_valid_ticket_charges_all_existing_reusable_pages(tmp_path):
    import training_checkpoint as cp
    from test_training_checkpoint import Fixture
    f=Fixture(tmp_path)
    m,files=f.statement()
    f.store.reserve_fixture(m)
    # Controlled real page geometry for the valid domain graph: no
    # synthetic CP receipts and no retained scratch table.
    with closing(sqlite3.connect(f.h.ledger.path)) as db,db:
        db.execute("CREATE TABLE scratch_page_budget(data BLOB)")
        db.execute("INSERT INTO scratch_page_budget VALUES (?)",(b'x'*256*1024,))
        db.execute("DROP TABLE scratch_page_budget")
    with f.h.ledger._read() as db:
        free=db.execute("PRAGMA freelist_count").fetchone()[0]
        assert 22<free<=22+sr.CP_TICKET_REWRITE_PAGES
        sr.check_metadata_budget(db,1)
    f.store.stage_fixture(m,files)
    assert f.store.promote_fixture(m).state=="COMMITTED"
    assert f.store.recover_fixture()["cap_bytes"]==2_000_000_000
    # Exceed the entire CP ticket's remaining free-page reserve, with a
    # valid retained graph. No extra SR reservation or history removal.
    with closing(sqlite3.connect(f.h.ledger.path)) as db,db:
        db.execute("CREATE TABLE scratch_page_budget(data BLOB)")
        db.execute("INSERT INTO scratch_page_budget VALUES (?)",(b'x'*1024*1024,))
        db.execute("DROP TABLE scratch_page_budget")
    with f.h.ledger._read() as db:
        assert db.execute("PRAGMA freelist_count").fetchone()[0]>22+sr.CP_TICKET_REWRITE_PAGES
        with pytest.raises(ContractError,match="STORAGE_HOLD"):sr.check_metadata_budget(db,1)
    assert cp.charged_bytes(f.h.rows("SELECT reserved_bytes,metadata_bytes,observed_bytes,released FROM training_storage_charges"))<2_000_000_000
