import importlib.util
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest

spec = importlib.util.spec_from_file_location(
    "android_build_preflight",
    Path(__file__).resolve().parents[1] / "remote_worker_gui/scripts/android_build_preflight.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
Profile, evaluate = module.Profile, module.evaluate
G = 1024**3


def snapshot():
    now = datetime.now(timezone.utc)
    return dict(memory=3*G, swap=3*G, controllers={"cpu","memory","io","pids"},
                psi={"cpu":0,"memory":0,"io":0}, now=now,
                backup_clear_until=now+timedelta(hours=3),
                required_paths=("worktree","cache","tmp"),
                filesystems={"worktree":(1,12*G,5000,2*G),
                             "cache":(1,12*G,5000,3*G),
                             "tmp":(2,2*G,5000,G)})


def test_valid():
    assert evaluate(Profile(), **snapshot()) == []


@pytest.mark.parametrize("key,value,reason", [
    ("memory",None,"memory"), ("swap",0,"swap"),
    ("controllers",{"cpu","memory","pids"},"controllers"),
    ("psi",{"cpu":0,"memory":float("nan"),"io":0},"psi:memory"),
    ("psi",{},"psi:io"), ("backup_clear_until",None,"backup_window")])
def test_missing_or_unsafe(key,value,reason):
    data=snapshot()
    data[key]=value
    assert reason in evaluate(Profile(), **data)


def test_disk_threshold():
    data=snapshot()
    data["filesystems"]["worktree"]=(1,9*G,5000,G)
    assert "worktree_disk" in evaluate(Profile(), **data)


def test_shared_and_separate_devices():
    data=snapshot()
    data["filesystems"]["cache"]=(1,12*G,5000,11*G)
    data["filesystems"]["tmp"]=(2,G,500,2*G)
    result=evaluate(Profile(), **data)
    assert {"capacity:1","capacity:2"} <= set(result)


def test_missing_path():
    data=snapshot()
    del data["filesystems"]["tmp"]
    assert "filesystem:tmp" in evaluate(Profile(), **data)


def test_backup_expiry():
    data=snapshot()
    data["backup_clear_until"]=data["now"]+timedelta(minutes=30)
    assert "backup_window" in evaluate(Profile(), **data)


@pytest.mark.parametrize("kwargs", [
    {"disk_min":9*G},{"cpu_percent":101},{"memory_high":3*G},
    {"psi_max":float("nan")},{"tasks_max":True},{"runtime_seconds":7201}])
def test_invalid_profile(kwargs):
    with pytest.raises(ValueError):
        Profile(**kwargs)
