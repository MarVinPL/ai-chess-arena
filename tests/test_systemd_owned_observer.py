"""3B isolated direct-child and storage fixtures; no unit operations."""
from contextlib import ExitStack
from dataclasses import replace
import errno
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from tools import release_retention as r
from tools import release_slots as s
from tools import release_lifecycle as l
from tools import systemd_observer_contract as o
from tools import systemd_owned_observer as v
from test_release_slots import Fixture


@pytest.fixture
def child():
    # A directly owned, harmless child with an independent finite timeout.
    # No shell, no production process, no arbitrary PID input.
    p=subprocess.Popen([sys.executable,"-c",
        "import select,sys; print('ready',flush=True); select.select([sys.stdin],[],[],8)"],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    fd=None
    try:
        assert p.stdout.readline()==b"ready\n"
        fd=os.pidfd_open(p.pid)
        proc=r._open_base("/proc/"+str(p.pid))
        try:
            ns=v._namespace_inodes(proc)
            path=v._cgroup_path(v._record(proc,"cgroup"))
            # Group identity is synthetic; never claim ownership of the
            # surrounding SSH cgroup or enumerate its other processes.
            b=o.Boundary(*ns,path,(0,1),1,1,"cgroup2")
            pid,ticks=o.process_stat(v._record(proc,"stat"))
            _,parent,uid,gid=v._status(v._record(proc,"status",v.MAX_STATUS))
            assert parent==os.getpid()
            expected=o.Process(pid,ticks,"a"*64,b,v._exe_digest(proc)[0],uid,gid)
        finally:
            os.close(proc)
        yield p,fd,expected
    finally:
        if p.stdin:
            p.stdin.close()
        p.wait(timeout=10)
        if p.stdout:
            p.stdout.close()
        if fd is not None:
            os.close(fd)


@pytest.fixture
def owned(child):
    p,fd,expected=child
    with v.OwnedPidfd(fd,expected) as handle:
        yield p,handle


def marker(tmp_path):
    d=tmp_path/"private"
    d.mkdir(mode=0o700)
    f=d/"armed"
    f.touch(mode=0o600)
    f.chmod(0o600)
    fd=r._open_base(str(d))
    a=os.fstat(fd)
    return d,fd,v.LatchPin(a.st_ino,f.stat().st_ino,a.st_dev,r._mount_id(fd),os.geteuid())


def window(seconds=2):
    now=time.monotonic_ns()
    return o.LocalWindow(s._boot(),now,now,now+5*o.NS,
                         now+int(seconds*o.NS),now+5*o.NS)


def arm(fd,pin,h,w=None):
    return v.ArmedLatch(fd,pin,"b"*64,h,window() if w is None else w)


def test_actual_retained_pidfd_and_natural_exit(owned):
    p,h=owned
    assert h.sample()[0].tid==p.pid
    assert h.sample()[1]==os.getpid()
    assert not h.exited()
    p.stdin.close()
    p.wait(timeout=3)
    assert h.exited()
    with pytest.raises(s.Refused):
        h.sample()


@pytest.mark.parametrize("field,value",[("pid",2),("start_ticks",1),("uid",12345),
                                        ("executable_sha256","c"*64)])
def test_wrong_child_identity(child,field,value):
    _,fd,p=child
    with pytest.raises((s.Refused,OSError)):
        v.OwnedPidfd(fd,replace(p,**{field:value}))


def test_non_pidfd_refused(child,tmp_path):
    _,_,p=child
    f=tmp_path/"ordinary"
    f.write_text("Pid: "+str(p.pid))
    with f.open() as stream:
        with pytest.raises(s.Refused,match="not a pidfd"):
            v.OwnedPidfd(stream.fileno(),p)


def test_namespace_mismatch(child):
    _,fd,p=child
    with pytest.raises(s.Refused):
        v.OwnedPidfd(fd,replace(p,boundary=replace(p.boundary,mount_ns=1)))


def test_custody_close_preserves_borrowed_descriptor(owned):
    p,h=owned
    with h._borrow() as (fd,_):
        h.close()
        assert v._target(fd)==p.pid
        assert not v._pidfd_exited(fd)
    with pytest.raises(s.Refused):
        h.sample()


def test_bounded_record(tmp_path):
    f=tmp_path/"data"
    f.write_bytes(b"x"*33)
    with f.open("rb") as stream:
        with pytest.raises(s.Refused,match="bound"):
            v._read(stream.fileno(),32)


@pytest.mark.parametrize("raw",[b"",b"Tgid: 2\nPPid: 1\nUid: 1 1 1 2\nGid: 1 1 1 1\n",
    b"Tgid: 2\nPPid: 1\nUid: 1 1 1 1\nGid: 1 1 1 1\nTgid: 2\n"])
def test_status_refuses_ambiguous(raw):
    with pytest.raises(s.Refused):
        v._status(raw)


def test_actual_group_records_fixture(tmp_path):
    for name,value in (("cgroup.procs",b"123\n"),("cgroup.threads",b"123\n"),
                       ("cgroup.events",b"populated 1\n")):
        (tmp_path/name).write_bytes(value)
    fd=r._open_base(str(tmp_path))
    try:
        assert v._group_records(fd)==(b"123\n",b"123\n",b"populated 1\n")
        (tmp_path/"descendant").mkdir()
        with pytest.raises(s.Refused,match="descendant"):
            v._group_records(fd)
    finally:
        os.close(fd)


def test_collector_real_child_and_synthetic_group(owned,tmp_path,monkeypatch):
    p,h=owned
    for name,value in (("cgroup.procs",f"{p.pid}\n"),("cgroup.threads",f"{p.pid}\n"),
                       ("cgroup.events","populated 1\n")):
        (tmp_path/name).write_text(value)
    def group(boundary,stack):
        fd=r._open_base(str(tmp_path))
        stack.callback(os.close,fd)
        return fd
    monkeypatch.setattr(v,"_open_group",group)
    sample=v.collect_light(h)
    assert len(sample.members)==1 and sample.members[0].tid==p.pid
    assert not sample.consumers_complete and not sample.writers_excluded
    assert not sample.execution_authorized
    (tmp_path/"cgroup.procs").write_text(f"{p.pid}\n2\n")
    with pytest.raises(s.Refused):
        v.collect_light(h)


def test_durable_marker_no_rearm(owned,tmp_path):
    _,h=owned
    d,fd,pin=marker(tmp_path)
    try:
        with arm(fd,pin,h) as a:
            a.intact()
            assert (d/"armed").read_bytes()==a.record
            with pytest.raises(s.Refused,match="busy"):
                arm(fd,pin,h)
        with pytest.raises(s.Refused,match="recovery"):
            arm(fd,pin,h)
    finally:
        os.close(fd)


def test_partial_marker_remains_frozen(owned,tmp_path,monkeypatch):
    _,h=owned
    d,fd,pin=marker(tmp_path)
    try:
        real=os.write
        with monkeypatch.context() as m:
            m.setattr(os,"write",lambda f,b:real(f,b[:5]))
            with pytest.raises(s.Refused,match="partial"):
                arm(fd,pin,h)
        assert (d/"armed").stat().st_size==5
        with pytest.raises(s.Refused,match="recovery"):
            arm(fd,pin,h)
    finally:
        os.close(fd)


def test_fsync_failure_not_acknowledged(owned,tmp_path,monkeypatch):
    _,h=owned
    d,fd,pin=marker(tmp_path)
    try:
        def fail(_):
            raise OSError(errno.EIO,"fixture")
        with monkeypatch.context() as m:
            m.setattr(os,"fsync",fail)
            with pytest.raises(OSError):
                arm(fd,pin,h)
        assert (d/"armed").stat().st_size>0
        with pytest.raises(s.Refused,match="recovery"):
            arm(fd,pin,h)
    finally:
        os.close(fd)


def test_marker_pin_mode_and_mutation(owned,tmp_path):
    _,h=owned
    d,fd,pin=marker(tmp_path)
    try:
        with pytest.raises(s.Refused):
            arm(fd,replace(pin,file_inode=pin.file_inode+1),h)
        (d/"armed").chmod(0o644)
        with pytest.raises(s.Refused):
            arm(fd,pin,h)
        (d/"armed").chmod(0o600)
        with arm(fd,pin,h) as a:
            (d/"armed").write_bytes(b"changed")
            with pytest.raises(s.Refused,match="changed"):
                a.intact()
    finally:
        os.close(fd)


def test_watchdog_real_owned_child_independent_of_release_lock(owned,tmp_path,monkeypatch):
    p,h=owned
    d,fd,pin=marker(tmp_path)
    f=Fixture(tmp_path,monkeypatch)
    f.log.write_bytes(l.header(f.p))
    try:
        with arm(fd,pin,h) as a:
            w=v.Watchdog(a)
            with pytest.raises(s.Refused,match="claimed"):
                v.Watchdog(a)
            # Close observer custody; the independent watchdog retains
            # the original pidfd. Only this fixture child receives STOP.
            h.close()
            with s._locked(f.p):
                w.checkpoint(observation_ok=True,transport_ok=False,pending_uncertain=True)
                result=w.run()
            assert result.pidfd_exited and result.freeze_required
            assert not result.release_authorized and not result.hold_authorized
            assert not result.execution_authorized
            p.wait(timeout=3)
            assert p.returncode<0
            a.intact()
            with pytest.raises(s.Refused,match="already used"):
                w.run()
    finally:
        os.close(fd)


def test_watchdog_runs_independent_deadline_without_checkpoint(owned,tmp_path):
    p,h=owned
    d,fd,pin=marker(tmp_path)
    try:
        with arm(fd,pin,h,window(.15)) as a:
            w=v.Watchdog(a)
            results=[]
            worker=threading.Thread(target=lambda:results.append(w.run()))
            worker.start()
            worker.join(timeout=3)
            assert not worker.is_alive()
            assert results[0].reason=="execution-deadline"
            assert results[0].pidfd_exited and results[0].freeze_required
            a.intact()
    finally:
        os.close(fd)


def test_watchdog_fault_sticky(owned,tmp_path):
    _,h=owned
    d,fd,pin=marker(tmp_path)
    try:
        with arm(fd,pin,h) as a:
            w=v.Watchdog(a)
            w.checkpoint(observation_ok=False,transport_ok=True,pending_uncertain=False)
            w.checkpoint(observation_ok=True,transport_ok=True,pending_uncertain=False)
            assert w.run().reason=="local-fault"
    finally:
        os.close(fd)


def test_escalation_order_and_bounded_confirmation(owned,tmp_path,monkeypatch):
    _,h=owned
    _,fd,pin=marker(tmp_path)
    try:
        with arm(fd,pin,h) as a:
            w=v.Watchdog(a)
            sent=[]
            clock=[time.monotonic_ns()]
            monkeypatch.setattr(v.time,"monotonic_ns",lambda:clock[0])
            monkeypatch.setattr(v.time,"sleep",lambda delay:clock.__setitem__(0,clock[0]+max(1,int(delay*o.NS))))
            monkeypatch.setattr(v,"_pidfd_exited",lambda fd:len(sent)==2)
            monkeypatch.setattr(v.signal,"pidfd_send_signal",lambda fd,sig:sent.append(sig))
            w.fault()
            result=w.run()
            assert sent==[v.signal.SIGTERM,v.signal.SIGKILL]
            assert result.pidfd_exited and result.freeze_required
            assert clock[0]<=a.window.total_deadline_ns
    finally:
        os.close(fd)


def test_signal_failure_freezes_without_fallback(owned,tmp_path,monkeypatch):
    _,h=owned
    _,fd,pin=marker(tmp_path)
    try:
        with arm(fd,pin,h) as a:
            w=v.Watchdog(a)
            def denied(*args):
                raise PermissionError(errno.EPERM,"fixture")
            monkeypatch.setattr(v.signal,"pidfd_send_signal",denied)
            w.fault()
            result=w.run()
            assert result.reason=="stop-uncertain" and not result.pidfd_exited
            assert result.freeze_required and not result.release_authorized
            a.intact()
    finally:
        os.close(fd)


def test_checkpoint_contention_does_not_wait(owned,tmp_path):
    _,h=owned
    _,fd,pin=marker(tmp_path)
    try:
        with arm(fd,pin,h) as a:
            w=v.Watchdog(a)
            with w._guard:
                w.checkpoint(observation_ok=True,transport_ok=True,pending_uncertain=False)
                assert w._fault.is_set()
            assert w.run().freeze_required
    finally:
        os.close(fd)


def test_incomplete_cgroup_member_view_refuses(owned,tmp_path,monkeypatch):
    p,h=owned
    def group(boundary,stack):
        fd=r._open_base(str(tmp_path))
        stack.callback(os.close,fd)
        return fd
    monkeypatch.setattr(v,"_open_group",group)
    monkeypatch.setattr(v,"_group_records",lambda fd:(f"{p.pid}\n".encode(),b"",b"populated 1\n"))
    with pytest.raises(s.Refused):
        v.collect_light(h)


@pytest.mark.parametrize("case",["valid","early","fault","marker","closed","ended","expired"])
def test_prelaunch_sample(owned,tmp_path,case):
    p,h=owned
    d,fd,pin=marker(tmp_path)
    try:
        with arm(fd,pin,h) as a:
            w=v.Watchdog(a)
            if case=="early":
                with pytest.raises(s.Refused,match="valid cycle"):
                    w.prelaunch_sample()
                assert w.run().pidfd_exited
                return
            results=[]
            thread=threading.Thread(target=lambda:results.append(w.run()))
            thread.start()
            try:
                assert w._first_cycle.wait(1)
                if case=="valid":
                    digest,stamp=w.prelaunch_sample()
                    assert digest==v.hashlib.sha256(a.record).hexdigest()
                    assert stamp>=w.window.reserved_ns and p.poll() is None
                elif case=="fault":
                    w.fault()
                elif case=="marker":
                    (d/"armed").write_bytes(b"changed")
                elif case=="closed":
                    a.close()
                elif case=="ended":
                    p.stdin.close()
                    thread.join(2)
                    assert w._ended.is_set()
                elif case=="expired":
                    with w._guard:
                        w._last-=o.POLL_NS
                with pytest.raises(s.Refused):
                    w.prelaunch_sample()
                assert w._fault.is_set()
            finally:
                w.fault()
                thread.join(3)
            assert not thread.is_alive() and results[0].pidfd_exited
            assert results[0].freeze_required and not results[0].execution_authorized
    finally:
        os.close(fd)


@pytest.mark.parametrize("case", ["ready", "timeout", "cancel", "fault", "ended", "repeat", "late-cancel"])
def test_await_start_gate(owned, tmp_path, monkeypatch, case):
    p, h = owned
    _, fd, pin = marker(tmp_path)
    try:
        with arm(fd, pin, h) as a:
            w = v.Watchdog(a)
            cancelled = threading.Event()
            deadline = time.monotonic_ns() + o.NS
            results = []
            thread = threading.Thread(target=lambda: results.append(w.run()))
            started = False
            try:
                if case == "timeout":
                    deadline = time.monotonic_ns() + 10_000_000
                elif case == "cancel":
                    cancelled.set()
                else:
                    thread.start()
                    started = True
                    assert w._first_cycle.wait(1)
                    if case == "fault":
                        w.fault()
                    elif case == "ended":
                        p.stdin.close()
                        thread.join(2)
                        assert w._ended.is_set()
                    elif case == "late-cancel":
                        original = w.prelaunch_sample
                        def sample():
                            result = original()
                            cancelled.set()
                            return result
                        monkeypatch.setattr(w, "prelaunch_sample", sample)
                if case in ("ready", "repeat"):
                    digest, stamp = w.await_start_gate(deadline_ns=deadline, cancelled=cancelled)
                    assert digest == v.hashlib.sha256(a.record).hexdigest()
                    assert stamp < deadline
                    assert p.poll() is None
                if case != "ready":
                    with pytest.raises(s.Refused):
                        w.await_start_gate(deadline_ns=deadline, cancelled=cancelled)
                    assert w._fault.is_set()
            finally:
                w.fault()
                if not started:
                    thread.start()
                thread.join(3)
            assert not thread.is_alive()
            assert results[0].pidfd_exited and results[0].freeze_required
            assert not results[0].execution_authorized
    finally:
        os.close(fd)
