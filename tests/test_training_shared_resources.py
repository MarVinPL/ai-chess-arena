"""SR core acceptance, synthetic fixture only; no Worker route or runtime."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import hmac
import itertools
import json
import multiprocessing as mp
import os
import secrets
import sqlite3

import pytest

import training_lifecycle as lc
import training_shared_resources as sr
import training_local_resources as lr
import training_checkpoint as cp
from training_backend import Backend,BackendScope,ContractError
from test_training_lifecycle_terminal import TerminalHarness,IndependentFixtureProducer,stop,locks
from test_training_resume import ResumeFixture
from test_training_checkpoint import child_exit

class SharedHarness(TerminalHarness):
    def open(self,create=False,**kw):
        if create:
            self.aliases={("enroll-a","worker-a"):"a",("enroll-b","worker-a2"):"a",("enroll-a","worker-b"):"b"}
            self.local_keys={"local-a-producer":(secrets.token_bytes(32),("local-a",)),
                             "local-b-producer":(secrets.token_bytes(32),("local-b",))}
        kw.setdefault("local_aliases",self.aliases)
        kw.setdefault("local_terminal_producers",self.local_keys)
        return super().open(create=create,**kw)

    def local(self):
        return self.ledger.control().local_resources(lambda:self.now)

    def grant(self,kind="INFERENCE",op="local-op",alias=("enroll-a","worker-a")):
        return self.local().reserve(*alias,kind,op,"d"*64,authority=self.op)

    def evidence(self,claim,rev=1,seq=1,producer="local-a-producer"):
        proof=lr.LocalTerminalEvidenceV1(claim.ref,producer,"local-proof-"+str(seq),seq,self.now,rev,claim.incarnation,
                                        True,True,True,"0"*64)
        return self.sign(proof)

    def sign(self,proof,key=None):
        key=key or self.local_keys[proof.producer_id][0]
        return replace(proof,signature=hmac.new(key,b"arena-local-terminal-v1\x00"+proof.body(),sha256).hexdigest())

@pytest.fixture
def h(tmp_path):
    return SharedHarness(tmp_path)

def owners(h):
    return h.rows("SELECT resource_id,kind,generation,lease_id,state,state_rev FROM execution_resource_claims ORDER BY resource_id")

def test_sr01_02_03_05_07_08_identity_map_and_namespace(h):
    assert h.rows("SELECT version FROM training_schema")==[(8,)]
    assert h.rows("SELECT resource_id FROM training_resources ORDER BY resource_id")==[("local-a",),("local-b",),("physical-a",)]
    assert len(json.loads(h.ledger._identity)["local_journals"])==2
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):
        h.open(local_aliases={**h.aliases,("enroll-a","worker-a"):"b"})
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):
        h.open(local_terminal_producers={"other":(secrets.token_bytes(32),("local-a",))})
    with pytest.raises(ContractError,match="UNAUTHORIZED"):
        h.local().reserve("enroll-c","worker-a","INFERENCE","op","a"*64,authority=h.op)
    with pytest.raises(ContractError,match="LOCAL_REQUEST"):
        h.grant("TRAINING")
    assert owners(h)==[]

@pytest.mark.parametrize("damage",["missing","replace","symlink","hardlink","truncated"])
def test_sr01_04_18_28_local_anchor_damage_only_fences_exact_resource(h,damage):
    x=h.grant();p=lr._path(h.path,"local-a")
    if damage=="missing":p.unlink()
    elif damage=="replace":
        data=p.read_bytes();other=p.with_suffix(".other");other.write_bytes(data);other.chmod(0o600);other.replace(p)
    elif damage=="symlink":
        other=p.with_suffix(".other");p.rename(other);p.symlink_to(other)
    elif damage=="hardlink":os.link(p,p.with_suffix(".hardlink"))
    else:p.write_bytes(p.read_bytes()[:-1])
    with pytest.raises(ContractError,match="LOCAL_JOURNAL_HOLD"):
        h.local().claim(x.ref,authority=h.op)
    assert h.local().stop(x.ref,"stop-a",authority=h.stop).state=="STOPPED"
    assert h.grant(alias=("enroll-a","worker-b")).state=="RESERVED"
    h.prepare();assert h.reserve().state=="RESERVED"

@pytest.mark.parametrize("first,second",list(itertools.product(sorted(lr.KINDS),repeat=2)))
def test_sr09_10_11_12_13_14_15_16_ordered_actual_multiprocess_alias_conflict(h,first,second):
    ctx=mp.get_context("fork");ready=ctx.Event();started=ctx.Event();release=ctx.Event();q=ctx.Queue()
    def writer():
        old=lr._Journal.append
        def append(self,kind,value):
            result=old(self,kind,value)
            if kind=="PENDING":
                ready.set();assert release.wait(5)
            return result
        lr._Journal.append=append
        q.put(h.grant(first,"first").state)
    def contender():
        assert ready.wait(4);started.set()
        try:q.put(h.grant(second,"second",("enroll-b","worker-a2")).state)
        except ContractError as e:q.put(str(e))
    ps=[ctx.Process(target=writer),ctx.Process(target=contender)]
    for p in ps:p.start()
    try:
        assert started.wait(4);release.set()
        assert sorted([q.get(timeout=5),q.get(timeout=5)])==["RESERVED","RESOURCE_BUSY"]
        for p in ps:p.join(3);assert p.exitcode==0
        assert h.rows("SELECT kind,generation,state FROM execution_resource_claims")==[(first,1,"RESERVED")]
        assert h.rows("SELECT COUNT(*) FROM execution_local_history")==[(1,)]
    finally:
        release.set()
        for p in ps:
            if p.is_alive():p.terminate();p.join()
        q.close()

def test_sr17_18_local_cloud_independence_with_absent_cloud_guard(h,monkeypatch):
    h.prepare();cloud=h.reserve();h.claim(cloud)
    h.ledger.guard_path.unlink()
    h.ledger._clock=lambda:pytest.fail("cloud clock")
    h.ledger._source=lambda scope:pytest.fail("cloud source")
    real=sqlite3.connect
    reads=[]
    def connect(*a,**kw):
        db=real(*a,**kw)
        def auth(action,table,column,*args):
            if action==sqlite3.SQLITE_READ and table in ("training_seen_observations","training_quota_claims","training_account_watermarks","training_settlements"):
                reads.append(table);return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        db.set_authorizer(auth);return db
    with monkeypatch.context() as mm:
        mm.setattr(sqlite3,"connect",connect)
        a=h.grant("BENCHMARK")
        b=h.grant("INFERENCE",alias=("enroll-a","worker-b"))
        assert a.state==b.state=="RESERVED"
        assert h.local().claim(a.ref,authority=h.op).state=="DISPATCH_PENDING"
    assert reads==[]
    assert len(owners(h))==3
    assert stop(h,cloud).state=="STOPPING" and len(locks(h))==3

def test_sr06_19_21_22_exact_ref_and_history(h):
    local=h.local();x=h.grant()
    assert h.grant()==x
    with pytest.raises(ContractError,match="ID_CONFLICT"):h.grant("UPDATE")
    with pytest.raises(ContractError,match="UNAUTHORIZED"):local.claim(x.ref,authority=h.reader)
    with pytest.raises(ContractError,match="LOCAL_FENCED"):local.claim(replace(x.ref,generation=2),authority=h.op)
    with pytest.raises(ContractError,match="LOCAL_FENCED"):local.claim(replace(x.ref,lease="a"*64),authority=h.op)
    old=local.stop(x.ref,"stop-a",authority=h.stop)
    y=h.grant("UPDATE","second",("enroll-b","worker-a2"))
    assert y.ref.generation==2 and y.ref.lease!=x.ref.lease
    assert local.stop(x.ref,"stop-a",authority=h.stop)==old
    assert h.grant().state=="STOPPED"
    with pytest.raises(ContractError,match="LOCAL_FENCED"):local.claim(x.ref,authority=h.op)
    assert owners(h)[0][2:]==(2,y.ref.lease,"RESERVED",0)

def test_sr20_36_history_capacity_no_reset_other_resource_works(h):
    for i in range(lr.MAX_GRANTS):
        x=h.grant(op="op-"+str(i))
        assert x.ref.generation==i+1
        h.local().stop(x.ref,"stop-"+str(i),authority=h.stop)
    with pytest.raises(ContractError,match="LOCAL_HISTORY_FULL"):h.grant(op="overflow")
    assert h.rows("SELECT generation_hi FROM training_resources WHERE resource_id='local-a'")==[(lr.MAX_GRANTS,)]
    assert h.grant(alias=("enroll-a","worker-b")).ref.generation==1
    assert h.rows("SELECT COUNT(*) FROM execution_local_history WHERE resource_id='local-a'")==[(2*lr.MAX_GRANTS,)]

@pytest.mark.parametrize("phase",["grant","claim"])
def test_sr27_28_36_stop_in_commit_to_ack_window(h,phase):
    x=h.grant() if phase=="claim" else None
    ctx=mp.get_context("fork");ready=ctx.Event();release=ctx.Event();q=ctx.Queue()
    def writer():
        old=lr._Journal.append
        def append(self,kind,value):
            if kind=="COMMITTED":
                ready.set();assert release.wait(6)
            return old(self,kind,value)
        lr._Journal.append=append
        receipt=h.grant() if x is None else h.local().claim(x.ref,authority=h.op)
        q.put(receipt)
    p=ctx.Process(target=writer);p.start()
    try:
        assert ready.wait(4)
        body=json.loads(h.rows("SELECT payload FROM execution_local_history WHERE revision=0")[0][0])
        ref=lr.LocalRef(**body["ref"])
        old=h.local().stop(ref,"stop-a",authority=h.stop)
        assert old.state==("STOPPED" if phase=="grant" else "STOPPING")
        assert p.is_alive()
        release.set();p.join(4);assert p.exitcode==0
        receipt=q.get(timeout=2)
        assert receipt.state==("RESERVED" if phase=="grant" else "DISPATCH_PENDING")
        assert h.grant().state==old.state
        assert len(owners(h))==(0 if phase=="grant" else 1)
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()
        q.close()

@pytest.mark.parametrize("op",["grant","claim"])
@pytest.mark.parametrize("phase",["before","after"])
def test_sr29_31_33_34_local_process_death_fences_no_new_right(h,op,phase):
    x=h.grant() if op=="claim" else None
    def child():
        old=lr._Journal.append
        def append(self,kind,value):
            if phase=="before" and kind=="PENDING":
                old(self,kind,value);os._exit(79)
            if phase=="after" and kind=="COMMITTED":os._exit(79)
            return old(self,kind,value)
        lr._Journal.append=append
        h.grant() if x is None else h.local().claim(x.ref,authority=h.op)
    child_exit(child,79)
    h.ledger=h.open()
    if op=="grant" and phase=="before":
        assert not owners(h)
        with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):h.grant()
    else:
        hist=h.grant()
        assert hist.state==("UNKNOWN" if op=="claim" and phase=="after" else "RESERVED")
        with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):h.local().claim(hist.ref,authority=h.op)
        if hist.state=="UNKNOWN":
            assert h.local().recover(hist.ref,authority=h.recovery).state=="UNKNOWN"
        assert h.local().stop(hist.ref,"stop-a",authority=h.stop).state==("STOPPING" if hist.state=="UNKNOWN" else "STOPPED")
    with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):h.grant(op="new")
    assert h.grant(alias=("enroll-a","worker-b")).state=="RESERVED"

@pytest.mark.parametrize("op",["grant","claim"])
def test_sr32_local_real_busy_commit_definite_rollback(h,op):
    x=h.grant() if op=="claim" else None
    action=lambda:h.grant() if x is None else h.local().claim(x.ref,authority=h.op)
    with closing(sqlite3.connect(h.ledger.path)) as db:
        db.execute("BEGIN");db.execute("SELECT * FROM execution_local_history").fetchall()
        with pytest.raises(ContractError,match="DATABASE_HOLD") as e:action()
        assert e.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
    assert action().state==("RESERVED" if x is None else "DISPATCH_PENDING")
    lines=[json.loads(line)[0] for line in lr._path(h.path,"local-a").read_bytes().splitlines()]
    assert any(type(e) is list and e[1]=="ROLLED_BACK" for e in lines)

def test_sr33_34_whole_local_history_loss_detected_even_if_sql_graph_consistent(h):
    x=h.grant();h.local().stop(x.ref,"stop-a",authority=h.stop)
    with closing(sqlite3.connect(h.ledger.path)) as db,db:
        db.execute("DELETE FROM execution_local_history WHERE resource_id='local-a'")
        db.execute("UPDATE training_resources SET generation_hi=0 WHERE resource_id='local-a'")
    with pytest.raises(ContractError,match="SHARED_RESOURCE_HISTORY"):h.grant(op="new")
    assert h.grant(alias=("enroll-a","worker-b")).state=="RESERVED"

@pytest.mark.parametrize("field,value",[
    ("execution_ended",False),("joined",False),("restart_fenced",False),("incarnation","f"*64),
    ("expected_rev",2),("observed_at",99),("sequence",True),("origin","LIVE"),
])
def test_sr35_terminal_requires_exact_independent_evidence(h,field,value):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op)
    bad=h.sign(replace(h.evidence(c),**{field:value}))
    with pytest.raises(ContractError,match="LOCAL_|SHARED_RESOURCE_HISTORY"):h.local().terminal(bad)
    assert owners(h)[0][4]=="DISPATCH_PENDING"
    proof=h.evidence(c)
    assert h.local().terminal(proof).state=="STOPPED"
    assert h.local().terminal(proof).state=="STOPPED"
    assert not owners(h)

def test_sr35_foreign_key_and_replay_cannot_release_new_owner(h):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op);proof=h.evidence(c)
    with pytest.raises(ContractError,match="LOCAL_TERMINAL_SIGNATURE"):
        h.local().terminal(h.sign(proof,h.local_keys["local-b-producer"][0]))
    with pytest.raises(ContractError,match="LOCAL_TERMINAL_UNAUTHORIZED"):
        h.local().terminal(h.sign(replace(proof,producer_id="local-b-producer")))
    old=h.local().terminal(proof)
    y=h.grant(op="next");h.local().claim(y.ref,authority=h.op)
    assert h.local().terminal(proof)==old
    assert owners(h)[0][2:4]==(2,y.ref.lease)

def test_sr06_07_15_27_29_35_training_shared_projection_and_commitments(h):
    h.prepare();x=h.reserve()
    assert owners(h)==[("physical-a","TRAINING",x.permit.ref.generation,x.permit.ref.lease_id,"RESERVED",0)]
    h.claim(x);h.ledger=h.open()
    assert owners(h)[0][4:] == ("UNKNOWN",2)
    assert stop(h,x).state=="STOPPING"
    producer=IndependentFixtureProducer(h,x);producer.join_and_fence()
    assert h.ledger.accept_terminal_fixture(producer.evidence()).state=="STOPPED"
    assert owners(h)==[]
    rows=h.rows("SELECT event,sha256,journal_sequence FROM execution_training_history")
    assert {x[0] for x in rows}=={"GRANT","CLAIM","RECOVERY","STOP","TERMINAL"}
    with h.ledger._guard() as g:
        assert {v[2] for v in g.shared_transactions.values() if v[3]=="COMMITTED"}=={rd for event,rd,seq in rows if seq is not None}
    assert h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]

def test_sr33_34_cloud_grant_whole_metadata_loss(h):
    h.prepare();h.reserve()
    with closing(sqlite3.connect(h.ledger.path)) as db,db:
        for table in ("execution_resource_claims","execution_training_history","training_active_locks",
                      "training_quota_claims","training_attempts","training_tasks"):
            db.execute("DELETE FROM "+table)
    with pytest.raises(ContractError,match="SHARED_RESOURCE_HISTORY"):h.open()
    # Cloud admission journal is not a local execution authority.
    assert h.grant().state=="RESERVED"

def test_sr07_37_38_resume_shared_history_and_pin(tmp_path):
    f=ResumeFixture(tmp_path);inputs,_=f.ready();x=f.reserve_resume(inputs)
    assert f.h.rows("SELECT generation,lease_id,state FROM execution_resource_claims")==[(2,x.permit.ref.lease_id,"RESERVED")]
    f.claim_resume(inputs,x)
    assert f.h.rows("SELECT generation,state FROM execution_resource_claims")==[(2,"DISPATCH_PENDING")]
    f.reopen()
    assert f.h.rows("SELECT generation,state FROM execution_resource_claims")==[(2,"UNKNOWN")]
    assert stop(f.h,x).state=="STOPPING"
    assert f.h.rows("SELECT checkpoint_id FROM training_checkpoint_pins")==[(f.checkpoint.checkpoint_id,)]
    with f.h.ledger._guard() as g:
        assert {e[1] for e in g.shared_transactions.values()}=={"T1","T2","RESUME_T1","RESUME_T2"}
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("SETTLED",),("UNCERTAIN",)]

def test_sr37_max_width_static_registry_and_reserved_control_pages(tmp_path):
    # Actual configured maximum width/count, no simulated GPU/backend.
    mapping={BackendScope("a"*92+str(i).zfill(4),Backend.ZEROGPU,"r"*92+str(i).zfill(4)):"c"*92+str(i).zfill(4) for i in range(256)}
    aliases={("n"*92+str(i).zfill(4),"w"*92+str(i).zfill(4)):"l"*90+str(i%8) for i in range(64)}
    keys={("p"*95+str(i)):(secrets.token_bytes(32),("local-"+"l"*90+str(i),)) for i in range(8)}
    # Local ID <=96 after prefix, so shorten raw value by one.
    aliases={a:v[:-2]+v[-1] for a,v in aliases.items()}
    keys={n:(k,(s[0][:-2]+s[0][-1],)) for n,(k,s) in keys.items()}
    operator,observer,reader,stopper,recovery=[object() for _ in range(5)]
    ledger=lc.IsolatedTrainingLedger(tmp_path,operator=operator,observer=observer,reader=reader,stop=stopper,recovery=recovery,
        resource_map=mapping,clock=lambda:100,source=lambda scope:pytest.fail("cloud source"),
        local_aliases=aliases,local_terminal_producers=keys,create=True)
    loc=ledger.control().local_resources(lambda:100)
    claims=[]
    for i,(ns,w) in enumerate(list(aliases)[:8]):
        x=loc.reserve(ns,w,"LOCAL_TRAINING_PROBE","o"*96,"f"*64,authority=operator)
        claims.append(loc.claim(x.ref,authority=operator))
    with ledger._read() as db:
        sr.check_metadata_budget(db,0)
        fixed=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
            (SELECT name FROM sqlite_master WHERE tbl_name IN
            ('execution_resource_aliases','execution_resource_claims','training_resources','training_resource_map'))""").fetchone()[0]
        assert 4*fixed<=sr.SHARED_FIXED_BYTES
    for i,x in enumerate(claims):
        loc.recover(x.ref,authority=recovery)
        s=loc.stop(x.ref,"s"*96,authority=stopper)
        prod="p"*95+str(i)
        proof=lr.LocalTerminalEvidenceV1(x.ref,prod,"z"*96,1,100,s.revision,x.incarnation,True,True,True,"0"*64)
        proof=replace(proof,signature=hmac.new(keys[prod][0],b"arena-local-terminal-v1\x00"+proof.body(),sha256).hexdigest())
        assert loc.terminal(proof).state=="STOPPED"
    with ledger._read() as db:
        assert db.execute("SELECT COUNT(*) FROM execution_local_history").fetchone()==(40,)
        assert db.execute("SELECT max(length(payload)) FROM execution_local_history").fetchone()[0]<=lr.MAX_LOCAL_PAYLOAD
        lr._budget(db)
        assert sr.CP_BASE_BYTES==cp.BASE_BYTES==8388608
        assert lc.CHECKPOINT_STORE_CAP_BYTES==2000000000
        # 3 B-trees: each <= 2*N+1 pages without overflow. 5 events
        # per grant; 32 pages per grant plus empty-table allowance.
        assert sr.TRAINING_HISTORY_BYTES//(4*4096)>=30
        assert lr.HISTORY_BYTES//(4*4096)>=30


