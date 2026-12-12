"""Stage 2: static candidate checks, synthetic mounts and real fixture hashing."""
from contextlib import ExitStack
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import release_retention as r
from tools import release_slots as s
from tools import release_lifecycle as l
from tools import systemd_candidate_preflight as c
from tools import systemd_effective_contract as baseline

ROOT=Path(__file__).resolve().parents[1]
CAND=ROOT/"deploy/systemd/candidates"
SHA="a"*40
UUID="12345678-1234-1234-1234-123456789abc"
OTHER="abcdef01-2345-6789-abcd-ef0123456789"
BOOT="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
RM=s.Mount(os.makedev(8,1),10,UUID)
DM=s.Mount(os.makedev(8,2),20,OTHER)
ROWS=b"10 1 8:1 / / rw,relatime - ext4 /dev/sda1 rw\n20 10 8:2 / /data rw,relatime - ext4 /dev/sdb1 rw\n"


def safe_result(ans):
    assert ans.observed
    assert not ans.execution_authorized and not ans.deployment_authorized


def fields(text):
    """Preserve repeated directives and section names; not a systemd parser."""
    section=""
    out=[]
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            section=line
        else:
            key,val=line.split("=",1)
            out.append((section,key,val))
    return out


def test_candidate_base_preserves_observed_sandbox_and_data():
    rows=fields((CAND/"api-base.service.example").read_text())
    actual={k:v for sec,k,v in rows if sec=="[Service]"}
    for k in ("Type","User","Group","ProtectSystem","ProtectHome","NoNewPrivileges",
              "PrivateTmp","PrivateDevices","ProtectKernelTunables","ProtectKernelModules",
              "ProtectKernelLogs","ProtectControlGroups","ProtectClock","ProtectHostname",
              "RestrictSUIDSGID","LockPersonality","RestrictRealtime","SystemCallArchitectures",
              "KillMode","Restart","UMask","StandardOutput","StandardError"):
        assert actual[k]==baseline.SCALARS[k]
    assert set(actual["RestrictAddressFamilies"].split())==set(baseline.SETS["RestrictAddressFamilies"])
    assert set(actual["ReadWritePaths"].split())==set(baseline.SETS["ReadWritePaths"])
    assert set(actual["ReadOnlyPaths"].split())==set(baseline.SETS["ReadOnlyPaths"])|{"/opt/ai-chess-arena"}
    assert actual["InaccessiblePaths"]=="/home/debian/ai-agent/models"
    assert actual["EnvironmentFile"]=="/etc/ai-chess-arena/auth.env"
    tracked = dict((k, v) for sec, k, v in fields(
        (CAND.parent / "ai-chess-arena.service").read_text()) if sec == "[Service]")
    assert actual["TimeoutStopSec"] == tracked["TimeoutStopSec"] == "1960s"
    assert actual["TimeoutStartSec"] == "90s"
    assert actual["KillSignal"]=="SIGTERM" and actual["RestartSec"]=="5s"
    assert actual["ExecStartPre"]==actual["ExecStart"]=="/usr/bin/false"
    assert "RuntimeDirectory" not in actual and "BindPaths" not in actual
    assert not any(sec=="[Install]" for sec,k,v in rows)
    assert [v for sec,k,v in rows if k=="Environment"]==["ARENA_DATABASE_PATH="+c.SQLITE]
    assert actual["AmbientCapabilities"]==""
    assert not any(k in {"LoadCredential","CapabilityBoundingSet"} for sec,k,v in rows)
    assert not any(v=="/data" or v.startswith("/data/") for sec,k,v in rows)
    assert c.SQLITE=="/var/lib/ai-chess-arena/arena.sqlite3"


def test_release_fragment_fixed_sha_no_guard_reset():
    raw=(CAND/"40-api-release.conf.example").read_text()
    out=c.release_fragment(SHA,raw)
    expected=c.BASE+"/"+SHA
    assert fields(out)==[("[Unit]","RequiresMountsFor",expected),
                         ("[Service]","WorkingDirectory",expected),
                         ("[Service]","ExecStart",""),
                         ("[Service]","ExecStart",expected+"/runtime/bin/python "+expected+"/server.py")]
    assert "current" not in out and "previous" not in out
    assert "/data" not in out and "ExecStartPre=" not in out


