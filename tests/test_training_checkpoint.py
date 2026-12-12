"""B3C: trusted synthetic runtime/state; no ML, providers, resume or settlement."""
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
import multiprocessing as mp
import os
import errno
import mmap
from pathlib import Path
import secrets
import sqlite3

import pytest

import training_checkpoint as cp
import training_lifecycle as lc
from training_backend import ContractError, digest, lineage_digest
from test_training_lifecycle import Harness
from test_training_lifecycle_stop import locks
from test_training_lifecycle_terminal import TerminalHarness, IndependentFixtureProducer


def stop(h,x):
    return h.ledger.control().stop_fixture(x.permit.ref,x.permit.request_sha256,"checkpoint-stop",authority=h.stop)


def state_json(data):
    return lc._guard_bytes(data)


class Fixture:
    def __init__(self,path,terminal=False,large=False,multi=False):
        self.h=(TerminalHarness if terminal else Harness)(path)
        self.h.prepare()
        self.x=self.h.reserve()
        self.h.claim(self.x)
        self.keys={k:secrets.token_bytes(32) for k in ("producer","readback","inventory","delete")}
        self.profile=self.make_profile(self.h.r,self.h.p)
        if large:
            self.profile=replace(self.profile,tensors=(("adapter","bf16",(500_000_000,)),*self.profile.tensors[1:]))
        self.profiles=(self.profile,)
        self.other=None
        if multi:
            self.other=self.h.inputs(account="account-b",resource="space-b",suffix="-other")
            p=self.make_profile(self.other[0],self.other[3])
            if large:
                p=replace(p,tensors=self.profile.tensors)
            self.profiles+=(p,)
        self.store=self.open(create=True)

    @staticmethod
    def make_profile(r,p):
        return cp.CheckpointProfile(r.scope,lineage_digest(r),digest(p),"d"*40,"e"*64,
            "fixture-abi","fixture-linux","bf16",r.plan.hardware,"a"*64,"b"*64,17,("q_proj",),
            (("adapter","bf16",(2,2)),("optimizer-m","f32",(2,2)),("optimizer-v","f32",(2,2))),
            p.max_optimizer_steps,True,True)

    def source(self,kind,challenge,scan):
        payload={"challenge":challenge,"result":scan()}
        return {"payload":payload,"signature":cp._signature(self.keys[kind],kind,state_json(payload))}

    def open(self,create=False,**kw):
        cfg=dict(profiles=self.profiles,keys=self.keys,readback_source=lambda c,s:self.source("readback",c,s),
                 inventory_source=lambda c,s:self.source("inventory",c,s),create=create)
        cfg.update(kw)
        return cp.FixtureCheckpointStore(self.h.ledger,**cfg)

    def statement(self,step=1,identifier=None,prior=None):
        h=self.h
        if prior is None:
            head=h.rows("SELECT checkpoint_id,manifest_sha256 FROM training_checkpoint_heads WHERE task_id=?",(h.r.task_id,))
            prior=head[0] if head else (None,None)
        files={
            "adapter.bin":bytes(range(8)),
            "optimizer-m.bin":bytes(range(16)),
            "optimizer-v.bin":bytes(range(16,32)),
            "optimizer.json":state_json({"step":step,"kind":"adamw-fixture","slots":["optimizer-m","optimizer-v"]}),
            "scheduler.json":state_json({"step":step,"position":step}),
            "rng-python.json":state_json({"state":[11,12]}),
            "rng-cpu.json":state_json({"state":[13,14]}),
            "rng-gpu.json":state_json({"state":[15,16]}),
            "sampler.json":state_json({"cursor":step*2,"order_sha256":self.profile.order_sha256}),
            "scaler.json":state_json({"scale":32,"growth_tracker":step}),
        }
        tensors={r:(d,list(s)) for r,d,s in self.profile.tensors}
        entries=[]
        for name,data in sorted(files.items(),key=lambda x:x[0].rsplit(".",1)[0]):
            role=name.rsplit(".",1)[0]
            is_tensor=role in tensors
            dtype,shape=tensors.get(role,(None,None))
            entries.append(dict(role=role,name=name,format="raw-le-v1" if is_tensor else "canonical-json-v1",
                                size=cp._tensor_size(dtype,shape) if is_tensor else len(data),sha256=cp._sha(data),dtype=dtype,shape=shape,tensor_id=role if is_tensor else None))
        incarnation=h.rows("SELECT e.incarnation FROM training_execution_claims e JOIN training_attempts a ON a.id=e.attempt_id WHERE a.lease_id=?",(self.x.permit.ref.lease_id,))[0][0]
        rev=h.rows("SELECT state_rev FROM training_attempts WHERE lease_id=?",(self.x.permit.ref.lease_id,))[0][0]
        body=dict(schema=1,origin="SYNTHETIC_FIXTURE",store_uuid=h.ledger._store_uuid,
            checkpoint_id=identifier or "checkpoint-"+str(step),ref=asdict(self.x.permit.ref),request=asdict(h.r),
            request_sha256=self.x.permit.request_sha256,lineage_sha256=lineage_digest(h.r),profile_sha256=digest(h.p),
            runtime=asdict(self.profile),resource_id=h.mapping[h.r.scope],mapping_rev=1,incarnation=incarnation,
            previous_checkpoint=prior[0],previous_manifest_sha256=prior[1],step=step,sampler_cursor=step*2,
            accumulation_index=0,observed_at=h.now,expected_rev=rev,files=entries,total_bytes=sum(e["size"] for e in entries))
        return self.sign(body),files

    def sign(self,body,key=None):
        raw=state_json(body)
        return cp.CheckpointManifestV1(raw,cp._signature(key or self.keys["producer"],"producer",raw))

    def publish(self,step=1):
        m,files=self.statement(step)
        self.store.reserve_fixture(m)
        self.store.stage_fixture(m,files)
        return m,self.store.promote_fixture(m)

    def auth_delete(self,plan,identifier="delete-a"):
        body={k:plan[k] for k in ("schema","origin","store_uuid","checkpoint_id","revision","manifest_sha256")}
        body.update(plan_sha256=cp._digest(plan),delete_id=identifier)
        return {"payload":body,"signature":cp._signature(self.keys["delete"],"delete",state_json(body))}

    def snapshot(self):
        return tuple(tuple(self.h.rows("SELECT * FROM "+t)) for t in (
            "training_checkpoints","training_storage_charges","training_checkpoint_receipts",
            "training_checkpoint_heads","training_checkpoint_pins","training_quota_claims",
            "training_attempts","training_active_locks"))


@pytest.fixture
def f(tmp_path):
    return Fixture(tmp_path)


def deny(call,code):
    with pytest.raises(ContractError,match=code):
        call()