def test_sr28_29_30_restart_recovers_claimed_local_and_cloud_without_dispatch(h):
    h.prepare();x=h.reserve();h.claim(x)
    a=h.grant();b=h.grant("UPDATE","second",("enroll-a","worker-b"))
    h.local().claim(a.ref,authority=h.op)
    h.ledger=h.open()
    assert h.rows("SELECT resource_id,state FROM execution_resource_claims ORDER BY resource_id")==[
        ("local-a","UNKNOWN"),("local-b","RESERVED"),("physical-a","UNKNOWN")]
    assert h.ledger.control().recover_fixture(authority=h.recovery)==0
    h.ledger.guard_path.unlink()
    lr._path(h.path,"local-a").unlink()
    assert h.local().stop(a.ref,"stop-a",authority=h.stop).state=="STOPPING"
    assert h.local().stop(b.ref,"stop-b",authority=h.stop).state=="STOPPED"
    assert stop(h,x).state=="STOPPING"
    assert len(owners(h))==2


def test_sr37_cp_envelope_stops_new_training_grant_without_erasing_history(h):
    # No checkpoint file or extra metadata ticket is used to expand the
    # already approved BASE_BYTES envelope.
    last=None
    for i in range(16):
        h.now=100+i
        inputs=h.inputs(suffix="-budget-"+str(i))
        h.prepare(inputs)
        before=h.rows("SELECT count(*) FROM training_attempts")[0][0]
        try:x=h.reserve(inputs)
        except ContractError as e:
            assert str(e)=="STORAGE_HOLD"
            assert before>=1 and h.rows("SELECT count(*) FROM training_attempts")==[(before,)]
            assert h.rows("SELECT count(*) FROM execution_training_history")==[(2*before,)]
            assert owners(h)==[]
            assert h.ledger.read(last[0][0],authority=h.reader).state=="STOPPED"
            assert stop(h,last[1],"budget-stop-"+str(i-1)).state=="STOPPED"
            break
        assert stop(h,x,"budget-stop-"+str(i)).state=="STOPPED"
        last=inputs,x
    else:pytest.fail("bounded history never saturated")
    assert h.grant().state=="RESERVED"
    with h.ledger._read() as db:
        sr.check_metadata_budget(db,0)
        assert db.execute("SELECT * FROM training_store_policy").fetchall()==[(1,2000000000)]