@pytest.mark.parametrize("sha",["",None,"a"*39,"a"*41,"A"*40,"0"*40,"../escape","a"*40+"\nExecStartPre="])
def test_bad_sha_refused(sha):
    with pytest.raises(s.Refused):
        c.release_fragment(sha,(CAND/"40-api-release.conf.example").read_text())


def test_modified_template_refused():
    with pytest.raises(s.Refused):
        c.release_fragment(SHA,(CAND/"40-api-release.conf.example").read_text()+"ExecStartPre=\n")


def test_only_selected_consumer_has_data_dependency():
    raw=(CAND/"40-light-development-mount.conf.example").read_text()
    rows=fields(c.resource_fragment((c.SDK,c.RUSTUP),raw))
    assert rows==[("[Unit]","RequiresMountsFor",c.SDK+" "+c.RUSTUP),
                  ("[Service]","ExecStartPre","/usr/bin/false"),
                  ("[Service]","ReadOnlyPaths","/data")]
    assert all("/data" not in (CAND/name).read_text()
               for name in ("api-base.service.example","40-api-release.conf.example"))


def test_mountinfo_exact_rows():
    c._mount_row(ROWS,RM,"/")
    c._mount_row(ROWS,DM,"/data")


@pytest.mark.parametrize("raw",[
    ROWS.replace(b"20 10 8:2",b"21 10 8:2"),
    ROWS.replace(b"8:2",b"8:3"),
    ROWS.replace(b"/ /data",b"/subdir /data"),
    ROWS.replace(b"/ /data",b"/ /elsewhere"),
    ROWS.replace(b"ext4",b"tmpfs"),
    ROWS.replace(b"/data rw",b"/data ro"),
    ROWS.replace(b"/dev/sdb1 rw",b"/dev/sdb1 ro"),
    ROWS+ROWS.splitlines()[1]+b"\n",
    ROWS+b"21 10 8:2 / /data rw - ext4 /dev/sdb1 rw\n",
    ROWS+b"malformed\n",
    b"",b"x"*(c.MAX_MOUNTINFO+1),
])
def test_mountinfo_fail_closed(raw):
    with pytest.raises(s.Refused):
        c._mount_row(raw,DM,"/data")


def test_check_mount_combines_uuid_and_mountinfo(monkeypatch):
    calls=[]
    monkeypatch.setattr(s,"_mount",lambda fd,pin:calls.append((fd,pin)))
    monkeypatch.setattr(c,"_mountinfo",lambda:ROWS)
    c._check_mount(3,DM,"/data")
    assert calls==[(3,DM)]
    def wrong(*a):
        raise s.Refused("block UUID mismatch")
    monkeypatch.setattr(s,"_mount",wrong)
    with pytest.raises(s.Refused,match="UUID"):
        c._check_mount(3,DM,"/data")


@pytest.mark.parametrize("field,value",[
    ("f_bavail",s.ROOT_RESERVE-1),("f_favail",s.INODE_RESERVE-1),
    ("f_flag",os.ST_RDONLY),("f_frsize",0),("f_bavail",True),
])
def test_capacity_refuses(field,value,monkeypatch):
    d=dict(f_bavail=s.ROOT_RESERVE+10,f_frsize=1,f_favail=s.INODE_RESERVE+10,f_flag=0)
    d[field]=value
    monkeypatch.setattr(os,"fstatvfs",lambda fd:SimpleNamespace(**d))
    with pytest.raises(s.Refused):
        c._capacity(3,s.ROOT_RESERVE,0,s.INODE_RESERVE,0)


def test_capacity_includes_growth_and_stricter_inode_floor(monkeypatch):
    monkeypatch.setattr(os,"fstatvfs",lambda fd:SimpleNamespace(
        f_bavail=s.ROOT_RESERVE+64,f_frsize=1,f_favail=350_010,f_flag=0))
    c._capacity(3,s.ROOT_RESERVE,64,350_000,10)
    for growth,floor,inodes in [(65,350_000,10),(64,350_000,11),(64,350_011,0)]:
        with pytest.raises(s.Refused):
            c._capacity(3,s.ROOT_RESERVE,growth,floor,inodes)