@pytest.mark.parametrize("role",["readback","inventory","delete"])
def test_cp01_producer_key_separation(f,role):
    m,_=f.statement()
    bad=f.sign(cp._json(m.payload),f.keys[role])
    before=f.snapshot()
    deny(lambda:f.store.reserve_fixture(bad),"CHECKPOINT_UNAUTHORIZED")
    assert before==f.snapshot()
    badkeys=dict(f.keys);badkeys["producer"]=badkeys["delete"]
    deny(lambda:f.open(keys=badkeys),"CHECKPOINT_CONFIGURATION")


@pytest.mark.parametrize("field,value",[
    ("incarnation","f"*64),("request_sha256","f"*64),("lineage_sha256","f"*64),
    ("resource_id","foreign"),("mapping_rev",2),("store_uuid","f"*32),
    ("step",4),("step",True),("accumulation_index",1),("observed_at",69),
    ("expected_rev",2)])
def test_cp02_03_39_bound_manifest(f,field,value):
    m,_=f.statement()
    body=cp._json(m.payload);body[field]=value
    before=f.snapshot()
    deny(lambda:f.store.reserve_fixture(f.sign(body)),"CHECKPOINT_")
    assert f.snapshot()==before


@pytest.mark.parametrize("field,value",[("task_id","other-task"),("operation_id","other-op"),("attempt_id","other-attempt"),
    ("lease_id","other-lease"),("generation",2)])
def test_cp02_exact_attempt(f,field,value):
    m,_=f.statement();body=cp._json(m.payload);body["ref"][field]=value
    deny(lambda:f.store.reserve_fixture(f.sign(body)),"CHECKPOINT_BINDING")


@pytest.mark.parametrize("role",["optimizer-m","optimizer-v","optimizer","scheduler","rng-python","rng-cpu","rng-gpu","sampler","scaler"])
def test_cp04_08_missing_state(f,role):
    m,_=f.statement();body=cp._json(m.payload)
    body["files"]=[x for x in body["files"] if x["role"]!=role]
    deny(lambda:f.store.reserve_fixture(f.sign(body)),"CHECKPOINT_INCOMPLETE")


@pytest.mark.parametrize("kind",["size","dtype","shape","traversal","wrong-format","duplicate","runtime","noncanonical","oversize","bool-size"])
def test_cp06_07_strict_manifest(f,kind):
    m,_=f.statement();b=cp._json(m.payload)
    if kind=="size":b["files"][0]["size"]+=1
    elif kind=="dtype":b["files"][0]["dtype"]="i64"
    elif kind=="shape":b["files"][0]["shape"]=[4,1]
    elif kind=="traversal":b["files"][0]["name"]="../outside"
    elif kind=="wrong-format":b["files"][0]["format"]="pickle"
    elif kind=="duplicate":b["files"].append(b["files"][0])
    elif kind=="runtime":b["runtime"]["scaler"]=False
    elif kind=="bool-size":b["files"][0]["size"]=True
    if kind=="noncanonical":
        raw=m.payload+b" "
        bad=cp.CheckpointManifestV1(raw,cp._signature(f.keys["producer"],"producer",raw))
    elif kind=="oversize":
        raw=b" "* (cp.MANIFEST_MAX+1)
        bad=cp.CheckpointManifestV1(raw,cp._signature(f.keys["producer"],"producer",raw))
    else:bad=f.sign(b)
    deny(lambda:f.store.reserve_fixture(bad),"CHECKPOINT_")


def test_cp05_stage_hash_and_full_state_readback(f):
    m,files=f.statement()
    r=f.store.reserve_fixture(m)
    bad=dict(files);bad["adapter.bin"]=b"x"*len(files["adapter.bin"])
    deny(lambda:f.store.stage_fixture(m,bad),"CHECKPOINT_READBACK")
    assert f.store.recover_fixture()["checkpoints"][r.checkpoint_id]["name"] is None
    f.store.stage_fixture(m,files)
    name=f.store.root/("s-"+r.revision)/"adapter.bin"
    name.write_bytes(b"x"*len(files["adapter.bin"]))
    deny(lambda:f.store.promote_fixture(m),"CHECKPOINT_READBACK")
    assert f.h.rows("SELECT * FROM training_checkpoint_heads")==[]


def test_cp06_invalid_optimizer_boundary_state(f):
    m,files=f.statement()
    b=cp._json(m.payload)
    files["optimizer.json"]=state_json({"step":2,"kind":"adamw-fixture","slots":["optimizer-m","optimizer-v"]})
    for item in b["files"]:
        if item["name"]=="optimizer.json":item.update(size=len(files[item["name"]]),sha256=cp._sha(files[item["name"]]))
    b["total_bytes"]=sum(e["size"] for e in b["files"])
    m=f.sign(b);f.store.reserve_fixture(m)
    deny(lambda:f.store.stage_fixture(m,files),"CHECKPOINT_FORMAT")


def test_cp09_10_11_13_14_charge_arithmetic():
    cap=cp.CHECKPOINT_STORE_CAP_BYTES
    rest=cap-cp.BASE_BYTES-2*cp.METADATA_BYTES
    a=(rest-1,cp.METADATA_BYTES,0,0)
    b=(1,cp.METADATA_BYTES,1,0)
    assert cp.charged_bytes([a,b])==cap
    deny(lambda:cp.charged_bytes([a,(2,cp.METADATA_BYTES,0,0)]),"STORAGE_HOLD")
    deny(lambda:cp.charged_bytes([a,(1,cp.METADATA_BYTES,2,0)]),"STORAGE_HOLD")
    assert cp.charged_bytes([a,(1,cp.METADATA_BYTES,1,1)])==cap-1
    deny(lambda:cp.charged_bytes([(True,cp.METADATA_BYTES,0,0)]),"STORAGE_HOLD")


def test_cp06_13_18_25_reservation_orphan_charged(f):
    m,files=f.statement()
    before=f.store.recover_fixture()["used_bytes"]
    r=f.store.reserve_fixture(m)
    assert f.store.reserve_fixture(m)==r
    pending=f.store.recover_fixture()
    assert pending["used_bytes"]>before
    assert pending["checkpoints"][r.checkpoint_id]["name"] is None
    f.store.stage_fixture(m,files)
    assert f.store.recover_fixture()["used_bytes"]==pending["used_bytes"]
    assert f.open().recover_fixture()["checkpoints"][r.checkpoint_id]["state"]=="STAGING"
    assert f.h.rows("SELECT * FROM training_checkpoint_heads")==[]


