"""Local Android build coordination. No live privileged backend is enabled.

A backend must gate execution on effective cgroup verification; the next stage
supplies that gate and watchdog. This module never invokes systemd itself.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import fcntl
import json
import os
import re
import tempfile
import subprocess
import uuid

from build_preflight import STOP_GRACE_SECONDS, Profile, collect, evaluate

TERMINAL = frozenset({"SUCCESS", "FAILED", "CANCELLED", "OOM", "TIMEOUT",
                      "PREFLIGHT_DENIED"})
ATTEMPT = re.compile(r"[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class UnitSpec:
    name: str
    properties: tuple
    argv: tuple


def unit_spec(profile: Profile, attempt: str, worktree: Path, sha: str):
    if not ATTEMPT.fullmatch(attempt) or not SHA.fullmatch(sha):
        raise ValueError("invalid attempt or SHA")
    if not worktree.is_absolute() or worktree.resolve(strict=True) != worktree:
        raise ValueError("noncanonical worktree")
    # Reserved entry point; no live backend until the effective-limit gate exists.
    entry = worktree / "remote_worker_gui/scripts/build_unit_entry.py"
    return UnitSpec("arena-android-build-" + attempt + ".service", tuple({
        "Type": "exec", "Slice": "system.slice", "User": "debian",
        "Group": "debian", "WorkingDirectory": str(worktree),
        "NoNewPrivileges": "yes", "Delegate": "no",
        "ProtectControlGroups": "yes", "UMask": "0077",
        "CPUQuota": f"{profile.cpu_percent}%",
        "MemoryHigh": str(profile.memory_high), "MemoryMax": str(profile.memory_max),
        "MemorySwapMax": str(profile.swap_max), "IOWeight": str(profile.io_weight),
        "TasksMax": str(profile.tasks_max), "RuntimeMaxSec": str(profile.runtime_seconds),
        "TimeoutStopSec": str(STOP_GRACE_SECONDS), "KillMode": "control-group", "OOMPolicy": "stop",
        "Restart": "no", "Nice": "10",
    }.items()), ("/usr/bin/python3", str(entry), "--attempt", attempt, "--sha", sha))


class Store:
    """Single host-wide state directory, fixed by the trusted caller.

    An advisory lock serializes transactions; the durable active record, not
    the lifetime of the client process, prevents overlapping build attempts.
    """
    def __init__(self, directory: Path):
        self.directory = directory.resolve(strict=True)
        if not self.directory.is_dir() or self.directory.stat().st_mode & 0o077:
            raise ValueError("state directory must be private")
        self.path = self.directory / "active.json"

    def transaction(self, action):
        fd = os.open(self.directory / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return action()
        finally:
            os.close(fd)

    def read(self):
        try:
            with self.path.open() as stream:
                value = json.load(stream)
        except FileNotFoundError:
            return None
        if (not isinstance(value, dict) or not isinstance(value.get("attempt"), str)
                or not ATTEMPT.fullmatch(value["attempt"])):
            raise ValueError("invalid durable status")
        if value.get("unit") != "arena-android-build-" + value["attempt"] + ".service":
            raise ValueError("invalid unit binding")
        if (value.get("state") not in TERMINAL | {"RESERVED", "STARTING", "RUNNING", "STOPPING", "UNKNOWN"}
                or not isinstance(value.get("sha"), str) or not SHA.fullmatch(value["sha"])
                or (value.get("invocation") is not None
                    and (not isinstance(value["invocation"], str)
                         or not ATTEMPT.fullmatch(value["invocation"])))):
            raise ValueError("invalid state binding")
        return value

    def write(self, record):
        fd, name = tempfile.mkstemp(prefix=".state-", dir=self.directory)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(record, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            # Keep per-attempt status history outside the replaceable active slot.
            history = self.directory / ("attempt-" + record["attempt"] + ".json")
            hfd, hname = tempfile.mkstemp(prefix=".attempt-", dir=self.directory)
            try:
                with os.fdopen(hfd, "w") as stream:
                    json.dump(record, stream, sort_keys=True)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(hname, history)
            finally:
                if os.path.exists(hname):
                    os.unlink(hname)
            os.replace(name, self.path)
            dfd = os.open(self.directory, os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def verify_source(worktree: Path, sha: str):
    def git(*args):
        return subprocess.run(["git", "-C", str(worktree), *args],
                              check=True, capture_output=True, text=True,
                              timeout=10).stdout.strip()
    if (git("rev-parse", "--show-toplevel") != str(worktree)
            or git("rev-parse", "HEAD") != sha
            or git("status", "--porcelain", "--untracked-files=normal")):
        raise ValueError("source mismatch or dirty worktree")


class Launcher:
    """Backend contract is injectable; production launch remains disabled."""
    def __init__(self, store, backend, collector=collect, clock=None, source_check=None):
        self.store, self.backend, self.collector = store, backend, collector
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.source_check = source_check or verify_source

    def reserve(self, profile, paths, backup, sha, *, disk_budgets=None):
        def action():
            old = self.store.read()
            if old and old.get("state") not in TERMINAL:
                raise RuntimeError("unresolved build attempt")
            attempt = uuid.uuid4().hex
            spec = unit_spec(profile, attempt, Path(paths["worktree"]), sha)
            record = dict(attempt=attempt, unit=spec.name, sha=sha,
                          state="RESERVED", invocation=None, created_at=self.clock().isoformat())
            self.store.write(record)
            try:
                self.source_check(Path(paths["worktree"]), sha)
                snapshot = self.collector(profile, paths, backup, disk_budgets=disk_budgets)
                reasons = evaluate(profile, snapshot, self.clock())
            except Exception:
                reasons = ("snapshot_unavailable",)
            if reasons:
                record.update(state="PREFLIGHT_DENIED", reasons=list(reasons))
                self.store.write(record)
                return record
            record["state"] = "STARTING"
            self.store.write(record)
            try:
                invocation = self.backend.start(spec)
                if not isinstance(invocation, str) or not ATTEMPT.fullmatch(invocation):
                    raise ValueError("missing invocation identity")
            except Exception:
                record["state"] = "UNKNOWN"
            else:
                record.update(state="RUNNING", invocation=invocation)
            self.store.write(record)
            return record
        return self.store.transaction(action)

    def cancel(self, attempt):
        def action():
            record = self.store.read()
            if not record or record["attempt"] != attempt or record["state"] in TERMINAL:
                raise ValueError("wrong or terminal attempt")
            if not record.get("invocation"):
                raise RuntimeError("unconfirmed invocation")
            record.update(state="STOPPING", cancel_requested=True)
            self.store.write(record)
            try:
                self.backend.stop(record["unit"], record["invocation"])
            except Exception:
                record["state"] = "UNKNOWN"
                self.store.write(record)
            return record
        return self.store.transaction(action)

    def recover(self):
        def action():
            record = self.store.read()
            if not record or record["state"] in TERMINAL:
                return record
            try:
                observation = self.backend.inspect(record["unit"])
                exact = (record["invocation"] is not None
                         and observation["invocation"] == record["invocation"]
                         and observation["unit"] == record["unit"])
                if exact and observation["active"] is True:
                    record["state"] = "STOPPING" if record.get("cancel_requested") else "RUNNING"
                elif exact and observation["active"] is False and observation["empty"] is True:
                    result, code = observation["result"], observation["exit"]
                    state = (
                        "SUCCESS" if result == "success" and type(code) is int and code == 0
                        else {"oom-kill": "OOM", "timeout": "TIMEOUT",
                              "signal": "FAILED", "exit-code": "FAILED"}.get(result, "UNKNOWN"))
                    if result == "signal" and record.get("cancel_requested") is True and type(code) is int and code in (9, 15):
                        state = "CANCELLED"
                    record.update(state=state, result=result, exit=code)
                    if state in TERMINAL:
                        record["finished_at"] = self.clock().isoformat()
                else:
                    record["state"] = "UNKNOWN"
            except Exception:
                record["state"] = "UNKNOWN"
            self.store.write(record)
            return record
        return self.store.transaction(action)