def test_api_does_not_open_data(tmp_path,monkeypatch):
    real=os.open
    monkeypatch.setattr(os,"open",lambda path,*a,**kw:real(str(tmp_path) if path=="/" else path,*a,**kw))
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    seen=[]
    monkeypatch.setattr(c,"_check_mount",lambda fd,pin,path:seen.append(path))
    monkeypatch.setattr(c,"_capacity",lambda *a:None)
    safe_result(c.host_preflight(c.API,c.HostPins(BOOT,RM)))
    assert seen==["/","/"]
    assert not (tmp_path/"data").exists()


@pytest.mark.parametrize("delta",[
    {"boot_id":OTHER},{"root_growth":-1},{"root_inodes":True},
    {"root_inode_floor":199999},{"data_inode_floor":199999},
    {"data":DM},{"data_growth":1},{"data_inodes":1},
])
def test_api_invalid_pins_refused(delta,monkeypatch):
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    with pytest.raises(s.Refused):
        c.host_preflight(c.API,replace(c.HostPins(BOOT,RM),**delta))


def resource_pins():
    return (c.DirectoryPin(c.SDK,1,1000,1000,0o775),
            c.DirectoryPin(c.RUSTUP,2,1000,1000,0o775))


@pytest.mark.parametrize("delta",[
    {"data":None},{"data":RM},{"data":replace(DM,uuid=UUID)},
    {"data":replace(DM,mount_id=RM.mount_id)},{"resources":()},
    {"resources":resource_pins()[::-1]},
    {"resources":(replace(resource_pins()[0],path="/tmp/alias"),resource_pins()[1])},
])
def test_light_requires_exact_distinct_resource_pins(delta,monkeypatch):
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    p=c.HostPins(BOOT,RM,DM,resource_pins())
    with pytest.raises(s.Refused):
        c.host_preflight(c.LIGHT,replace(p,**delta))


def test_unrelated_service_never_gets_mount_policy(monkeypatch):
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    for unit in ("arena-release-registry.service","ai-chess-arena-runtime-supervisor.service","runner"):
        with pytest.raises(s.Refused,match="unsupported consumer"):
            c.host_preflight(unit,c.HostPins(BOOT,RM))


def test_missing_or_symlink_data_no_fallback(tmp_path,monkeypatch):
    real=os.open
    monkeypatch.setattr(os,"open",lambda path,*a,**kw:real(str(tmp_path) if path=="/" else path,*a,**kw))
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    monkeypatch.setattr(c,"_check_mount",lambda *a:None)
    monkeypatch.setattr(c,"_capacity",lambda *a:None)
    p=c.HostPins(BOOT,RM,DM,resource_pins())
    with pytest.raises(s.Refused):
        c.host_preflight(c.LIGHT,p)
    assert not (tmp_path/"data").exists()
    (tmp_path/"data").symlink_to(tmp_path)
    with pytest.raises(s.Refused):
        c.host_preflight(c.LIGHT,p)


def test_light_rechecks_root_and_data_and_resources(tmp_path,monkeypatch):
    (tmp_path/"data").mkdir()
    real=os.open
    monkeypatch.setattr(os,"open",lambda path,*a,**kw:real(str(tmp_path) if path=="/" else path,*a,**kw))
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    mounts=[];caps=[];paths=[]
    monkeypatch.setattr(c,"_check_mount",lambda fd,pin,path:mounts.append(path))
    monkeypatch.setattr(c,"_protected_parent",lambda fd:None)
    monkeypatch.setattr(c,"_mountinfo",lambda:ROWS)
    monkeypatch.setattr(c,"_capacity",lambda fd,*a:caps.append(a))
    def resource(fd,pin,p,stack):
        paths.append(pin.path)
        return fd  # synthetic observation, tested separately below
    monkeypatch.setattr(c,"_resource_path",resource)
    p=c.HostPins(BOOT,RM,DM,resource_pins(),10,2,20,3,200001,350000)
    safe_result(c.host_preflight(c.LIGHT,p))
    assert mounts==["/","/data","/data","/"]
    assert paths==[c.SDK,c.RUSTUP,c.SDK,c.RUSTUP]
    assert caps==[(s.ROOT_RESERVE,10,200001,2),(s.DATA_RESERVE,20,350000,3),
                  (s.DATA_RESERVE,20,350000,3),(s.ROOT_RESERVE,10,200001,2)]


