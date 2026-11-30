from pathlib import Path
import pytest
from test_android_build_preflight import P, GOOD
from test_android_build_launcher import setup, INV, SHA
from build_systemd import Backend, verify_limits
from build_unit_entry import gate, Watchdog
from build_launcher import unit_spec
from build_preflight import Filesystem, GIB, MIB


def limits(tmp_path):
    values = {"cpu.max":"100000 100000", "memory.high":str(P.memory_high),
              "memory.max":str(P.memory_max), "memory.swap.max":str(P.swap_max),
              "pids.max":str(P.tasks_max), "io.weight":"default "+str(P.io_weight),
              "cgroup.type":"domain"}
    for k,v in values.items():
        (tmp_path/k).write_text(v)
    return tmp_path


def test_gate(tmp_path):
    attempt="a"*32
    path="/system.slice/arena-android-build-"+attempt+".service"
    directory=tmp_path/path.lstrip("/")
    directory.mkdir(parents=True)
    limits(directory)
    gate(P,attempt,"0::"+path,tmp_path)
    with pytest.raises(ValueError):
        gate(P,attempt,"0::/other",tmp_path)


@pytest.mark.parametrize("name",["cpu.max","memory.high","memory.max","memory.swap.max","pids.max","io.weight","cgroup.type"])
def test_missing_or_changed_limit(tmp_path,name):
    limits(tmp_path)
    (tmp_path/name).write_text("max")
    with pytest.raises(ValueError):
        verify_limits(P,tmp_path)


def test_live_disabled(tmp_path):
    calls=[]
    b=Backend(P,tmp_path,SHA,lambda *a,**k:calls.append(a))
    with pytest.raises(RuntimeError):
        b.start(unit_spec(P,"a"*32,tmp_path,SHA))
    assert not calls


def sample(**changes):
    data=dict(now=1,filesystems=(Filesystem(1,12*GIB,5000, P.disk_min, True, MIB),),
              memory_psi=0,io_psi=0,available_ram=1024**3,free_swap=1024**3,oom_delta=0)
    data.update(changes)
    return data


@pytest.mark.parametrize("changes,reason",[
    ({"oom_delta":1},"oom"),({"now":7200},"timeout"),
    ({"filesystems":(Filesystem(1,0,5000, P.disk_min, True, MIB),)},"disk"),({"memory_psi":float("nan")},"snapshot_unavailable")])
def test_watchdog(changes,reason):
    assert Watchdog(P,0).check(**sample(**changes))==reason


def test_pressure():
    w=Watchdog(P,0)
    assert w.check(**sample(memory_psi=10)) is None
    assert w.check(**sample(memory_psi=10))=="pressure"


def test_cancel_waits_for_empty(setup):
    launcher,store,backend,paths=setup
    record=launcher.reserve(P,paths,GOOD.backup,SHA)
    backend.stop=lambda unit,inv: None
    assert launcher.cancel(record["attempt"])["state"]=="STOPPING"
    backend.observation=dict(unit=record["unit"],invocation=INV,active=False,empty=False,result="signal",exit=15)
    assert launcher.recover()["state"]=="UNKNOWN"
    backend.observation["empty"]=True
    result=launcher.recover()
    assert result["state"]=="CANCELLED"
    assert result["exit"]==15 and result["finished_at"]


def test_wrong_invocation_never_stops(tmp_path):
    from types import SimpleNamespace
    calls=[]
    unit="arena-android-build-"+"a"*32+".service"
    def runner(argv,timeout):
        calls.append(argv)
        data=dict(Id=unit,InvocationID=INV,ActiveState="active",SubState="running",
                  LoadState="loaded",Transient="yes",Description="fixture",ExecMainCode="0",
                  ControlGroup="/system.slice/"+unit,Result="success",
                  ExecMainStatus="0",User="debian",KillMode="control-group",Delegate="no")
        return SimpleNamespace(returncode=0,stdout="\n".join(k+"="+v for k,v in data.items()))
    b=Backend(P,tmp_path,SHA,runner,tmp_path)
    with pytest.raises(ValueError):
        b.stop(unit,"c"*32)
    assert len(calls)==1
    b.stop(unit,INV)
    assert calls[-1]==["/usr/bin/systemctl","stop",unit]


@pytest.mark.parametrize("result,code,expected",[("oom-kill",9,"OOM"),("timeout",15,"TIMEOUT"),("exit-code",1,"FAILED")])
def test_terminal_status(setup,result,code,expected):
    launcher,store,backend,paths=setup
    record=launcher.reserve(P,paths,GOOD.backup,SHA)
    backend.observation=dict(unit=record["unit"],invocation=INV,active=False,empty=True,result=result,exit=code)
    final=launcher.recover()
    assert final["state"]==expected and final["exit"]==code
    assert final["finished_at"] and store.read()==final


def test_separate_tmpfs_watchdog():
    w = Watchdog(P, 0)
    primary = Filesystem(1, 4*GIB, 5000, P.disk_min, True, MIB)
    tmp = Filesystem(2, GIB, 5000, P.tmp_min, False, MIB)
    assert w.check(**sample(filesystems=(primary, tmp))) is None
    assert w.check(**sample(filesystems=(primary, Filesystem(2, 511*MIB, 5000, P.tmp_min, False, MIB)))) == "disk"


def test_shared_device_strictest_emergency_floor():
    roots = (Filesystem(1, 4*GIB, 5000, P.disk_min, True, MIB),
             Filesystem(1, 2*GIB, 5000, P.tmp_min, False, MIB))
    assert Watchdog(P, 0).check(**sample(filesystems=roots)) == "disk"


def test_higher_start_floor_keeps_primary_emergency_floor():
    roots = (Filesystem(1, 2*GIB, 5000, 12*GIB, True, MIB),
             Filesystem(2, 512*MIB, 5000, 13*GIB, False, MIB))
    assert Watchdog(P, 0).check(**sample(filesystems=roots)) == "disk"
    roots = (Filesystem(1, 3*GIB, 5000, 12*GIB, True, MIB), roots[1])
    assert Watchdog(P, 0).check(**sample(filesystems=roots)) is None


@pytest.mark.parametrize("roots", [(), (Filesystem(2,GIB,5000, P.tmp_min, False, MIB),),
                                  (None,), (Filesystem(1, 4*GIB, 5000, 0, True, MIB),)])
def test_missing_or_invalid_filesystem_evidence(roots):
    assert Watchdog(P, 0).check(**sample(filesystems=roots)) == "snapshot_unavailable"