def test_sr37_max_local_control_history_preserves_independent_namespace(h):
    loc=h.local()
    for i in range(lr.MAX_GRANTS):
        x=h.grant(op="full-cycle-"+str(i))
        c=loc.claim(x.ref,authority=h.op)
        loc.recover(x.ref,authority=h.recovery)
        s=loc.stop(x.ref,"full-stop-"+str(i),authority=h.stop)
        loc.terminal(h.evidence(c,s.revision,i+1))
    assert h.rows("SELECT COUNT(*) FROM execution_local_history")==[(5*lr.MAX_GRANTS,)]
    with pytest.raises(ContractError,match="LOCAL_HISTORY_FULL"):h.grant(op="after-full")
    assert h.grant(alias=("enroll-a","worker-b")).state=="RESERVED"
    with h.ledger._read() as db:
        lr._budget(db)
        sr.check_metadata_budget(db,0)
    assert h.rows("SELECT generation_hi FROM training_resources WHERE resource_id='local-a'")==[(lr.MAX_GRANTS,)]


def test_sr18_28_local_admission_while_actual_cloud_arbiter_held(h):
    h.prepare();x=h.reserve();h.claim(x)
    ctx=mp.get_context("fork");ready=ctx.Event();release=ctx.Event()
    def hold():
        with h.ledger._guard():
            ready.set();assert release.wait(5)
    proc=ctx.Process(target=hold);proc.start()
    try:
        assert ready.wait(3)
        a=h.grant()
        assert h.local().claim(a.ref,authority=h.op).state=="DISPATCH_PENDING"
        assert stop(h,x).state=="STOPPING"
        assert proc.is_alive()
    finally:
        release.set();proc.join(4)
        if proc.is_alive():proc.terminate();proc.join()
    assert proc.exitcode==0
    assert len(owners(h))==2