def test_resource_real_inode_mode_and_mount(tmp_path):
    pth=tmp_path/"sdk"
    pth.mkdir(mode=0o755)
    fd=r._open_base(str(pth))
    try:
        a=os.fstat(fd)
        mount=s.Mount(a.st_dev,r._mount_id(fd),OTHER)
        d=c.DirectoryPin(c.SDK,a.st_ino,a.st_uid,a.st_gid,a.st_mode&0o777)
        p=c.HostPins(BOOT,RM,mount,(d,))
        c._resource(fd,d,p)
        for key in ("inode","uid","gid","mode"):
            with pytest.raises(s.Refused):
                c._resource(fd,replace(d,**{key:getattr(d,key)+1}),p)
        with pytest.raises(s.Refused):
            c._resource(fd,d,replace(p,data=replace(mount,mount_id=mount.mount_id+1)))
    finally:
        os.close(fd)


def runtime_fixture(tmp_path,*,runtime_manifest=False,execute=True):
    releases=tmp_path/"releases";releases.mkdir(mode=0o755)
    release=releases/SHA;release.mkdir(mode=0o755)
    runtime=release/"runtime";runtime.mkdir(mode=0o755)
    bin=runtime/"bin";bin.mkdir(mode=0o755)
    (bin/"python").write_bytes(b"synthetic executable bytes")
    (bin/"python").chmod(0o755 if execute else 0o644)
    (release/"server.py").write_text("synthetic application")
    (release/"server.py").chmod(0o644)
    if runtime_manifest:
        (runtime/r.MANIFEST).write_text("uncommitted nested root")
        (runtime/r.MANIFEST).chmod(0o644)
    def digest(path):
        fd=r._open_base(str(path))
        try:
            return l.tree_digest(fd,r._mount_id(fd),os.geteuid())
        finally:
            os.close(fd)
    doc={"schema":1,"source_sha":SHA,"tree_sha":"b"*40,"inventory_sha256":digest(release),
         "runtime_sha256":digest(runtime),"config_sha256":"c"*64,
         "db_compat_sha256":"d"*64,"origin_sha256":"e"*64}
    raw=s.canonical(doc)
    (release/r.MANIFEST).write_bytes(raw)
    (release/r.MANIFEST).chmod(0o644)
    fd=r._open_base(str(releases))
    try:
        mount=s.Mount(os.fstat(fd).st_dev,r._mount_id(fd),UUID)
    finally:
        os.close(fd)
    pin=c.RuntimePin(l.ReleasePin(SHA,s.digest(raw),doc["tree_sha"],doc["runtime_sha256"],
                     doc["config_sha256"],doc["db_compat_sha256"],doc["origin_sha256"]),
                     release.stat().st_ino)
    return releases,release,c.HostPins(BOOT,mount),pin


def check_runtime(releases,p,pin):
    with ExitStack() as stack:
        fd=r._open_base(str(releases))
        stack.callback(os.close,fd)
        c._runtime_tree(fd,p,pin,stack,owner=os.geteuid())


def test_runtime_actual_fixture_hash_and_independent_pin(tmp_path):
    releases,release,p,pin=runtime_fixture(tmp_path)
    check_runtime(releases,p,pin)
    with pytest.raises(s.Refused,match="wrong release identity"):
        check_runtime(releases,p,replace(pin,directory_inode=pin.directory_inode+1))
    with pytest.raises(s.Refused,match="commitment mismatch"):
        check_runtime(releases,p,replace(pin,release=replace(pin.release,runtime_sha256="f"*64)))


