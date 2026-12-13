"""#583 stage 2: serialized durable slot reservations, no materializer/release.

Protected preprovisioned state only. The caller must establish trusted pins,
qualification and exclusive participation by all writers; no live CLI.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from dataclasses import asdict, dataclass
import fcntl
import hashlib
import json
import os
import re
import stat

from tools import release_retention as r

GIB = 1024**3
ROOT_RESERVE = 10_000_000_000
DATA_RESERVE = 6 * GIB
INODE_RESERVE = 200_000
LEDGER_OVERHEAD = 64 * 1024
MAX_LEDGER = 64 * 1024
TOKEN = re.compile(r"[0-9a-f]{32}\Z")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
LOCK = "lock"
LEDGER = "reservations.jsonl"


class Refused(ValueError):
    """No new reservation acknowledged. Inspect protected state on ambiguity."""


def require(ok, message):
    if not ok:
        raise Refused(message)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def uint(x, minimum=0):
    return type(x) is int and minimum <= x <= 2**63-1


@dataclass(frozen=True)
class Mount:
    device: int
    mount_id: int
    uuid: str


@dataclass(frozen=True)
class Pins:
    base: str
    uid: int
    boot_id: str
    root_mount: Mount
    release_mount: Mount
    base_inode: int
    releases_inode: int
    state_inode: int
    lock_inode: int
    ledger_inode: int
    ledger_id: str
    root_inode_floor: int = INODE_RESERVE
    release_inode_floor: int = INODE_RESERVE
    release_byte_floor: int = DATA_RESERVE


@dataclass(frozen=True)
class Request:
    token: str
    sha: str
    bytes: int
    inodes: int


@dataclass(frozen=True)
class Capacity:
    root_free: int
    root_inodes: int
    release_free: int
    release_inodes: int


@dataclass(frozen=True)
class Result:
    token: str
    sha: str
    occupied_slots: int
    ledger_sha256: str
    reservation_created: bool = True
    materialization_authorized: bool = False
    deletion_authorized: bool = False
    execution_authorized: bool = False


def _boot():
    with open("/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as f:
        return f.read(80).strip()


def _mount(fd, expected):
    """Compare actual kernel dev/mount ID and independently pinned block UUID.

    No shell, lsblk, fallback to path or st_dev-only mount identification.
    Block UUID alias must resolve to the actual block device.
    """
    require(type(expected) is Mount and uint(expected.device)
            and uint(expected.mount_id, 1) and type(expected.uuid) is str
            and UUID.fullmatch(expected.uuid), "invalid mount pin")
    s = os.fstat(fd)
    require(s.st_dev == expected.device and r._mount_id(fd) == expected.mount_id,
            "mount identity mismatch")
    alias = os.stat("/dev/disk/by-uuid/" + expected.uuid)
    require(stat.S_ISBLK(alias.st_mode) and alias.st_rdev == s.st_dev,
            "block UUID mismatch")


def _pin_dir(fd, inode, uid, *, private=False):
    s = os.fstat(fd)
    require(stat.S_ISDIR(s.st_mode) and s.st_ino == inode and s.st_uid == uid
            and not s.st_mode & 0o022 and
            (not private or stat.S_IMODE(s.st_mode) == 0o700),
            "unsafe directory identity")


def _pin_file(fd, parent, name, inode, uid, mount):
    s = os.fstat(fd)
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == uid
            and stat.S_IMODE(s.st_mode) == 0o600 and s.st_ino == inode
            and s.st_dev == mount.device and r._mount_id(fd) == mount.mount_id
            and r._identity(r._stat(parent, name)) == r._identity(s),
            "unsafe state file identity")


def _open_file(parent, name, inode, pins, *, append=False):
    # First pin metadata; avoid opening a substituted special device.
    pin = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    fd = None
    try:
        _pin_file(pin, parent, name, inode, pins.uid, pins.release_mount)
        flags = os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC
        if append:
            flags |= os.O_APPEND
        fd = os.open(f"/proc/self/fd/{pin}", flags)
        _pin_file(fd, parent, name, inode, pins.uid, pins.release_mount)
        return fd
    except BaseException:
        if fd is not None:
            os.close(fd)
        raise
    finally:
        os.close(pin)


def _valid_pins(p):
    require(type(p) is Pins, "invalid pins")
    r._canonical_base(p.base)
    require(uint(p.uid) and p.uid == os.geteuid()
            and type(p.boot_id) is str and UUID.fullmatch(p.boot_id)
            and type(p.ledger_id) is str and TOKEN.fullmatch(p.ledger_id)
            and all(uint(x, 1) for x in (p.base_inode,p.releases_inode,p.state_inode,
                                        p.lock_inode,p.ledger_inode))
            and p.lock_inode != p.ledger_inode
            and uint(p.root_inode_floor, INODE_RESERVE)
            and uint(p.release_inode_floor, INODE_RESERVE)
            and uint(p.release_byte_floor, DATA_RESERVE)
            and p.boot_id == _boot(), "unqualified pins or boot")


def _request_ok(q):
    return (type(q) is Request and type(q.token) is str and TOKEN.fullmatch(q.token)
            and q.token != "0"*32 and type(q.sha) is str and r.SHA.fullmatch(q.sha)
            and q.sha != "0"*40 and uint(q.bytes, 1) and uint(q.inodes, 1))


def header(p):
    """Provisioning format only. Never creates or resets a ledger."""
    return canonical({"schema": 1, "ledger_id": p.ledger_id,
                      "base_inode": p.base_inode, "releases_inode": p.releases_inode,
                      "state_inode": p.state_inode, "device": p.release_mount.device,
                      "uuid": p.release_mount.uuid, "boot_id": p.boot_id,
                      "release_mount_id": p.release_mount.mount_id,
                      "root_mount": asdict(p.root_mount)}) + b"\n"


@contextmanager
def _locked(p):
    _valid_pins(p)
    with ExitStack() as stack:
        def keep(fd):
            stack.callback(os.close, fd)
            return fd
        root = keep(os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC))
        base = keep(r._open_base(p.base))
        releases = keep(r._dir(base, "releases"))
        state = keep(r._dir(base, "slot-state"))
        _mount(root,p.root_mount)
        for fd, inode, private in ((base,p.base_inode,False),
                                   (releases,p.releases_inode,False),
                                   (state,p.state_inode,True)):
            _mount(fd,p.release_mount)
            _pin_dir(fd,inode,p.uid,private=private)
        lock = keep(_open_file(state,LOCK,p.lock_inode,p))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("reservation lock busy") from exc
        log = keep(_open_file(state,LEDGER,p.ledger_inode,p,append=True))
        _recheck(p,root,base,releases,state,lock,log)
        yield root,base,releases,state,lock,log


def _recheck(p,root,base,releases,state,lock,log):
    require(_boot()==p.boot_id, "boot changed")
    _mount(root,p.root_mount)
    for fd, inode, private in ((base,p.base_inode,False),
                               (releases,p.releases_inode,False),
                               (state,p.state_inode,True)):
        _mount(fd,p.release_mount)
        _pin_dir(fd,inode,p.uid,private=private)
    check=r._open_base(p.base)
    try:
        _pin_dir(check,p.base_inode,p.uid)
        _mount(check,p.release_mount)
        for name,expected in (("releases",releases),("slot-state",state)):
            child=r._dir(check,name)
            try:
                require(r._identity(os.fstat(child))==r._identity(os.fstat(expected))
                        and r._mount_id(child)==p.release_mount.mount_id,
                        "state path changed")
            finally:
                os.close(child)
    finally:
        os.close(check)
    _pin_file(lock,state,LOCK,p.lock_inode,p.uid,p.release_mount)
    _pin_file(log,state,LEDGER,p.ledger_inode,p.uid,p.release_mount)
    require(os.fstat(lock).st_size == 0 and
            r._entries(state) == sorted((LOCK,LEDGER)), "unknown state entry or lock contents")


def _read(fd):
    before=os.fstat(fd)
    require(0 < before.st_size <= MAX_LEDGER, "missing or oversized ledger")
    raw=os.pread(fd,MAX_LEDGER+1,0)
    require(len(raw)==before.st_size and r._identity(os.fstat(fd))==r._identity(before),
            "ledger changed during read")
    return raw


def _decode(raw,p):
    prefix=header(p)
    require(raw.startswith(prefix) and raw.endswith(b"\n"), "invalid ledger header or partial record")
    prior=digest(prefix)
    requests=[]
    for line in raw[len(prefix):].split(b"\n")[:-1]:
        require(len(requests)<r.HARD_LIMIT, "ledger exceeds slot bound")
        row=json.loads(line.decode("ascii"),object_pairs_hook=r._no_duplicates)
        require(type(row) is dict and set(row)=={"previous","request","inventory_sha256","retain"} and row["previous"]==prior
                and type(row["inventory_sha256"]) is str and r.HASH.fullmatch(row["inventory_sha256"])
                and type(row["retain"]) is int and r.DEFAULT_RETAIN<=row["retain"]<=r.HARD_LIMIT
                and type(row["request"]) is dict and set(row["request"])=={"token","sha","bytes","inodes"}
                and canonical(row)==line, "ledger chain or schema mismatch")
        q=Request(**row["request"])
        require(_request_ok(q) and all(q.token!=old.token and q.sha!=old.sha for old in requests),
                "duplicate or invalid reservation")
        requests.append(q)
        prior=digest(line+b"\n")
    return requests,prior


def _capacity(root,releases):
    def free(fd):
        s=os.fstatvfs(fd)
        require(uint(s.f_bavail) and uint(s.f_frsize,1) and uint(s.f_favail)
                and not (s.f_flag & os.ST_RDONLY),
                "unknown capacity")
        return s.f_bavail*s.f_frsize,s.f_favail
    rb,ri=free(root)
    db,di=free(releases)
    return Capacity(rb,ri,db,di)


def _budget(p,cap,requests):
    require(type(cap) is Capacity and all(uint(x) for x in asdict(cap).values()),
            "invalid capacity")
    # Count full outstanding budgets even for partially materialized staging;
    # no speculative reclamation or credit for bytes already written.
    bytes_needed=sum(q.bytes for q in requests)+LEDGER_OVERHEAD
    inodes_needed=sum(q.inodes for q in requests)+2
    same=p.root_mount.device==p.release_mount.device
    require(cap.root_free>=ROOT_RESERVE+(bytes_needed if same else 0)
            and cap.root_inodes>=p.root_inode_floor+(inodes_needed if same else 0),
            "root reserve insufficient")
    require(cap.release_free>=(max(ROOT_RESERVE,p.release_byte_floor) if same else p.release_byte_floor)+bytes_needed
            and cap.release_inodes>=p.release_inode_floor+inodes_needed,
            "release capacity insufficient")


def _occupied(inv,requests):
    physical={e.name:e for e in inv.entries}
    stage_names={".staging-"+q.sha+"-"+q.token for q in requests}
    require(all(e.kind!="staging" or e.name in stage_names for e in inv.entries),
            "unregistered staging")
    # Publication/handoff is not implemented. A final SHA alongside its
    # reservation is ambiguous and must be reconciled, not auto-released.
    require(all(q.sha not in physical for q in requests), "reservation/publication ambiguity")
    return len(physical)+sum(".staging-"+q.sha+"-"+q.token not in physical for q in requests)


def reserve(pins,request,qualification,*,retain=r.DEFAULT_RETAIN):
    """Persist exactly one reservation under the protected common lock.

    No materialization permission. No auto retry, release, cancellation,
    expiry, rollback or deletion. A partial write freezes future admission.
    External trusted provisioning and complete writer participation required.
    """
    require(_request_ok(request), "invalid request")
    try:
        with _locked(pins) as (root,base,releases,state,lock,log):
            raw=_read(log)
            requests,prior=_decode(raw,pins)
            inv=r.scan(pins.base)
            require(inv.base_identity[1]==pins.base_inode and
                    inv.releases_identity[1]==pins.releases_inode and
                    inv.mount_id==pins.release_mount.mount_id and
                    inv.releases_identity[0]==pins.release_mount.device,
                    "inventory pin mismatch")
            report=r.plan(inv,qualification,retain=retain)
            require(report["planning_ready"], "inventory not independently qualified")
            require(all(request.token!=q.token and request.sha!=q.sha for q in requests)
                    and all(request.sha!=e.name for e in inv.entries),
                    "duplicate request or release")
            occupied=_occupied(inv,requests)
            require(occupied<r.HARD_LIMIT, "no free slot")
            all_requests=requests+[request]
            _budget(pins,_capacity(root,releases),all_requests)
            record=canonical({"previous":prior,"request":asdict(request),
                              "inventory_sha256":inv.digest,"retain":retain})+b"\n"
            require(len(raw)+len(record)<=MAX_LEDGER, "ledger capacity")
            _recheck(pins,root,base,releases,state,lock,log)
            require(r.scan(pins.base)==inv and _read(log)==raw,
                    "inventory or ledger changed")
            _budget(pins,_capacity(root,releases),all_requests)
            # One append; never retry a short/uncertain write. A complete
            # lost-ACK record stays counted; a torn record freezes.
            require(os.write(log,record)==len(record), "partial reservation write")
            os.fsync(log)
            os.fsync(state)
            _recheck(pins,root,base,releases,state,lock,log)
            require(_read(log)==raw+record, "reservation readback mismatch")
            require(r.scan(pins.base)==inv, "inventory changed after append")
            _budget(pins,_capacity(root,releases),all_requests)
            return Result(request.token,request.sha,occupied+1,digest(raw+record))
    except (OSError,ValueError,TypeError,AttributeError,RecursionError,OverflowError) as exc:
        if isinstance(exc,Refused):
            raise
        raise Refused("unsafe or uncertain reservation; inspect ledger, never retry blindly") from exc