@pytest.mark.parametrize("kind",["extra","symlink","hardlink","foreign-revision","double-copy"])
def test_cp15_16_inventory_fail_closed(f,kind):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    stage=f.store.root/("s-"+r.revision)
    if kind=="extra":(stage/"extra").write_bytes(b"unknown")
    elif kind=="symlink":(stage/"adapter.bin").unlink();(stage/"adapter.bin").symlink_to("/etc/passwd")
    elif kind=="hardlink":os.link(stage/"adapter.bin",stage/"unknown")
    elif kind=="foreign-revision":(f.store.root/"r-foreign").mkdir()
    else:(f.store.root/("r-"+r.revision)).mkdir()
    deny(f.store.recover_fixture,"STORAGE_INVENTORY")
    assert f.h.rows("SELECT * FROM training_checkpoint_heads")==[]


def test_cp16_foreign_store_identity(f):
    f.store.root.rename(f.store.root.with_name("old-store"))
    f.store.root.mkdir(mode=0o700)
    (f.store.root/cp.LOCK_NAME).touch(mode=0o600)
    deny(f.open,"STORAGE_IDENTITY")


def test_cp16_configuration_pinned(f):
    bad=dict(f.keys);bad["producer"]=secrets.token_bytes(32)
    deny(lambda:f.open(keys=bad),"STORAGE_IDENTITY")


def test_cp08_21_23_promotion_history(f):
    m,files=f.statement()
    r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    out=f.store.promote_fixture(m)
    assert out.state=="COMMITTED" and out.revision==r.revision and not out.live_allowed
    assert f.store.promote_fixture(m)==out
    assert f.open().promote_fixture(m)==out
    assert (f.store.root/("r-"+r.revision)).is_dir()
    assert not (f.store.root/("s-"+r.revision)).exists()
    assert f.h.rows("SELECT checkpoint_id,step FROM training_checkpoint_heads")==[(r.checkpoint_id,1)]
    body=cp._json(m.payload);body["sampler_cursor"]+=1
    deny(lambda:f.store.reserve_fixture(f.sign(body)),"CHECKPOINT_ID_CONFLICT")


@pytest.mark.parametrize("kind",["no-scan","wrong-key","wrong-result","wrong-challenge","repeat-scan"])
def test_cp01_21_independent_readback(f,kind):
    m,files=f.statement();f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    def bad(challenge,scan):
        result=scan() if kind!="no-scan" else {"files_sha256":"a"*64,"observed_bytes":1}
        if kind=="wrong-result":result["observed_bytes"]+=1
        if kind=="wrong-challenge":challenge["nonce"]="f"*64
        if kind=="repeat-scan":
            try:scan()
            except ContractError:pass
        payload={"challenge":challenge,"result":result}
        return {"payload":payload,"signature":cp._signature(f.keys["producer" if kind=="wrong-key" else "readback"],"readback",state_json(payload))}
    f.store._readback_source=bad
    deny(lambda:f.store.promote_fixture(m),"CHECKPOINT_")
    assert f.h.rows("SELECT * FROM training_checkpoint_heads")==[]
    assert f.store.recover_fixture()["checkpoints"]["checkpoint-1"]["state"]=="STAGING"


def test_cp22_stale_cas_fences_older_candidate(f):
    a,files=f.statement(1);f.store.reserve_fixture(a);f.store.stage_fixture(a,files)
    b,files=f.statement(2);f.store.reserve_fixture(b);f.store.stage_fixture(b,files)
    f.store.promote_fixture(b)
    deny(lambda:f.store.promote_fixture(a),"CHECKPOINT_FENCED")
    assert f.h.rows("SELECT checkpoint_id,step FROM training_checkpoint_heads")==[("checkpoint-2",2)]


def test_cp27_28_30_retention_protects_latest_two(f):
    for step in (1,2,3):f.publish(step)
    before=f.store.recover_fixture()["used_bytes"]
    for n in (2,3):deny(lambda:f.store.plan_delete_fixture("checkpoint-"+str(n)),"CHECKPOINT_PROTECTED")
    plan=f.store.plan_delete_fixture("checkpoint-1")
    auth=f.auth_delete(plan)
    out=f.store.delete_fixture(auth)
    assert out.state=="DELETED" and f.store.delete_fixture(auth)==out
    assert f.store.recover_fixture()["used_bytes"]<before
    assert f.h.rows("SELECT released FROM training_storage_charges ORDER BY checkpoint_id")==[(1,),(0,),(0,)]
    assert len(f.h.rows("SELECT * FROM training_checkpoints"))==3
    assert f.h.rows("SELECT checkpoint_id FROM training_checkpoint_heads")==[("checkpoint-3",)]


def test_cp29_conservative_pin_blocks_deletion(f):
    for step in (1,2,3):f.publish(step)
    aid=f.h.rows("SELECT id FROM training_attempts")[0][0]
    f.h.fixture_sql("INSERT INTO training_checkpoint_pins VALUES (?,?)",(aid,"checkpoint-1"))
    deny(lambda:f.store.plan_delete_fixture("checkpoint-1"),"CHECKPOINT_PROTECTED")


def test_cp30_pending_delete_keeps_charge_until_observed(f):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    before=f.store.recover_fixture()["used_bytes"]
    auth=f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id))
    f.store._inventory_source=lambda c,s:{"payload":{"challenge":c,"result":{"absent":True,"readers_drained":True}},
        "signature":"0"*64}
    deny(lambda:f.store.delete_fixture(auth),"CHECKPOINT_PROOF")
    assert f.store.recover_fixture()["used_bytes"]==before
    assert f.h.rows("SELECT state FROM training_checkpoints")==[("DELETING",)]
    assert f.h.rows("SELECT released FROM training_storage_charges")==[(0,)]
    assert f.open().delete_fixture(auth).state=="DELETED"
    assert f.h.rows("SELECT released FROM training_storage_charges")==[(1,)]


def test_cp31_stop_during_readback_and_no_new_ticket(f):
    m,files=f.statement();f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    def source(challenge,scan):
        p=f.source("readback",challenge,scan)
        assert stop(f.h,f.x).state=="STOPPING"
        return p
    f.store._readback_source=source
    out=f.store.promote_fixture(m)
    assert out.state=="COMMITTED" and len(locks(f.h))==3
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]
    new,_=f.statement(2)
    deny(lambda:f.store.reserve_fixture(new),"CHECKPOINT_")


def test_cp32_terminal_wins_before_cas(tmp_path):
    f=Fixture(tmp_path,terminal=True)
    m,files=f.statement();f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    producer=IndependentFixtureProducer(f.h,f.x);producer.join_and_fence()
    def source(c,s):
        p=f.source("readback",c,s)
        f.h.ledger.accept_terminal_fixture(producer.evidence())
        return p
    f.store._readback_source=source
    deny(lambda:f.store.promote_fixture(m),"CHECKPOINT_FENCED")
    assert not f.h.rows("SELECT * FROM training_checkpoint_heads")
    assert f.h.rows("SELECT released FROM training_storage_charges")==[(0,)]
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]