@pytest.mark.parametrize("fault",["python-bytes","server-bytes","extra-file","symlink","writable","manifest"])
def test_runtime_mutation_refused(tmp_path,fault):
    releases,release,p,pin=runtime_fixture(tmp_path)
    binary=release/"runtime/bin/python"
    if fault=="python-bytes":
        binary.write_bytes(b"changed")
    elif fault=="server-bytes":
        (release/"server.py").write_text("changed")
    elif fault=="extra-file":
        (release/"runtime/extra").touch(mode=0o644)
    elif fault=="symlink":
        binary.unlink()
        binary.symlink_to("/nonexistent")
    elif fault=="writable":
        binary.chmod(0o775)
    else:
        (release/r.MANIFEST).write_bytes(b"{}")
    with pytest.raises((s.Refused,r.InventoryError,OSError)):
        check_runtime(releases,p,pin)


def test_runtime_rejects_nonexecutable_even_with_valid_manifest(tmp_path):
    releases,release,p,pin=runtime_fixture(tmp_path,execute=False)
    with pytest.raises(s.Refused,match="runtime entry"):
        check_runtime(releases,p,pin)


def test_runtime_rejects_nested_manifest_even_with_valid_pins(tmp_path):
    releases,release,p,pin=runtime_fixture(tmp_path,runtime_manifest=True)
    with pytest.raises(s.Refused,match="nested runtime manifest"):
        check_runtime(releases,p,pin)


def test_runtime_rejects_invalid_pin_before_any_files(monkeypatch):
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    with pytest.raises(s.Refused,match="invalid runtime pin"):
        c.runtime_preflight(c.HostPins(BOOT,RM),None)

@pytest.mark.parametrize("target",["/data/development",c.SDK,c.RUSTUP,
                                   c.SDK+"/nested",c.RUSTUP+"/nested"])
def test_nested_mount_even_on_same_device_refused(target):
    raw=ROWS+("21 20 8:2 /sub "+target+" rw - ext4 /dev/sdb1 rw\n").encode()
    with pytest.raises(s.Refused,match="nested resource"):
        c._no_nested_resources(raw)


def test_other_mounts_do_not_expand_consumer_scope():
    c._no_nested_resources(ROWS+b"21 20 8:2 /other /data/ci rw - ext4 /dev/sdb1 rw\n")


def test_capacity_reader_uses_real_descriptor(tmp_path):
    fd=r._open_base(str(tmp_path))
    try:
        # Exercise real statvfs without assuming any runner free space.
        v=os.fstatvfs(fd)
        c._capacity(fd,0,0,0,0)
        with pytest.raises(s.Refused):
            c._capacity(fd,v.f_bavail*v.f_frsize+1024**3,0,0,0)
    finally:
        os.close(fd)

@pytest.mark.parametrize("selected",[(c.SDK,), (c.RUSTUP,), (c.SDK,c.RUSTUP)])
def test_render_selected_subset(selected):
    raw=(CAND/"40-light-development-mount.conf.example").read_text()
    out=c.resource_fragment(selected,raw)
    assert ("[Unit]","RequiresMountsFor"," ".join(selected)) in fields(out)
    assert all(path not in out for path in (c.SDK,c.RUSTUP) if path not in selected)
    assert "ExecStartPre=/usr/bin/false" in out


@pytest.mark.parametrize("selected",[(),("/data",),(c.SDK,c.SDK),(c.RUSTUP,c.SDK),
                                     (c.SDK+"\nExecStart=",),[c.SDK]])
def test_render_unknown_or_duplicate_resources_refused(selected):
    with pytest.raises(s.Refused):
        c.resource_fragment(selected,(CAND/"40-light-development-mount.conf.example").read_text())


def test_resource_template_cannot_clear_guard():
    with pytest.raises(s.Refused):
        c.resource_fragment((c.SDK,),(CAND/"40-light-development-mount.conf.example").read_text()+"ExecStartPre=\n")


def test_only_selected_resource_submount_blocks():
    raw=ROWS+b"21 20 8:2 /sub /data/development/rustup/nested rw - ext4 /dev/sdb1 rw\n"
    c._no_nested_resources(raw,(c.SDK,))
    with pytest.raises(s.Refused):
        c._no_nested_resources(raw,(c.RUSTUP,))


