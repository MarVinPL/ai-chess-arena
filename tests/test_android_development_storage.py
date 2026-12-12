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
    monkeypatch.setattr(storage,"profile_bytes",lambda *a: (_ for _ in ()).throw(FileNotFoundError()))
    with pytest.raises(FileNotFoundError):
        storage.capture(paths)
    with pytest.raises(ValueError,match="other data"):
        storage.observe({**paths,"worktree":"/data/worktree"})


def test_mount_binding_stale_host_and_unit_namespace(monkeypatch):
    binding={"kind":"data-v1","host":{"mount_id":260,"write_mounts":{}},"profile_sha256":"a"*64,"uuid":PROFILE["uuid"]}
    host={"view":binding["host"],"namespace":"mnt:[1]"}
    unit={"view":{"mount_id":401,"write_mounts":{}},"namespace":"mnt:[2]"}
    monkeypatch.setattr(storage,"observe",lambda _,**kw: (binding,host))
    assert storage.capture({})==binding
    assert storage.verify({},binding,host=True)==host
    monkeypatch.setattr(storage,"observe",lambda _,**kw: (binding,unit))
    assert storage.verify({},binding,host=False)==unit
    with pytest.raises(ValueError,match="namespace"):
        storage.verify({},binding,host=True)
    with pytest.raises(ValueError,match="host mount"):
        storage.capture({})
    for field,value in (("uuid","different"),("profile_sha256","b"*64),("host",{"mount_id":261})):
        monkeypatch.setattr(storage,"observe",lambda _,f=field,v=value,**kw: ({**binding,f:v},host))
        with pytest.raises(ValueError,match="identity changed"):
            storage.verify({},binding)


def test_independent_root_and_aggregate_device_reserves():
    # Project entirely on data; root must still be measured independently.
    data=Filesystem(2,20*GIB,500000,P.disk_min,True,2*GIB)
    assert storage.capacity_failures((data,), root=(1, 10_000_000_000, 200_000)) == ()
    assert storage.capacity_failures((data,), root=(1, 9_999_999_999, 200_000)) == ("storage_root_reserve",)
    assert storage.capacity_failures(
        (data,), root=(1, 10_000_000_000, 199_999), emergency=True,
    ) == ("storage_root_reserve",)
    # Both paths on the same filesystem: sum budgets, use lowest observation.
    aux=Filesystem(2,7*GIB,500000,P.tmp_min,False,MIB)
    assert "storage_device_reserve" in storage.capacity_failures((data,aux),root=(1,12*GIB,300000))
    assert not storage.capacity_failures((data,aux),root=(1,12*GIB,300000),emergency=True)
    assert "storage_device_reserve" in storage.capacity_failures((replace(data,inodes=199999),),root=(1,12*GIB,300000))
    assert "storage_budget" in storage.capacity_failures((data,replace(aux,budget=4*GIB)),root=(1,12*GIB,300000))
    root_write = Filesystem(1, 10_000_000_000 + 2 * GIB - 1, 500_000, P.tmp_min, False, 2 * GIB)
    root = (1, 20 * GIB, 500_000)
    assert storage.capacity_failures((data, root_write), root=root) == ("storage_root_reserve",)


@pytest.mark.parametrize("shortfall", [0, 1])
def test_system_reserve_counts_both_write_budgets_on_one_device(shortfall):
    available = 10_000_000_000 + 5 * GIB
    primary = Filesystem(1, available, 200_000, P.disk_min, True, 2 * GIB)
    data_bind = Filesystem(1, available - shortfall, 200_000, P.tmp_min, False, 3 * GIB)
    expected = ("storage_root_reserve",) if shortfall else ()
    assert storage.capacity_failures((primary, data_bind), root=(1, available, 200_000)) == expected


@pytest.fixture
def config(shared,monkeypatch):
    # Synthetic paths only; storage verifier is independently tested above.
    c=replace(shared[5],storage={"schema":1,"kind":"data-v1","profile_sha256":"a"*64})
    monkeypatch.setattr(storage,"verify",lambda *a,**kw: {"mount":1,"namespace":"fixture"})
    return c


