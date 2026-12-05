"""3A contract fixtures, no actual unit, signal, signing or CAS."""
from dataclasses import replace
import os
from pathlib import Path

import pytest

from tools import release_slots as s
from tools import systemd_observer_contract as o
from tools import release_lifecycle as l
from test_release_slots import Fixture

BOOT="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
B=o.Boundary(10,11,12,13,14,"/system.slice/arena-light-fixture.service",(0,25),16,17,"cgroup2")
P=o.Process(123,456,"a"*64,B,"b"*64,1000,1000)
M=o.Member(P.pid,P.pid,P.start_ticks,B,P.uid,P.gid)
T=replace(M,tid=124,start_ticks=457)
W=o.LocalWindow(BOOT,10,10,400*o.NS,10+o.EXEC_NS,10+o.TOTAL_NS)


def stat_record(pid=123,ticks=456,comm=b"a ) b"):
    return str(pid).encode()+b" ("+comm+b") R "+b"0 "*18+str(ticks).encode()+b" 0\n"


def test_proc_stat_handles_parens_and_spaces():
    assert o.process_stat(stat_record())==(123,456)


def test_proc_stat_actual_own_process_read_only():
    # Only this isolated test process; no other process inspection.
    pid,ticks=o.process_stat(Path("/proc/self/stat").read_bytes())
    assert pid==os.getpid() and ticks>0


@pytest.mark.parametrize("raw",[b"",b"123 (a) R\n",stat_record(1),stat_record(ticks=0),
                                 stat_record()[:-1],stat_record()+b"\x00",
                                 stat_record(comm=b"x"*4096),b"bad (x) R 1\n"])
def test_bad_stat(raw):
    with pytest.raises(s.Refused):
        o.process_stat(raw)


def test_retained_pidfd_fdinfo_shape_is_not_exit_proof():
    assert o.pidfd_target(b"pos:\t0\nPid:\t123\nNSpid:\t123 1\n")==123
    assert o.pidfd_target(b"Pid:\t-1\n")==None
    with pytest.raises(s.Refused):
        o.stopped_facts(P,P,B,pidfd_exited=False,populated=False,members=(),
                        no_writers=True,visibility_complete=True)


@pytest.mark.parametrize("raw",[b"",b"Pid: 0\n",b"Pid: 1\n",b"Pid: -2\n",
                                 b"Pid: 123\nPid: 123\n",b"Pid: 123",
                                 b"NSpid: 123\n"])
def test_bad_pidfd(raw):
    with pytest.raises(s.Refused):
        o.pidfd_target(raw)


def test_member_parser():
    assert o.pid_list(b"")==()
    assert o.pid_list(b"124\n123\n")== (123,124)


@pytest.mark.parametrize("raw",[b"123\n123\n",b"0\n",b"1\n",b"01\n",b"123",
                                 b"123\n\n",b"-2\n",b"2147483648\n",
                                 b"".join(str(x).encode()+b"\n" for x in range(2,35))])
def test_bad_member_list(raw):
    with pytest.raises(s.Refused):
        o.pid_list(raw)


def test_cgroup_events_positive_empty_and_nested_populated():
    assert o.cgroup_events(b"populated 0\nfrozen 0\n")== (False,False)
    assert o.cgroup_events(b"populated 1\n")== (True,None)


@pytest.mark.parametrize("raw",[b"",b"frozen 0\n",b"populated 2\n",
                                 b"populated 0\npopulated 1\n",
                                 b"populated 0\nunknown 0\n",b"populated 0",
                                 b"populated 0\nfrozen false\n"])
def test_bad_cgroup_events(raw):
    with pytest.raises(s.Refused):
        o.cgroup_events(raw)


def test_light_identity_and_threads():
    assert o.light_members(P,P,(T,M),populated=True,visibility_complete=True)==(123,124)


