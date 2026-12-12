"""#584 3B: bounded local collection, retained pidfd and fail-closed STOP.

Private trusted-controller building blocks, no CLI or service launcher.
The actuator is intentionally limited to a directly owned child. PID1
handoff, privilege isolation, full closure and all-writer exclusion are
separate gates. No operation here grants execution, release or HOLD.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
import fcntl
import hashlib
import os
import select
import signal
import stat
import threading
import time

from tools import release_retention as r
from tools import release_slots as s
from tools import systemd_observer_contract as o
from tools import systemd_candidate_preflight as pre

MAX_EXE = 64 * 1024**2
MAX_STATUS = 32 * 1024
MAX_LATCH = 4096
MAX_CGROUP_ENTRIES = 256
NAMESPACES = ("pid", "mnt", "net", "user", "cgroup")


def _read(fd, maximum):
    data = bytearray()
    while len(data) <= maximum:
        chunk = os.read(fd, min(65536, maximum + 1 - len(data)))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
    raise s.Refused("record exceeds bound")


def _record(parent, name, maximum=o.MAX_RECORD):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC |
                 os.O_NONBLOCK, dir_fd=parent)
    try:
        s.require(stat.S_ISREG(os.fstat(fd).st_mode), "unexpected record type")
        return _read(fd, maximum)
    finally:
        os.close(fd)


def _status(raw):
    o._raw(raw, MAX_STATUS)
    found = {}
    for line in raw.splitlines():
        key, sep, body = line.partition(b":")
        if key in (b"Tgid", b"PPid", b"Uid", b"Gid"):
            s.require(sep and key not in found, "ambiguous process status")
            found[key] = body.split()
    s.require(set(found) == {b"Tgid", b"PPid", b"Uid", b"Gid"},
              "missing process status")
    s.require(len(found[b"Tgid"]) == len(found[b"PPid"]) == 1,
              "invalid process ancestry")
    ids = []
    for key in (b"Uid", b"Gid"):
        row = tuple(o._decimal(x) for x in found[key])
        s.require(len(row) == 4 and len(set(row)) == 1, "mixed credentials")
        ids.append(row[0])
    return (o._decimal(found[b"Tgid"][0], minimum=2, maximum=o.MAX_PID),
            o._decimal(found[b"PPid"][0], maximum=o.MAX_PID), *ids)


def _cgroup_path(raw):
    o._raw(raw)
    lines = raw.splitlines()
    s.require(len(lines) == 1 and lines[0].startswith(b"0::"),
              "not a unified cgroup")
    return lines[0][3:].decode("ascii")


def _namespace_inodes(proc):
    ns = r._dir(proc, "ns")
    try:
        # Kernel magic links; open their actual namespace objects rather
        # than trusting readlink text. Never setns or enter a namespace.
        with ExitStack() as stack:
            values = []
            for name in NAMESPACES:
                fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC, dir_fd=ns)
                stack.callback(os.close, fd)
                values.append(os.fstat(fd).st_ino)
            return tuple(values)
    finally:
        os.close(ns)


def _exe_digest(proc):
    fd = os.open("exe", os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=proc)
    try:
        before = os.fstat(fd)
        s.require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= MAX_EXE,
                  "unqualified executable size or type")
        h = hashlib.sha256()
        total = 0
        while total < before.st_size:
            chunk = os.read(fd, min(65536, before.st_size-total))
            s.require(bool(chunk), "short executable read")
            total += len(chunk)
            h.update(chunk)
        s.require(os.read(fd, 1) == b"" and
                  r._identity(os.fstat(fd)) == r._identity(before) and
                  r._identity(os.stat("exe", dir_fd=proc)) == r._identity(before),
                  "executable changed")
        return h.hexdigest(), r._identity(before)
    finally:
        os.close(fd)


def _process_sample(proc, expected, *, tid, executable=False):
    first = o.process_stat(_record(proc, "stat"))
    group, parent, uid, gid = _status(_record(proc, "status", MAX_STATUS))
    ns = _namespace_inodes(proc)
    b = expected.boundary
    s.require(first[0] == tid and group == expected.pid and
              (uid, gid) == (expected.uid, expected.gid) and
              ns == (b.pid_ns,b.mount_ns,b.network_ns,b.user_ns,b.cgroup_ns) and
              _cgroup_path(_record(proc, "cgroup")) == b.cgroup_path,
              "process boundary changed")
    if tid == expected.pid:
        s.require(first[1] == expected.start_ticks, "original process changed")
    # Read full unit mount view as a bounded digest; later verifier must
    # compare its actual resource and writable-alias closure to trusted pins.
    mount_view = s.digest(_record(proc, "mountinfo", pre.MAX_MOUNTINFO))
    exe = _exe_digest(proc) if executable else None
    if executable:
        s.require(exe[0] == expected.executable_sha256, "executable mismatch")
    s.require(o.process_stat(_record(proc, "stat")) == first and
              _status(_record(proc, "status", MAX_STATUS)) == (group,parent,uid,gid) and
              _namespace_inodes(proc) == ns and
              _cgroup_path(_record(proc, "cgroup")) == b.cgroup_path and
              s.digest(_record(proc, "mountinfo", pre.MAX_MOUNTINFO)) == mount_view,
              "unstable process sample")
    return o.Member(tid,group,first[1],b,uid,gid),parent,mount_view,exe


def _pidfd_exited(fd):
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    result = poll.poll(0)
    if not result:
        return False
    s.require(len(result) == 1 and result[0][0] == fd and
              result[0][1] & select.POLLIN and
              not result[0][1] & (select.POLLERR | select.POLLNVAL),
              "uncertain pidfd state")
    return True


def _target(fd):
    s.require(os.readlink(f"/proc/self/fd/{fd}")=="anon_inode:[pidfd]",
              "not a pidfd")
    with open(f"/proc/self/fdinfo/{fd}", "rb") as f:
        return o.pidfd_target(f.read(o.MAX_RECORD+1))


@dataclass(frozen=True)
class KernelSample:
    members: tuple[o.Member, ...]
    mount_view_sha256: str
    executable_identity: tuple
    # Local bounded observation is NOT a complete consumer census.
    consumers_complete: bool = False
    writers_excluded: bool = False
    execution_authorized: bool = False


class OwnedPidfd:
    """Retained duplicate of a launcher-owned direct child's original pidfd.

    Trusted caller supplies enrolled identity; this does not authenticate
    caller-provided pins or grant manager-owned process authority. No
    pidfd_open by numeric PID and no fallback lookup after custody loss.
    """

    def __init__(self, original_fd, expected):
        self._fd = self._proc = None
        self._expected = expected
        self._owner_pid = os.getpid()
        self._boot = s._boot()
        self._custody = threading.Lock()
        try:
            s.require(o._process(expected) and expected.pid != self._owner_pid
                      and s.uint(original_fd), "unqualified owned child")
            self._fd = os.dup(original_fd)
            s.require(_target(self._fd) == expected.pid and not _pidfd_exited(self._fd),
                      "wrong or exited original pidfd")
            self._proc = r._open_base("/proc/"+str(expected.pid))
            first = self.sample()
            s.require(first[1] == self._owner_pid, "not a direct child")
        except BaseException:
            self.close()
            raise

    @property
    def expected(self):
        return self._expected

    def _check(self):
        s.require(os.getpid() == self._owner_pid and s._boot() == self._boot,
                  "custody epoch lost")

    @contextmanager
    def _borrow(self):
        # Only descriptor duplication under this guard, never a proc read,
        # filesystem wait or signal. Borrowed FDs cannot be recycled by
        # concurrent close of the originals.
        self._check()
        with ExitStack() as stack:
            s.require(self._custody.acquire(blocking=False),"custody busy")
            try:
                s.require(self._fd is not None and self._proc is not None,
                          "custody lost")
                fd=os.dup(self._fd)
                stack.callback(os.close,fd)
                proc=os.dup(self._proc)
                stack.callback(os.close,proc)
            finally:
                self._custody.release()
            yield fd,proc

    def sample(self):
        with self._borrow() as (fd,proc):
            s.require(not _pidfd_exited(fd) and _target(fd)==self.expected.pid,
                      "original pidfd not live")
            facts = _process_sample(proc,self.expected,tid=self.expected.pid,
                                    executable=True)
            s.require(facts[1] == self._owner_pid and not _pidfd_exited(fd)
                      and _target(fd)==self.expected.pid,"child ownership changed")
            return facts

    def exited(self):
        with self._borrow() as (fd,_):
            return _pidfd_exited(fd)

    def close(self):
        # Never close while watchdog is active. Borrowed operation
        # descriptors remain valid even if the owner closes the originals.
        with self._custody:
            for key in ("_proc","_fd"):
                fd=getattr(self,key,None)
                if fd is not None:
                    setattr(self,key,None)
                    os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.close()


def _open_group(boundary, stack):
    fd=r._open_base("/sys/fs/cgroup")
    stack.callback(os.close,fd)
    s.require(o._boundary(boundary),"invalid boundary")
    for name in boundary.cgroup_path.split("/")[1:]:
        fd=r._dir(fd,name)
        stack.callback(os.close,fd)
        s.require(r._mount_id(fd)==boundary.cgroup_mount_id,
                  "nested cgroup mount")
    info=os.fstat(fd)
    s.require((os.major(info.st_dev),os.minor(info.st_dev))==boundary.cgroup_device
              and info.st_ino==boundary.cgroup_inode
              and r._mount_id(fd)==boundary.cgroup_mount_id,"cgroup replaced")
    rows=pre._mount_rows(pre._mountinfo())
    found=[(a,b) for a,b in rows if a[0]==str(boundary.cgroup_mount_id).encode()]
    s.require(len(found)==1 and found[0][1][0]==b"cgroup2"
              and found[0][0][2]==("%d:%d"%boundary.cgroup_device).encode()
              and found[0][0][3:5]==[b"/",b"/sys/fs/cgroup"],"foreign cgroup filesystem")
    return fd


def _group_records(fd):
    # This profile refuses all descendants, not just populated ones.
    count=0
    with os.scandir(fd) as entries:
        for entry in entries:
            count+=1
            s.require(count<=MAX_CGROUP_ENTRIES and not entry.is_dir(follow_symlinks=False)
                      and not entry.is_symlink(),"unknown descendant cgroup")
    return (_record(fd,"cgroup.procs"),_record(fd,"cgroup.threads"),
            _record(fd,"cgroup.events"))


def collect_light(handle):
    """Actual direct cgroup/thread facts; no global escape/writer claim."""
    s.require(type(handle) is OwnedPidfd,"unknown custody")
    p=handle.expected
    with ExitStack() as stack:
        fd=_open_group(p.boundary,stack)
        before=_group_records(fd)
        procs,threads,events=before
        ids=o.pid_list(threads)
        s.require(o.pid_list(procs)==(p.pid,) and p.pid in ids
                  and o.cgroup_events(events)[0],"foreign or absent group")
        leader=handle.sample()
        members=[]
        samples=[]
        for tid in ids:
            proc=r._open_base("/proc/"+str(tid))
            stack.callback(os.close,proc)
            member,_,view,_=_process_sample(proc,p,tid=tid)
            s.require(view==leader[2],"member mount view differs")
            members.append(member)
            samples.append((proc,member,view))
        s.require(next(x for x in members if x.tid==p.pid)==leader[0],
                  "leader membership changed")
        for proc,member,view in samples:
            again,_,v,_=_process_sample(proc,p,tid=member.tid)
            s.require(again==member and v==view,"thread identity changed")
        check=_open_group(p.boundary,stack)
        s.require(_group_records(check)==before and _group_records(fd)==before
                  and handle.sample()==leader,"unstable cgroup sample")
        return KernelSample(tuple(members),leader[2],leader[3][1])


@dataclass(frozen=True)
class LatchPin:
    directory_inode: int
    file_inode: int
    device: int
    mount_id: int
    uid: int


class ArmedLatch:
    """One pre-provisioned 0600 marker; no reset, adoption or rotation.

    Any nonempty/uncertain marker means freeze on restart. The marker is
    outside #583's ledger and not a second release transaction lock.
    """

    def __init__(self, directory_fd, pin, attempt, handle, window):
        self._dir = self._fd = None
        try:
            s.require(type(pin) is LatchPin and s.uint(pin.uid)
                      and pin.uid==os.geteuid() and o._digest(attempt)
                      and type(handle) is OwnedPidfd and type(window) is o.LocalWindow,
                      "invalid latch enrollment")
            self.pin=pin
            self._dir=os.dup(directory_fd)
            a=os.fstat(self._dir)
            s.require(stat.S_ISDIR(a.st_mode) and a.st_ino==pin.directory_inode
                      and a.st_uid==pin.uid and stat.S_IMODE(a.st_mode)==0o700
                      and a.st_dev==pin.device and r._mount_id(self._dir)==pin.mount_id
                      and not os.listxattr(self._dir),"unsafe latch directory")
            probe=os.open("armed",os.O_PATH|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=self._dir)
            try:
                self._verify(probe,attrs=False)
                self._fd=os.open(f"/proc/self/fd/{probe}",os.O_RDWR|os.O_APPEND|os.O_CLOEXEC)
            finally:
                os.close(probe)
            self._verify(self._fd)
            try:
                fcntl.flock(self._fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise s.Refused("latch custody busy") from exc
            self._verify(self._fd)
            s.require(os.fstat(self._fd).st_size==0,"existing latch requires recovery")
            handle._check()
            decision=o.local_decision(window,boot_id=handle._boot,now_ns=time.monotonic_ns(),
                observation_ok=True,transport_ok=True,pending_uncertain=False,
                previously_stopped_or_required=False)
            s.require(not decision.stop_required and window.stop_started_ns is None,
                      "invalid arm window")
            self.record=s.canonical({"schema":1,"attempt":attempt,
                  "process":asdict(handle.expected),"window":asdict(window)})+b"\n"
            s.require(len(self.record)<=MAX_LATCH,"latch bound")
            s.require(os.write(self._fd,self.record)==len(self.record),"partial arm")
            os.fsync(self._fd)
            os.fsync(self._dir)
            self._verify(self._fd)
            s.require(os.pread(self._fd,MAX_LATCH+1,0)==self.record,"arm readback mismatch")
            self.handle=handle
            self.window=window
            self._watch_claimed=False
            self._watch_guard=threading.Lock()
        except BaseException:
            self.close()
            raise

    def _verify(self,fd,*,attrs=True):
        p=self.pin
        d=os.fstat(self._dir)
        s.require(stat.S_ISDIR(d.st_mode) and d.st_ino==p.directory_inode
                  and d.st_uid==p.uid and stat.S_IMODE(d.st_mode)==0o700
                  and d.st_dev==p.device and r._mount_id(self._dir)==p.mount_id
                  and not os.listxattr(self._dir),"latch directory changed")
        a=os.fstat(fd)
        s.require(stat.S_ISREG(a.st_mode) and stat.S_IMODE(a.st_mode)==0o600
                  and a.st_uid==p.uid and a.st_nlink==1 and a.st_ino==p.file_inode
                  and a.st_dev==p.device and r._mount_id(fd)==p.mount_id
                  and r._identity(r._stat(self._dir,"armed"))==r._identity(a)
                  and (not attrs or not os.listxattr(fd)),"unsafe latch file")

    def intact(self):
        s.require(self._fd is not None,"latch custody lost")
        self._verify(self._fd)
        s.require(os.pread(self._fd,MAX_LATCH+1,0)==self.record,"latch changed")

    def close(self):
        for key in ("_fd","_dir"):
            fd=getattr(self,key,None)
            if fd is not None:
                setattr(self,key,None)
                os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.close()


@dataclass(frozen=True)
class StopResult:
    reason: str
    pidfd_exited: bool
    # Exit alone is not #600 Stop; no empty-cgroup or writer proof here.
    freeze_required: bool = True
    release_authorized: bool = False
    hold_authorized: bool = False
    execution_authorized: bool = False


class Watchdog:
    """Independent local deadline loop; no network, ledger or disk writes.

    A protected controller must run this separately from blocking
    observation/transport. No hard realtime or crash survival claim.
    The pre-armed durable marker remains even after confirmed child exit.
    """

    def __init__(self,latch):
        s.require(type(latch) is ArmedLatch,"missing armed latch")
        latch.intact()
        self._latch=latch
        self._first_cycle=threading.Event()
        self._ended=threading.Event()
        self._sample_lock=threading.Lock()
        self.handle=latch.handle
        self.window=latch.window
        with latch._watch_guard:
            s.require(not latch._watch_claimed,"latch watchdog already claimed")
            latch._watch_claimed=True
        with self.handle._borrow() as (fd,_):
            self._stop_fd=os.dup(fd)
        self._owner_pid=os.getpid()
        self._expected_pid=self.handle.expected.pid
        self._guard=threading.Lock()
        self._wake=threading.Event()
        self._fault=threading.Event()
        self._started=False
        self._last=latch.window.last_checkpoint_ns

    def await_start_gate(self, *, deadline_ns, cancelled):
        """Bounded, single-use local readiness gate; not execution authority.

        Cancellation must be a threading.Event owned by the coordinator.
        Failure is terminal and wakes the independent STOP loop.
        """
        try:
            s.require(os.getpid() == self._owner_pid, "foreign coordinator")
            s.require(type(cancelled) is threading.Event and
                      type(deadline_ns) is int, "invalid gate inputs")
            w = self.window
            limit = min(deadline_ns, w.pin_valid_until_ns,
                        w.execution_deadline_ns, w.total_deadline_ns)
            while True:
                now = time.monotonic_ns()
                s.require(now < limit and not cancelled.is_set() and
                          not self._fault.is_set() and not self._ended.is_set(),
                          "start gate closed")
                if self._first_cycle.is_set():
                    break
                self._first_cycle.wait(min(.01, (limit-now)/o.NS))
            sample = self.prelaunch_sample()
            s.require(time.monotonic_ns() < limit and
                      not cancelled.is_set() and not self._fault.is_set() and
                      not self._ended.is_set(), "start gate invalidated")
            return sample
        except BaseException:
            self.fault()
            raise

    def prelaunch_sample(self):
        """One local observation only. Never releases a child or grants START."""
        s.require(os.getpid()==self._owner_pid,"foreign observer process")
        try:
            s.require(self._sample_lock.acquire(blocking=False),"sample already consumed")
            s.require(self._first_cycle.is_set(),"watchdog has no valid cycle")
            s.require(not self._ended.is_set() and not self._fault.is_set(),
                      "watchdog stopped or faulted")
            # No disk or procfs access on the independent STOP loop.
            self._latch.intact()
            self.handle.sample()
            self._latch.intact()
            with self._guard:
                last=self._last
            now=time.monotonic_ns()
            w=self.window
            s.require(last<=now<min(last+o.POLL_NS,w.pin_valid_until_ns,
                      w.execution_deadline_ns,w.total_deadline_ns),"expired sample")
            s.require(not self._ended.is_set() and not self._fault.is_set(),
                      "watchdog stopped or faulted")
            return (hashlib.sha256(self._latch.record).hexdigest(),now)
        except BaseException:
            self.fault()
            raise

    def fault(self):
        self._fault.set()
        self._wake.set()

    def checkpoint(self, *, observation_ok, transport_ok, pending_uncertain):
        # Only protected local coordinator may publish. Failure never
        # resets a fault or extends the absolute deadlines.
        if (os.getpid()!=self._owner_pid or observation_ok is not True or transport_ok is not True or
                pending_uncertain is not False or self._fault.is_set()):
            self.fault()
            return
        if not self._guard.acquire(blocking=False):
            self.fault()
            return
        try:
            now=time.monotonic_ns()
            if now<self._last or now-self._last>=o.POLL_NS:
                self.fault()
            else:
                self._last=now
        finally:
            self._guard.release()
        self._wake.set()

    def _signal(self,sig):
        s.require(os.getpid()==self._owner_pid and self._stop_fd is not None,
                  "watchdog custody lost")
        fd=self._stop_fd
        if _pidfd_exited(fd):
            return
        if _target(fd)!=self._expected_pid:
            s.require(_pidfd_exited(fd),"uncertain stop target")
            return
        try:
            signal.pidfd_send_signal(fd,sig)
        except ProcessLookupError:
            s.require(_pidfd_exited(fd),"unconfirmed disappearance")

    def _wait_exit(self,deadline):
        while not _pidfd_exited(self._stop_fd):
            remaining=deadline-time.monotonic_ns()
            if remaining<=0:
                return
            time.sleep(min(.01,remaining/o.NS))

    def _stop(self,reason):
        self._ended.set()
        self.fault()
        try:
            if not _pidfd_exited(self._stop_fd):
                self._signal(signal.SIGTERM)
                now=time.monotonic_ns()
                limit=min(now+o.STOP_NS,self.window.total_deadline_ns)
                # Reserve part of the stop window for positive exit
                # observation after escalation; never extend total time.
                grace=min(now+o.NS,now+max(0,limit-now)//2)
                self._wait_exit(grace)
                if not _pidfd_exited(self._stop_fd):
                    self._signal(signal.SIGKILL)
                    self._wait_exit(limit)
            return StopResult(reason,_pidfd_exited(self._stop_fd))
        except (OSError,ValueError,TypeError):
            return StopResult("stop-uncertain",False)

    def run(self):
        # One runner per object. A separate retained stop FD is never
        # closed by the observer or replaced by a numeric PID lookup.
        s.require(os.getpid()==self._owner_pid,"foreign watchdog process")
        s.require(self._guard.acquire(blocking=False),"watchdog busy")
        try:
            s.require(not self._started,"watchdog already used")
            self._started=True
        finally:
            self._guard.release()
        try:
            return self._run()
        finally:
            self._ended.set()
            fd=self._stop_fd
            self._stop_fd=None
            os.close(fd)

    def _run(self):
        while True:
            if self._fault.is_set():
                return self._stop("local-fault")
            try:
                if _pidfd_exited(self._stop_fd):
                    return self._stop("child-exited")
            except (OSError,ValueError,TypeError):
                return self._stop("pidfd-uncertain")
            if not self._guard.acquire(blocking=False):
                return self._stop("checkpoint-contention")
            try:
                last=self._last
            finally:
                self._guard.release()
            w=o.LocalWindow(self.window.boot_id,self.window.reserved_ns,last,
                            self.window.pin_valid_until_ns,self.window.execution_deadline_ns,
                            self.window.total_deadline_ns,self.window.stop_started_ns)
            now=time.monotonic_ns()
            d=o.local_decision(w,boot_id=self.handle._boot,now_ns=now,
                observation_ok=True,transport_ok=True,pending_uncertain=False,
                previously_stopped_or_required=self._fault.is_set())
            if d.stop_required:
                return self._stop(d.reason)
            self._first_cycle.set()
            until=min(last+o.POLL_NS,w.pin_valid_until_ns,w.execution_deadline_ns,w.total_deadline_ns)
            self._wake.wait(min(.05,max(0,(until-now)/o.NS)))
            self._wake.clear()