def test_cp32_checkpoint_first_survives_terminal(tmp_path):
    f=Fixture(tmp_path,terminal=True)
    _,r=f.publish()
    producer=IndependentFixtureProducer(f.h,f.x);producer.join_and_fence()
    f.h.ledger.accept_terminal_fixture(producer.evidence())
    assert f.open().recover_fixture()["checkpoints"][r.checkpoint_id]["state"]=="COMMITTED"
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]
    assert locks(f.h)==[]


def test_cp48_checkpoint_metadata_damage_does_not_block_independent_stop(f):
    f.publish()
    f.h.fixture_sql("UPDATE training_checkpoint_heads SET checkpoint_id='missing-checkpoint'")
    deny(f.store.recover_fixture,"STORAGE_LEDGER")
    assert stop(f.h,f.x).state=="STOPPING" and len(locks(f.h))==3


def child_exit(target,code):
    p=mp.get_context("fork").Process(target=target);p.start()
    try:
        p.join(10);assert p.exitcode==code
    finally:
        if p.is_alive():p.terminate();p.join()


def test_cp12_multiprocess_last_reservation(tmp_path):
    f=Fixture(tmp_path,large=True)
    a,_=f.statement(1);b,_=f.statement(2)
    ctx=mp.get_context("fork");barrier=ctx.Barrier(2);out=ctx.Queue()
    def writer(m):
        barrier.wait(5)
        try:
            r=f.store.reserve_fixture(m)
            out.put(r.state)
        except ContractError as e:out.put(str(e))
    ps=[ctx.Process(target=writer,args=(m,)) for m in (a,b)]
    for p in ps:p.start()
    try:
        results=[out.get(timeout=8) for _ in ps]
        for p in ps:p.join(5);assert p.exitcode==0
        assert sorted(results)==["STAGING","STORAGE_HOLD"]
        used=f.store.recover_fixture()["used_bytes"]
        assert 1_000_000_000<used<cp.CHECKPOINT_STORE_CAP_BYTES
        assert len(f.h.rows("SELECT * FROM training_storage_charges"))==1
        assert all(x.name==cp.LOCK_NAME for x in f.store.root.iterdir())
    finally:
        for p in ps:
            if p.is_alive():p.terminate();p.join()
        out.close()


def test_cp11_13_multitask_orphan_reservation_counts(tmp_path):
    f=Fixture(tmp_path,terminal=True,large=True,multi=True)
    a,_=f.statement()
    f.store.reserve_fixture(a)
    producer=IndependentFixtureProducer(f.h,f.x);producer.join_and_fence()
    f.h.ledger.accept_terminal_fixture(producer.evidence())
    h=f.h;h.now=101
    f.other=h.inputs(account="account-b",resource="space-b",suffix="-other")
    h.prepare(f.other)
    f.x=h.reserve(f.other);h.claim(f.x,f.other)
    h.r,h.q,h.c,h.p=f.other
    f.profile=f.profiles[1]
    b,_=f.statement(identifier="other-checkpoint")
    deny(lambda:f.store.reserve_fixture(b),"STORAGE_HOLD")
    assert len(h.rows("SELECT * FROM training_storage_charges"))==1
    assert f.store.recover_fixture()["used_bytes"]>1_000_000_000
    assert h.rows("SELECT settlement_state FROM training_quota_claims ORDER BY attempt_id")==[("UNCERTAIN",),("UNCERTAIN",)]


@pytest.mark.parametrize("stage",["before","after"])
def test_cp17_18_reservation_process_death(f,stage):
    m,files=f.statement()
    def child():
        old=lc._AdmissionGuard._append
        def append(self,event):
            if event[0]=="TX_PENDING" and event[2]=="CP_RESERVE" and stage=="before":
                old(self,event);os._exit(61)
            if event[0]=="TX_RESOLVED" and stage=="after":os._exit(61)
            return old(self,event)
        lc._AdmissionGuard._append=append
        f.store.reserve_fixture(m)
    child_exit(child,61)
    h=f.h;h.ledger=h.open();f.store=f.open()
    rows=h.rows("SELECT state FROM training_checkpoints")
    assert rows==([("STAGING",)] if stage=="after" else [])
    assert all(x.name==cp.LOCK_NAME for x in f.store.root.iterdir())
    if stage=="after":
        r=f.store.reserve_fixture(m)
        assert r.state=="STAGING"
        deny(lambda:f.store.stage_fixture(m,files),"COMMIT_HOLD")
    else:
        deny(lambda:f.store.reserve_fixture(m),"COMMIT_HOLD")
    assert stop(h,f.x).state=="STOPPING"


@pytest.mark.parametrize("failure",["short","enospc","file-fsync"])
def test_cp19_20_partial_write_is_charged(f,monkeypatch,failure):
    m,files=f.statement();r=f.store.reserve_fixture(m)
    used=f.store.recover_fixture()["used_bytes"]
    real_write=os.write;real_sync=os.fsync
    def target(fd):
        return "/s-"+r.revision+"/" in os.readlink("/proc/self/fd/"+str(fd))
    def write(fd,data):
        if target(fd):
            if failure=="short":return real_write(fd,data[:1])
            if failure=="enospc":raise OSError(errno.ENOSPC,"fixture full")
        return real_write(fd,data)
    def sync(fd):
        if target(fd) and failure=="file-fsync":raise OSError(errno.EIO,"fixture sync")
        return real_sync(fd)
    with monkeypatch.context() as mm:
        mm.setattr(os,"write",write);mm.setattr(os,"fsync",sync)
        deny(lambda:f.store.stage_fixture(m,files),"STORAGE_SHORT_WRITE|STORAGE_HOLD")
    status=f.store.recover_fixture()
    assert status["used_bytes"]==used and status["checkpoints"][r.checkpoint_id]["state"]=="STAGING"
    assert not status["checkpoints"][r.checkpoint_id]["complete"]
    deny(lambda:f.store.promote_fixture(m),"CHECKPOINT_READBACK")
    deny(lambda:f.store.stage_fixture(m,files),"STORAGE_ORPHAN")
    assert f.store.delete_fixture(f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id))).state=="DELETED"


@pytest.mark.parametrize("phase",["rename","parent-fsync"])
def test_cp20_26_failed_promotion_no_auto_replay(f,monkeypatch,phase):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    real=os.fsync
    def fail(*args):raise OSError(errno.EIO,"fixture rename")
    def sync(fd):
        if (f.store.root/("r-"+r.revision)).exists() and os.readlink("/proc/self/fd/"+str(fd))==str(f.store.root):
            raise OSError(errno.EIO,"fixture parent sync")
        return real(fd)
    with monkeypatch.context() as mm:
        if phase=="rename":mm.setattr(cp,"_rename_noreplace",fail)
        else:mm.setattr(os,"fsync",sync)
        deny(lambda:f.store.promote_fixture(m),"STORAGE_HOLD")
    assert f.h.rows("SELECT * FROM training_checkpoint_heads")==[]
    assert f.open().recover_fixture()["checkpoints"][r.checkpoint_id]["state"]=="STAGING"
    assert f.store.promote_fixture(m).state=="COMMITTED"


