"""ADM-B tests: transport and systemd boundary are synthetic only."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from test_android_build_preflight import GOOD, NOW, P
from test_android_build_launcher import SHA, INV
from build_admission import Adapter, identity, resource_failures, GIB, RESERVE
from build_handoff import Handoff
from build_launcher import Launcher, Store
from build_preflight import Filesystem, WRITE_ROOTS
from build_unit_entry import monitor, run


class Wire:
    def __init__(self):
        self.calls = []
        self.change = lambda req, response: response
        self.lease = None
        self.assert_unlocked = lambda: None

    def __call__(self, raw):
        self.assert_unlocked()
        req = json.loads(raw)
        self.calls.append(req)
        op = req["operation"]
        response = dict(schema=1, code="OK", replayed=False)
        if op == "reserve":
            self.lease = dict(reservation_id="c"*32, fencing_generation=1, revision=1, state="RESERVED")
        else:
            assert req["reservation_id"] == self.lease["reservation_id"]
            assert req["fencing_generation"] == self.lease["fencing_generation"]
            assert req["expected_revision"] == self.lease["revision"]
            self.lease = dict(self.lease, revision=self.lease["revision"]+1,
                              state={"bind_started":"RUNNING", "begin_finalize":"FINALIZING"}.get(op,self.lease["state"]))
        response.update(self.lease)
        return self.change(req,response)


class ParkedBackend:
    def __init__(self):
        self.starts = []
        self.cancels = []
        self.observation = {}
    def start_parked(self,spec):
        self.starts.append(spec)
        return INV
    def start(self,spec):
        raise AssertionError("real path must not run")
    def cancel(self,unit,invocation):
        self.cancels.append((unit,invocation))
    def inspect(self,unit):
        return self.observation


@pytest.fixture
def shared(tmp_path, monkeypatch):
    import fcntl, os
    import build_storage
    # All shared lifecycle tests use a deterministic root sample, never the CI
    # machine's unrelated filesystem or available inode count.
    monkeypatch.setattr(build_storage, "root_capacity", lambda: (1,12*GIB,500000))
    monkeypatch.setattr("build_unit_entry.root_capacity", lambda: (1,12*GIB,500000))
    roots = {}
    for name in WRITE_ROOTS:
        path=tmp_path/name
        path.mkdir()
        roots[name]=str(path)
    config=Handoff(P,roots,dict.fromkeys(roots,1024),GOOD.backup,"/usr")
    snapshot=replace(GOOD,filesystems=(Filesystem(1,12*GIB,500000,P.disk_min,True,
                                               sum(config.budgets.values())),))
    state=tmp_path/"state";state.mkdir(mode=0o700)
    store=Store(state)
    backend=ParkedBackend()
    wire=Wire()
    def unlocked():
        fd=os.open(state/"lock",os.O_RDWR|os.O_NOFOLLOW)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        finally:
            os.close(fd)
    wire.assert_unlocked=unlocked
    launcher=Launcher(store,backend,lambda *a,**kw:snapshot,
                      clock=lambda:NOW,source_check=lambda *a:None)
    adapter=Adapter(wire)
    def start():
        return launcher.reserve_shared(P,config.paths,config.backup,SHA,
                                        disk_budgets=config.budgets,handoff=config,adapter=adapter)
    return launcher,store,backend,wire,adapter,config,start


def test_shared_lifecycle_preserves_local_launcher_and_never_releases(shared):
    launcher,store,backend,wire,adapter,config,start=shared
    record=start()
    assert record["state"]=="RUNNING"
    assert record["shared_admission"]["phase"]=="ACTIVE"
    assert [r["operation"] for r in wire.calls]==["reserve","checkpoint","bind_started"]
    ident=wire.calls[0]["identity"]
    assert ident==identity(config,record["attempt"],SHA)
    assert record["handoff"]==sha256(config.encode(record["attempt"],SHA)).hexdigest()
    assert backend.starts[0].name==record["unit"]
    assert launcher.shared_checkpoint(adapter,record["attempt"])
    backend.observation=dict(unit=record["unit"],invocation=INV,binding="Arena Android build "+record["handoff"],
                             active=False,empty=True,result="success",exit=0)
    assert launcher.recover()["state"]=="SUCCESS"
    final=launcher.finalize_shared(adapter,record["attempt"],"a"*64)
    assert final["shared_admission"]["phase"]=="FINALIZING"
    assert wire.calls[-1]["outcome"]=="success"
    assert wire.calls[-1]["evidence_sha256"]=="a"*64
    assert not any(r["operation"] in {"release","reconcile"} for r in wire.calls)
    with pytest.raises(RuntimeError):start()
    with pytest.raises(RuntimeError):launcher.reserve(P,config.paths,config.backup,SHA)
    assert store.read()==final


@pytest.mark.parametrize("code",["BUSY","HOLD","CONSUMED","INVALID_APPROVAL","RESOURCE_DENIED","OBSERVATION_UNKNOWN"])
def test_authoritative_denial_before_start(shared,code):
    _,store,backend,wire,_,_,start=shared
    wire.change=lambda req,response:dict(schema=1,code=code,replayed=False)
    r=start()
    assert r["state"]=="PREFLIGHT_DENIED"
    assert r["shared_admission"]["phase"]=="DENIED"
    assert not backend.starts
    assert store.read()==r


def test_lost_grant_response_persisted_and_blocks_reentry(shared):
    launcher,store,backend,wire,_,_,start=shared
    def lost(req,response):
        raise TimeoutError("synthetic response lost")
    wire.change=lost
    r=start()
    assert r["state"]=="UNKNOWN" and r["shared_admission"]["phase"]=="HOLD"
    assert r["shared_admission"]["pending"]["inflight"]
    assert r["shared_admission"]["pending"]["id"]==wire.calls[0]["request_id"]
    assert not backend.starts
    assert launcher.recover()["state"]=="UNKNOWN"
    with pytest.raises(RuntimeError):start()


@pytest.mark.parametrize("change",[
    lambda r:dict(r,replayed=True),
    lambda r:dict(r,fencing_generation=True),
    lambda r:dict(r,state="FREE"),
    lambda r:dict(r,unexpected=True),
])
def test_bad_grant_never_starts(shared,change):
    _,_,backend,wire,_,_,start=shared
    wire.change=lambda req,r:change(r)
    assert start()["state"]=="UNKNOWN"
    assert not backend.starts


def test_cas_or_fence_failure_before_parked_start(shared):
    _,_,backend,wire,_,_,start=shared
    wire.change=lambda req,r:dict(r,fencing_generation=2) if req["operation"]=="checkpoint" else r
    assert start()["state"]=="UNKNOWN"
    assert not backend.starts


def test_bind_refused_stops_only_own_parked_unit(shared):
    launcher,_,backend,wire,adapter,_,start=shared
    wire.change=lambda req,r:dict(r,code="HOLD",state="HOLD") if req["operation"]=="bind_started" else r
    r=start()
    assert r["state"]=="STOPPING"
    assert backend.cancels==[(r["unit"],INV)]
    assert not launcher.shared_checkpoint(adapter,r["attempt"])


def test_checkpoint_denial_blocks_next_phase(shared):
    launcher,_,backend,wire,adapter,_,start=shared
    r=start()
    wire.change=lambda req,res:dict(res,code="HOLD",state="HOLD")
    calls=[]
    assert monitor([("synthetic",)],root=Path("/tmp"),env={},check=lambda:None,
                   spawn=lambda *a,**kw:calls.append(a),
                   admission_check=lambda:launcher.shared_checkpoint(adapter,r["attempt"]))==70
    assert not calls


def test_midphase_hold_returns_failure_and_no_next_spawn(shared):
    launcher,_,backend,wire,adapter,_,start=shared
    r=start()
    count=0
    def change(req,res):
        nonlocal count
        count+=1
        return dict(res,code="HOLD",state="HOLD") if count==2 else res
    wire.change=change
    class Child:
        def poll(self):return None
    spawned=[]
    def spawn(argv,**kw):
        spawned.append(argv)
        return Child()
    tick=[0]
    def sleep(seconds):tick[0]+=seconds
    assert monitor([("first",),("second",)],root=Path("/tmp"),env={},check=lambda:None,
                   spawn=spawn,sleep=sleep,checkpoint_clock=lambda:tick[0],
                   admission_check=lambda:launcher.shared_checkpoint(adapter,r["attempt"]))==70
    assert spawned==[("first",)]


def test_before_plan_gate(shared):
    _,_,_,_,_,config,_=shared
    snap=replace(GOOD,filesystems=(Filesystem(1,12*GIB,500000,P.disk_min,True,
                                               sum(config.budgets.values())),))
    checks=[]
    with patch("build_unit_entry.verify_source"), patch("build_unit_entry.collect",return_value=snap), \
         patch("build_unit_entry.evaluate",return_value=()), patch("build_unit_entry.build_plan") as plan:
        assert run(config,"b"*32,SHA,Path("/tmp"),0,
                   admission_check=lambda:checks.append("gate") or False)==70
        assert checks==["gate"]
        plan.assert_not_called()


def test_shared_resource_policy_stricter_start_and_emergency():
    fs=Filesystem(1,11*GIB,350000,P.disk_min,True,5*GIB)
    assert resource_failures(P,(fs,))==()
    assert resource_failures(P,(replace(fs,available=11*GIB-1),))
    assert resource_failures(P,(replace(fs,available=6*GIB-1),),emergency=True)
    assert resource_failures(P,(replace(fs,inodes=199999),),emergency=True)
    assert resource_failures(P,(replace(fs,budget=5*GIB+1),))
    assert resource_failures(replace(P,disk_min=12*GIB),(replace(fs,required=12*GIB),))


def test_budget_over_cap_denied_without_transport(shared):
    launcher,_,backend,wire,adapter,config,_=shared
    config=replace(config,budgets={**config.budgets,"target":5*GIB})
    with pytest.raises(ValueError):
        launcher.reserve_shared(P,config.paths,config.backup,SHA,disk_budgets=config.budgets,
                                handoff=config,adapter=adapter)
    assert not wire.calls and not backend.starts


def test_no_production_backend_path(shared):
    launcher,_,backend,wire,adapter,config,_=shared
    backend.start_parked=None
    with pytest.raises(ValueError):
        launcher.reserve_shared(P,config.paths,config.backup,SHA,disk_budgets=config.budgets,
                                handoff=config,adapter=adapter)
    assert not wire.calls


def test_tampered_durable_binding_refused(shared):
    _,store,_,_,_,_,start=shared
    record=start()
    record["shared_admission"]["identity"]["attempt_id"]="0"*32
    store.write(record)
    with pytest.raises(ValueError):store.read()


def test_client_cannot_invoke_observer(shared):
    _,_,_,wire,adapter,config,_=shared
    ident=identity(config,"b"*32,SHA)
    with pytest.raises(ValueError):
        adapter.request("release",ident,"a"*32)
    assert not wire.calls

def test_invalid_finalize_evidence_does_not_corrupt_store(shared):
    launcher,store,backend,wire,adapter,_,start=shared
    record=start()
    backend.observation=dict(unit=record["unit"],invocation=INV,binding="Arena Android build "+record["handoff"],
                             active=False,empty=True,result="success",exit=0)
    final=launcher.recover()
    with pytest.raises(ValueError):
        launcher.finalize_shared(adapter,record["attempt"],"invalid")
    assert store.read()==final
    assert wire.calls[-1]["operation"]=="bind_started"


def test_pending_request_durable_before_transport(shared):
    _,store,backend,wire,_,_,start=shared
    seen=[]
    def inspect_pending(req,response):
        record=store.read()
        pending=record["shared_admission"]["pending"]
        assert pending["inflight"] is True
        assert pending["id"]==req["request_id"]
        assert pending["operation"]==req["operation"]
        seen.append(req["operation"])
        return response
    wire.change=inspect_pending
    assert start()["state"]=="RUNNING"
    assert seen==["reserve","checkpoint","bind_started"]
    assert not store.read()["shared_admission"]["pending"]["inflight"]


def test_local_start_refusal_preserves_hold(shared):
    launcher,store,backend,wire,adapter,_,start=shared
    backend.start_parked=lambda _:None
    r=start()
    assert r["state"]=="UNKNOWN" and r["shared_admission"]["phase"]=="HOLD"
    assert [req["operation"] for req in wire.calls]==["reserve","checkpoint"]
    assert not launcher.shared_checkpoint(adapter,r["attempt"])
    assert store.read()==r


def test_local_profile_and_shared_plan_mismatch_refuse_before_rpc(shared):
    launcher,_,backend,wire,_,config,start=shared
    launcher.collector=lambda *a,**kw:replace(GOOD,filesystems=(Filesystem(1,12*GIB,500000,P.disk_min,True,1),))
    r=start()
    assert r["state"]=="PREFLIGHT_DENIED"
    assert "shared_plan_mismatch" in r["reasons"]
    assert not wire.calls and not backend.starts


def test_uncertain_finalize_preserves_terminal_status_and_blocks_next_attempt(shared):
    launcher,store,backend,wire,adapter,_,start=shared
    record=start()
    backend.observation=dict(unit=record["unit"],invocation=INV,binding="Arena Android build "+record["handoff"],
                             active=False,empty=True,result="success",exit=0)
    assert launcher.recover()["state"]=="SUCCESS"
    def lost(req,response):
        raise TimeoutError("synthetic acknowledgement lost")
    wire.change=lost
    terminal=launcher.finalize_shared(adapter,record["attempt"],"a"*64)
    assert terminal["state"]=="SUCCESS"
    assert terminal["shared_admission"]["phase"]=="HOLD"
    assert terminal["shared_admission"]["pending"]["args"]["evidence"]=="a"*64
    assert launcher.recover()["state"]=="SUCCESS"
    with pytest.raises(RuntimeError):start()
    assert store.read()["shared_admission"]["pending"]["inflight"]


def test_false_local_denial_cannot_clear_existing_lease(shared):
    _,store,_,_,_,_,start=shared
    record=start()
    record["state"]="PREFLIGHT_DENIED"
    record["shared_admission"]["phase"]="DENIED"
    store.write(record)
    with pytest.raises(ValueError):store.read()
