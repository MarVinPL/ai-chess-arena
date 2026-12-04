"""Bounded systemd adapter; no service is installed or started on import."""
from pathlib import Path
import re
import os
import stat
import subprocess
from hashlib import sha256
from build_handoff import Handoff
from build_admission import identity
from build_launcher import ATTEMPT, unit_spec

UNIT = re.compile(r"arena-android-build-([0-9a-f]{32})\.service")


def checked_unit(name):
    if not isinstance(name, str) or not UNIT.fullmatch(name):
        raise ValueError("invalid build unit")
    return name


def trusted_entry():
    """The already reviewed administrator launcher tree supplies unit code."""
    entry = Path(__file__).absolute().with_name("build_unit_entry.py")
    if entry.resolve(strict=True) != entry:
        raise ValueError("Noncanonical controller entry")
    for parent in entry.parents:
        st = parent.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid != 0
                or st.st_gid != 0 or st.st_mode & 0o022):
            raise ValueError("Unprotected controller directory")
    verify_controller_sources(entry.parent)
    return entry


def verify_controller_sources(directory):
    """Include every project-local import in the existing protected inventory."""
    for name in ("build_unit_entry.py","build_launcher.py","build_admission.py",
                 "build_handoff.py","build_preflight.py","build_systemd.py","build_storage.py",
                 "android-build-guard.py"):
        st = (directory/name).lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0
                or st.st_gid != 0 or st.st_mode & 0o022 or st.st_nlink != 1):
            raise ValueError("Unprotected controller source")
    if os.path.lexists(directory/"__pycache__"):
        raise ValueError("Controller bytecode cache requires review")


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


def verify_storage_policy(raw, paths, *, data=True):
    """Effective systemd properties must match the exact bound storage roots."""
    policy = {}
    for line in raw.splitlines():
        key, sep, value = line.partition("=")
        if not sep or key in policy:
            raise ValueError("ambiguous storage unit policy")
        policy[key] = value
    if (set(policy) != {"RequiresMountsFor", "ProtectSystem", "ReadWritePaths"}
            or (data and "/data" not in policy["RequiresMountsFor"].split())
            or policy["ProtectSystem"] != "strict"
            or set(policy["ReadWritePaths"].split()) != set(paths.values())):
        raise ValueError("effective storage unit policy mismatch")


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
        # The former unshared production path is disabled. Fake backends
        # can still exercise the legacy local contract in unit tests.
        if self.store is None:
            raise RuntimeError("build credential store is required")
        raise ValueError("Shared admission required; direct start refused")

    def start_parked(self, spec):
        attempt = UNIT.fullmatch(checked_unit(spec.name)).group(1)
        if self.store is None:
            raise RuntimeError("build credential store is required")
        credential = self.store.credential_path(attempt)
        data = credential.read_bytes()
        digest = sha256(data).hexdigest()
        handoff = Handoff.decode(data, attempt, self.sha, digest)
        handoff.require_bound_storage()
        handoff.check_storage(host=True)
        if spec != unit_spec(self.profile, attempt, self.worktree, self.sha,
                             handoff=handoff, credential=credential):
            raise ValueError("spec differs from policy")
        if spec.argv[4] != str(trusted_entry()):
            raise ValueError("Unexpected trusted controller entry")
        # Caller holds the existing local transaction. No authority RPC here.
        record = self.store.read()
        if (not record or record["attempt"] != attempt or record["unit"] != spec.name
                or record["state"] != "STARTING" or record["handoff"] != digest):
            raise ValueError("No exact parked launch intent")
        shared = record.get("shared_admission", {})
        lease = shared.get("lease") or {}
        if (shared.get("phase") != "ACTIVE"
                or shared.get("identity") != identity(handoff,attempt,self.sha)
                or shared.get("pending",{}).get("inflight") is not False
                or shared["pending"]["operation"] != "checkpoint"
                or lease.get("state") != "RESERVED" or lease.get("revision",0) < 2):
            raise ValueError("No exact reserved checkpoint")
        argv = ["/usr/bin/systemd-run", "--no-ask-password", "--expand-environment=no",
                "--unit=" + spec.name, "--description=" + dict(spec.properties)["Description"]]
        argv.extend("--property=" + key + "=" + value
                    for key, value in spec.properties if key != "Description")
        self.call([*argv, "--", *spec.argv,
                   "--reservation-id", lease["reservation_id"],
                   "--generation", str(lease["fencing_generation"]),
                   "--reserved-revision", str(lease["revision"])])
        if handoff.storage is not None:
            raw = self.call(["/usr/bin/systemctl", "show", "--no-pager",
                             "--property=RequiresMountsFor,ProtectSystem,ReadWritePaths", spec.name])
            verify_storage_policy(raw, handoff.paths, data=handoff.storage["kind"] == "data-v1")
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