def test_handoff_v2_binds_profile_and_unit_policy(config):
    raw=config.encode(ATTEMPT,SHA)
    assert json.loads(raw)["version"]==2
    assert Handoff.decode(raw,ATTEMPT,SHA,sha256(raw).hexdigest())==config
    changed=replace(config,storage={"schema":1,"kind":"data-v1","profile_sha256":"b"*64})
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


def test_refuse_before_allocation_and_exact_pins(config, tmp_path):
    java_home = tmp_path / "jdk"
    javac = java_home / "bin" / "javac"
    javac.parent.mkdir(parents=True)
    javac.touch()
    config = replace(config, java_home=str(java_home))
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


# Stage 2H: independent root floor, exact rollback device, and sandbox proof.
LEGACY_PROFILE = {**PROFILE, "mount": "/", "sdk": str(storage.LEGACY_SDK),
                  "rustup": str(storage.LEGACY_RUSTUP)}
LEGACY_HOST = "28 1 8:1 / / rw,relatime - ext4 /dev/sda1 rw\n"
LEGACY_PATHS = {"sdk": str(storage.LEGACY_SDK), "rustup": str(storage.LEGACY_RUSTUP),
                "worktree": "/home/debian/build/worktree"}
LEGACY_UNIT = ("501 1 8:1 / / ro,relatime - ext4 /dev/sda1 rw\n" +
               "".join(f"{n} 501 8:1 {p} {p} rw - ext4 /dev/sda1 rw\n"
                       for n,p in enumerate(LEGACY_PATHS.values(),502)))


def test_legacy_profile_is_explicit_and_protected(monkeypatch):
    assert storage.decode_profile(json.dumps(LEGACY_PROFILE).encode(),legacy=True)==LEGACY_PROFILE
    for p in (PROFILE,{**LEGACY_PROFILE,"sdk":str(storage.SDK)},{**LEGACY_PROFILE,"mount":"/data"}):
        with pytest.raises(ValueError):
            storage.decode_profile(json.dumps(p).encode(),legacy=True)
    opened=[]
    def no_profile(path):
        opened.append(path)
        raise FileNotFoundError
    monkeypatch.setattr(storage,"profile_bytes",no_profile)
    with pytest.raises(FileNotFoundError):
        storage.capture(LEGACY_PATHS,legacy=True)
    assert opened==[storage.LEGACY_CONFIG]
    with pytest.raises(ValueError,match="mixed"):
        storage.capture({**LEGACY_PATHS,"rustup":str(storage.RUSTUP)},legacy=True)
    with pytest.raises(ValueError,match="other data"):
        storage.capture({**LEGACY_PATHS,"worktree":"/data/worktree"},legacy=True)


def test_legacy_mount_exact_host_and_unit():
    assert storage.legacy_mount_view(storage.mount_rows(LEGACY_HOST),"8:1",LEGACY_PATHS)=={
        "mount_id":28,"write_mounts":{}}
    assert set(storage.legacy_mount_view(storage.mount_rows(LEGACY_UNIT),"8:1",LEGACY_PATHS,
                                         unit=True)["write_mounts"])==set(LEGACY_PATHS.values())


