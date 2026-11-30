"""Bounded systemd adapter; no service is installed or started on import."""
from pathlib import Path
import re
import subprocess
from hashlib import sha256
from build_handoff import Handoff
from build_launcher import ATTEMPT, unit_spec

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


ACTIVE = {"active", "activating", "deactivating"}


def run_system_command(argv, timeout):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                          env={"PATH": "/usr/bin:/bin", "LANG": "C"},
                          stdin=subprocess.DEVNULL)


class Backend:
    """Only the reserved service, its credential, and bounded manager operations."""
    def __init__(self, profile=None, worktree=None, sha=None, runner=run_system_command,
                 cgroup_root=Path("/sys/fs/cgroup"), *, store=None):
        self.profile, self.worktree, self.sha = profile, worktree, sha
        self.runner, self.root, self.store = runner, cgroup_root, store

    def call(self, argv, timeout=30):
        result = self.runner(argv, timeout=timeout)
        if result.returncode:
            raise RuntimeError("systemd command failed")
        return result.stdout

    def show(self, unit):
        checked_unit(unit)
        fields = ("Id", "InvocationID", "ActiveState", "SubState", "ControlGroup",
                  "LoadState", "Transient", "Description", "Result", "ExecMainCode",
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
        if (data["LoadState"], data["ActiveState"], data["SubState"], data["ControlGroup"],
                data["InvocationID"]) == ("not-found", "inactive", "dead", "", ""):
            return None
        if data["LoadState"] != "loaded":
            raise ValueError("invalid unit properties")
        if not ATTEMPT.fullmatch(data["InvocationID"]) or data["InvocationID"] == "0" * 32:
            raise ValueError("missing invocation")
        if (data["User"], data["KillMode"], data["Delegate"], data["Transient"]) != (
                "debian", "control-group", "no", "yes"):
            raise ValueError("unexpected unit policy")
        return data

    def population(self, unit):
        # An accessible cgroup v2 parent is required before ENOENT can prove
        # that the expected service cgroup is gone.
        parent = self.root / "system.slice"
        (parent / "cgroup.controllers").read_text()
        directory = parent / checked_unit(unit)
        try:
            events = (directory / "cgroup.events").read_text().splitlines()
        except FileNotFoundError:
            try:
                directory.stat()
            except FileNotFoundError:
                return None
            raise ValueError("existing cgroup without population evidence")
        populated = [line.split()[1:] for line in events
                     if line.split()[:1] == ["populated"]]
        if populated not in ([["0"]], [["1"]]):
            raise ValueError("invalid population")
        return populated == [["1"]]

    def inspect(self, unit):
        data = self.show(unit)
        populated = self.population(unit)
        if data is None:
            return dict(unit=unit, absent=populated is None)
        expected = "/system.slice/" + unit
        state, substate = data["ActiveState"], data["SubState"]
        if state not in ACTIVE | {"failed", "inactive"}:
            raise ValueError("unknown unit state")
        retained = state == "active" and substate == "exited"
        active = state in ACTIVE and not retained
        if data["ControlGroup"] != expected and (
                data["ControlGroup"] or active or populated is not None):
            raise ValueError("unknown cgroup identity")
        if active and (populated is None or data["ControlGroup"] != expected):
            raise ValueError("active unit without expected cgroup")
        return dict(unit=unit, invocation=data["InvocationID"], active=active,
                    empty=populated is not True, retained=retained,
                    binding=data["Description"], result=data["Result"],
                    exit=int(data["ExecMainStatus"]), exit_kind=int(data["ExecMainCode"]))

    def start(self, spec):
        attempt = UNIT.fullmatch(checked_unit(spec.name)).group(1)
        if self.store is None:
            raise RuntimeError("build credential store is required")
        credential = self.store.credential_path(attempt)
        data = credential.read_bytes()
        digest = sha256(data).hexdigest()
        handoff = Handoff.decode(data, attempt, self.sha, digest)
        if spec != unit_spec(self.profile, attempt, self.worktree, self.sha,
                             handoff=handoff, credential=credential):
            raise ValueError("spec differs from policy")
        argv = ["/usr/bin/systemd-run", "--no-ask-password", "--expand-environment=no",
                "--unit=" + spec.name, "--description=" + dict(spec.properties)["Description"]]
        argv.extend("--property=" + key + "=" + value
                    for key, value in spec.properties if key != "Description")
        self.call([*argv, "--", *spec.argv])
        observed = self.show(spec.name)
        if observed is None or observed["Description"] != "Arena Android build " + digest:
            raise ValueError("unconfirmed launch binding")
        return observed["InvocationID"]

    def stop(self, unit, invocation):
        data = self.show(unit)
        if data is None or data["InvocationID"] != invocation:
            raise ValueError("invocation mismatch")
        if data["ActiveState"] in ACTIVE:
            self.call(["/usr/bin/systemctl", "stop", unit], timeout=45)

    def cancel(self, unit, invocation):
        data = self.show(unit)
        if data is None or data["InvocationID"] != invocation:
            raise ValueError("invocation mismatch")
        if data["ActiveState"] == "active" and data["SubState"] == "running":
            # A nonzero main-process exit preserves the terminal result.
            # The service's KillMode takes care of the remaining processes.
            self.call(["/usr/bin/systemctl", "kill", "--kill-whom=main", "--signal=SIGUSR1", unit])
