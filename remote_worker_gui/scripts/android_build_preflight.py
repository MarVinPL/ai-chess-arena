"""Pure, fail-closed resource admission for the future guarded build launcher."""
from dataclasses import dataclass
from datetime import datetime, timezone
import math


@dataclass(frozen=True)
class Profile:
    disk_min: int = 10 * 1024**3
    memory_min: int = 2560 * 1024**2
    swap_min: int = 2048 * 1024**2
    memory_high: int = 1536 * 1024**2
    memory_max: int = 2048 * 1024**2
    swap_max: int = 1536 * 1024**2
    cpu_percent: int = 100
    io_weight: int = 25
    tasks_max: int = 256
    psi_max: float = 1.0
    runtime_seconds: int = 7200

    def __post_init__(self):
        for key in ("disk_min", "memory_min", "swap_min", "memory_high",
                    "memory_max", "swap_max", "cpu_percent", "io_weight",
                    "tasks_max", "runtime_seconds"):
            value = getattr(self, key)
            if type(value) is not int or value <= 0:
                raise ValueError(key)
        if (self.disk_min < 10 * 1024**3 or
                self.memory_high > self.memory_max or
                self.memory_max >= self.memory_min or
                self.swap_max > self.swap_min or
                self.cpu_percent > 100 or self.io_weight > 10000 or
                self.tasks_max > 256 or self.runtime_seconds > 7200):
            raise ValueError("unsafe profile")
        if (type(self.psi_max) not in (int, float) or
                not math.isfinite(self.psi_max) or not 0 <= self.psi_max <= 1):
            raise ValueError("psi_max")


def evaluate(profile, *, memory, swap, controllers, psi, filesystems,
             required_paths, backup_clear_until, now):
    """Return refusal reasons. All observations must be explicitly supplied.

    filesystems maps every required canonical write root to (device, free bytes,
    free inodes, reserved bytes). Reservations are summed per device.
    backup_clear_until is an operator-confirmed timezone-aware expiry, not a
    claim that the external backup provider was queried.
    """
    reasons = []
    for name, value, minimum in (("memory", memory, profile.memory_min),
                                  ("swap", swap, profile.swap_min)):
        if type(value) is not int or value < minimum:
            reasons.append(name)
    if not isinstance(controllers, (set, frozenset)) or not {
            "cpu", "memory", "io", "pids"}.issubset(controllers):
        reasons.append("controllers")
    for key in ("memory", "io", "cpu"):
        value = psi.get(key) if isinstance(psi, dict) else None
        if (type(value) not in (int, float) or not math.isfinite(value)
                or not 0 <= value <= profile.psi_max):
            reasons.append("psi:" + key)
    if (not isinstance(now, datetime) or now.utcoffset() is None or
            not isinstance(backup_clear_until, datetime) or
            backup_clear_until.utcoffset() is None or
            (backup_clear_until - now).total_seconds() < profile.runtime_seconds):
        reasons.append("backup_window")
    devices = {}
    if not required_paths or not isinstance(filesystems, dict):
        reasons.append("filesystems")
        return reasons
    for path in set(required_paths):
        item = filesystems.get(path)
        if (not isinstance(item, tuple) or len(item) != 4 or
                any(type(v) is not int or v < 0 for v in item)):
            reasons.append("filesystem:" + path)
            continue
        dev, free, inodes, budget = item
        old_free, old_inodes, old_budget = devices.get(dev, (free, inodes, 0))
        devices[dev] = (min(free, old_free), min(inodes, old_inodes),
                        old_budget + budget)
    for dev, (free, inodes, budget) in devices.items():
        if free < budget or inodes < 1024:
            reasons.append("capacity:" + str(dev))
    # Preserve the existing repository filesystem threshold independently
    # of reservations, including when several paths share the same device.
    root = filesystems.get("worktree")
    if not isinstance(root, tuple) or len(root) != 4 or type(root[1]) is not int or root[1] < profile.disk_min:
        reasons.append("worktree_disk")
    if "worktree" not in required_paths:
        reasons.append("worktree_required")
    return reasons
