"""Read-only admission policy for a local Android build; no process launch."""
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
import math
import os
import re

GIB = 1024**3
MIB = 1024**2
REQUIRED_CONTROLLERS = frozenset(("cpu", "memory", "io", "pids"))
REQUIRED_ROOTS = frozenset(("project", "sdk", "gradle", "cargo", "rustup", "npm", "tmp", "logs", "android_user"))

@dataclass(frozen=True)
class BuildProfile:
    cpu_percent: int = 100
    memory_high: int = 1536*MIB
    memory_max: int = 2*GIB
    swap_max: int = 1536*MIB
    io_weight: int = 25
    tasks_max: int = 256
    jobs: int = 1
    jvm_heap: int = 768*MIB
    jvm_metaspace: int = 384*MIB
    runtime_seconds: int = 7200
    host_available: int = 2560*MIB
    host_swap_free: int = 2*GIB
    project_free: int = 10*GIB
    other_fs_free: int = 512*MIB
    emergency_free: int = 3*GIB
    min_inodes: int = 10000
    psi_max_avg10: int = 5

    def __post_init__(self):
        if any(type(getattr(self, f.name)) is not int or getattr(self, f.name) <= 0 for f in fields(self)):
            raise ValueError("profile requires positive integers")
        if not (self.project_free >= 10*GIB and self.project_free > self.emergency_free >= 3*GIB
                and self.memory_high <= self.memory_max < self.host_available
                and self.jvm_heap + self.jvm_metaspace < self.memory_high
                and self.swap_max <= self.host_swap_free
                and 1 <= self.io_weight <= 10000 and self.cpu_percent <= 100
                and self.jobs == 1 and self.runtime_seconds <= 7200
                and self.psi_max_avg10 <= 100):
            raise ValueError("unsafe or inconsistent profile")

@dataclass(frozen=True)
class Filesystem:
    device: int
    free: int
    inodes: int

@dataclass(frozen=True)
class Snapshot:
    available: int
    swap_free: int
    memory_psi: float
    io_psi: float
    controllers: frozenset
    filesystems: dict
    now: datetime
    backup_clear_until: datetime

def assess(profile, snapshot):
    """Pure fail-closed check. Backup clearance is an explicit operator claim."""
    errors = []
    if type(snapshot.available) is not int or snapshot.available < profile.host_available:
        errors.append("host memory")
    if type(snapshot.swap_free) is not int or snapshot.swap_free < profile.host_swap_free:
        errors.append("host swap")
    for name in ("memory_psi", "io_psi"):
        value = getattr(snapshot, name)
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= profile.psi_max_avg10:
            errors.append(name)
    if not isinstance(snapshot.controllers, frozenset) or not REQUIRED_CONTROLLERS <= snapshot.controllers:
        errors.append("cgroup controllers")
    if not isinstance(snapshot.filesystems, dict):
        return errors + ["filesystem inventory"]
    if set(snapshot.filesystems) != REQUIRED_ROOTS:
        errors.append("filesystem inventory")
    budgets = {}
    for role, fs in snapshot.filesystems.items():
        if not isinstance(fs, Filesystem) or any(type(v) is not int or v < 0 for v in (fs.device, fs.free, fs.inodes)):
            errors.append("invalid filesystem")
            continue
        required = profile.project_free if role == "project" else profile.other_fs_free
        old = budgets.get(fs.device, (0, fs.free, fs.inodes))
        budgets[fs.device] = (max(old[0], required), min(old[1], fs.free), min(old[2], fs.inodes))
    for device, (required, free, inodes) in budgets.items():
        if free < required or inodes < profile.min_inodes:
            errors.append(f"filesystem {device}")
    try:
        if (snapshot.now.utcoffset() is None or snapshot.backup_clear_until.utcoffset() is None
                or snapshot.backup_clear_until < snapshot.now + timedelta(seconds=profile.runtime_seconds)):
            errors.append("backup window")
    except (AttributeError, TypeError, OverflowError):
        errors.append("backup window")
    return errors

def read_snapshot(roots, backup_clear_until, *, proc=Path("/proc"),
                  cgroup=Path("/sys/fs/cgroup/system.slice")):
    """Collect actual evidence; missing paths/fields raise instead of assuming zero."""
    mem = {}
    for line in (proc/"meminfo").read_text().splitlines():
        match = re.fullmatch(r"(MemAvailable|SwapFree):\s+(\d+) kB", line)
        if match:
            mem[match[1]] = int(match[2])*1024
    def pressure(name):
        lines = (proc/"pressure"/name).read_text().splitlines()
        values = []
        for kind in ("some", "full"):
            line = next(line for line in lines if line.startswith(kind+" "))
            values.append(float(next(x.split("=")[1] for x in line.split() if x.startswith("avg10="))))
        if not all(math.isfinite(x) and 0 <= x <= 100 for x in values):
            raise ValueError("invalid PSI")
        return max(values)
    controllers = frozenset((cgroup/"cgroup.controllers").read_text().split())
    filesystems = {}
    for role, path in roots.items():
        path = Path(path).resolve(strict=True)
        if not path.is_dir():
            raise ValueError("write root is not a directory")
        st, sv = path.stat(), os.statvfs(path)
        filesystems[role] = Filesystem(st.st_dev, sv.f_bavail*sv.f_frsize, sv.f_favail)
    return Snapshot(mem["MemAvailable"], mem["SwapFree"], pressure("memory"), pressure("io"),
                    controllers, filesystems, datetime.now(timezone.utc), backup_clear_until)