@pytest.mark.parametrize("op",["grant","claim"])
@pytest.mark.parametrize("phase",["before","after"])
def test_sr32_local_ambiguous_sqlite_commit_never_confers_new_claim(h,op,phase,monkeypatch):
    x=h.grant() if op=="claim" else None
    action=lambda:h.grant() if x is None else h.local().claim(x.ref,authority=h.op)
    real=sqlite3.connect
    class Fault(sqlite3.Connection):
        def commit(self):
            if phase=="after":super().commit()
            raise sqlite3.OperationalError("isolated ambiguous COMMIT")
    with monkeypatch.context() as mm:
        mm.setattr(sqlite3,"connect",lambda *a,**kw:real(*a,**kw,factory=Fault))
        with pytest.raises(ContractError,match="DATABASE_HOLD"):action()
    h.ledger=h.open()
    with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):h.grant(op="new")
    if x is not None or phase=="after":
        r=h.grant()
        expected="UNKNOWN" if op=="claim" and phase=="after" else "RESERVED"
        assert r.state==expected
        assert h.local().stop(r.ref,"stop-a",authority=h.stop).state==("STOPPING" if expected=="UNKNOWN" else "STOPPED")
    assert h.grant(alias=("enroll-a","worker-b")).state=="RESERVED"


def test_sr33_34_older_acknowledged_loss_not_masked_by_newer_pending(h):
    x=h.grant();h.local().stop(x.ref,"stop-a",authority=h.stop)
    def child():
        old=lr._Journal.append
        def append(self,kind,value):
            if kind=="COMMITTED":os._exit(79)
            return old(self,kind,value)
        lr._Journal.append=append
        h.grant(op="new")
    child_exit(child,79)
    assert h.grant(op="new").state=="RESERVED"
    # Exact whole-set loss of an older reservation even while the newer
    # pending record exists. It must not be interpreted as no history.
    h.fixture_sql("DELETE FROM execution_local_history WHERE resource_id='local-a' AND generation=1")
    with pytest.raises(ContractError,match="SHARED_RESOURCE_HISTORY"):h.grant(op="new")


