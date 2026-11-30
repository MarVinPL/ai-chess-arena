from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"remote_worker_gui"/"scripts"))
from android_build_profile import (BuildProfile, Snapshot, Filesystem, assess,
                                  REQUIRED_ROOTS, REQUIRED_CONTROLLERS, GIB, MIB)

def good():
    now = datetime.now(timezone.utc)
    return Snapshot(3*GIB, 3*GIB, 0, 0, REQUIRED_CONTROLLERS,
                    {role: Filesystem(1, 12*GIB, 20000) for role in REQUIRED_ROOTS},
                    now, now+timedelta(hours=3))

def test_good_and_dedup():
    assert assess(BuildProfile(), good()) == []

@pytest.mark.parametrize("kw", [
    {"project_free":9*GIB}, {"memory_max":3*GIB}, {"jobs":2},
    {"memory_high":True}, {"swap_max":3*GIB}, {"runtime_seconds":7201},
    {"jvm_heap":1536*MIB}, {"cpu_percent":101},
])
def test_bad_profiles(kw):
    with pytest.raises(ValueError):
        BuildProfile(**kw)

@pytest.mark.parametrize("kw", [
    {"available":0}, {"swap_free":0}, {"memory_psi":float("nan")},
    {"io_psi":6}, {"controllers":frozenset(("cpu","memory","pids"))},
    {"filesystems":{}}, {"backup_clear_until":None},
    {"backup_clear_until":datetime(2026,1,1)},
])
def test_fail_closed(kw):
    assert assess(BuildProfile(), replace(good(), **kw))

def test_short_backup_window():
    s=good()
    assert "backup window" in assess(BuildProfile(), replace(s, backup_clear_until=s.now+timedelta(minutes=1)))

@pytest.mark.parametrize("fs", [Filesystem(2, 1, 20000), Filesystem(2, GIB, 1)])
def test_separate_tmp_filesystem(fs):
    s=good()
    assert assess(BuildProfile(), replace(s, filesystems={**s.filesystems,"tmp":fs}))

def test_project_floor_even_on_shared_device():
    s=good()
    assert assess(BuildProfile(), replace(s, filesystems={**s.filesystems,"project":Filesystem(1,9*GIB,20000)}))
