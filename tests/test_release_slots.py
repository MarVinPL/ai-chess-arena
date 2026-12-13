"""Actual flock and fsync on isolated files; fabricated qualification and UUID/capacity faults."""
from dataclasses import replace
import errno
import multiprocessing as mp
import os
from pathlib import Path
import stat

import pytest

from tools import release_retention as r
from tools import release_slots as s
from test_release_retention import add, fill, q, sha

UUID = "12345678-1234-1234-1234-123456789abc"
OTHER_UUID = "87654321-4321-4321-4321-cba987654321"
TARGET_UUID = "abcdef01-2345-6789-abcd-ef0123456789"


def mount(path, uuid=UUID):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:
        return s.Mount(os.fstat(fd).st_dev,r._mount_id(fd),uuid)
    finally:
        os.close(fd)


def fake_block_alias(expected_device):
    """Only UUID device-alias evidence is fabricated, not actual mount ID."""
    class Alias:
        st_mode=stat.S_IFBLK|0o600
        st_rdev=expected_device
    return Alias()


def patch_alias(monkeypatch,devices):
    real=os.stat
    def check(path,*args,**kwargs):
        if isinstance(path,str) and path.startswith("/dev/disk/by-uuid/"):
            uuid=path.rsplit("/",1)[1]
            if uuid in devices:
                return fake_block_alias(devices[uuid])
            raise FileNotFoundError(path)
        return real(path,*args,**kwargs)
    monkeypatch.setattr(os,"stat",check)


class Fixture:
    def __init__(self,tmp_path,monkeypatch):
        self.base=tmp_path/"arena"
        self.base.mkdir(mode=0o700)
        self.releases=self.base/"releases"
        self.releases.mkdir(mode=0o700)
        self.state=self.base/"slot-state"
        self.state.mkdir(mode=0o700)
        self.lock=self.state/s.LOCK
        self.log=self.state/s.LEDGER
        for p in (self.lock,self.log):
            p.touch(mode=0o600)
            p.chmod(0o600)
        root=mount("/")
        target=mount(self.base)
        if root.device!=target.device:
            target=replace(target,uuid=TARGET_UUID)
        patch_alias(monkeypatch,{root.uuid:root.device,target.uuid:target.device})
        # Fixture budgets must not depend on free space on the hosted runner.
        # Keep actual descriptor/mount checks, locks, writes and fsync.
        self.real_capacity=s._capacity
        monkeypatch.setattr(s,"_capacity",lambda *a:ample())
        self.p=s.Pins(str(self.base),os.geteuid(),s._boot(),root,target,
                      self.base.stat().st_ino,self.releases.stat().st_ino,
                      self.state.stat().st_ino,self.lock.stat().st_ino,
                      self.log.stat().st_ino,"f"*32)
        self.log.write_bytes(s.header(self.p))

    def qual(self):
        return q(r.scan(str(self.base)))

    def reserve(self,n=1,**kw):
        req=kw.pop("request",request(n))
        qualification=kw.pop("qualification") if "qualification" in kw else self.qual()
        return s.reserve(kw.pop("pins",self.p),req,qualification,**kw)

    def requests(self):
        return s._decode(self.log.read_bytes(),self.p)[0]


def request(n,bytes=4096,inodes=1):
    return s.Request(f"{n:032x}",sha(n+100),bytes,inodes)


@pytest.fixture
def f(tmp_path,monkeypatch):
    return Fixture(tmp_path,monkeypatch)


def no_authority(result):
    assert result.reservation_created is True
    assert not result.materialization_authorized and not result.deletion_authorized
    assert not result.execution_authorized


def test_actual_fsync_readback_and_restart_no_release(f):
    res=f.reserve()
    no_authority(res)
    assert res.occupied_slots==1 and res.ledger_sha256==s.digest(f.log.read_bytes())
    assert f.requests()==[request(1)]
    assert f.reserve(2).occupied_slots==2
    assert f.requests()==[request(1),request(2)]
    assert list(f.releases.iterdir())==[]
    with pytest.raises(s.Refused,match="duplicate"):
        f.reserve(1)


