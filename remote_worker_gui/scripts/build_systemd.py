"""Bounded systemd adapter; no service is installed or started on import."""
from pathlib import Path
import re
import subprocess
from build_launcher import ATTEMPT, unit_spec
from build_preflight import Profile

UNIT = re.compile(r"arena-android-build-([0-9a-f]{32})\.service")


def checked_unit(name):
    if not isinstance(name, str) or not UNIT.fullmatch(name):
        raise ValueError("invalid build unit")
    return name


def verify_limits(profile, directory):
    """Check kernel values, not just requested systemd properties."""
    def read(name):
        return (directory / name).read_text().strip()
    quota, period = map(int, read("cpu.max").split())
    if period <= 0 or quota <= 0 or quota * 100 != period * profile.cpu_percent:
        raise ValueError("cpu.max")
    for name, expected in {
        "memory.high": profile.memory_high, "memory.max": profile.memory_max,
        "memory.swap.max": profile.swap_max, "pids.max": profile.tasks_max,
    }.items():
        if read(name) != str(expected):
            raise ValueError(name)
    if read("io.weight").splitlines() != ["default " + str(profile.io_weight)]:
        raise ValueError("io.weight")
    if read("cgroup.type") != "domain":
        raise ValueError("cgroup.type")


class Backend:
    """Explicitly injected runner. Never grant arbitrary sudo or shell access."""
    def __init__(self, profile, worktree, sha, runner, cgroup_root=Path("/sys/fs/cgroup")):
        self.profile, self.worktree, self.sha = profile, worktree, sha
        self.runner, self.root = runner, cgroup_root

    def call(self, argv):
        result = self.runner(argv, timeout=30)
        if result.returncode:
            raise RuntimeError("systemd command failed")
        return result.stdout

    def show(self, unit):
        checked_unit(unit)
        fields = ("Id", "InvocationID", "ActiveState", "ControlGroup", "Result",
                  "ExecMainStatus", "User", "KillMode", "Delegate")
        raw = self.call(["/usr/bin/systemctl", "show", "--no-pager",
                         "--property=" + ",".join(fields), unit])
        data = {}
        for line in raw.splitlines():
            key, sep, value = line.partition("=")
            if not sep or key not in fields or key in data:
                raise ValueError("invalid systemd response")
            data[key] = value
        if set(data) != set(fields) or data["Id"] != unit:
            raise ValueError("incomplete unit identity")
        if not ATTEMPT.fullmatch(data["InvocationID"]):
            raise ValueError("missing invocation")
        if data["User"] != "debian" or data["KillMode"] != "control-group" or data["Delegate"] != "no":
            raise ValueError("unexpected unit policy")
        return data

    def inspect(self, unit):
        data = self.show(unit)
        cg = "/system.slice/" + unit
        if data["ControlGroup"] != cg:
            raise ValueError("unknown cgroup identity")
        directory = self.root / cg.lstrip("/")
        state = data["ActiveState"]
        if state not in {"active", "activating", "deactivating", "failed", "inactive"}:
            raise ValueError("unknown unit state")
        active = state in {"active", "activating", "deactivating"}
        # Missing cgroup is not proof of teardown.
        events = dict(line.split() for line in (directory / "cgroup.events").read_text().splitlines())
        empty = events["populated"] == "0"
        if events["populated"] not in {"0", "1"}:
            raise ValueError("invalid population")
        return dict(unit=unit, invocation=data["InvocationID"], active=active,
                    empty=empty, result=data["Result"], exit=int(data["ExecMainStatus"]))

    def start(self, spec):
        attempt = UNIT.fullmatch(checked_unit(spec.name)).group(1)
        if spec != unit_spec(self.profile, attempt, self.worktree, self.sha):
            raise ValueError("spec differs from policy")
        # Disabled until stage 5 validates the trusted entry/config binding.
        raise RuntimeError("live build backend not enabled")

    def stop(self, unit, invocation):
        data = self.show(unit)
        if data["InvocationID"] != invocation:
            raise ValueError("invocation mismatch")
        if data["ActiveState"] in {"active", "activating", "deactivating"}:
            self.call(["/usr/bin/systemctl", "stop", unit])
