"""Opt-in synthetic interoperability with verified external ADM-C sources."""
from dataclasses import replace
from hashlib import sha1
import json
import os
from pathlib import Path
import tempfile
import sys
import uuid
import pytest

reference = os.environ.get("ADM_C_REFERENCE")
if not reference:
    pytest.skip("External reviewed ADM-C fixture not supplied", allow_module_level=True)

from test_android_shared_admission import shared
from test_android_build_launcher import INV
from build_admission import CONTRACT_BLOB

root = Path(reference).resolve(strict=True)
pins = {"shared_host_admission.py": CONTRACT_BLOB,
        "session_contract.py": "18fda8f98b7ee6f14f7d785e16cc5a0bc74e52de",
        "test_shared_host_admission.py": "11434305339a8ccbe3c8102765068c09ff4a594e"}
for name, expected in pins.items():
    p = root / name
    raw = p.read_bytes()
    assert p.resolve() == p
    assert sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == expected
sys.path.insert(0,str(root))
import shared_host_admission as authority
from test_shared_host_admission import Fixture, ARENA, ADMIN, PILOT, OBS, CLOCK
from session_contract import Refused
assert Path(authority.__file__).resolve().parent == root

def observer_request(record, op, lease):
    return authority.canonical(dict(schema=1,operation=op,request_id=uuid.uuid4().hex,
        workload_class="arena-local-build",identity=record["shared_admission"]["identity"],
        reservation_id=lease["reservation_id"],fencing_generation=lease["fencing_generation"],
        expected_revision=lease["revision"]))

def terminal(launcher,backend,record):
    backend.observation=dict(unit=record["unit"],invocation=INV,binding="Arena Android build "+record["handoff"],
                             active=False,empty=True,result="success",exit=0)
    assert launcher.recover()["state"]=="SUCCESS"

def test_joint_contention_post_job_writers_and_next_attempt(shared):
    launcher,store,backend,wire,adapter,config,start=shared
    with tempfile.TemporaryDirectory(dir="/var/tmp") as path:
        f=Fixture(Path(path))
        def transport(raw):
            wire.assert_unlocked()
            return f.authority.handle(ARENA,raw)
        adapter.transport=transport
        r=start()
        assert r["state"]=="RUNNING"
        assert f.send(ADMIN)["code"]=="BUSY"
        assert f.send(PILOT)["code"]=="BUSY"
        terminal(launcher,backend,r)
        final=launcher.finalize_shared(adapter,r["attempt"],"e"*64)
        lease=final["shared_admission"]["lease"]
        # A writer after the primary unit's exit prevents release.
        f.obs_change=lambda o:replace(o,quiescent=False)
        held=f.authority.handle(OBS,observer_request(final,"release",lease))
        assert held["state"]=="HOLD"
        assert launcher.reconcile_shared_release(adapter,r["attempt"])==final
        assert f.send(PILOT)["code"]=="HOLD"
        f.obs_change=lambda o:o
        assert f.authority.handle(OBS,observer_request(final,"reconcile",held))["state"]=="FREE"
        released=launcher.reconcile_shared_release(adapter,r["attempt"])
        assert released["state"]=="SUCCESS"
        assert released["shared_admission"]["phase"]=="RELEASED"
        new=start()
        assert new["state"]=="RUNNING"
        assert new["shared_admission"]["lease"]["fencing_generation"] > lease["fencing_generation"]

def test_joint_lost_reserve_ack_reboot_receipt_and_unknown_outcome(shared):
    launcher,store,backend,wire,adapter,config,start=shared
    with tempfile.TemporaryDirectory(dir="/var/tmp") as path:
        f=Fixture(Path(path))
        committed=[]
        def lost(raw):
            result=f.authority.handle(ARENA,raw)
            committed.append(result)
            raise TimeoutError("synthetic acknowledgement lost")
        adapter.transport=lost
        r=start()
        assert r["state"]=="UNKNOWN" and not backend.starts
        assert committed[0]["state"]=="RESERVED"
        reopened=Fixture(Path(path),provision=False)
        reopened.now=replace(CLOCK,boot_id="f"*32)
        adapter.transport=lambda raw:reopened.authority.handle(ARENA,raw)
        assert launcher.reconcile_shared_release(adapter,r["attempt"])==r
        status=reopened.authority.handle(OBS,observer_request(r,"status",committed[0]))
        assert status["state"]=="HOLD"
        assert reopened.authority.handle(OBS,observer_request(r,"reconcile",status))["state"]=="FREE"
        local=launcher.reconcile_shared_release(adapter,r["attempt"])
        assert local["state"]=="FAILED" and local["exit"] is None
        assert local["shared_admission"]["phase"]=="RELEASED"
        assert len(backend.starts)==0

def test_joint_lost_finalize_ack_and_durable_observer_receipt(shared):
    launcher,store,backend,wire,adapter,config,start=shared
    with tempfile.TemporaryDirectory(dir="/var/tmp") as path:
        f=Fixture(Path(path))
        adapter.transport=lambda raw:f.authority.handle(ARENA,raw)
        r=start()
        terminal(launcher,backend,r)
        def lost(raw):
            response=f.authority.handle(ARENA,raw)
            if json.loads(raw)["operation"]=="begin_finalize":
                raise TimeoutError("synthetic acknowledgement lost")
            return response
        adapter.transport=lost
        held=launcher.finalize_shared(adapter,r["attempt"],"e"*64)
        assert held["state"]=="SUCCESS" and held["shared_admission"]["phase"]=="HOLD"
        assert launcher.reconcile_shared_release(adapter,r["attempt"])==held
        state=f.authority.handle(OBS,observer_request(held,"status",held["shared_admission"]["lease"]))
        assert state["state"]=="FINALIZING"
        with pytest.raises(Refused):
            f.authority.handle(ARENA,observer_request(held,"release",state))
        assert f.authority.handle(OBS,observer_request(held,"release",state))["state"]=="FREE"
        reopened=Fixture(Path(path),provision=False)
        adapter.transport=lambda raw:reopened.authority.handle(ARENA,raw)
        released=launcher.reconcile_shared_release(adapter,r["attempt"])
        assert released["state"]=="SUCCESS" and released["shared_admission"]["phase"]=="RELEASED"
        assert store.read()==released
        assert reopened.send(ADMIN)["code"]=="OK"