@pytest.mark.parametrize("phase",["before","after"])
def test_cp24_promotion_process_death(f,phase):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    def child():
        original=lc._AdmissionGuard._append
        def append(self,event):
            if phase=="before" and event[0]=="TX_PENDING" and event[2]=="CP_PROMOTE":
                original(self,event);os._exit(62)
            if phase=="after" and event[0]=="TX_RESOLVED":os._exit(62)
            return original(self,event)
        lc._AdmissionGuard._append=append
        f.store.promote_fixture(m)
    child_exit(child,62)
    f.h.ledger=f.h.open();f.store=f.open()
    assert (f.store.root/("r-"+r.revision)).exists()
    assert f.h.rows("SELECT state FROM training_checkpoints")==[("COMMITTED" if phase=="after" else "STAGING",)]
    if phase=="after":
        assert f.store.promote_fixture(m).state=="COMMITTED"
        assert len(f.h.rows("SELECT * FROM training_checkpoint_heads"))==1
    else:
        deny(lambda:f.store.promote_fixture(m),"COMMIT_HOLD")
        assert not f.h.rows("SELECT * FROM training_checkpoint_heads")
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]
    assert stop(f.h,f.x).state=="STOPPING"


@pytest.mark.parametrize("phase",["before","after"])
def test_cp24_ambiguous_sqlite_commit(f,monkeypatch,phase):
    m,files=f.statement();f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    real=sqlite3.connect
    class Fault(sqlite3.Connection):
        def commit(self):
            if phase=="after":super().commit()
            raise sqlite3.OperationalError("isolated ambiguous CP commit")
    with monkeypatch.context() as mm:
        mm.setattr(sqlite3,"connect",lambda *a,**kw:real(*a,**kw,factory=Fault))
        deny(lambda:f.store.promote_fixture(m),"DATABASE_HOLD")
    f.h.ledger=f.h.open();f.store=f.open()
    if phase=="after":assert f.store.promote_fixture(m).state=="COMMITTED"
    else:deny(lambda:f.store.promote_fixture(m),"COMMIT_HOLD")
    assert f.h.rows("SELECT state FROM training_checkpoints")==[("COMMITTED" if phase=="after" else "STAGING",)]


def test_cp30_open_reader_lock_blocks_retention(f):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    plan=f.store.plan_delete_fixture(r.checkpoint_id);auth=f.auth_delete(plan)
    ctx=mp.get_context("fork");entered=ctx.Event();release=ctx.Event()
    def reader():
        with f.store._lock() as root:
            with open(f.store.root/("s-"+r.revision)/"adapter.bin","rb") as stream:
                with mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as mapped:
                    entered.set();assert release.wait(7)
                    assert mapped[:]==files["adapter.bin"]
    p=ctx.Process(target=reader);p.start()
    try:
        assert entered.wait(4)
        deny(lambda:f.store.delete_fixture(auth),"STORAGE_BUSY")
        assert f.h.rows("SELECT released FROM training_storage_charges")==[(0,)]
        assert (f.store.root/("s-"+r.revision)/"adapter.bin").exists()
        release.set();p.join(5);assert p.exitcode==0
        assert f.store.delete_fixture(auth).state=="DELETED"
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()


def test_cp30_interrupted_unlink_keeps_charge_and_requalifies(f,monkeypatch):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    auth=f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id))
    real=os.unlink;n=0
    def fault(*args,**kw):
        nonlocal n
        n+=1
        if n==2:raise OSError(errno.EIO,"fixture unlink")
        return real(*args,**kw)
    before=f.store.recover_fixture()["used_bytes"]
    with monkeypatch.context() as mm:
        mm.setattr(os,"unlink",fault)
        deny(lambda:f.store.delete_fixture(auth),"STORAGE_HOLD")
    assert f.store.recover_fixture()["used_bytes"]==before
    assert f.h.rows("SELECT state FROM training_checkpoints")==[("DELETING",)]
    assert f.open().delete_fixture(auth).state=="DELETED"


@pytest.mark.parametrize("phase",["before","after"])
def test_cp30_deletion_release_death(f,phase):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    auth=f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id))
    def child():
        old=lc._AdmissionGuard._append
        n=0
        def append(self,event):
            nonlocal n
            if phase=="before" and event[0]=="TX_PENDING" and event[2]=="CP_DELETE_DONE":
                old(self,event);os._exit(63)
            if event[0]=="TX_RESOLVED":
                n+=1
                if phase=="after" and n==2:os._exit(63)
            return old(self,event)
        lc._AdmissionGuard._append=append
        f.store.delete_fixture(auth)
    child_exit(child,63)
    f.h.ledger=f.h.open();f.store=f.open()
    assert not (f.store.root/("s-"+r.revision)).exists()
    assert f.h.rows("SELECT released FROM training_storage_charges")==[(int(phase=="after"),)]
    if phase=="after":assert f.store.delete_fixture(auth).state=="DELETED"
    else:deny(lambda:f.store.delete_fixture(auth),"COMMIT_HOLD")


def test_cp30_delete_intent_binding_and_inode(f):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    auth=f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id))
    target=f.store.root/("s-"+r.revision)/"adapter.bin"
    other=target.with_name("replacement")
    other.write_bytes(target.read_bytes());other.chmod(0o600);other.replace(target)
    deny(lambda:f.store.delete_fixture(auth),"CHECKPOINT_DELETE_BINDING")
    assert f.h.rows("SELECT released FROM training_storage_charges")==[(0,)]


def test_cp31_storage_lock_in_other_process_does_not_block_stop(f):
    m,files=f.statement();f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    ctx=mp.get_context("fork");entered=ctx.Event();release=ctx.Event()
    def holder():
        with f.store._lock():
            entered.set();assert release.wait(8)
    p=ctx.Process(target=holder);p.start()
    try:
        assert entered.wait(4)
        r=stop(f.h,f.x)
        assert r.state=="STOPPING" and not r.release_allowed and p.is_alive()
        assert len(locks(f.h))==3
        release.set();p.join(5);assert p.exitcode==0
        assert f.store.promote_fixture(m).state=="COMMITTED"
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()


@pytest.mark.parametrize("damage",["anchor","store-row","root","guard","pin"])
def test_cp48_storage_damage_never_blocks_qualified_stop(f,damage):
    f.publish()
    if damage=="anchor":(f.store.root.parent/cp.ANCHOR_NAME).unlink()
    elif damage=="store-row":f.h.fixture_sql("DELETE FROM training_checkpoint_store")
    elif damage=="root":f.store.root.rename(f.store.root.with_name("missing-root"))
    elif damage=="guard":f.h.ledger.guard_path.unlink()
    else:f.h.fixture_sql("INSERT INTO training_checkpoint_pins VALUES (999,'checkpoint-1')")
    if damage!="guard":deny(f.open,"STORAGE_")
    else:
        m,_=f.statement(2)
        deny(lambda:f.store.reserve_fixture(m),"ADMISSION_GUARD_HOLD")
    assert stop(f.h,f.x).state=="STOPPING" and len(locks(f.h))==3