def test_sr35_36_terminal_replay_without_clock_remains_historical(h):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op);proof=h.evidence(c)
    old=h.local().terminal(proof);y=h.grant(op="next")
    ctl=h.ledger.control().local_resources(lambda:pytest.fail("historical replay sampled clock"))
    assert ctl.terminal(proof)==old
    assert owners(h)[0][2:4]==(2,y.ref.lease)


@pytest.mark.parametrize("phase",["before-pending","after-ack"])
def test_sr31_local_process_death_at_other_grant_boundaries(h,phase):
    def child():
        old=lr._Journal.append
        def append(self,kind,value):
            if phase=="before-pending" and kind=="PENDING":os._exit(79)
            result=old(self,kind,value)
            if phase=="after-ack" and kind=="COMMITTED":os._exit(79)
            return result
        lr._Journal.append=append
        h.grant()
    child_exit(child,79)
    h.ledger=h.open()
    if phase=="before-pending":
        assert owners(h)==[]
        assert h.rows("SELECT COUNT(*) FROM execution_local_history")==[(0,)]
        assert h.grant().ref.generation==1
    else:
        assert owners(h)[0][4]=="RESERVED"
        assert h.grant().ref.generation==1
        assert h.rows("SELECT COUNT(*) FROM execution_local_history")==[(1,)]
        with pytest.raises(ContractError,match="RESOURCE_BUSY"):h.grant(op="another")


