"""Fail-closed unit-side admission and watchdog primitives.

No build command is enabled until the trusted configuration handoff is tested.
"""
import math
from pathlib import Path
from build_systemd import verify_limits
from build_preflight import STOP_GRACE_SECONDS, filesystem_failures


def gate(profile, attempt, membership, root=Path("/sys/fs/cgroup")):
    from build_launcher import ATTEMPT
    if not ATTEMPT.fullmatch(attempt):
        raise ValueError("invalid attempt")
    expected = "/system.slice/arena-android-build-" + attempt + ".service"
    if membership.strip() != "0::" + expected:
        raise ValueError("wrong cgroup")
    verify_limits(profile, root / expected.lstrip("/"))


class Watchdog:
    """Pure decision engine; two consecutive pressure violations, hard disk/time."""
    def __init__(self, profile, start):
        self.profile, self.start, self.streak = profile, start, 0

    def check(self, *, now, filesystems, memory_psi, io_psi,
              available_ram, free_swap, oom_delta):
        if (type(now) not in (int, float) or not math.isfinite(now) or now < self.start
                or not filesystems):
            return "snapshot_unavailable"
        if any(type(x) is not int or x < 0 for x in
               (available_ram, free_swap, oom_delta)):
            return "snapshot_unavailable"
        if oom_delta:
            return "oom"
        if now - self.start >= self.profile.runtime_seconds - STOP_GRACE_SECONDS:
            return "timeout"
        failures = filesystem_failures(self.profile, filesystems, emergency=True)
        if failures:
            return "snapshot_unavailable" if any(not x.startswith("filesystem:") for x in failures) else "disk"
        if any(type(x) not in (int, float) or not math.isfinite(x) or not 0 <= x <= 100
               for x in (memory_psi, io_psi)):
            return "snapshot_unavailable"
        pressure = (max(memory_psi, io_psi) > self.profile.psi_max
                    or available_ram < 512 * 1024**2 or free_swap < 512 * 1024**2)
        self.streak = self.streak + 1 if pressure else 0
        return "pressure" if self.streak >= 2 else None


if __name__ == "__main__":
    raise SystemExit("Build entry disabled: trusted handoff not yet validated")