def test_cp07_checked_total_and_duplicate_json_fields(f):
    m,_=f.statement()
    b=cp._json(m.payload);b["total_bytes"]+=1
    deny(lambda:f.store.reserve_fixture(f.sign(b)),"CHECKPOINT_SIZE")
    raw=b'{"schema":1,'+m.payload[1:]
    bad=cp.CheckpointManifestV1(raw,cp._signature(f.keys["producer"],"producer",raw))
    deny(lambda:f.store.reserve_fixture(bad),"CHECKPOINT_EVIDENCE")


def test_cp07_21_same_content_replaced_inode_is_not_immutable(f):
    m,r=f.publish()
    target=f.store.root/("r-"+r.revision)/"adapter.bin"
    other=target.with_name("replacement")
    other.write_bytes(target.read_bytes());other.chmod(0o600);other.replace(target)
    deny(f.store.recover_fixture,"CHECKPOINT_READBACK")
    deny(lambda:f.store.promote_fixture(m),"CHECKPOINT_READBACK")
    assert stop(f.h,f.x).state=="STOPPING"


def test_cp01_no_keys_in_persistent_store(f):
    f.publish()
    # Read SQLite through its own SQL API, never a raw descriptor of DB inode.
    for table in ("training_checkpoint_store","training_checkpoints","training_checkpoint_receipts"):
        rows=f.h.rows("SELECT * FROM "+table)
        encoded=repr(rows)
        for key in f.keys.values():
            assert repr(key) not in encoded and key.hex() not in encoded
    for name in (cp.ANCHOR_NAME,lc._GUARD_NAME):
        raw=(f.h.path/name).read_bytes()
        for key in f.keys.values():
            assert key not in raw and key.hex().encode() not in raw


def test_cp30_tampered_delete_release_proof_detected(f):
    m,files=f.statement();r=f.store.reserve_fixture(m)
    f.store.stage_fixture(m,files)
    f.store.delete_fixture(f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id)))
    raw=f.h.rows("SELECT payload FROM training_checkpoint_receipts WHERE kind='DELETED'")[0][0]
    receipt=cp._json(raw);receipt["absence"]["payload"]["result"]["intent_sha256"]="f"*64
    raw=state_json(receipt)
    f.h.fixture_sql("UPDATE training_checkpoint_receipts SET payload=?,sha256=? WHERE kind='DELETED'",(raw,cp._sha(raw)))
    deny(f.store.recover_fixture,"CHECKPOINT_UNAUTHORIZED|CHECKPOINT_PROOF")
    assert stop(f.h,f.x).state=="STOPPING"


def test_cp24_real_sqlite_busy_at_promotion_commit(f):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    before=f.snapshot()
    with closing(sqlite3.connect(f.h.ledger.path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM training_attempts").fetchall()
        with pytest.raises(ContractError,match="DATABASE_HOLD") as err:
            f.store.promote_fixture(m)
        assert err.value.__cause__.sqlite_errorcode==sqlite3.SQLITE_BUSY
    assert f.snapshot()==before
    assert (f.store.root/("r-"+r.revision)).exists()
    assert f.store.promote_fixture(m).state=="COMMITTED"


@pytest.mark.parametrize("event",["stop","terminal"])
def test_cp31_32_multiprocess_readback_vs_stop_terminal(tmp_path,event):
    f=Fixture(tmp_path,terminal=True)
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    ctx=mp.get_context("fork");entered=ctx.Event();release=ctx.Event();out=ctx.Queue()
    def child():
        def source(challenge,scan):
            proof=f.source("readback",challenge,scan)
            entered.set();assert release.wait(8)
            return proof
        f.store._readback_source=source
        try:out.put(f.store.promote_fixture(m).state)
        except ContractError as e:out.put(str(e))
    p=ctx.Process(target=child);p.start()
    try:
        assert entered.wait(4)
        if event=="stop":
            assert stop(f.h,f.x).state=="STOPPING" and len(locks(f.h))==3
        else:
            producer=IndependentFixtureProducer(f.h,f.x);producer.join_and_fence()
            assert f.h.ledger.accept_terminal_fixture(producer.evidence()).state=="STOPPED"
        assert p.is_alive()
        release.set();p.join(5);assert p.exitcode==0
        assert out.get(timeout=2)==("COMMITTED" if event=="stop" else "CHECKPOINT_FENCED")
        assert f.h.rows("SELECT state FROM training_checkpoints")==[("COMMITTED" if event=="stop" else "STAGING",)]
        assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]
    finally:
        release.set()
        if p.is_alive():p.terminate();p.join()
        out.close()


def test_cp15_unknown_metadata_accounting_holds(f,monkeypatch):
    m,_=f.statement()
    real=sqlite3.connect
    class Fault(sqlite3.Connection):
        def execute(self,query,*args,**kwargs):
            if "FROM dbstat" in query:raise sqlite3.OperationalError("fixture dbstat unavailable")
            return super().execute(query,*args,**kwargs)
    with monkeypatch.context() as mm:
        mm.setattr(sqlite3,"connect",lambda *a,**kw:real(*a,**kw,factory=Fault))
        deny(lambda:f.store.reserve_fixture(m),"STORAGE_HOLD")
        assert stop(f.h,f.x).state=="STOPPING"
    assert not f.h.rows("SELECT * FROM training_storage_charges")


def test_cp01_31_storage_lock_order_and_reentry(f):
    with f.h.ledger._guard():
        deny(f.store.recover_fixture,"STORAGE_LOCK_ORDER")
    m,files=f.statement();f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    def source(challenge,scan):
        deny(f.store.recover_fixture,"STORAGE_LOCK_ORDER")
        return f.source("readback",challenge,scan)
    f.store._readback_source=source
    assert f.store.promote_fixture(m).state=="COMMITTED"


def test_cp01_30_separate_delete_authorization(f):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    auth=f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id))
    auth["signature"]=cp._signature(f.keys["producer"],"delete",state_json(auth["payload"]))
    deny(lambda:f.store.delete_fixture(auth),"CHECKPOINT_UNAUTHORIZED")
    assert f.h.rows("SELECT state FROM training_checkpoints")==[("STAGING",)]


def test_cp04_16_fifo_is_not_opened(f):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    target=f.store.root/("s-"+r.revision)/"adapter.bin"
    target.unlink();os.mkfifo(target,0o600)
    deny(f.store.recover_fixture,"STORAGE_INVENTORY")
    assert stop(f.h,f.x).state=="STOPPING"