def test_sr32_local_busy_begin_no_pending_or_mutation(h):
    before=lr._path(h.path,"local-a").read_bytes()
    with closing(sqlite3.connect(h.ledger.path)) as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ContractError,match="DATABASE_HOLD") as e:h.grant()
        assert e.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
        db.rollback()
    assert lr._path(h.path,"local-a").read_bytes()==before
    assert owners(h)==[] and h.rows("SELECT COUNT(*) FROM execution_local_history")==[(0,)]
    assert h.grant().ref.generation==1


def test_sr34_rehashed_local_receipt_and_matching_owner_still_denied(h):
    x=h.grant()
    payload=h.rows("SELECT payload FROM execution_local_history")[0][0]
    body=json.loads(payload);body["ref"]["request_sha256"]="e"*64
    changed=lr.raw(body);rd=lr.digest(changed)
    with closing(sqlite3.connect(h.ledger.path)) as db,db:
        db.execute("UPDATE execution_local_history SET payload=?,sha256=?",(changed,rd))
        db.execute("UPDATE execution_resource_claims SET receipt_sha256=?",(rd,))
    # Internally consistent SQL graph is not sufficient authority.
    with h.ledger._read() as db:
        lr.check_graph(db,h.ledger._store_uuid,h.aliases,h.local_keys)
    with pytest.raises(ContractError,match="SHARED_RESOURCE_HISTORY"):h.grant()
