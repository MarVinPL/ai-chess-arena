"""Read-only resource policy for the local Android build launcher."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
import os
import json
import argparse

GIB = 1024**3
MIB = 1024**2
REQUIRED_CONTROLLERS = frozenset({"cpu", "memory", "io", "pids"})


@dataclass(frozen=True)
class Profile:
    disk_min: int = 10 * GIB
    emergency_disk: int = 3 * GIB
    tmp_min: int = GIB
    available_ram: int = 2560 * MIB
    free_swap: int = 2 * GIB
    cpu_percent: int = 100
    memory_high: int = 1536 * MIB
    memory_max: int = 2 * GIB
    swap_max: int = 1536 * MIB
    io_weight: int = 25
    tasks_max: int = 256
    runtime_seconds: int = 7200
    psi_max: float = 1.0
    cpu_min: int = 2
    load_max: float = 1.0

    def __post_init__(self):
        for name, value in vars(self).items():
            if name in {"psi_max", "load_max"}:
                if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 100:
                    raise ValueError(name)
            elif type(value) is not int or value <= 0:
                raise ValueError(name)
        if not (self.disk_min >= 10 * GIB > self.emergency_disk >= 3 * GIB
                and self.memory_high <= self.memory_max <= 2 * GIB
                and self.available_ram >= self.memory_max + 512 * MIB
                and GIB <= self.tmp_min < self.disk_min
                and self.cpu_min >= 2
                and self.swap_max <= 1536 * MIB
                and self.free_swap >= self.swap_max + 512 * MIB
                and self.cpu_percent <= 100 and self.io_weight <= 25
                and self.tasks_max <= 256 and self.psi_max <= 1.0
                and self.load_max <= 1.0
                and self.runtime_seconds <= 7200):
            raise ValueError("unsafe resource profile")


@dataclass(frozen=True)
class Filesystem:
    device: int
    available: int
    inodes: int
    required: int


@dataclass(frozen=True)
class Snapshot:
    available_ram: int
    free_swap: int
    controllers: frozenset[str]
    unified: bool
    memory_psi: float
    io_psi: float
    filesystems: tuple[Filesystem, ...]
    backup_safe_until: datetime | None
    cpu_count: int = 0
    load_one: float = float('inf')
    cpu_psi: float = float('inf')


def filesystem_failures(profile, filesystems, *, emergency=False):
    """Deduplicate devices and apply primary or auxiliary capacity floors."""
    failures = []
    grouped = {}
    if not isinstance(filesystems, (tuple, list)) or not filesystems:
        return ("filesystems_unknown",)
    for fs in filesystems:
        if (not isinstance(fs, Filesystem) or
                any(type(x) is not int or x < 0 for x in vars(fs).values()) or
                fs.required not in {profile.disk_min, profile.tmp_min}):
            failures.append("filesystem_invalid")
            continue
        old = grouped.get(fs.device, fs)
        grouped[fs.device] = Filesystem(fs.device, min(fs.available, old.available),
                                       min(fs.inodes, old.inodes), max(fs.required, old.required))
    if not any(fs.required == profile.disk_min for fs in grouped.values()):
        failures.append("project_filesystem_unknown")
    for fs in grouped.values():
        floor = fs.required
        if emergency:
            floor = profile.emergency_disk if fs.required == profile.disk_min else 512 * MIB
        if fs.available < floor or fs.inodes < 1024:
            failures.append(f"filesystem:{fs.device}")
    return tuple(failures)


def evaluate(profile: Profile, snapshot: Snapshot, now: datetime) -> tuple[str, ...]:
    """Return all refusal reasons. No side effects or launch authorization."""
    failures = []
    if snapshot.unified is not True or not REQUIRED_CONTROLLERS <= snapshot.controllers:
        failures.append("cgroup_controllers")
    for value, minimum, name in (
        (snapshot.available_ram, profile.available_ram, "ram"),
        (snapshot.free_swap, profile.free_swap, "swap"),
    ):
        if type(value) is not int or value < minimum:
            failures.append(name)
    for value, name in ((snapshot.memory_psi, "memory_psi"), (snapshot.io_psi, "io_psi"), (snapshot.cpu_psi, "cpu_psi")):
        if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= profile.psi_max:
            failures.append(name)
    if type(snapshot.cpu_count) is not int or snapshot.cpu_count < profile.cpu_min:
        failures.append("cpu")
    if (type(snapshot.load_one) not in (int, float)
            or not isfinite(snapshot.load_one) or not 0 <= snapshot.load_one <= profile.load_max):
        failures.append("load")
    failures.extend(filesystem_failures(profile, snapshot.filesystems))
    until = snapshot.backup_safe_until
    if (not isinstance(now, datetime) or not isinstance(until, datetime)
            or now.tzinfo is None or now.utcoffset() is None or until is None
            or until.tzinfo is None or until.utcoffset() is None
            or until < now + timedelta(seconds=profile.runtime_seconds + 20)):
        failures.append("backup_window")
    return tuple(failures)


# These are minimum free-space floors, not predicted byte allocations.
# The same filesystem is checked once at its strictest floor; no double counting.
WRITE_ROOTS = frozenset({
    "worktree", "sdk", "gradle", "cargo", "npm", "rustup",
    "android_home", "tmp", "logs", "target",
})


def _meminfo(path: Path) -> dict[str, int]:
    result = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.partition(":")
        if sep and key in {"MemAvailable", "SwapFree"}:
            fields = value.split()
            if key in result or len(fields) != 2 or fields[1] != "kB":
                raise ValueError("invalid meminfo")
            result[key] = int(fields[0]) * 1024
    if set(result) != {"MemAvailable", "SwapFree"} or min(result.values()) < 0:
        raise ValueError("missing memory data")
    return result


def _psi(path: Path) -> float:
    # "some" measures the proportion of time at least one task was stalled.
    lines = [line.split() for line in path.read_text().splitlines() if line.startswith("some ")]
    if len(lines) != 1:
        raise ValueError("missing PSI some")
    fields = [x.partition("=")[2] for x in lines[0][1:] if x.startswith("avg10=")]
    if len(fields) != 1:
        raise ValueError("missing PSI avg10")
    value = float(fields[0])
    if not isfinite(value) or not 0 <= value <= 100:
        raise ValueError("invalid PSI")
    return value


def collect(profile: Profile, paths: dict[str, str], backup_safe_until: datetime | None,
            *, proc: Path = Path("/proc"), cgroup: Path = Path("/sys/fs/cgroup"),
            slice_name: str = "system.slice") -> Snapshot:
    """Collect live host data; unavailable or malformed inputs raise and deny start.

    Paths must name existing directories. The later launcher must bind these
    exact roots and recheck effective unit properties before executing a build.
    """
    if set(paths) != WRITE_ROOTS or slice_name != "system.slice":
        raise ValueError("incomplete or unsupported write roots/slice")
    mem = _meminfo(proc / "meminfo")
    membership = (proc / "self/cgroup").read_text().splitlines()
    unified = len(membership) == 1 and membership[0].startswith("0::/")
    root = frozenset((cgroup / "cgroup.controllers").read_text().split())
    parent = frozenset((cgroup / "cgroup.subtree_control").read_text().split())
    target = frozenset((cgroup / slice_name / "cgroup.controllers").read_text().split())
    filesystems = []
    for name, value in sorted(paths.items()):
        path = Path(value)
        if not path.is_absolute():
            raise ValueError("write root must be absolute")
        path = path.resolve(strict=True)
        if not path.is_dir():
            raise ValueError("write root is not a directory")
        st = path.stat()
        vfs = os.statvfs(path)
        # Worktree floor includes the existing conservative 10 GiB gate.
        # All other roots have at least the configurable auxiliary floor.
        floor = profile.disk_min if name == "worktree" else profile.tmp_min
        filesystems.append(Filesystem(st.st_dev, vfs.f_bavail * vfs.f_frsize,
                                      vfs.f_favail, floor))
    return Snapshot(mem["MemAvailable"], mem["SwapFree"], root & parent & target,
                    unified, _psi(proc / "pressure/memory"), _psi(proc / "pressure/io"),
                    tuple(filesystems), backup_safe_until, len(os.sched_getaffinity(0)),
                    float((proc / "loadavg").read_text().split()[0]),
                    _psi(proc / "pressure/cpu"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paths-json", required=True, help="JSON file of all named write roots")
    parser.add_argument("--profile-json", help="optional JSON resource profile")
    parser.add_argument("--backup-safe-until", help="explicit operator-confirmed end of backup-free window (ISO 8601 with offset)")
    args = parser.parse_args()
    try:
        profile = Profile(**json.loads(Path(args.profile_json).read_text())) if args.profile_json else Profile()
        paths = json.loads(Path(args.paths_json).read_text())
        until = datetime.fromisoformat(args.backup_safe_until) if args.backup_safe_until else None
        reasons = evaluate(profile, collect(profile, paths, until), datetime.now(timezone.utc))
    except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError) as exc:
        print(json.dumps({"allowed": False, "reasons": ["snapshot_unavailable"], "detail": str(exc)}))
        return 2
    print(json.dumps({"allowed": not reasons, "reasons": reasons}))
    return 3 if reasons else 0


if __name__ == "__main__":
    raise SystemExit(main())