def test_cp07_10_wrong_manifest_total_and_unbounded_metadata(f):
    m,_=f.statement();b=cp._json(m.payload)
    b["total_bytes"]=cp.CHECKPOINT_STORE_CAP_BYTES+1
    deny(lambda:f.store.reserve_fixture(f.sign(b)),"CHECKPOINT_EVIDENCE")
    b=cp._json(m.payload);b["request"]["extra"]="x"*(cp.STATE_MAX+1)
    deny(lambda:f.store.reserve_fixture(f.sign(b)),"CHECKPOINT_EVIDENCE")


def test_cp23_39_step_replay_conflict(f):
    _,r=f.publish()
    m,_=f.statement(1,identifier="different-id")
    deny(lambda:f.store.reserve_fixture(m),"CHECKPOINT_FENCED|CHECKPOINT_STEP_CONFLICT")
    assert f.h.rows("SELECT checkpoint_id,step FROM training_checkpoint_heads")==[(r.checkpoint_id,1)]


def test_cp47_48_no_resume_settlement_or_live_entry(f):
    _,r=f.publish()
    assert not hasattr(f.store,"resume_fixture") and not hasattr(f.store,"settle_fixture")
    assert r.synthetic and not r.live_allowed
    assert f.h.rows("SELECT dispatch_consumed,settlement_state FROM training_quota_claims")==[(1,"UNCERTAIN")]
    assert len(locks(f.h))==3


# B3C.1: only R1 (immutable input/bounded writes) and R2 (complete CP history).
@pytest.mark.parametrize("change",["over-reservation","same-size","added-name","removed-name"])
def test_cp09_10_13_14_15_16_19_r1_snapshot_before_lock(f,change,monkeypatch):
    import threading
    m,files=f.statement()
    original_files=dict(files)
    r=f.store.reserve_fixture(m)
    charge=f.h.rows("SELECT reserved_bytes FROM training_storage_charges")[0][0]
    before=f.store.recover_fixture()["used_bytes"]
    original=f.store._lock
    entered=threading.Event()
    result=[];errors=[]
    @contextmanager
    def mark(*args,**kw):
        entered.set()
        with original(*args,**kw) as root:yield root
    def writer():
        try:result.append(f.store.stage_fixture(m,files))
        except BaseException as e:errors.append(str(e))
    with original():
        monkeypatch.setattr(f.store,"_lock",mark)
        t=threading.Thread(target=writer);t.start()
        assert entered.wait(1)
        if change=="over-reservation":files["adapter.bin"]=b"x"*(charge+1)
        elif change=="same-size":files["adapter.bin"]=b"x"*len(files["adapter.bin"])
        elif change=="added-name":files["extra.bin"]=b"x"
        else:del files["adapter.bin"]
    t.join(5);assert not t.is_alive()
    assert len(result)==1 and result[0]==r and not errors
    root=f.store.root/("s-"+r.revision)
    assert set(x.name for x in root.iterdir())==set(original_files)|{cp.MANIFEST_NAME}
    assert all((root/n).read_bytes()==data for n,data in original_files.items())
    assert f.store.recover_fixture()["used_bytes"]==before
    assert f.store.promote_fixture(m).state=="COMMITTED"
    assert stop(f.h,f.x).state=="STOPPING" and len(locks(f.h))==3


@pytest.mark.parametrize("kind",["too-large","wrong-hash","wrong-name"])
def test_cp06_19_r1_writer_checks_exact_durable_file_bound_before_create(f,kind):
    m,files=f.statement();r=f.store.reserve_fixture(m)
    row=f.store._snapshot()["rows"][r.checkpoint_id]
    spec=next(x for x in f.store._expected_files(row,row["body"]) if x["name"]=="adapter.bin")
    data=files["adapter.bin"];name=spec["name"]
    if kind=="too-large":data+=b"x"
    elif kind=="wrong-hash":data=b"x"*len(data)
    else:name="unreserved.bin"
    with f.store._lock() as root:
        deny(lambda:f.store._write_file(root,name,data,spec),"CHECKPOINT_READBACK")
        assert os.listdir(root)==[cp.LOCK_NAME]
    assert f.h.rows("SELECT state FROM training_checkpoints")==[("STAGING",)]


def test_cp06_19_r1_reject_mutable_payload_and_nonplain_key(f):
    m,files=f.statement();f.store.reserve_fixture(m)
    bad=dict(files);bad["adapter.bin"]=bytearray(bad["adapter.bin"])
    deny(lambda:f.store.stage_fixture(m,bad),"CHECKPOINT_READBACK")
    class String(str):pass
    bad=dict(files);value=bad.pop("adapter.bin");bad[String("adapter.bin")]=value
    deny(lambda:f.store.stage_fixture(m,bad),"CHECKPOINT_READBACK")
    assert set(x.name for x in f.store.root.iterdir())=={cp.LOCK_NAME}


def r2_remove_checkpoint_metadata(f,r):
    # Localized loss of a related set. No changes to guard, identity,
    # other claims, signatures, or the remaining graph.
    with closing(sqlite3.connect(f.h.ledger.path)) as db,db:
        for table in ("training_checkpoint_receipts","training_storage_charges","training_checkpoints"):
            db.execute("DELETE FROM "+table+" WHERE checkpoint_id=?",(r.checkpoint_id,))


@pytest.mark.parametrize("phase",["reserved","deleted","deleted-committed"])
def test_cp18_23_25_26_30_r2_whole_acknowledged_record_loss(f,phase):
    m,files=f.statement()
    r=f.store.reserve_fixture(m)
    if phase=="deleted":
        f.store.stage_fixture(m,files)
        f.store.delete_fixture(f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id)))
    elif phase=="deleted-committed":
        f.store.stage_fixture(m,files);f.store.promote_fixture(m)
        f.publish(2);f.publish(3)
        f.store.delete_fixture(f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id)))
        assert f.h.rows("SELECT checkpoint_id FROM training_checkpoint_heads")==[("checkpoint-3",)]
    journal=f.h.ledger.guard_path.read_bytes()
    r2_remove_checkpoint_metadata(f,r)
    deny(f.store.recover_fixture,"STORAGE_LEDGER")
    deny(lambda:f.store.reserve_fixture(m),"STORAGE_LEDGER")
    f.h.ledger=f.h.open()
    deny(f.open,"STORAGE_LEDGER")
    assert f.h.ledger.guard_path.read_bytes().startswith(journal)
    assert stop(f.h,f.x).state=="STOPPING"
    assert len(locks(f.h))==3
    assert f.h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]