@pytest.mark.parametrize("raw,unit",[
    (LEGACY_HOST.replace("8:1","8:17"),False),
    (LEGACY_HOST.replace("ext4","xfs"),False),
    (LEGACY_HOST.replace("rw,relatime","ro,relatime"),False),
    (LEGACY_HOST+"29 28 8:17 /development/android-sdk /home/debian/android-sdk rw - ext4 /dev/sdb1 rw\n",False),
    (LEGACY_HOST+"29 28 8:1 /elsewhere /home/debian/android-sdk rw - ext4 /dev/sda1 rw\n",False),
    (LEGACY_HOST+"29 28 8:1 /home/debian /home/debian rw - ext4 /dev/sda1 rw\n",False),
    (LEGACY_HOST,True),
    (LEGACY_UNIT.replace("ro,relatime","rw,relatime"),True),
    ("\n".join(LEGACY_UNIT.splitlines()[:-1])+"\n",True),
    (LEGACY_UNIT.replace("502 501 8:1","502 501 8:17"),True),
    (LEGACY_UNIT+"599 501 8:1 /elsewhere /alias rw - ext4 /dev/sda1 rw\n",True),
    (LEGACY_UNIT+"599 501 8:1 /elsewhere /home/debian/android-sdk/ndk rw - ext4 /dev/sda1 rw\n",True),
])
def test_legacy_wrong_device_or_mount_refused(raw,unit):
    with pytest.raises(ValueError):
        storage.legacy_mount_view(storage.mount_rows(raw),"8:1",LEGACY_PATHS,unit=unit)


def test_legacy_device_stat_is_independent_of_path_text(monkeypatch):
    from types import SimpleNamespace
    original=Path.stat
    devices={"/":1,**dict.fromkeys(LEGACY_PATHS.values(),1)}
    def stat(path,*a,**kw):
        if str(path) in devices:
            return SimpleNamespace(st_dev=devices[str(path)])
        return original(path,*a,**kw)
    monkeypatch.setattr(Path,"stat",stat)
    storage.legacy_device_check(LEGACY_PATHS,1)
    with pytest.raises(ValueError,match="not the system"):
        storage.legacy_device_check(LEGACY_PATHS,2)
    devices[LEGACY_PATHS["sdk"]]=2
    with pytest.raises(ValueError,match="foreign device"):
        storage.legacy_device_check(LEGACY_PATHS,1)


@pytest.mark.parametrize("raw",[
    HOST, UNIT.replace("ro,relatime","rw,relatime"),
    UNIT+"404 401 8:17 / /alias rw - ext4 /dev/sdb1 rw\n",
    UNIT+"404 401 8:17 /other /data/other rw - ext4 /dev/sdb1 rw\n",
])
def test_unit_requires_readonly_data_outer_and_no_writable_aliases(raw):
    with pytest.raises(ValueError):
        storage.mount_view(storage.mount_rows(raw),DEVICE,unit=True)


def test_handoff_legacy_v2_bound_and_v1_read_only_compatibility(shared,monkeypatch):
    old=shared[5]
    raw=old.encode(ATTEMPT,SHA)
    assert Handoff.decode(raw,ATTEMPT,SHA,sha256(raw).hexdigest())==old
    with pytest.raises(storage.StorageIdentityError,match="Historical"):
        old.require_bound_storage()
    bound=replace(old,storage={"schema":1,"kind":"legacy","profile_sha256":"a"*64})
    calls=[]
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:calls.append(kw["host"]) or {})
    raw=bound.encode(ATTEMPT,SHA)
    assert json.loads(raw)["version"]==2
    assert Handoff.decode(raw,ATTEMPT,SHA,sha256(raw).hexdigest(),host=False)==bound
    assert calls==[True,False]
    assert bound.require_bound_storage()["kind"]=="legacy"
    props=dict(unit_spec(P,ATTEMPT,Path(bound.paths["worktree"]),SHA,
                         handoff=bound,credential="/fixture").properties)
    assert "RequiresMountsFor" not in props
    assert props["ProtectSystem"]=="strict"


@pytest.mark.parametrize("kind",["legacy","data-v1"])
def test_both_profiles_refuse_below_system_reserve(shared,monkeypatch,kind):
    launcher,_,backend,wire,adapter,old,_=shared
    cfg=replace(old,storage={"schema":1,"kind":kind})
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:{})
    monkeypatch.setattr(storage,"root_capacity",lambda:(1,9_999_999_999,500000))
    # Worktree resides on a different device with plenty of space.
    launcher.collector=lambda *a,**kw:replace(GOOD,filesystems=(
        Filesystem(2,20*GIB,500000,P.disk_min,True,sum(cfg.budgets.values())),))
    r=launcher.reserve_shared(P,cfg.paths,cfg.backup,SHA,
        disk_budgets=cfg.budgets,handoff=cfg,adapter=adapter)
    assert r["state"]=="PREFLIGHT_DENIED"
    assert "storage_root_reserve" in r["reasons"]
    assert not wire.calls and not backend.starts


