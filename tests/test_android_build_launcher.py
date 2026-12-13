from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import pytest
from test_android_build_preflight import P, GOOD, NOW, DISK_BUDGETS
from build_launcher import Launcher, Store, unit_spec

SHA = "a"*40
INV = "b"*32

class Fake:
    def __init__(self):
        self.starts = []
        self.observation = {}
    def start(self, spec):
        self.starts.append(spec)
        return INV
    def cancel(self, unit, invocation):
        self.stop(unit, invocation)
    def inspect(self, unit):
        return self.observation

@pytest.fixture
def setup(tmp_path):
    tmp_path.chmod(0o700)
    backend = Fake()
    store = Store(tmp_path)
    launcher = Launcher(store, backend, lambda *args, **kwargs: GOOD, lambda: NOW, source_check=lambda *a: None)
    return launcher, store, backend, {"worktree":str(tmp_path)}

def test_spec(tmp_path):
    spec = unit_spec(P, "c"*32, tmp_path, SHA)
    props = dict(spec.properties)
    assert props["MemoryMax"] == str(P.memory_max)
    assert props["IOWeight"] == str(P.io_weight)
    assert props["KillMode"] == "control-group"
    assert props["User"] == "debian"
    assert props["Delegate"] == "no"

def test_durable_overlap_and_recovery(setup):
    launcher, store, backend, paths = setup
    record = launcher.reserve(P, paths, GOOD.backup, SHA)
    assert record["state"] == "RUNNING"
    other = Launcher(store, backend, lambda *a, **kw: GOOD, lambda: NOW, source_check=lambda *a: None)
    with pytest.raises(RuntimeError):
        other.reserve(P, paths, GOOD.backup, SHA)
    backend.observation = dict(unit=record["unit"], invocation=INV,
                               active=False, empty=True, result="success", exit=0)
    assert other.recover()["state"] == "SUCCESS"
    assert len(backend.starts) == 1

@pytest.mark.parametrize("changes", [{"invocation":"d"*32}, {"empty":False}, {"exit":1}])
def test_unknown_blocks(setup, changes):
    launcher, store, backend, paths = setup
    record = launcher.reserve(P, paths, GOOD.backup, SHA)
    backend.observation = dict(unit=record["unit"], invocation=INV,
                               active=False, empty=True, result="success", exit=0)
    backend.observation.update(changes)
    assert launcher.recover()["state"] == "UNKNOWN"
    with pytest.raises(RuntimeError):
        launcher.reserve(P, paths, GOOD.backup, SHA)

def test_collector_failure_denies(setup):
    launcher, store, backend, paths = setup
    def fail(*args, **kwargs):
        raise OSError("missing")
    launcher.collector = fail
    assert launcher.reserve(P, paths, None, SHA)["state"] == "PREFLIGHT_DENIED"
    assert not backend.starts


def test_stale_backup_denies_before_start(setup):
    launcher, _, backend, paths = setup
    stale = replace(GOOD.backup, checked_at=NOW - timedelta(minutes=6))

    def collector(profile, roots, backup, *, disk_budgets):
        assert (profile, roots, backup, disk_budgets) == (P, paths, stale, DISK_BUDGETS)
        return replace(GOOD, backup=backup)

    launcher.collector = collector
    record = launcher.reserve(P, paths, stale, SHA, disk_budgets=DISK_BUDGETS)
    assert record["state"] == "PREFLIGHT_DENIED"
    assert record["reasons"] == ["backup_window"]
    assert not backend.starts

def test_start_uncertainty_blocks(setup):
    launcher, store, backend, paths = setup
    backend.start = lambda spec: None
    assert launcher.reserve(P, paths, GOOD.backup, SHA)["state"] == "UNKNOWN"
    assert launcher.recover()["state"] == "UNKNOWN"

def test_source_mismatch_denies(setup):
    launcher, store, backend, paths = setup
    def fail(*args, **kwargs):
        raise ValueError("dirty")
    launcher.source_check = fail
    assert launcher.reserve(P, paths, GOOD.backup, SHA)["state"] == "PREFLIGHT_DENIED"
    assert not backend.starts

def test_attempt_history_survives_next_reservation(setup):
    launcher, store, backend, paths = setup
    first = launcher.reserve(P, paths, GOOD.backup, SHA)
    backend.observation = dict(unit=first["unit"], invocation=INV,
                               active=False, empty=True, result="success", exit=0)
    assert launcher.recover()["state"] == "SUCCESS"
    second = launcher.reserve(P, paths, GOOD.backup, SHA)
    assert first["attempt"] != second["attempt"]
    assert (store.directory / ("attempt-" + first["attempt"] + ".json")).exists()

def test_corrupt_status_blocks(setup):
    launcher, store, backend, paths = setup
    store.path.write_text("{")
    with pytest.raises(ValueError):
        launcher.reserve(P, paths, GOOD.backup, SHA)
    assert not backend.starts