@pytest.mark.parametrize("change",[
    {"pid":125},{"start_ticks":457},{"pidfd_token_sha256":"c"*64},
    {"executable_sha256":"c"*64},{"uid":1001},{"gid":1001},
    {"boundary":replace(B,mount_ns=22)},
    {"boundary":replace(B,pid_ns=22)},
    {"boundary":replace(B,cgroup_inode=22)},
    {"boundary":replace(B,cgroup_mount_id=22)},
    {"boundary":replace(B,cgroup_device=(0,26))},
])
def test_identity_mismatch(change):
    with pytest.raises(s.Refused):
        o.light_members(P,replace(P,**change),(M,),populated=True,visibility_complete=True)


@pytest.mark.parametrize("members",[
    (), (T,), (M,M), (M,replace(T,tgid=125)),
    (replace(M,start_ticks=457),), (M,replace(T,uid=1001)),
    (M,replace(T,gid=1001)), (M,replace(T,boundary=replace(B,mount_ns=99))),
    tuple(replace(T,tid=i) for i in range(123,156)),
])
def test_foreign_or_missing_member(members):
    with pytest.raises(s.Refused):
        o.light_members(P,P,members,populated=True,visibility_complete=True)


@pytest.mark.parametrize("boundary",[
    replace(B,cgroup_path="/"),replace(B,cgroup_path="/system.slice/../other"),
    replace(B,cgroup_path="/system.slice//other"),replace(B,fs_type="cgroup"),
    replace(B,mount_ns=0),replace(B,cgroup_device=(True,1)),replace(B,cgroup_inode=False),
])
def test_invalid_boundary_even_if_both_match(boundary):
    p=replace(P,boundary=boundary)
    with pytest.raises(s.Refused):
        o.light_members(p,p,(replace(M,boundary=boundary),),populated=True,visibility_complete=True)


@pytest.mark.parametrize("flags",[{"populated":False},{"visibility_complete":False},{"visibility_complete":1}])
def test_no_complete_light_observation(flags):
    kwargs=dict(populated=True,visibility_complete=True)
    kwargs.update(flags)
    with pytest.raises(s.Refused):
        o.light_members(P,P,(M,),**kwargs)


def test_positive_stop_facts_only():
    assert o.stopped_facts(P,P,B,pidfd_exited=True,populated=False,members=(),
                           no_writers=True,visibility_complete=True)


@pytest.mark.parametrize("delta",[
    {"pidfd_exited":False},{"pidfd_exited":1},{"populated":True},{"populated":None},
    {"members":(123,)},{"members":[]},{"no_writers":False},{"visibility_complete":False},
    {"boundary":replace(B,cgroup_inode=18)},
    {"original":replace(P,pidfd_token_sha256="e"*64)},
    {"original":replace(P,start_ticks=999)},{"boundary":None},
])
def test_stop_never_inferred_from_partial_facts(delta):
    args=dict(expected=P,original=P,boundary=B,pidfd_exited=True,populated=False,
              members=(),no_writers=True,visibility_complete=True)
    args.update(delta)
    with pytest.raises(s.Refused):
        o.stopped_facts(**args)


def decide(w=W,**kwargs):
    args=dict(boot_id=BOOT,now_ns=11,observation_ok=True,transport_ok=True,
              pending_uncertain=False,previously_stopped_or_required=False)
    args.update(kwargs)
    d=o.local_decision(w,**args)
    assert not d.execution_authorized and not d.release_authorized and not d.hold_authorized
    return d


def test_healthy_observation_not_authority():
    assert not decide().stop_required


