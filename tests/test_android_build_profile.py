from dataclasses import replace
from datetime import timedelta
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_android_build_preflight import GOOD, GIB, MIB, NOW, P, evaluate
from build_preflight import STOP_GRACE_SECONDS


@pytest.mark.parametrize("changes", [
    {"workers": True}, {"workers": 2}, {"jvm_heap": 900*MIB},
    {"jvm_heap": 127*MIB}, {"jvm_metaspace": 385*MIB}, {"jvm_metaspace": 63*MIB},
    {"memory_high": P.jvm_heap + P.jvm_metaspace}, {"memory_high": 1537*MIB},
    {"emergency_disk": 10*GIB}, {"emergency_tmp": 511*MIB}, {"tmp_min": GIB - 1},
    {"memory_high": 512*MIB, "memory_max": GIB, "jvm_heap": 128*MIB,
     "jvm_metaspace": 64*MIB, "available_ram": 2*GIB},
    {"swap_max": 0, "free_swap": GIB},
])
def test_unsafe_profile(changes):
    with pytest.raises(ValueError):
        replace(P, **changes)


@pytest.mark.parametrize("changes", [
    {"checked_at": NOW - timedelta(minutes=5, microseconds=1)},
    {"checked_at": NOW + timedelta(microseconds=1)},
    {"checked_at": NOW.replace(tzinfo=None)},
    {"clear_until": NOW + timedelta(seconds=P.runtime_seconds + STOP_GRACE_SECONDS - 1)},
    {"confirmed": False}, {"confirmed": 1},
])
def test_backup_requires_fresh_confirmed_window(changes):
    snapshot = replace(GOOD, backup=replace(GOOD.backup, **changes))
    assert "backup_window" in evaluate(P, snapshot, NOW)


def test_backup_admits_at_age_and_coverage_limits():
    backup = replace(GOOD.backup, checked_at=NOW - timedelta(minutes=5),
                     clear_until=NOW + timedelta(seconds=P.runtime_seconds + STOP_GRACE_SECONDS))
    assert evaluate(P, replace(GOOD, backup=backup), NOW) == ()


@pytest.mark.parametrize("name", ["memory_psi_full", "io_psi_full"])
@pytest.mark.parametrize("value", [None, float("nan"), 2.0])
def test_full_psi_is_required(name, value):
    assert name in evaluate(P, replace(GOOD, **{name: value}), NOW)


@pytest.mark.parametrize("device", [1, 2])
def test_write_budgets_are_summed_only_on_the_same_device(device):
    primary, auxiliary = GOOD.filesystems
    chosen = primary if device == 1 else auxiliary
    first = replace(chosen, budget=chosen.available // 2)
    second = replace(first, primary=False, required=P.tmp_min)
    other = auxiliary if device == 1 else primary
    assert evaluate(P, replace(GOOD, filesystems=(first, other)), NOW) == ()
    snapshot = replace(GOOD, filesystems=(first, second, other))
    assert evaluate(P, snapshot, NOW) == (f"filesystem:{device}",)


@pytest.mark.parametrize("changes", [{"available": 0}, {"inodes": 0}])
def test_separate_auxiliary_capacity_and_inodes(changes):
    primary, auxiliary = GOOD.filesystems
    snapshot = replace(GOOD, filesystems=(primary, replace(auxiliary, **changes)))
    assert "filesystem:2" in evaluate(P, snapshot, NOW)


def test_elevated_floors_do_not_determine_the_primary_role():
    primary, auxiliary = GOOD.filesystems
    auxiliary = replace(auxiliary, required=12*GIB, available=12*GIB)
    primary = replace(primary, required=11*GIB)
    assert evaluate(P, replace(GOOD, filesystems=(primary, auxiliary)), NOW) == ()
    assert "project_filesystem_unknown" in evaluate(
        P, replace(GOOD, filesystems=(auxiliary,)), NOW,
    )


def test_android_preflight_denies_when_toolchain_missing(tmp_path):
    source = Path(__file__).resolve().parents[1] / "remote_worker_gui/scripts"
    app = tmp_path / "remote_worker_gui"
    scripts = app / "scripts"
    scripts.mkdir(parents=True)
    (app / "src-tauri").mkdir()
    (app / "src-tauri/tauri.conf.json").write_text(
        '{"identifier":"pl.marvin.aichessarena.worker","version":"1.0.0"}'
    )
    (app / "package.json").write_text('{"version":"1.0.0"}')
    for name in ("android-preflight.py", "build_preflight.py"):
        shutil.copyfile(source / name, scripts / name)

    result = subprocess.run([sys.executable, str(scripts / "android-preflight.py")],
                            env={"PATH": str(tmp_path)}, capture_output=True, text=True,
                            timeout=10, check=False)
    assert result.returncode == 2
    assert "NOT READY: missing free Android build dependencies" in result.stdout
