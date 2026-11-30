"""Pure, fail-closed resource admission for local Android builds.

No build or systemd operation is performed here. The launcher must repeat
admission inside its unit and verify effective cgroup limits before spawning.
"""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import math

GIB = 1024 ** 3
MIB = 1024 ** 2

@dataclass(frozen=True)
class BuildProfile:
    cpu_percent: int = 100
    memory_high: int = 1536 * MIB
    memory_max: int = 2 * GIB
    swap_max: int = 1536 * MIB
    io_weight: int = 25
    tasks_max: int = 256
    runtime_seconds: int = 7200
    workers: int = 1
    jvm_heap: int = 768 * MIB
    jvm_metaspace: int = 384 * MIB
    disk_start: int = 10 * GIB
    disk_stop: int = 3 * GIB
    host_available: int = 2560 * MIB
    host_swap_free: int = 2 * GIB
    psi_max_avg10: float = 1.0

    def __post_init__(self):
        bounds = {
            "cpu_percent": (1, 100), "memory_high": (256*MIB, 1536*MIB),
            "memory_max": (256*MIB, 2*GIB), "swap_max": (0, 1536*MIB),
            "io_weight": (1, 25), "tasks_max": (1, 256),
            "runtime_seconds": (1, 7200), "workers": (1, 1),
            "jvm_heap": (128*MIB, 768*MIB), "jvm_metaspace": (64*MIB, 384*MIB),
            "disk_start": (10*GIB, 1024*GIB), "disk_stop": (3*GIB, 1024*GIB),
            "host_available": (2560*MIB, 1024*GIB),
            "host_swap_free": (2*GIB, 1024*GIB),
        }
        for name, (lo, hi) in bounds.items():
            value = getattr(self, name)
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(name)
        if not (self.jvm_heap + self.jvm_metaspace < self.memory_high
                <= self.memory_max < self.host_available
                and self.disk_stop < self.disk_start):
            raise ValueError("inconsistent resource profile")
        if (type(self.psi_max_avg10) not in (int, float)
                or not math.isfinite(self.psi_max_avg10)
                or not 0 <= self.psi_max_avg10 <= 1):
            raise ValueError("psi_max_avg10")

@dataclass(frozen=True)
class Filesystem:
    device: int
    available: int
    free_inodes: int

@dataclass(frozen=True)
class WriteRoot:
    path: str
    filesystem: Filesystem
    budget: int

@dataclass(frozen=True)
class BackupClearance:
    checked_at: datetime
    clear_until: datetime
    confirmed: bool

@dataclass(frozen=True)
class Snapshot:
    prerequisites_ok: bool
    unified_cgroup: bool
    controllers: frozenset
    available_ram: int
    free_swap: int
    psi: dict
    roots: tuple
    backup: BackupClearance | None

REQUIRED_ROOTS = frozenset(("worktree", "sdk", "gradle", "cargo", "tmp", "logs"))
REQUIRED_CONTROLLERS = frozenset(("cpu", "memory", "io", "pids"))
REQUIRED_PSI = frozenset(("memory_some", "memory_full", "io_some", "io_full"))

def evaluate(profile: BuildProfile, snapshot: Snapshot, now: datetime) -> tuple[str, ...]:
    """Return all denial reasons; empty means admission, never authorization."""
    denied = []
    if snapshot.prerequisites_ok is not True:
        denied.append("prerequisites")
    if (snapshot.unified_cgroup is not True
            or not isinstance(snapshot.controllers, frozenset)
            or not REQUIRED_CONTROLLERS <= snapshot.controllers):
        denied.append("cgroup_controllers")
    for value, minimum, name in (
        (snapshot.available_ram, profile.host_available, "ram"),
        (snapshot.free_swap, profile.host_swap_free, "swap"),
    ):
        if type(value) is not int or value < minimum:
            denied.append(name)
    if not isinstance(snapshot.psi, dict) or any(
        type(snapshot.psi.get(key)) not in (int, float)
        or not math.isfinite(snapshot.psi[key])
        or not 0 <= snapshot.psi[key] <= profile.psi_max_avg10
        for key in REQUIRED_PSI
    ):
        denied.append("psi")
    devices = {}
    seen = set()
    for name, root in snapshot.roots:
        if name in seen or name not in REQUIRED_ROOTS:
            denied.append("root_identity")
        seen.add(name)
        f = root.filesystem
        if (not root.path.startswith("/") or type(root.budget) is not int
                or root.budget <= 0 or any(type(v) is not int or v < 0
                    for v in (f.device, f.available, f.free_inodes))):
            denied.append("filesystem_invalid")
            continue
        old, budget, primary = devices.get(f.device, (f, 0, False))
        # Same device measured repeatedly: retain the most conservative reading.
        merged = Filesystem(f.device, min(old.available, f.available),
                            min(old.free_inodes, f.free_inodes))
        devices[f.device] = merged, budget + root.budget, primary or name == "worktree"
    if seen != REQUIRED_ROOTS:
        denied.append("missing_roots")
    for device, (f, budget, primary) in devices.items():
        minimum = max(profile.disk_start if primary else 0,
                      budget + (profile.disk_stop if primary else 0))
        if f.available < minimum or f.free_inodes < 1024:
            denied.append(f"filesystem:{device}")
    b = snapshot.backup
    if (b is None or b.confirmed is not True or now.tzinfo is None
            or b.checked_at.tzinfo is None or b.clear_until.tzinfo is None
            or not timedelta(0) <= now - b.checked_at <= timedelta(minutes=5)
            or b.clear_until < now + timedelta(seconds=profile.runtime_seconds + 20)):
        denied.append("backup_clearance")
    return tuple(denied)