@pytest.mark.parametrize("delta,reason",[
    ({"transport_ok":False},"transport"),({"transport_ok":None},"transport"),
    ({"pending_uncertain":True},"pending-uncertain"),({"pending_uncertain":None},"pending-uncertain"),
    ({"observation_ok":False},"observation"),({"observation_ok":1},"observation"),
    ({"boot_id":"foreign"},"clock-or-policy"),({"now_ns":9},"clock-or-policy"),
    ({"now_ns":True},"clock-or-policy"),({"previously_stopped_or_required":True},"latched-stop"),
    ({"previously_stopped_or_required":None},"latched-stop"),
    ({"now_ns":10+o.POLL_NS},"checkpoint"),
])
def test_independent_stop_and_freeze(delta,reason):
    d=decide(**delta)
    assert d.stop_required and d.freeze_required and d.reason==reason


@pytest.mark.parametrize("delta",[
    {"execution_deadline_ns":11+o.EXEC_NS},{"total_deadline_ns":11+o.TOTAL_NS},
    {"pin_valid_until_ns":10},{"last_checkpoint_ns":9},{"stop_started_ns":True},
])
def test_bad_policy_is_stop(delta):
    assert decide(replace(W,**delta)).stop_required


def test_execution_total_and_stop_deadlines():
    execution=W.execution_deadline_ns
    total=W.total_deadline_ns
    assert decide(replace(W,last_checkpoint_ns=execution),now_ns=execution).reason=="execution-deadline"
    assert decide(replace(W,last_checkpoint_ns=total),now_ns=total).reason=="absolute-deadline"
    assert decide(replace(W,stop_started_ns=11)).reason=="stopping"
    now=11+o.STOP_NS
    assert decide(replace(W,stop_started_ns=11,last_checkpoint_ns=now),now_ns=now).reason=="stop-deadline"


def test_transport_recovery_cannot_clear_latched_stop():
    first=decide(transport_ok=False)
    assert decide(previously_stopped_or_required=first.stop_required).stop_required


def test_active_release_mapping_keeps_multiple_api_consumers():
    a,b="a"*40,"b"*40
    assert o.protect_release_consumers((a,b),(b,a,b))==(a,b)


@pytest.mark.parametrize("consumers",[(None,),("c"*40,),("current",),("0"*40,),[None]])
def test_unknown_consumer_never_silently_discarded(consumers):
    with pytest.raises(s.Refused):
        o.protect_release_consumers(("a"*40,),consumers)


def test_common_lock_callback_does_not_acquire_second_lock(tmp_path,monkeypatch):
    # Actual #583 lock on a disposable v2 ledger; no operational Review
    # authority is produced by protect_release_consumers.
    f=Fixture(tmp_path,monkeypatch)
    f.log.write_bytes(l.header(f.p))
    with s._locked(f.p):
        assert o.protect_release_consumers(("a"*40,),("a"*40,))==("a"*40,)
        with pytest.raises(s.Refused,match="lock busy"):
            with s._locked(f.p):
                pytest.fail("unexpected second acquisition")


def test_no_actuator_or_signing_calls():
    import ast
    tree=ast.parse(Path(o.__file__).read_text())
    forbidden={"kill","killpg","pidfd_send_signal","system","Popen","run",
               "exec","fork","sign","transact","_locked","write","fsync"}
    assert not any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
                   and n.func.attr in forbidden for n in ast.walk(tree))


def records(**delta):
    args=dict(procs=b"123\n",threads=b"124\n123\n",events=b"populated 1\nfrozen 0\n",
              descendants_empty=True,visibility_complete=True,no_escaped_tasks=True)
    args.update(delta)
    return o.light_cgroup_records(P,P,(M,T),**args)


def test_cgroup_records_cross_check_members():
    assert records()==(123,124)


@pytest.mark.parametrize("delta",[
    {"procs":b""},{"procs":b"123\n125\n"},{"threads":b"123\n"},
    {"threads":b"123\n124\n125\n"},{"events":b"populated 0\n"},
    {"descendants_empty":False},{"descendants_empty":None},
    {"no_escaped_tasks":False},{"visibility_complete":False},
])
def test_direct_files_not_complete_boundary_proof(delta):
    with pytest.raises(s.Refused):
        records(**delta)
