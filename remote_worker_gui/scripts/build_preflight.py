"""Read-only resource policy for the local Android build launcher."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import json
import argparse

GIB = 1024**3
MIB = 1024**2
# Single source of shared admission policy, consumed by the existing adapter
# and the additional-disk profile's per-device checks.
SHARED_MAX_BUDGET = 5 * GIB
SHARED_RESERVE = 6 * GIB
SHARED_INODE_RESERVE = 200000
SHARED_INODE_BUDGET = 150000
STOP_GRACE_SECONDS = 20
BACKUP_MAX_AGE = timedelta(minutes=5)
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
    workers: int = 1
    jvm_heap: int = 768 * MIB
    jvm_metaspace: int = 384 * MIB
    emergency_tmp: int = 512 * MIB

    def __post_init__(self):
        for name, value in vars(self).items():
            if name in {"psi_max", "load_max"}:
                if type(value) not in (int, float) or not 0 <= value <= 1:
                    raise ValueError(name)
            elif type(value) is not int or value < 0 or (name != "swap_max" and value == 0):
                raise ValueError(name)
        if not (10 * GIB <= self.disk_min <= 1024 * GIB
                and 3 * GIB <= self.emergency_disk < 10 * GIB
                and GIB <= self.tmp_min < self.disk_min
                and 512 * MIB <= self.emergency_tmp < self.tmp_min
                and 128 * MIB <= self.jvm_heap <= 768 * MIB
                and 64 * MIB <= self.jvm_metaspace <= 384 * MIB
                and self.jvm_heap + self.jvm_metaspace < self.memory_high
                and 256 * MIB <= self.memory_high <= min(self.memory_max, 1536 * MIB)
                and self.memory_max <= 2 * GIB
                and max(2560 * MIB, self.memory_max + 512 * MIB)
                <= self.available_ram <= 1024 * GIB
                and self.cpu_min >= 2
                and self.swap_max <= 1536 * MIB
                and max(2 * GIB, self.swap_max + 512 * MIB) <= self.free_swap <= 1024 * GIB
                and self.cpu_percent <= 100 and self.io_weight <= 25
                and self.tasks_max <= 256 and self.workers == 1
                and self.runtime_seconds <= 7200):
            raise ValueError("unsafe resource profile")


@dataclass(frozen=True)
class Filesystem:
    device: int
    available: int
    inodes: int
    required: int
    primary: bool
    budget: int


@dataclass(frozen=True)
class BackupClearance:
    checked_at: datetime
    clear_until: datetime
    confirmed: bool

    @classmethod
    def from_operator(cls, checked_at: str, clear_until: str):
        return cls(datetime.fromisoformat(checked_at), datetime.fromisoformat(clear_until), True)

    def covers(self, now: datetime, runtime_seconds: int) -> bool:
        times = (now, self.checked_at, self.clear_until)
        return (self.confirmed is True
                and all(isinstance(value, datetime) and value.utcoffset() is not None
                        for value in times)
                and timedelta(0) <= now - self.checked_at <= BACKUP_MAX_AGE
                and self.clear_until - now >= timedelta(seconds=runtime_seconds + STOP_GRACE_SECONDS))


@dataclass(frozen=True)
class Snapshot:
    available_ram: int
    free_swap: int
    controllers: frozenset[str]
    unified: bool
    memory_psi: float
    io_psi: float
    filesystems: tuple[Filesystem, ...]
    backup: BackupClearance | None
    cpu_count: int = 0
    load_one: float = float('inf')
    cpu_psi: float = float('inf')
    memory_psi_full: float = float('inf')
    io_psi_full: float = float('inf')


def filesystem_failures(profile, filesystems, *, emergency=False):
    """Apply floors and account for all write reservations on each device."""
    failures = []
    grouped = {}
    if not isinstance(filesystems, (tuple, list)) or not filesystems:
        return ("filesystems_unknown",)
    for fs in filesystems:
        if (not isinstance(fs, Filesystem) or type(fs.primary) is not bool
                or any(type(x) is not int or x < 0
                       for x in (fs.device, fs.available, fs.inodes, fs.required, fs.budget))
                or fs.budget == 0
                or fs.required < (profile.disk_min if fs.primary else profile.tmp_min)):
            failures.append("filesystem_invalid")
            continue
        old = grouped.get(fs.device)
        grouped[fs.device] = fs if old is None else Filesystem(
            fs.device, min(fs.available, old.available), min(fs.inodes, old.inodes),
            max(fs.required, old.required), fs.primary or old.primary, fs.budget + old.budget,
        )
    if sum(fs.primary for fs in grouped.values()) != 1:
        failures.append("project_filesystem_unknown")
    for fs in grouped.values():
        reserve = profile.emergency_disk if fs.primary else profile.emergency_tmp
        floor = reserve if emergency else max(fs.required, fs.budget + reserve)
        if fs.available < floor or fs.inodes < 1024:
            failures.append(f"filesystem:{fs.device}")
    return tuple(failures)


def evaluate(profile: Profile, snapshot: Snapshot, now: datetime) -> tuple[str, ...]:
    """Return all refusal reasons. No side effects or launch authorization."""
    failures = []
    if (snapshot.unified is not True or not isinstance(snapshot.controllers, frozenset)
            or not REQUIRED_CONTROLLERS <= snapshot.controllers):
        failures.append("cgroup_controllers")
    for value, minimum, name in (
        (snapshot.available_ram, profile.available_ram, "ram"),
        (snapshot.free_swap, profile.free_swap, "swap"),
    ):
        if type(value) is not int or value < minimum:
            failures.append(name)
    for name in ("memory_psi", "memory_psi_full", "io_psi", "io_psi_full", "cpu_psi"):
        value = getattr(snapshot, name)
        if type(value) not in (int, float) or not 0 <= value <= profile.psi_max:
            failures.append(name)
    if type(snapshot.cpu_count) is not int or snapshot.cpu_count < profile.cpu_min:
        failures.append("cpu")
    if (type(snapshot.load_one) not in (int, float)
            or not 0 <= snapshot.load_one <= profile.load_max):
        failures.append("load")
    failures.extend(filesystem_failures(profile, snapshot.filesystems))
    if (not isinstance(snapshot.backup, BackupClearance)
            or not snapshot.backup.covers(now, profile.runtime_seconds)):
        failures.append("backup_window")
    return tuple(failures)


# Every root needs a byte budget even when multiple roots share a device.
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


def _psi(path: Path, *levels: str) -> tuple[float, ...]:
    lines = [line.split() for line in path.read_text().splitlines() if line.strip()]
    values = []
    for level in levels:
        matching = [line for line in lines if line[0] == level]
        if len(matching) != 1:
            raise ValueError(f"missing or duplicate PSI {level}")
        fields = [word.partition("=")[2] for word in matching[0][1:] if word.startswith("avg10=")]
        if len(fields) != 1:
            raise ValueError("missing or duplicate PSI avg10")
        value = float(fields[0])
        if not 0 <= value <= 100:
            raise ValueError("invalid PSI")
        values.append(value)
    return tuple(values)


def collect(profile: Profile, paths: dict[str, str], backup: BackupClearance | None,
            *, disk_budgets: dict[str, int] | None,
            proc: Path = Path("/proc"), cgroup: Path = Path("/sys/fs/cgroup"),
            slice_name: str = "system.slice") -> Snapshot:
    """Collect live host data; unavailable or malformed inputs raise and deny start.

    Paths must name existing directories. The later launcher must bind these
    exact roots and recheck effective unit properties before executing a build.
    """
    if not isinstance(paths, dict) or set(paths) != WRITE_ROOTS or slice_name != "system.slice":
        raise ValueError("incomplete or unsupported write roots/slice")
    if (not isinstance(disk_budgets, dict) or set(disk_budgets) != WRITE_ROOTS
            or any(type(value) is not int or value <= 0 for value in disk_budgets.values())):
        raise ValueError("each build write root needs a positive byte budget")
    mem = _meminfo(proc / "meminfo")
    membership = (proc / "self/cgroup").read_text().splitlines()
    unified = len(membership) == 1 and membership[0].startswith("0::/")
    # systemd can enable available controllers when it creates the service.
    # The entry checks the actual limits before running any build command.
    controllers = frozenset((cgroup / "cgroup.controllers").read_text().split())
    (cgroup / slice_name / "cgroup.controllers").stat()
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
        primary = name == "worktree"
        floor = profile.disk_min if primary else profile.tmp_min
        filesystems.append(Filesystem(st.st_dev, vfs.f_bavail * vfs.f_frsize,
                                      vfs.f_favail, floor, primary, disk_budgets[name]))
    memory_some, memory_full = _psi(proc / "pressure/memory", "some", "full")
    io_some, io_full = _psi(proc / "pressure/io", "some", "full")
    (cpu_some,) = _psi(proc / "pressure/cpu", "some")
    return Snapshot(
        available_ram=mem["MemAvailable"], free_swap=mem["SwapFree"],
        controllers=controllers, unified=unified, memory_psi=memory_some,
        io_psi=io_some, filesystems=tuple(filesystems), backup=backup,
        cpu_count=len(os.sched_getaffinity(0)),
        load_one=float((proc / "loadavg").read_text().split()[0]),
        cpu_psi=cpu_some, memory_psi_full=memory_full, io_psi_full=io_full,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paths-json", required=True, help="JSON file of all named write roots")
    parser.add_argument("--disk-budgets-json", type=Path, help="JSON mapping of all write roots to byte budgets")
    parser.add_argument("--profile-json", help="optional JSON resource profile")
    parser.add_argument("--backup-checked-at", help="time the operator checked the OVH window (ISO 8601 with offset)")
    parser.add_argument("--backup-safe-until", help="operator-confirmed end of backup-free window (ISO 8601 with offset)")
    args = parser.parse_args()
    try:
        profile = Profile(**json.loads(Path(args.profile_json).read_text())) if args.profile_json else Profile()
        paths = json.loads(Path(args.paths_json).read_text())
        budgets = json.loads(args.disk_budgets_json.read_text()) if args.disk_budgets_json else None
        backup = (BackupClearance.from_operator(args.backup_checked_at, args.backup_safe_until)
                  if args.backup_checked_at and args.backup_safe_until else None)
        snapshot = collect(profile, paths, backup, disk_budgets=budgets)
        reasons = evaluate(profile, snapshot, datetime.now(timezone.utc))
    except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError) as exc:
        print(json.dumps({"allowed": False, "reasons": ["snapshot_unavailable"], "detail": str(exc)}))
        return 2
    print(json.dumps({"allowed": not reasons, "reasons": reasons}))
    return 3 if reasons else 0


if __name__ == "__main__":
    raise SystemExit(main())