def test_legacy_root_floor_includes_planned_root_writes(shared,monkeypatch):
    launcher,_,backend,wire,adapter,old,_=shared
    cfg=replace(old,storage={"schema":1,"kind":"legacy"})
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:{})
    monkeypatch.setattr(storage,"root_capacity",lambda:(1,10_000_000_000,500000))
    r=launcher.reserve_shared(P,cfg.paths,cfg.backup,SHA,
        disk_budgets=cfg.budgets,handoff=cfg,adapter=adapter)
    assert r["state"]=="PREFLIGHT_DENIED" and "storage_root_reserve" in r["reasons"]
    assert not wire.calls and not backend.starts


def test_root_floor_rechecked_after_reservation(shared,monkeypatch):
    launcher,_,backend,wire,adapter,old,_=shared
    cfg=replace(old,storage={"schema":1,"kind":"legacy"})
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:{})
    capacity=[12*GIB]
    monkeypatch.setattr(storage,"root_capacity",lambda:(1,capacity[0],500000))
    def change(req,response):
        if req["operation"]=="checkpoint":
            capacity[0]=9_999_999_999
        return response
    wire.change=change
    r=launcher.reserve_shared(P,cfg.paths,cfg.backup,SHA,
        disk_budgets=cfg.budgets,handoff=cfg,adapter=adapter)
    assert r["state"]=="UNKNOWN" and r["shared_admission"]["phase"]=="HOLD"
    assert not backend.starts
    assert [r["operation"] for r in wire.calls]==["reserve","checkpoint"]


def test_legacy_unit_rechecks_root_before_allocation(shared,monkeypatch):
    cfg=replace(shared[5],storage={"schema":1,"kind":"legacy"})
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:{"stable":1})
    snap=replace(GOOD,filesystems=(Filesystem(2,20*GIB,500000,P.disk_min,True,
                                               sum(cfg.budgets.values())),))
    monkeypatch.setattr("build_unit_entry.verify_source",lambda *a:None)
    monkeypatch.setattr("build_unit_entry.collect",lambda *a,**kw:snap)
    monkeypatch.setattr("build_unit_entry.evaluate",lambda *a:())
    capacity=[12*GIB]
    monkeypatch.setattr(storage,"root_capacity",lambda:(1,capacity[0],500000))
    def admission():
        capacity[0]=9_999_999_999
        return True
    with patch("build_unit_entry.build_plan") as plan:
        assert run(cfg,ATTEMPT,SHA,Path("/tmp"),0,admission_check=admission)==70
        plan.assert_not_called()


def test_legacy_watchdog_refuses_root_floor_between_samples(shared,monkeypatch):
    cfg=replace(shared[5],storage={"schema":1,"kind":"legacy"})
    monkeypatch.setattr(storage,"verify",lambda *a,**kw:{"stable":1})
    snap=replace(GOOD,filesystems=(Filesystem(2,20*GIB,500000,P.disk_min,True,
                                               sum(cfg.budgets.values())),))
    monkeypatch.setattr("build_unit_entry.verify_source",lambda *a:None)
    monkeypatch.setattr("build_unit_entry.collect",lambda *a,**kw:snap)
    monkeypatch.setattr("build_unit_entry.evaluate",lambda *a:())
    monkeypatch.setattr("build_unit_entry.root_capacity",lambda:(1,9_999_999_999,500000))
    with patch("build_unit_entry.build_plan",return_value=({},(("first",),))), patch("build_unit_entry.monitor") as monitor:
        monitor.side_effect=lambda *a,**kw:72 if kw["check"]()=="disk" else 0
        assert run(cfg,ATTEMPT,SHA,Path("/tmp"),10**12,admission_check=lambda:True)==72


