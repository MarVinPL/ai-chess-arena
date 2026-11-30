from dataclasses import replace
from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "remote_worker_gui/scripts"))
from build_preflight import Profile, Snapshot, Filesystem, evaluate, GIB, REQUIRED_CONTROLLERS

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)
P = Profile()
GOOD = Snapshot(P.available_ram, P.free_swap, REQUIRED_CONTROLLERS, True, 0, 0,
                (Filesystem(1, 11*GIB, 2000, P.disk_min),
                 Filesystem(2, 2*GIB, 2000, P.tmp_min)),
                NOW + timedelta(hours=3), 2, 0.0, 0.0)


def test_accept():
    assert evaluate(P, GOOD, NOW) == ()


@pytest.mark.parametrize("changes,reason", [
    ({"cpu_count": 1}, "cpu"),
    ({"load_one": 3.0}, "load"),
    ({"unified": False}, "cgroup_controllers"),
    ({"controllers": frozenset({"cpu","memory","pids"})}, "cgroup_controllers"),
    ({"available_ram": 0}, "ram"),
    ({"free_swap": 0}, "swap"),
    ({"memory_psi": float("nan")}, "memory_psi"),
    ({"io_psi": 10}, "io_psi"),
    ({"backup_safe_until": None}, "backup_window"),
    ({"backup_safe_until": NOW + timedelta(hours=1)}, "backup_window"),
    ({"filesystems": ()}, "filesystems_unknown"),
    ({"filesystems": (Filesystem(1, 8*GIB, 2000, P.disk_min),)}, "filesystem:1"),
    ({"filesystems": GOOD.filesystems + (Filesystem(2, 0, 2000, P.tmp_min),)}, "filesystem:2"),
])
def test_refusal(changes, reason):
    assert reason in evaluate(P, replace(GOOD, **changes), NOW)


@pytest.mark.parametrize("changes", [
    {"disk_min": 8*GIB}, {"cpu_percent": 200}, {"memory_max": 1},
    {"psi_max": float("inf")}, {"tasks_max": True},
])
def test_profile_invalid(changes):
    with pytest.raises(ValueError):
        replace(P, **changes)


def fixture_host(tmp_path):
    from build_preflight import WRITE_ROOTS
    proc, cg = tmp_path / "proc", tmp_path / "cgroup"
    for path in (proc / "self", proc / "pressure", cg / "system.slice"):
        path.mkdir(parents=True)
    (proc / "meminfo").write_text("MemAvailable: 3000000 kB\nSwapFree: 3000000 kB\n")
    (proc / "self/cgroup").write_text("0::/test\n")
    (proc / "loadavg").write_text("0.00 0.00 0.00 1/100 1\n")
    for kind in ("memory", "io", "cpu"):
        (proc / "pressure" / kind).write_text("some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    for path in (cg / "cgroup.controllers", cg / "cgroup.subtree_control",
                 cg / "system.slice/cgroup.controllers"):
        path.write_text("cpu memory io pids\n")
    roots = {name: str(tmp_path) for name in WRITE_ROOTS}
    return proc, cg, roots


def test_collect_fixture_and_missing_io(tmp_path):
    from build_preflight import collect
    proc, cg, roots = fixture_host(tmp_path)
    s = collect(P, roots, GOOD.backup_safe_until, proc=proc, cgroup=cg)
    assert s.controllers == REQUIRED_CONTROLLERS
    assert len(s.filesystems) == len(roots)
    (cg / "cgroup.subtree_control").write_text("cpu memory pids")
    s = collect(P, roots, GOOD.backup_safe_until, proc=proc, cgroup=cg)
    assert "cgroup_controllers" in evaluate(P, s, NOW)


def test_collect_missing_root(tmp_path):
    from build_preflight import collect
    proc, cg, roots = fixture_host(tmp_path)
    del roots["tmp"]
    with pytest.raises(ValueError):
        collect(P, roots, GOOD.backup_safe_until, proc=proc, cgroup=cg)


@pytest.mark.parametrize("data", ["", "some avg10=nan", "some avg10=0 avg10=1"])
def test_collect_invalid_psi(tmp_path, data):
    from build_preflight import collect
    proc, cg, roots = fixture_host(tmp_path)
    (proc / "pressure/memory").write_text(data)
    with pytest.raises(ValueError):
        collect(P, roots, GOOD.backup_safe_until, proc=proc, cgroup=cg)


def test_same_device_strictest_floor():
    s = replace(GOOD, filesystems=(
        Filesystem(1, 10*GIB, 2000, P.disk_min),
        Filesystem(1, 10*GIB, 2000, P.tmp_min),
    ))
    assert evaluate(P, s, NOW) == ()


def test_naive_backup_confirmation():
    assert "backup_window" in evaluate(P, replace(GOOD, backup_safe_until=NOW.replace(tzinfo=None)), NOW)