@pytest.mark.parametrize("kind,field",[("RESERVED","reserved_at"),("COMMITTED","accepted_at")])
def test_cp23_24_r2_rehashed_receipt_and_matching_metadata_still_denied(f,kind,field):
    m,files=f.statement();r=f.store.reserve_fixture(m)
    if kind=="COMMITTED":
        f.store.stage_fixture(m,files);f.store.promote_fixture(m)
    raw=f.h.rows("SELECT payload FROM training_checkpoint_receipts WHERE kind=?",(kind,))[0][0]
    receipt=cp._json(raw);receipt[field]+=1
    raw=state_json(receipt)
    with closing(sqlite3.connect(f.h.ledger.path)) as db,db:
        if kind=="RESERVED":
            db.execute("UPDATE training_checkpoints SET reserved_at=reserved_at+1")
        db.execute("UPDATE training_checkpoint_receipts SET payload=?,sha256=? WHERE kind=?",(raw,cp._sha(raw),kind))
    deny(f.store.recover_fixture,"STORAGE_LEDGER")
    deny(f.open,"STORAGE_LEDGER")
    assert stop(f.h,f.x).state=="STOPPING"


def test_cp30_r2_alternate_validly_signed_absence_cannot_replace_receipt(f):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    f.store.delete_fixture(f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id)))
    raw=f.h.rows("SELECT payload FROM training_checkpoint_receipts WHERE kind='DELETED'")[0][0]
    receipt=cp._json(raw)
    proof=receipt["absence"];proof["payload"]["challenge"]["nonce"]=secrets.token_hex(32)
    proof["signature"]=cp._signature(f.keys["inventory"],"inventory",state_json(proof["payload"]))
    raw=state_json(receipt)
    f.h.fixture_sql("UPDATE training_checkpoint_receipts SET payload=?,sha256=? WHERE kind='DELETED'",(raw,cp._sha(raw)))
    deny(f.store.recover_fixture,"STORAGE_LEDGER")
    assert stop(f.h,f.x).state=="STOPPING"


def test_cp18_25_r2_initialization_history_cannot_be_recreated(f):
    # No checkpoint files exist. Losing CP_INIT identity rows and namespace
    # does not authorize creation of a different store in the same epoch.
    (f.store.root/cp.LOCK_NAME).unlink();f.store.root.rmdir()
    (f.store.root.parent/cp.ANCHOR_NAME).unlink()
    f.h.fixture_sql("DELETE FROM training_checkpoint_store")
    deny(lambda:f.open(create=True),"STORAGE_LEDGER")
    assert not f.store.root.exists()
    assert stop(f.h,f.x).state=="STOPPING"


@pytest.mark.parametrize("phase",["before","after","after-metadata-loss"])
def test_cp18_23_24_25_r2_pending_commit_exact_or_absent_remains_hold(f,phase):
    m,files=f.statement()
    def child():
        old=lc._AdmissionGuard._append
        def append(self,event):
            if phase=="before" and event[0]=="TX_PENDING" and event[2]=="CP_RESERVE":
                old(self,event);os._exit(64)
            if phase!="before" and event[0]=="TX_RESOLVED":os._exit(64)
            return old(self,event)
        lc._AdmissionGuard._append=append
        f.store.reserve_fixture(m)
    child_exit(child,64)
    if phase=="after-metadata-loss":
        identifier=cp._json(m.payload)["checkpoint_id"]
        with closing(sqlite3.connect(f.h.ledger.path)) as db,db:
            for table in ("training_checkpoint_receipts","training_storage_charges","training_checkpoints"):
                db.execute("DELETE FROM "+table+" WHERE checkpoint_id=?",(identifier,))
    f.h.ledger=f.h.open();f.store=f.open()
    deny(f.store.recover_fixture,"COMMIT_HOLD")
    if phase=="after":
        r=f.store.reserve_fixture(m)
        assert r.state=="STAGING"
        deny(lambda:f.store.stage_fixture(m,files),"COMMIT_HOLD")
    else:
        deny(lambda:f.store.reserve_fixture(m),"COMMIT_HOLD")
    assert set(x.name for x in f.store.root.iterdir())=={cp.LOCK_NAME}
    assert stop(f.h,f.x).state=="STOPPING"


def test_cp23_24_30_r2_exact_journal_binding_all_cp_operations(f):
    m,files=f.statement();r=f.store.reserve_fixture(m);f.store.stage_fixture(m,files)
    f.store.promote_fixture(m)
    f.publish(2);f.publish(3)
    f.store.delete_fixture(f.auth_delete(f.store.plan_delete_fixture(r.checkpoint_id)))
    identity=f.h.rows("SELECT sha256 FROM training_checkpoint_store")[0][0]
    expected={(f.h.r.account_ref,"CP_INIT",identity)}
    expected.update((account,op,sha) for account,kind,sha in f.h.rows("""
        SELECT a.account_ref,r.kind,r.sha256 FROM training_checkpoint_receipts r
        JOIN training_checkpoints c ON c.checkpoint_id=r.checkpoint_id
        JOIN training_attempts a ON a.id=c.attempt_id""")
        for op,k in cp._CP_RECEIPT_KINDS.items() if k==kind)
    with f.h.ledger._guard() as guard:
        actual=[x[:3] for x in guard.cp_transactions.values() if x[3]=="COMMITTED"]
        assert len(actual)==len(expected) and set(actual)==expected
        assert {x[1] for x in actual}=={"CP_INIT",*cp._CP_RECEIPT_KINDS}
    assert f.open().recover_fixture()["checkpoints"][r.checkpoint_id]["state"]=="DELETED"


def test_cp23_24_r2_unjournaled_receipt_denied(f):
    m,files=f.statement();f.store.reserve_fixture(m)
    lines=f.h.ledger.guard_path.read_bytes().splitlines(keepends=True)
    assert cp._json(b'{}')=={}
    import json
    assert json.loads(lines[-2])[0][1:4]==["TX_PENDING",f.h.r.account_ref,"CP_RESERVE"]
    assert json.loads(lines[-1])[0][1]=="TX_RESOLVED"
    f.h.ledger.guard_path.write_bytes(b"".join(lines[:-2]))
    deny(f.store.recover_fixture,"STORAGE_LEDGER")
    deny(f.open,"STORAGE_LEDGER")
    assert stop(f.h,f.x).state=="STOPPING"


def test_cp23_24_r2_old_journal_format_not_reinterpreted(f):
    import json
    lines=[json.loads(line)[0] for line in f.h.ledger.guard_path.read_bytes().splitlines()]
    assert lines[0].pop("checkpoint_history")==1
    # Same trusted fixture, explicitly simulate the previous header format.
    last="0"*64;raw=b""
    for event in lines:
        last=cp._sha(last.encode()+state_json(event))
        raw+=state_json([event,last])+b"\n"
    f.h.ledger.guard_path.write_bytes(raw)
    deny(f.h.open,"FIXTURE_SCHEMA_OR_MAPPING")
    assert stop(f.h,f.x).state=="STOPPING"
