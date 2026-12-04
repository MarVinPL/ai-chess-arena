"""Pure/synthetic regressions for #582 profile integration; no mount or service."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch
import pytest

from test_android_build_preflight import GOOD, P, NOW
from test_android_build_launcher import SHA, INV
from test_android_shared_admission import shared
from build_handoff import Handoff
from build_launcher import unit_spec
from build_preflight import GIB, MIB, Filesystem, WRITE_ROOTS
from build_unit_entry import build_plan, run
import build_storage as storage

DEVICE = "8:17"
ATTEMPT = "a" * 32
HOST = "260 28 8:17 / /data rw,relatime shared:368 - ext4 /dev/sdb1 rw\n"
UNIT = ("401 28 8:17 / /data ro,relatime - ext4 /dev/sdb1 rw\n"
        "402 401 8:17 /development/android-sdk /data/development/android-sdk rw - ext4 /dev/sdb1 rw\n"
        "403 401 8:17 /development/rustup /data/development/rustup rw - ext4 /dev/sdb1 rw\n")
PROFILE = dict(schema=1, mount="/data", filesystem="ext4", uuid="12345678-1234-1234-1234-123456789abc",
               sdk=str(storage.SDK), rustup=str(storage.RUSTUP), uid=1000, gid=1000, mode=0o775,
               toolchain=storage.TOOLCHAIN, ndk=storage.NDK)


def test_host_and_unit_mount_views():
    host = storage.mount_view(storage.mount_rows(HOST), DEVICE)
    unit = storage.mount_view(storage.mount_rows(UNIT), DEVICE, unit=True)
    assert host == {"mount_id": 260, "write_mounts": {}}
    assert unit["write_mounts"] == {str(storage.SDK):402, str(storage.RUSTUP):403}
    assert unit["mount_id"] == 401


@pytest.mark.parametrize("raw,unit", [
    ("1 0 8:1 / / rw - ext4 /dev/sda1 rw\n",False),
    (HOST.replace("8:17","8:18"),False),
    (HOST.replace("ext4","xfs"),False),
    (HOST.replace("rw,relatime","ro,relatime"),False),
    (HOST.replace("sdb1 rw","sdb1 ro"),False),
    (HOST.replace(" / /data "," /other /data "),False),
    (HOST + HOST.replace("260 ","261 ",1),False),
    (HOST + "300 260 8:17 /development /data/development rw - ext4 /dev/sdb1 rw\n",False),
    (HOST + "300 260 8:17 /development/android-sdk /data/development/android-sdk rw - ext4 /dev/sdb1 rw\n",False),
    (UNIT.replace("/development/android-sdk /data","/foreign /data"),True),
    (UNIT.replace("402 401 8:17","402 401 8:18"),True),
    (UNIT.replace("android-sdk rw -","android-sdk ro -"),True),
    (UNIT.splitlines()[0]+"\n"+UNIT.splitlines()[1]+"\n",True),
    (UNIT+"404 402 8:17 /foreign /data/development/android-sdk/ndk rw - ext4 /dev/sdb1 rw\n",True),
])
def test_bad_mount_view_refused(raw,unit):
    with pytest.raises(ValueError):
        storage.mount_view(storage.mount_rows(raw), DEVICE, unit=unit)


@pytest.mark.parametrize("change",[
    {"uuid":"wrong"}, {"schema":True}, {"schema":2}, {"uid":0},
    {"mode":0o777}, {"sdk":"/home/debian/android-sdk"}, {"toolchain":"stable"},
    {"ndk":"latest"}, {"extra":1},
])
def test_profile_invalid(change):
    with pytest.raises(ValueError):
        storage.decode_profile(json.dumps({**PROFILE,**change}).encode())


def test_profile_exact_schema_and_duplicate_refusal():
    raw=json.dumps(PROFILE).encode()
    assert storage.decode_profile(raw)==PROFILE
    with pytest.raises(ValueError):
        storage.decode_profile(raw[:-1]+b',"uid":1000}')


def test_missing_profile_and_mixed_roots_denied_before_observation(monkeypatch):
    paths={"sdk":str(storage.SDK),"rustup":str(storage.RUSTUP)}
    with pytest.raises(ValueError,match="explicit"):
        storage.verify(paths,None)
    with pytest.raises(ValueError,match="mixed"):
        storage.observe({**paths,"rustup":"/home/debian/.rustup"})
    monkeypatch.setattr(storage,"profile_bytes",lambda: (_ for _ in ()).throw(FileNotFoundError()))
    with pytest.raises(FileNotFoundError):
        storage.capture(paths)
    with pytest.raises(ValueError,match="other data"):
        storage.observe({**paths,"worktree":"/data/worktree"})


def test_mount_binding_stale_host_and_unit_namespace(monkeypatch):
    binding={"host":{"mount_id":260,"write_mounts":{}},"profile_sha256":"a"*64,"uuid":PROFILE["uuid"]}
    host={"view":binding["host"],"namespace":"mnt:[1]"}
    unit={"view":{"mount_id":401,"write_mounts":{}},"namespace":"mnt:[2]"}
    monkeypatch.setattr(storage,"observe",lambda _: (binding,host))
    assert storage.capture({})==binding
    assert storage.verify({},binding,host=True)==host
    monkeypatch.setattr(storage,"observe",lambda _: (binding,unit))
    assert storage.verify({},binding)==unit
    with pytest.raises(ValueError,match="namespace"):
        storage.verify({},binding,host=True)
    with pytest.raises(ValueError,match="host mount"):
        storage.capture({})
    for field,value in (("uuid","different"),("profile_sha256","b"*64),("host",{"mount_id":261})):
        monkeypatch.setattr(storage,"observe",lambda _,f=field,v=value: ({**binding,f:v},host))
        with pytest.raises(ValueError,match="identity changed"):
            storage.verify({},binding)


def test_independent_root_and_aggregate_device_reserves():
    # Project entirely on data; root must still be measured independently.
    data=Filesystem(2,20*GIB,500000,P.disk_min,True,2*GIB)
    assert storage.capacity_failures((data,),root=(1,11*GIB,200000))==()
    assert "storage_root_reserve" in storage.capacity_failures((data,),root=(1,11*GIB-1,200000))
    assert "storage_root_reserve" in storage.capacity_failures((data,),root=(1,11*GIB,199999),emergency=True)
    # Both paths on the same filesystem: sum budgets, use lowest observation.
    aux=Filesystem(2,7*GIB,500000,P.tmp_min,False,MIB)
    assert "storage_device_reserve" in storage.capacity_failures((data,aux),root=(1,12*GIB,300000))
    assert not storage.capacity_failures((data,aux),root=(1,12*GIB,300000),emergency=True)
    assert "storage_device_reserve" in storage.capacity_failures((replace(data,inodes=199999),),root=(1,12*GIB,300000))
    assert "storage_budget" in storage.capacity_failures((data,replace(aux,budget=4*GIB)),root=(1,12*GIB,300000))
    root_write=Filesystem(1,12*GIB,500000,P.tmp_min,False,2*GIB)
    assert "storage_root_reserve" in storage.capacity_failures((data,root_write),root=(1,12*GIB,500000))


@pytest.fixture
def config(shared,monkeypatch):
    # Synthetic paths only; storage verifier is independently tested above.
    c=replace(shared[5],storage={"schema":1,"profile_sha256":"a"*64})
    monkeypatch.setattr(storage,"verify",lambda *a,**kw: {"mount":1,"namespace":"fixture"})
    return c


def test_handoff_v2_binds_profile_and_unit_policy(config):
    raw=config.encode(ATTEMPT,SHA)
    assert json.loads(raw)["version"]==2
    assert Handoff.decode(raw,ATTEMPT,SHA,sha256(raw).hexdigest())==config
    changed=replace(config,storage={"schema":1,"profile_sha256":"b"*64})
    assert sha256(changed.encode(ATTEMPT,SHA)).digest()!=sha256(raw).digest()
    old=json.loads(raw);old["version"]=1
    old=json.dumps(old,sort_keys=True,separators=(",",":")).encode()
    with pytest.raises(ValueError):
        Handoff.decode(old,ATTEMPT,SHA,sha256(old).hexdigest())
    props=dict(unit_spec(P,ATTEMPT,Path(config.paths["worktree"]),SHA,
                         handoff=config,credential="/fixture").properties)
    assert props["RequiresMountsFor"]=="/data"
    assert props["ProtectSystem"]=="strict"
    assert set(props["ReadWritePaths"].split())==set(config.paths.values())
    assert "/data" not in props["ReadWritePaths"].split()


def test_refuse_before_allocation_and_exact_pins(config,monkeypatch):
    with patch.object(Handoff,"check_storage",side_effect=ValueError("mount changed")):
        with pytest.raises(ValueError):
            build_plan(config,ATTEMPT)
    assert not list(Path(config.paths["gradle"]).iterdir())
    sdk=Path(config.paths["sdk"])
    tool=sdk/"ndk/27.2.12479018/build/cmake/android.toolchain.cmake"
    tool.parent.mkdir(parents=True);tool.touch()
    env,_=build_plan(config,ATTEMPT)
    assert env["RUSTUP_TOOLCHAIN"]==storage.TOOLCHAIN
    assert env["RUSTUP_AUTO_INSTALL"]=="0"
    assert env["PATH"].split(":")[0]==str(Path(config.paths["rustup"])/"toolchains"/storage.TOOLCHAIN/"bin")
    assert env["ANDROID_HOME"]==env["ANDROID_SDK_ROOT"]
    assert env["NDK_HOME"]==env["ANDROID_NDK_HOME"]


def test_mount_loss_after_reservation_holds_without_launch(shared,config,monkeypatch):
    launcher,store,backend,wire,adapter,_,_=shared
    monkeypatch.setattr("build_launcher.capacity_failures",lambda *a,**kw:())
    valid=True
    def verify(*a,**kw):
        if not valid:
            raise ValueError("remount")
        return {"mount":1}
    monkeypatch.setattr(storage,"verify",verify)
    def change(req,response):
        nonlocal valid
        if req["operation"]=="checkpoint":
            valid=False
        return response
    wire.change=change
    r=launcher.reserve_shared(P,config.paths,config.backup,SHA,
        disk_budgets=config.budgets,handoff=config,adapter=adapter)
    assert r["state"]=="UNKNOWN" and r["shared_admission"]["phase"]=="HOLD"
    assert not backend.starts
    assert [r["operation"] for r in wire.calls]==["reserve","checkpoint"]


def test_mount_change_in_unit_stops_before_next_phase(shared,config,monkeypatch):
    snap=replace(GOOD,filesystems=(Filesystem(1,20*GIB,500000,P.disk_min,True,
                                               sum(config.budgets.values())),))
    views=iter(({"mount":1},{"mount":1},{"mount":2},{"mount":2}))
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:next(views))
    monkeypatch.setattr("build_unit_entry.verify_source",lambda *a:None)
    monkeypatch.setattr("build_unit_entry.collect",lambda *a,**kw:snap)
    monkeypatch.setattr("build_unit_entry.evaluate",lambda *a:())
    monkeypatch.setattr("build_unit_entry.capacity_failures",lambda *a,**kw:())
    with patch("build_unit_entry.build_plan",return_value=({},(("first",),))) as plan, patch("build_unit_entry.monitor") as monitor:
        monitor.side_effect=lambda *a,**kw:77 if kw["check"]()=="storage_identity" else 0
        assert run(config,ATTEMPT,SHA,Path("/tmp"),0,admission_check=lambda:True)==77
        plan.assert_called_once()
        monitor.assert_called_once()


def test_storage_exit_sticky_hold_and_finalization_refusal(shared,config,monkeypatch):
    launcher,store,backend,wire,adapter,_,_=shared
    monkeypatch.setattr("build_launcher.capacity_failures",lambda *a,**kw:())
    r=launcher.reserve_shared(P,config.paths,config.backup,SHA,
        disk_budgets=config.budgets,handoff=config,adapter=adapter)
    backend.observation=dict(unit=r["unit"],invocation=INV,binding="Arena Android build "+r["handoff"],
                             active=False,empty=True,result="exit-code",exit=77)
    r=launcher.recover()
    assert r["state"]=="FAILED" and r["reason"]=="storage_identity"
    assert r["shared_admission"]["phase"]=="HOLD"
    with pytest.raises(RuntimeError):
        launcher.finalize_shared(adapter,r["attempt"])
    assert [x["operation"] for x in wire.calls]==["reserve","checkpoint","bind_started"]


def test_directory_identity_and_unprotected_profile(tmp_path):
    import os
    p=tmp_path/"sdk"
    p.mkdir(mode=0o775)
    p.chmod(0o775)
    s=p.stat()
    assert storage.root_identity(p,s.st_dev,s.st_uid,s.st_gid,0o775)==s.st_ino
    for device,uid,mode in ((s.st_dev+1,s.st_uid,0o775),(s.st_dev,s.st_uid+1,0o775),
                            (s.st_dev,s.st_uid,0o777)):
        with pytest.raises(ValueError):
            storage.root_identity(p,device,uid,s.st_gid,mode)
    alias=tmp_path/"alias"
    alias.symlink_to(p)
    with pytest.raises(ValueError,match="noncanonical"):
        storage.root_identity(alias,s.st_dev,s.st_uid,s.st_gid,0o775)
    raw=tmp_path/"profile.json"
    raw.write_text(json.dumps(PROFILE))
    # A writable temp ancestor cannot authorize an administrator profile.
    with pytest.raises(ValueError,match="unprotected"):
        storage.profile_bytes(raw)


def test_effective_unit_policy_exact_paths(config):
    from build_systemd import verify_storage_policy
    raw="RequiresMountsFor=/data\nProtectSystem=strict\nReadWritePaths="+" ".join(config.paths.values())+"\n"
    verify_storage_policy(raw,config.paths)
    for bad in (raw.replace("=/data","=/"),raw.replace("=strict","=full"),
                raw.rstrip()+" /data\n",raw+"ProtectSystem=strict\n",
                raw.replace(config.paths["sdk"],"/data/development")):
        with pytest.raises(ValueError):
            verify_storage_policy(bad,config.paths)


def test_storage_unavailable_before_reserve(shared,config,monkeypatch):
    launcher,_,backend,wire,adapter,_,_=shared
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:(_ for _ in ()).throw(FileNotFoundError("mount")))
    with pytest.raises(storage.StorageIdentityError):
        launcher.reserve_shared(P,config.paths,config.backup,SHA,
            disk_budgets=config.budgets,handoff=config,adapter=adapter)
    assert not backend.starts and not wire.calls


def test_finalization_holds_if_host_identity_changed(shared,config,monkeypatch):
    launcher,store,backend,wire,adapter,_,_=shared
    monkeypatch.setattr("build_launcher.capacity_failures",lambda *a,**kw:())
    r=launcher.reserve_shared(P,config.paths,config.backup,SHA,
        disk_budgets=config.budgets,handoff=config,adapter=adapter)
    backend.observation=dict(unit=r["unit"],invocation=INV,binding="Arena Android build "+r["handoff"],
                             active=False,empty=True,result="success",exit=0)
    assert launcher.recover()["state"]=="SUCCESS"
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:(_ for _ in ()).throw(ValueError("changed")))
    final=launcher.finalize_shared(adapter,r["attempt"])
    assert final["shared_admission"]["phase"]=="HOLD"
    assert [x["operation"] for x in wire.calls]==["reserve","checkpoint","bind_started"]