def test_controller_inventory_covers_storage_and_entry(tmp_path,monkeypatch):
    import stat
    from types import SimpleNamespace
    from build_systemd import verify_controller_sources
    names={"build_unit_entry.py","build_launcher.py","build_admission.py","build_handoff.py",
           "build_preflight.py","build_systemd.py","build_storage.py","android-build-guard.py"}
    original=Path.lstat
    states={name:dict(st_mode=stat.S_IFREG|0o644,st_uid=0,st_gid=0,st_nlink=1)
            for name in names}
    observed=[]
    def lstat(path):
        if path.parent==tmp_path and path.name in names:
            observed.append(path.name)
            if path.name not in states:
                raise FileNotFoundError(path)
            return SimpleNamespace(**states[path.name])
        return original(path)
    monkeypatch.setattr(Path,"lstat",lstat)
    verify_controller_sources(tmp_path)
    assert set(observed)==names
    normal=states["build_storage.py"].copy()
    for change in ({"st_mode":stat.S_IFLNK|0o777},{"st_mode":stat.S_IFREG|0o664},
                   {"st_uid":1000},{"st_gid":1000},{"st_nlink":2}):
        states["build_storage.py"]={**normal,**change}
        with pytest.raises(ValueError,match="Unprotected"):
            verify_controller_sources(tmp_path)
    del states["build_storage.py"]
    with pytest.raises(FileNotFoundError):
        verify_controller_sources(tmp_path)

@pytest.mark.parametrize("extra", [
    "610 501 8:17 / /data rw - ext4 /dev/sdb1 rw\n",
    "610 501 8:17 / /data ro - ext4 /dev/sdb1 rw\n"
    "611 501 8:17 /development /alias rw - ext4 /dev/sdb1 rw\n",
])
def test_legacy_unit_rejects_writable_data_device(extra):
    with pytest.raises(ValueError,match="writable data"):
        storage.legacy_mount_view(storage.mount_rows(LEGACY_UNIT+extra),"8:1",
                                  LEGACY_PATHS,unit=True)


def test_legacy_unit_allows_unrelated_readonly_data_mount():
    rows=storage.mount_rows(LEGACY_UNIT+"610 501 8:17 / /data ro - ext4 /dev/sdb1 rw\n")
    assert set(storage.legacy_mount_view(rows,"8:1",LEGACY_PATHS,unit=True)["write_mounts"])==set(LEGACY_PATHS.values())


def test_legacy_binding_rejects_changed_approved_root(monkeypatch):
    binding={"kind":"legacy","uuid":LEGACY_PROFILE["uuid"],"host":{"mount_id":28,"write_mounts":{}},
             "profile_sha256":"a"*64,"inodes":{"root":2,"sdk":11,"rustup":12}}
    view={"view":binding["host"],"namespace":"mnt:[1]"}
    monkeypatch.setattr(storage,"observe",lambda _,**kw:(binding,view))
    assert storage.capture(LEGACY_PATHS,legacy=True)==binding
    assert storage.verify(LEGACY_PATHS,binding,host=True)==view
    for changes in ({"uuid":"changed"},{"profile_sha256":"b"*64},
                    {"host":{"mount_id":29,"write_mounts":{}}},
                    {"inodes":{**binding["inodes"],"sdk":13}}):
        monkeypatch.setattr(storage,"observe",lambda _,c=changes,**kw:({**binding,**c},view))
        with pytest.raises(ValueError,match="identity changed"):
            storage.verify(LEGACY_PATHS,binding,host=True)

def test_legacy_rejects_host_data_device_alias_when_local_mount_hidden():
    rows=storage.mount_rows(LEGACY_UNIT+"610 501 8:17 /development /alias rw - ext4 /dev/sdb1 rw\n")
    with pytest.raises(ValueError,match="writable data"):
        storage.legacy_mount_view(rows,"8:1",LEGACY_PATHS,unit=True,
                                  host_data_devices={"8:17"})