@pytest.mark.parametrize("retain",[3,4,5])
def test_hard_five_including_existing_releases_and_reserved(f,retain):
    fill(f.base,3)
    assert f.reserve(1,retain=retain).occupied_slots==4
    assert f.reserve(2,retain=retain).occupied_slots==5
    old=f.log.read_bytes()
    with pytest.raises(s.Refused,match="no free slot"):
        f.reserve(3,retain=retain)
    assert f.log.read_bytes()==old


def test_matching_stage_not_double_counted_but_budget_remains(f):
    fill(f.base,3)
    f.reserve()
    (f.releases/(".staging-"+request(1).sha+"-"+request(1).token)).mkdir(mode=0o700)
    assert f.reserve(2).occupied_slots==5
    assert len(f.requests())==2
    with pytest.raises(s.Refused,match="no free slot"):
        f.reserve(3)


def test_unknown_stage_does_not_get_free_slot(f):
    (f.releases/(".staging-"+request(1).sha+"-"+request(1).token)).mkdir(mode=0o700)
    with pytest.raises(s.Refused,match="unregistered staging"):
        f.reserve()


def test_final_sha_cannot_implicitly_release_reservation(f):
    f.reserve()
    add(f.base,101)
    with pytest.raises(s.Refused,match="publication ambiguity"):
        f.reserve(2)
    assert f.requests()==[request(1)]


def test_existing_release_and_duplicate_sha_token_refused(f):
    add(f.base,101)
    with pytest.raises(s.Refused,match="duplicate"):
        f.reserve()
    f.reserve(2)
    for req in (replace(request(3),sha=request(2).sha),
                replace(request(3),token=request(2).token)):
        with pytest.raises(s.Refused,match="duplicate"):
            f.reserve(request=req)


@pytest.mark.parametrize("delta",[
    {"bytes":0},{"bytes":True},{"inodes":0},{"inodes":True},{"bytes":2**63},
    {"token":"0"*32},{"token":"../outside"},{"sha":"0"*40},{"sha":"../outside"},
])
def test_invalid_request_no_write(f,delta):
    before=f.log.read_bytes()
    with pytest.raises(s.Refused):
        f.reserve(request=replace(request(1),**delta))
    assert f.log.read_bytes()==before


@pytest.mark.parametrize("bad",["missing","empty","wrong-header","torn","duplicate-key","trailing-crlf",
                                  "unknown-state","lock-content","hardlink","symlink","fifo","mode"])
def test_corrupt_or_unqualified_ledger_freezes(f,bad):
    if bad=="missing":
        f.log.unlink()
    elif bad=="empty":
        f.log.write_bytes(b"")
    elif bad=="wrong-header":
        f.log.write_bytes(b"{}\n")
    elif bad=="torn":
        with f.log.open("ab") as out:
            out.write(b'{"previous":')
    elif bad=="duplicate-key":
        with f.log.open("ab") as out:
            out.write(b'{"previous":"a","previous":"b","request":{}}\n')
    elif bad=="trailing-crlf":
        f.reserve()
        f.log.write_bytes(f.log.read_bytes()[:-1]+b"\r\n")
    elif bad=="unknown-state":
        (f.state/"unknown").touch()
    elif bad=="lock-content":
        f.lock.write_bytes(b"unknown")
    elif bad=="hardlink":
        os.link(f.log,f.state/"alias")
    elif bad=="symlink":
        f.log.unlink()
        f.log.symlink_to("/nonexistent")
    elif bad=="fifo":
        f.log.unlink()
        os.mkfifo(f.log)
    else:
        f.log.chmod(0o666)
    with pytest.raises(s.Refused):
        f.reserve(2)


@pytest.mark.parametrize("field",["base_inode","releases_inode","state_inode","lock_inode","ledger_inode"])
def test_inode_pin_mismatch(f,field):
    before=f.log.read_bytes()
    with pytest.raises(s.Refused):
        f.reserve(pins=replace(f.p,**{field:getattr(f.p,field)+1}))
    assert f.log.read_bytes()==before


@pytest.mark.parametrize("target",["root_mount","release_mount"])
@pytest.mark.parametrize("field",["device","mount_id","uuid"])
def test_mount_pin_mismatch(f,target,field):
    old=getattr(f.p,target)
    bad=OTHER_UUID if field=="uuid" else getattr(old,field)+1
    with pytest.raises(s.Refused):
        f.reserve(pins=replace(f.p,**{target:replace(old,**{field:bad})}))
    assert not f.requests()


