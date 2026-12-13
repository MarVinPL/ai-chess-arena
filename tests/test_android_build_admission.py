"""Additional admission regressions from stage 2, on the shared policy."""
from dataclasses import replace
from datetime import timedelta
import pytest
from test_android_build_preflight import P, GOOD, NOW, evaluate, GIB, MIB, Filesystem

@pytest.mark.parametrize("changes,reason", [
    ({"cpu_psi": float("nan")}, "cpu_psi"),
    ({"cpu_psi": 1.1}, "cpu_psi"),
    ({"available_ram": None}, "ram"),
    ({"backup": replace(GOOD.backup, clear_until=NOW + timedelta(seconds=P.runtime_seconds))}, "backup_window"),
    ({"filesystems": GOOD.filesystems + (Filesystem(3, GIB, 500, 2*GIB, False, MIB),)}, "filesystem:3"),
])
def test_additional_refusals(changes, reason):
    assert reason in evaluate(P, replace(GOOD, **changes), NOW)

@pytest.mark.parametrize("changes", [
    {"cpu_percent":101}, {"memory_high":3*GIB}, {"runtime_seconds":7201},
    {"psi_max":float("nan")}, {"io_weight":26},
])
def test_profile_bounds(changes):
    with pytest.raises(ValueError):
        replace(P, **changes)