def test_real_kernel_mount_and_uuid_alias_faults(tmp_path,monkeypatch):
    # Reuse actual #583 mount validation, not a second implementation.
    import stat
    fd=os.open(tmp_path,os.O_RDONLY|os.O_DIRECTORY)
    try:
        actual=s.Mount(os.fstat(fd).st_dev,r._mount_id(fd),UUID)
        real=os.stat
        def alias(path,*args,**kwargs):
            if path=="/dev/disk/by-uuid/"+UUID:
                return SimpleNamespace(st_mode=stat.S_IFBLK,st_rdev=actual.device)
            return real(path,*args,**kwargs)
        monkeypatch.setattr(os,"stat",alias)
        s._mount(fd,actual)
        for pin in (replace(actual,mount_id=actual.mount_id+1),
                    replace(actual,device=actual.device+1)):
            with pytest.raises(s.Refused):
                s._mount(fd,pin)
        monkeypatch.setattr(os,"stat",lambda *a,**kw:SimpleNamespace(st_mode=stat.S_IFBLK,st_rdev=actual.device+1))
        with pytest.raises(s.Refused):
            s._mount(fd,actual)
    finally:
        os.close(fd)


def test_stricter_data_floor_cannot_be_lowered(monkeypatch):
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    with pytest.raises(s.Refused):
        c.host_preflight(c.LIGHT,c.HostPins(BOOT,RM,DM,resource_pins(),data_byte_floor=s.DATA_RESERVE-1))


def test_incomplete_mountinfo_refused():
    with pytest.raises(s.Refused):
        c._mount_row(ROWS[:-1],DM,"/data")


@pytest.mark.parametrize("selected",[(c.SDK,), (c.RUSTUP,), (c.SDK,c.RUSTUP)])
def test_host_policy_accepts_only_selected_pins(selected,monkeypatch):
    monkeypatch.setattr(s,"_boot",lambda:BOOT)
    pins=tuple(x for x in resource_pins() if x.path in selected)
    c._pins(c.LIGHT,c.HostPins(BOOT,RM,DM,pins))


def test_runtime_digest_must_match_tree_even_if_manifest_and_pin_agree(tmp_path):
    import json
    releases,release,p,pin=runtime_fixture(tmp_path)
    manifest=release/r.MANIFEST
    doc=json.loads(manifest.read_bytes())
    doc["runtime_sha256"]="f"*64
    raw=s.canonical(doc)
    manifest.write_bytes(raw)
    altered=replace(pin,release=replace(pin.release,runtime_sha256="f"*64,
                                        manifest_sha256=s.digest(raw)))
    with pytest.raises(s.Refused,match="runtime digest mismatch"):
        check_runtime(releases,p,altered)


def test_candidate_database_path_resolves_without_code_tree_write(tmp_path):
    from runtime_process_config import resolve_process_settings
    db,_,_=resolve_process_settings({"ARENA_DATABASE_PATH":c.SQLITE},root=tmp_path)
    assert str(db)==c.SQLITE


def test_blocked_writer_and_reader_keep_one_database_and_distinct_access():
    source = "/var/lib/arena-private/api"
    destination = "/var/lib/ai-chess-arena"
    mapping = f"{source}:{destination}:norbind"
    for role, binding in (("api-writer", "BindPaths"),
                          ("supervisor-reader", "BindReadOnlyPaths")):
        rows = fields((CAND / f"50-{role}.conf.example").read_text())
        assert ("[Unit]", "RequiresMountsFor", source) in rows
        assert [v for _, k, v in rows if k == "ExecStartPre"] == [
            "/usr/bin/false", f"/usr/bin/test -s {c.SQLITE}"]
        assert [(k, v) for _, k, v in rows if k.startswith("Bind")] == [(binding, mapping)]
        assert not any(k in {"ExecStart", "EnvironmentFile", "Environment", "ReadWritePaths"}
                       for _, k, _ in rows)
        props = {k: v for _, k, v in rows}
        assert props["Group"] == "arena-api" and props["PrivateMounts"] == "yes"
        if role == "api-writer":
            assert props["User"] == "arena-api"
            assert props["CapabilityBoundingSet"] == ""
            assert props["ProtectSystem"] == "strict"
            assert props["RuntimeDirectory"] == "ai-chess-arena-api"
            assert props["RuntimeDirectoryMode"] == "0750"
        else:
            assert "User" not in props
            assert props["ReadOnlyPaths"] == "/var/lib/arena-private"