def test_boot_change_requires_reconciliation_even_with_new_pin(f,monkeypatch):
    monkeypatch.setattr(s,"_boot",lambda: OTHER_UUID)
    with pytest.raises(s.Refused,match="boot"):
        f.reserve()
    with pytest.raises(s.Refused,match="header"):
        f.reserve(pins=replace(f.p,boot_id=OTHER_UUID))


def test_lock_contention_actual_cross_process(f):
    # Fork before acquisition, to avoid inheriting the locked fd.
    ctx=mp.get_context("fork")
    start=ctx.Event()
    queue=ctx.Queue()
    def worker():
        start.wait(5)
        try:
            f.reserve()
        except s.Refused as exc:
            queue.put(str(exc))
        else:
            queue.put("unexpected success")
    proc=ctx.Process(target=worker)
    proc.start()
    try:
        with s._locked(f.p):
            start.set()
            assert queue.get(timeout=5)=="reservation lock busy"
    finally:
        proc.join(5)
        if proc.is_alive():
            proc.kill()
            proc.join()
        queue.close()
        queue.join_thread()
    assert proc.exitcode==0
    assert not f.requests()


def test_two_processes_contend_for_last_slot(f):
    fill(f.base,4)
    ctx=mp.get_context("fork")
    ready=ctx.Barrier(2)
    out=ctx.Queue()
    qual=f.qual()
    def worker(n):
        ready.wait(5)
        try:
            result=f.reserve(n,qualification=qual)
            out.put(("ok",result.occupied_slots))
        except s.Refused as exc:
            out.put(("refused",str(exc)))
    ps=[ctx.Process(target=worker,args=(n,)) for n in (1,2)]
    for p in ps:
        p.start()
    try:
        results=[out.get(timeout=8) for _ in ps]
    finally:
        for p in ps:
            p.join(5)
            if p.is_alive():
                p.kill()
                p.join()
        out.close()
        out.join_thread()
    assert all(p.exitcode==0 for p in ps)
    assert sorted(x[0] for x in results)==["ok","refused"]
    assert ("ok",5) in results
    assert len(f.requests())==1


def ample():
    return s.Capacity(100*s.GIB,1_000_000,100*s.GIB,1_000_000)


@pytest.mark.parametrize("delta",[
    {"root_free":s.ROOT_RESERVE-1},{"root_inodes":s.INODE_RESERVE-1},
    {"release_free":s.ROOT_RESERVE-1},{"release_inodes":s.INODE_RESERVE-1},
    {"root_free":True},{"release_free":-1},
])
def test_capacity_refuses_without_write(f,monkeypatch,delta):
    if "release_free" in delta and delta["release_free"]==s.ROOT_RESERVE-1:
        delta={"release_free":release_floor(f)-1}
    monkeypatch.setattr(s,"_capacity",lambda *a: replace(ample(),**delta))
    old=f.log.read_bytes()
    with pytest.raises(s.Refused):
        f.reserve()
    assert f.log.read_bytes()==old


def release_floor(f):
    return max(s.ROOT_RESERVE,f.p.release_byte_floor) if (
        f.p.root_mount.device==f.p.release_mount.device) else f.p.release_byte_floor


def test_aggregate_pending_bytes_and_inodes_charged(f,monkeypatch):
    b=s.ROOT_RESERVE+s.LEDGER_OVERHEAD+8191
    target=release_floor(f)+s.LEDGER_OVERHEAD+8191
    cap=s.Capacity(b,s.INODE_RESERVE+10,target,s.INODE_RESERVE+10)
    monkeypatch.setattr(s,"_capacity",lambda *a:cap)
    f.reserve()
    with pytest.raises(s.Refused,match="reserve|capacity"):
        f.reserve(2)
    assert len(f.requests())==1
    cap=replace(ample(),root_inodes=s.INODE_RESERVE+3,release_inodes=s.INODE_RESERVE+3)
    with pytest.raises(s.Refused,match="reserve|capacity"):
        f.reserve(2)


def test_exact_decimal_root_reserve_shared_pool(f):
    assert s.ROOT_RESERVE == 10_000_000_000
    assert s.DATA_RESERVE == 6 * 1024**3
    p = replace(f.p, release_mount=replace(f.p.release_mount, device=f.p.root_mount.device))
    needed = 10_000_000_000 + s.LEDGER_OVERHEAD + 4096
    cap = replace(ample(), root_free=needed, release_free=needed)
    s._budget(p, cap, [request(1)])
    with pytest.raises(s.Refused):
        s._budget(p, replace(cap, root_free=needed-1, release_free=needed-1), [request(1)])


