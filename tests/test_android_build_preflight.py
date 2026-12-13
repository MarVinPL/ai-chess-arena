from dataclasses import replace
from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "remote_worker_gui/scripts"))
from build_preflight import (
    BackupClearance, Filesystem, GIB, MIB, Profile, REQUIRED_CONTROLLERS,
    Snapshot, WRITE_ROOTS, collect, evaluate,
)

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)
P = Profile()
GOOD = Snapshot(P.available_ram, P.free_swap, REQUIRED_CONTROLLERS, True, 0, 0,
                (Filesystem(1, 11*GIB, 2000, P.disk_min, True, MIB),
                 Filesystem(2, 2*GIB, 2000, P.tmp_min, False, MIB)),
                BackupClearance(NOW, NOW + timedelta(hours=3), True),
                2, 0.0, 0.0, 0.0, 0.0)
DISK_BUDGETS = dict.fromkeys(WRITE_ROOTS, MIB)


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
    ({"backup": None}, "backup_window"),
    ({"backup": replace(GOOD.backup, clear_until=NOW + timedelta(hours=1))}, "backup_window"),
    ({"filesystems": ()}, "filesystems_unknown"),
    ({"filesystems": (Filesystem(1, 8*GIB, 2000, P.disk_min, True, MIB),)}, "filesystem:1"),
    ({"filesystems": GOOD.filesystems + (Filesystem(2, 0, 2000, P.tmp_min, False, MIB),)}, "filesystem:2"),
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
    proc, cg = tmp_path / "proc", tmp_path / "cgroup"
    for path in (proc / "self", proc / "pressure", cg / "system.slice"):
        path.mkdir(parents=True)
    (proc / "meminfo").write_text("MemAvailable: 3000000 kB\nSwapFree: 3000000 kB\n")
    (proc / "self/cgroup").write_text("0::/test\n")
    (proc / "loadavg").write_text("0.00 0.00 0.00 1/100 1\n")
    for kind in ("memory", "io", "cpu"):
        lines = ["some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"]
        if kind != "cpu":
            lines.append("full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        (proc / "pressure" / kind).write_text("".join(lines))
    for path in (cg / "cgroup.controllers", cg / "cgroup.subtree_control",
                 cg / "system.slice/cgroup.controllers"):
        path.write_text("cpu memory io pids\n")
    roots = {name: str(tmp_path) for name in WRITE_ROOTS}
    return proc, cg, roots


def test_collect_accepts_available_io_before_systemd_enables_it(tmp_path):
    proc, cg, roots = fixture_host(tmp_path)
    (cg / "cgroup.subtree_control").write_text("cpu memory pids")
    (cg / "system.slice/cgroup.controllers").write_text("cpu memory pids")
    s = collect(P, roots, GOOD.backup, disk_budgets=DISK_BUDGETS, proc=proc, cgroup=cg)
    assert s.controllers == REQUIRED_CONTROLLERS
    assert "cgroup_controllers" not in evaluate(P, s, NOW)
    assert len(s.filesystems) == len(roots)
    assert sum(fs.primary for fs in s.filesystems) == 1
    assert all(fs.budget == MIB for fs in s.filesystems)


def test_collect_denies_io_unavailable_at_cgroup_root(tmp_path):
    proc, cg, roots = fixture_host(tmp_path)
    (cg / "cgroup.controllers").write_text("cpu memory pids")
    s = collect(P, roots, GOOD.backup, disk_budgets=DISK_BUDGETS, proc=proc, cgroup=cg)
    assert "cgroup_controllers" in evaluate(P, s, NOW)


def test_collect_missing_root(tmp_path):
    proc, cg, roots = fixture_host(tmp_path)
    del roots["tmp"]
    with pytest.raises(ValueError):
        collect(P, roots, GOOD.backup, disk_budgets=DISK_BUDGETS, proc=proc, cgroup=cg)


@pytest.mark.parametrize("budgets", [
    None, {}, {**DISK_BUDGETS, "tmp": 0}, {**DISK_BUDGETS, "sdk": True},
])
def test_collect_denies_missing_or_invalid_disk_budgets(tmp_path, budgets):
    proc, cg, roots = fixture_host(tmp_path)
    with pytest.raises(ValueError, match="positive byte budget"):
        collect(P, roots, GOOD.backup, disk_budgets=budgets, proc=proc, cgroup=cg)


@pytest.mark.parametrize("data", [
    "", "some avg10=nan\nfull avg10=0", "some avg10=0 avg10=1\nfull avg10=0",
    "some avg10=0", "some avg10=0\nfull avg10=nan",
])
def test_collect_invalid_psi(tmp_path, data):
    proc, cg, roots = fixture_host(tmp_path)
    (proc / "pressure/memory").write_text(data)
    with pytest.raises(ValueError):
        collect(P, roots, GOOD.backup, disk_budgets=DISK_BUDGETS, proc=proc, cgroup=cg)


def test_same_device_strictest_floor():
    s = replace(GOOD, filesystems=(
        Filesystem(1, 10*GIB, 2000, P.disk_min, True, MIB),
        Filesystem(1, 10*GIB, 2000, P.tmp_min, False, MIB),
    ))
    assert evaluate(P, s, NOW) == ()


def test_naive_backup_confirmation():
    assert "backup_window" in evaluate(P, replace(GOOD, backup=replace(GOOD.backup, clear_until=NOW.replace(tzinfo=None))), NOW)
