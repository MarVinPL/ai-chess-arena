from dataclasses import replace
from datetime import datetime, timezone, timedelta
import importlib.util
from pathlib import Path
import sys
import pytest

path = Path(__file__).resolve().parents[1] / "remote_worker_gui/scripts/android_build_profile.py"
spec = importlib.util.spec_from_file_location("android_build_profile", path)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)

def fixture():
    primary = m.Filesystem(1, 12*m.GIB, 100000)
    tmp = m.Filesystem(2, 2*m.GIB, 10000)
    roots = tuple((n, m.WriteRoot("/build/"+n, tmp if n == "tmp" else primary, m.MIB*100))
                  for n in sorted(m.REQUIRED_ROOTS))
    return m.Snapshot(True, True, m.REQUIRED_CONTROLLERS, 3*m.GIB, 3*m.GIB,
                      dict.fromkeys(m.REQUIRED_PSI, 0.0), roots,
                      m.BackupClearance(NOW, NOW+timedelta(hours=3), True))

def test_admit():
    assert m.evaluate(m.BuildProfile(), fixture(), NOW) == ()

@pytest.mark.parametrize("kwargs", [
    {"disk_start": 9*m.GIB}, {"memory_max": 3*m.GIB}, {"workers": True},
    {"psi_max_avg10": float("nan")}, {"disk_stop": 10*m.GIB},
    {"jvm_heap": 900*m.MIB}, {"cpu_percent": 200},
])
def test_bad_profiles(kwargs):
    with pytest.raises(ValueError):
        m.BuildProfile(**kwargs)

@pytest.mark.parametrize("changes,reason", [
    ({"prerequisites_ok": False}, "prerequisites"),
    ({"unified_cgroup": False}, "cgroup_controllers"),
    ({"controllers": frozenset(("cpu","memory","pids"))}, "cgroup_controllers"),
    ({"available_ram": 2*m.GIB}, "ram"),
    ({"free_swap": 0}, "swap"),
    ({"psi": {}}, "psi"),
    ({"psi": dict.fromkeys(m.REQUIRED_PSI,float("nan"))}, "psi"),
    ({"psi": dict.fromkeys(m.REQUIRED_PSI,2.0)}, "psi"),
    ({"backup": None}, "backup_clearance"),
    ({"backup": m.BackupClearance(NOW-timedelta(minutes=6), NOW+timedelta(hours=3),True)}, "backup_clearance"),
    ({"backup": m.BackupClearance(NOW, NOW+timedelta(hours=1),True)}, "backup_clearance"),
    ({"backup": m.BackupClearance(NOW, NOW+timedelta(hours=3),False)}, "backup_clearance"),
    ({"roots": ()}, "missing_roots"),
])
def test_deny(changes,reason):
    assert reason in m.evaluate(m.BuildProfile(), replace(fixture(),**changes), NOW)

def test_disk_and_shared_budget():
    s=fixture()
    roots=tuple((n,replace(r,filesystem=replace(r.filesystem,available=8*m.GIB)))
                if r.filesystem.device==1 else (n,r) for n,r in s.roots)
    assert "filesystem:1" in m.evaluate(m.BuildProfile(),replace(s,roots=roots),NOW)
    roots=tuple((n,replace(r,budget=2*m.GIB)) if r.filesystem.device==1 else (n,r)
                for n,r in s.roots)
    assert "filesystem:1" in m.evaluate(m.BuildProfile(),replace(s,roots=roots),NOW)

def test_separate_tmp_and_inodes():
    s=fixture()
    for changes in ({"available": 0}, {"free_inodes": 0}):
        roots=tuple((n,replace(r,filesystem=replace(r.filesystem,**changes)))
                    if n=="tmp" else (n,r) for n,r in s.roots)
        assert "filesystem:2" in m.evaluate(m.BuildProfile(),replace(s,roots=roots),NOW)