def test_distinct_filesystem_capacity_math_keeps_root_independent(f):
    p=replace(f.p,release_mount=replace(f.p.release_mount,device=f.p.root_mount.device+1))
    cap=s.Capacity(s.ROOT_RESERVE,s.INODE_RESERVE,s.DATA_RESERVE+s.LEDGER_OVERHEAD+4096,
                   s.INODE_RESERVE+3)
    s._budget(p,cap,[request(1)])
    with pytest.raises(s.Refused):
        s._budget(p,replace(cap,root_free=cap.root_free-1),[request(1)])
    with pytest.raises(s.Refused):
        s._budget(p,replace(cap,release_free=cap.release_free-1),[request(1)])


def test_stricter_inode_and_byte_floors(f):
    p=replace(f.p,release_inode_floor=350_000,release_byte_floor=12*s.GIB)
    with pytest.raises(s.Refused):
        s._budget(p,replace(ample(),release_inodes=349_999),[request(1)])
    with pytest.raises(s.Refused):
        s._budget(p,replace(ample(),release_free=12*s.GIB),[request(1)])


def test_precommit_capacity_change_prevents_append(f,monkeypatch):
    calls=iter([ample(),replace(ample(),root_free=0)])
    monkeypatch.setattr(s,"_capacity",lambda *a:next(calls))
    with pytest.raises(s.Refused):
        f.reserve()
    assert not f.requests()


def test_partial_append_freezes_no_truncate(f,monkeypatch):
    real=os.write
    def torn(fd,data):
        return real(fd,data[:len(data)//2])
    with monkeypatch.context() as m:
        m.setattr(os,"write",torn)
        with pytest.raises(s.Refused,match="partial"):
            f.reserve()
    partial=f.log.read_bytes()
    assert partial!=s.header(f.p)
    with pytest.raises(s.Refused,match="partial"):
        f.reserve(2)
    assert f.log.read_bytes()==partial


@pytest.mark.parametrize("point",["file","directory"])
def test_fsync_failure_lost_ack_retains_complete_record(f,monkeypatch,point):
    original=os.fsync
    def fail(fd):
        if (os.fstat(fd).st_ino==f.p.ledger_inode if point=="file" else
            os.fstat(fd).st_ino==f.p.state_inode):
            raise OSError(errno.EIO,"injected fsync")
        original(fd)
    with monkeypatch.context() as m:
        m.setattr(os,"fsync",fail)
        with pytest.raises(s.Refused):
            f.reserve()
    assert f.requests()==[request(1)]
    with pytest.raises(s.Refused,match="duplicate"):
        f.reserve()
    assert f.reserve(2).occupied_slots==2


def test_postappend_capacity_failure_not_release(f,monkeypatch):
    values=iter([ample(),ample(),replace(ample(),root_free=0)])
    with monkeypatch.context() as m:
        m.setattr(s,"_capacity",lambda *a:next(values))
        with pytest.raises(s.Refused):
            f.reserve()
    assert f.requests()==[request(1)]


def test_stale_qualification_and_unknown_inventory(f):
    old=f.qual()
    add(f.base,1)
    with pytest.raises(s.Refused,match="qualified"):
        f.reserve(qualification=old)
    (f.releases/"unknown").mkdir()
    with pytest.raises(s.Refused,match="qualified"):
        f.reserve()
    assert not f.requests()


def test_inventory_change_before_write(f,monkeypatch):
    original=r.scan
    qualification=f.qual()
    calls=0
    def changed(*args):
        nonlocal calls
        calls+=1
        if calls==2:
            add(f.base,1)
        return original(*args)
    monkeypatch.setattr(r,"scan",changed)
    with pytest.raises(s.Refused,match="changed"):
        f.reserve(qualification=qualification)
    assert not f.requests()


def test_lock_replacement_after_acquisition_detected(f,monkeypatch):
    original=s._capacity
    def changed(*args):
        f.lock.rename(f.state/"old-lock")
        f.lock.touch(mode=0o600)
        return original(*args)
    monkeypatch.setattr(s,"_capacity",changed)
    with pytest.raises(s.Refused):
        f.reserve()
    assert not f.requests()


@pytest.mark.parametrize("cut",["before-write","partial-write","after-file-fsync","after-dir-fsync"])
def test_real_process_exit_at_reservation_boundaries(f,cut):
    """Process crash, not proof of disk power-loss durability."""
    fill(f.base,4)
    qualification=f.qual()
    ctx=mp.get_context("fork")
    def worker():
        write=os.write
        fsync=os.fsync
        def crash_write(fd,data):
            if os.fstat(fd).st_ino==f.p.ledger_inode:
                if cut=="before-write":
                    os._exit(42)
                if cut=="partial-write":
                    write(fd,data[:len(data)//2])
                    os._exit(42)
            return write(fd,data)
        def crash_fsync(fd):
            fsync(fd)
            if ((cut=="after-file-fsync" and os.fstat(fd).st_ino==f.p.ledger_inode)
                or (cut=="after-dir-fsync" and os.fstat(fd).st_ino==f.p.state_inode)):
                os._exit(42)
        os.write=crash_write
        os.fsync=crash_fsync
        f.reserve(qualification=qualification)
        os._exit(99)
    p=ctx.Process(target=worker)
    p.start()
    p.join(5)
    if p.is_alive():
        p.kill()
        p.join()
    assert p.exitcode==42
    raw=f.log.read_bytes()
    if cut=="before-write":
        assert raw==s.header(f.p)
        assert f.reserve(2).occupied_slots==5
    elif cut=="partial-write":
        with pytest.raises(s.Refused,match="partial"):
            f.reserve(2)
        assert f.log.read_bytes()==raw
    else:
        assert f.requests()==[request(1)]
        with pytest.raises(s.Refused,match="no free slot"):
            f.reserve(2)
        assert f.log.read_bytes()==raw


def test_capacity_uses_actual_descriptor_statvfs_and_readonly_refuses(f,monkeypatch):
    # Exercise the production reader, not the fixture's capacity sample.
    monkeypatch.setattr(s,"_capacity",f.real_capacity)
    with s._locked(f.p) as (root,base,releases,state,lock,log):
        real=os.fstatvfs
        expected=real(releases)
        cap=s._capacity(root,releases)
        assert cap.release_free==expected.f_bavail*expected.f_frsize
        assert cap.release_inodes==expected.f_favail
        def readonly(fd):
            obj=real(fd)
            if fd==releases:
                class V:
                    f_bavail=obj.f_bavail
                    f_frsize=obj.f_frsize
                    f_favail=obj.f_favail
                    f_flag=os.ST_RDONLY
                return V()
            return obj
        monkeypatch.setattr(os,"fstatvfs",readonly)
        with pytest.raises(s.Refused,match="capacity"):
            s._capacity(root,releases)


def test_matching_stage_does_not_discount_outstanding_budget(f,monkeypatch):
    f.reserve()
    (f.releases/(".staging-"+request(1).sha+"-"+request(1).token)).mkdir(mode=0o700)
    cap=s.ROOT_RESERVE+s.LEDGER_OVERHEAD+8191
    target=release_floor(f)+s.LEDGER_OVERHEAD+8191
    monkeypatch.setattr(s,"_capacity",lambda *a: s.Capacity(cap,500_000,target,500_000))
    with pytest.raises(s.Refused):
        f.reserve(2)
    assert f.requests()==[request(1)]


def test_manifest_shape_does_not_establish_qualification(f):
    fill(f.base,3)
    with pytest.raises(s.Refused,match="qualified"):
        f.reserve(qualification=None)
    assert not f.requests()


def test_no_auto_provision_or_cleanup_api():
    import ast
    tree=ast.parse(Path(s.__file__).read_text())
    forbidden={"unlink","rmdir","mkdir","makedirs","remove","rename","replace","rmtree",
               "chmod","chown","symlink","link","truncate","ftruncate","system","exec","Popen"}
    assert not any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
                   and isinstance(n.func.value,ast.Name)
                   and n.func.value.id in {"os","shutil","subprocess"}
                   and n.func.attr in forbidden for n in ast.walk(tree))
    assert not any(isinstance(n,ast.Attribute) and n.attr in {"O_CREAT","O_TRUNC"}
                   for n in ast.walk(tree))
