"""Durable local coordination for Android builds."""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import fcntl
import json
import os
import pwd
import re
import tempfile
import subprocess
import uuid

from build_handoff import ATTEMPT, SHA, CREDENTIAL, Handoff
from build_storage import capacity_failures
from build_admission import Adapter, DIGEST, identity, resource_failures, validate_local
from build_preflight import STOP_GRACE_SECONDS, Profile, collect, evaluate

HANDOFF_DIGEST = re.compile(r"[0-9a-f]{64}")
WATCHDOG_EXITS = {70: "admission", 71: "pressure", 72: "disk", 73: "timeout",
                  74: "oom", 75: "snapshot_unavailable", 77: "storage_identity"}
TERMINAL = frozenset({"SUCCESS", "FAILED", "CANCELLED", "OOM", "TIMEOUT",
                      "PREFLIGHT_DENIED"})


@dataclass(frozen=True)
class UnitSpec:
    name: str
    properties: tuple
    argv: tuple


def unit_spec(profile: Profile, attempt: str, worktree: Path, sha: str, *,
              handoff=None, credential=None):
    if not ATTEMPT.fullmatch(attempt) or not SHA.fullmatch(sha):
        raise ValueError("invalid attempt or SHA")
    if not worktree.is_absolute() or worktree.resolve(strict=True) != worktree:
        raise ValueError("noncanonical worktree")
    # The administrator-reviewed controller, not mutable target source,
    # supplies the admission gate. Backend verifies its protected location.
    entry = Path(__file__).absolute().with_name("build_unit_entry.py")
    properties = {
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
    }
    argv = ("/usr/bin/python3", "-E", "-s", "-B", str(entry), "--attempt", attempt, "--sha", sha)
    if handoff is not None:
        digest = sha256(handoff.encode(attempt, sha)).hexdigest()
        properties.update({
            "Description": "Arena Android build " + digest,
            "LoadCredential": f"{CREDENTIAL}:{credential}",
            "RemainAfterExit": "yes", "CollectMode": "inactive",
            "ProtectSystem": "strict",
            "ReadWritePaths": " ".join(sorted(set(handoff.paths.values()))),
            "StandardInput": "null", "StandardOutput": "journal", "StandardError": "journal",
        })
        if handoff.storage is not None and handoff.storage.get("kind") == "data-v1":
            properties["RequiresMountsFor"] = "/data"
        argv += ("--digest", digest)
    return UnitSpec("arena-android-build-" + attempt + ".service", tuple(properties.items()), argv)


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
        handoff = value.get("handoff")
        if handoff is not None and (not isinstance(handoff, str) or not HANDOFF_DIGEST.fullmatch(handoff)):
            raise ValueError("invalid handoff binding")
        if "completion_pending" in value and (
                value["completion_pending"] is not True or not handoff or not value["invocation"]):
            raise ValueError("invalid completion evidence")
        if "shared_admission" in value:
            validate_local(value)
        return value

    def credential_path(self, attempt):
        if not ATTEMPT.fullmatch(attempt):
            raise ValueError("invalid attempt")
        return self.directory / ("config-" + attempt + ".json")

    def write_handoff(self, attempt, data):
        self._replace(self.credential_path(attempt), data)

    def write(self, record):
        data = json.dumps(record, sort_keys=True).encode()
        self._replace(self.directory / ("attempt-" + record["attempt"] + ".json"), data)
        self._replace(self.path, data)

    def _replace(self, destination, data):
        fd, name = tempfile.mkstemp(prefix=".write-", dir=self.directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, destination)
            dfd = os.open(self.directory, os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def verify_source(worktree: Path, sha: str):
    identity = {}
    if os.geteuid() == 0:
        account = pwd.getpwnam("debian")
        identity = dict(user=account.pw_uid, group=account.pw_gid, extra_groups=())

    def git(*args):
        return subprocess.run(["/usr/bin/git", "-c", "core.fsmonitor=false",
                               "-C", str(worktree), *args],
                              check=True, capture_output=True, text=True,
                              timeout=10, env={"PATH": "/usr/bin:/bin",
                                               "GIT_CONFIG_NOSYSTEM": "1",
                                               "GIT_CONFIG_GLOBAL": "/dev/null",
                                               "GIT_OPTIONAL_LOCKS": "0"},
                              **identity).stdout.strip()
    if (git("rev-parse", "--show-toplevel") != str(worktree)
            or git("rev-parse", "HEAD") != sha
            or git("status", "--porcelain", "--untracked-files=normal")):
        raise ValueError("source mismatch or dirty worktree")


class Launcher:
    """Serialize build admission, cancellation and recovery across client sessions."""
    def __init__(self, store, backend, collector=collect, clock=None, source_check=None):
        self.store, self.backend, self.collector = store, backend, collector
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.source_check = source_check or verify_source

    def _prepare(self, profile, paths, backup, sha, disk_budgets, handoff, shared=None):
        old = self.store.read()
        if old and (old.get("state") not in TERMINAL or
                    ("shared_admission" in old and old["shared_admission"]["phase"] not in {"DENIED", "RELEASED"})):
            raise RuntimeError("unresolved build attempt")
        attempt = uuid.uuid4().hex
        credential = self.store.credential_path(attempt)
        encoded = None
        if handoff is not None:
            if (profile, paths, disk_budgets, backup) != (
                    handoff.profile, handoff.paths, handoff.budgets, handoff.backup):
                raise ValueError("preflight and build configuration differ")
            encoded = handoff.encode(attempt, sha)
        spec = unit_spec(profile, attempt, Path(paths["worktree"]), sha,
                         handoff=handoff, credential=credential)
        record = dict(attempt=attempt, unit=spec.name, sha=sha,
                      state="RESERVED", invocation=None, created_at=self.clock().isoformat())
        if shared is not None:
            ident = identity(handoff, attempt, sha)
            if (ident["handoff_sha256"] != sha256(encoded).hexdigest()
                    or dict(spec.properties).get("Description") != "Arena Android build " + ident["handoff_sha256"]):
                raise ValueError("Shared handoff changed during preparation")
            record["handoff"] = ident["handoff_sha256"]
            record["shared_admission"] = dict(identity=ident, lease=None,
                                              pending=dict(id=shared.request_id(), operation="reserve", inflight=False, args={}),
                                              phase="PENDING")
        self.store.write(record)
        try:
            self.source_check(Path(paths["worktree"]), sha)
            snapshot = self.collector(profile, paths, backup, disk_budgets=disk_budgets)
            reasons = evaluate(profile, snapshot, self.clock())
            if handoff is not None:
                handoff.check_storage(host=True)
                reasons += capacity_failures(snapshot.filesystems)
            if shared is not None:
                reasons += resource_failures(profile, snapshot.filesystems)
                if sum(fs.budget for fs in snapshot.filesystems) != sum(disk_budgets.values()):
                    reasons += ("shared_plan_mismatch",)
        except Exception:
            reasons = ("snapshot_unavailable",)
        if reasons:
            record.update(state="PREFLIGHT_DENIED", reasons=list(dict.fromkeys(reasons)))
            if shared is not None:
                record["shared_admission"]["phase"] = "DENIED"
            self.store.write(record)
        return record, spec, encoded

    def _launch(self, record, spec, encoded, start):
        if encoded is not None:
            self.store.write_handoff(record["attempt"], encoded)
            record["handoff"] = sha256(encoded).hexdigest()
        record["state"] = "STARTING"
        self.store.write(record)
        try:
            invocation = start(spec)
            if not isinstance(invocation, str) or not ATTEMPT.fullmatch(invocation):
                raise ValueError("missing invocation identity")
        except Exception:
            record["state"] = "UNKNOWN"
        else:
            record.update(state="RUNNING", invocation=invocation)
        self.store.write(record)
        return record

    def reserve(self, profile, paths, backup, sha, *, disk_budgets=None, handoff=None):
        def action():
            record, spec, encoded = self._prepare(profile, paths, backup, sha, disk_budgets, handoff)
            if record["state"] != "RESERVED":
                return record
            return self._launch(record, spec, encoded, self.backend.start)
        return self.store.transaction(action)

    def _shared_update(self, expected, mutate):
        """Short local CAS; transport is never called while holding Store.lock."""
        def action():
            current = self.store.read()
            if current != expected:
                raise RuntimeError("local admission CAS mismatch")
            mutate(current)
            self.store.write(current)
            return current
        return self.store.transaction(action)

    def _shared_exchange(self, record, adapter, operation, **kwargs):
        shared = record["shared_admission"]
        if shared["pending"]["inflight"]:
            raise RuntimeError("unreconciled admission request")
        pending_id = shared["pending"]["id"] if operation == "reserve" else adapter.request_id()
        record = self._shared_update(record, lambda r: r["shared_admission"].update(
            pending=dict(id=pending_id, operation=operation, inflight=True, args=kwargs)))
        shared = record["shared_admission"]
        try:
            code, lease, replayed = adapter.request(operation, shared["identity"],
                pending_id, shared["lease"], **kwargs)
        except Exception:
            code, lease, replayed = "UNCERTAIN", None, False
        def apply(r):
            target = r["shared_admission"]
            # Keep uncertain request identity for explicit recovery.
            target["pending"]["inflight"] = code == "UNCERTAIN"
            if lease is not None:
                target["lease"] = lease
            if code == "OK" and not replayed:
                target["phase"] = "FINALIZING" if operation == "begin_finalize" else "ACTIVE"
            elif (operation == "reserve" and lease is None and not replayed and code in
                  {"BUSY", "HOLD", "CONSUMED", "INVALID_APPROVAL", "RESOURCE_DENIED", "OBSERVATION_UNKNOWN"}):
                target["phase"] = "DENIED"
                r.update(state="PREFLIGHT_DENIED", reasons=["shared_" + code.lower()])
            else:
                target["phase"] = "HOLD"
                if r["state"] not in TERMINAL:
                    r["state"] = "UNKNOWN"
        return self._shared_update(record, apply)

    def reserve_shared(self, profile, paths, backup, sha, *, disk_budgets, handoff, adapter):
        """Shared path: backend must park before executing any build phase.

        Durable local intent precedes the outer RPC (no heavy allocations).
        Outer lease acquired before the local launch transaction. No nested
        locks; unknown responses remain blocked for independent reconciliation.
        """
        if type(adapter) is not Adapter or not callable(getattr(self.backend, "start_parked", None)):
            raise ValueError("Shared adapter and parked backend required")
        record, spec, encoded = self.store.transaction(
            lambda: self._prepare(profile, paths, backup, sha, disk_budgets, handoff, adapter))
        if record["state"] != "RESERVED":
            return record
        record = self._shared_exchange(record, adapter, "reserve")
        if record["shared_admission"]["phase"] != "ACTIVE":
            return record
        record = self._shared_exchange(record, adapter, "checkpoint")
        if record["shared_admission"]["phase"] != "ACTIVE":
            return record
        def launch():
            if self.store.read() != record:
                raise RuntimeError("local admission CAS mismatch")
            try:
                handoff.check_storage(host=True)
                snap = self.collector(profile, paths, backup, disk_budgets=disk_budgets)
                if (evaluate(profile, snap, self.clock()) or capacity_failures(snap.filesystems)
                        or resource_failures(profile, snap.filesystems)
                        or sum(fs.budget for fs in snap.filesystems) != sum(disk_budgets.values())):
                    raise ValueError("pre-launch resources changed")
            except Exception:
                record.update(state="UNKNOWN")
                record["shared_admission"]["phase"] = "HOLD"
                self.store.write(record)
                return record
            return self._launch(record, spec, encoded, self.backend.start_parked)
        record = self.store.transaction(launch)
        if record["state"] != "RUNNING":
            return self._shared_update(record, lambda r: r["shared_admission"].update(phase="HOLD"))
        record = self._shared_exchange(record, adapter, "bind_started")
        if record["shared_admission"]["phase"] != "ACTIVE":
            # Never authorize compiler execution. Stop only the exact owned
            # parked unit using the existing cancellation contract.
            return self.cancel(record["attempt"])
        return record

    def shared_checkpoint(self, adapter, attempt):
        record = self.store.transaction(self.store.read)
        if (not record or record["attempt"] != attempt or record["state"] != "RUNNING"
                or record.get("shared_admission", {}).get("phase") != "ACTIVE"
                or record["shared_admission"]["pending"]["inflight"]
                or record["shared_admission"]["lease"]["state"] != "RUNNING"):
            return False
        result = self._shared_exchange(record, adapter, "checkpoint")
        return result["shared_admission"]["phase"] == "ACTIVE"

    def finalize_shared(self, adapter, attempt, evidence=None):
        """Report local result; only the external observer may release the slot."""
        if evidence is not None and (type(evidence) is not str or not DIGEST.fullmatch(evidence)):
            raise ValueError("Invalid evidence digest")
        record = self.store.transaction(self.store.read)
        if (not record or record["attempt"] != attempt or record["state"] not in TERMINAL
                or record.get("shared_admission", {}).get("phase") != "ACTIVE"):
            raise RuntimeError("shared finalization requires known local terminal result")
        credential = self.store.credential_path(attempt)
        try:
            if record.get("handoff"):
                Handoff.decode(credential.read_bytes(), attempt, record["sha"], record["handoff"]).check_storage(host=True)
        except (OSError, ValueError, TypeError, KeyError):
            return self._shared_update(record, lambda r: r["shared_admission"].update(phase="HOLD"))
        outcome = {"SUCCESS": "success", "CANCELLED": "cancelled",
                   "PREFLIGHT_DENIED": "blocked"}.get(record["state"], "failure")
        return self._shared_exchange(record, adapter, "begin_finalize", outcome=outcome, evidence=evidence)

    def reconcile_shared_release(self, adapter, attempt):
        """Apply an independent, exact receipt to the existing durable Store.

        The caller cannot supply a receipt or release a host lease. An unknown
        local outcome is never converted into success by a host receipt.
        """
        if type(adapter) is not Adapter:
            raise ValueError("ADM-C fixture adapter required")
        record = self.store.transaction(self.store.read)
        if (not record or record["attempt"] != attempt
                or record["state"] not in TERMINAL | {"UNKNOWN"}
                or record.get("shared_admission", {}).get("phase") not in {"HOLD", "FINALIZING", "ACTIVE"}):
            raise RuntimeError("No reconcilable shared attempt")
        shared = record["shared_admission"]
        proof = adapter.receipt(shared["identity"], shared["lease"])
        if proof is None:
            return record
        pending = shared["pending"]
        if pending["operation"] == "begin_finalize":
            if (proof["local_outcome"] != pending["args"]["outcome"]
                    or (pending["args"]["evidence"] is not None
                        and proof["evidence_sha256"] != pending["args"]["evidence"])):
                raise ValueError("Receipt does not bind terminal report")
        def apply(r):
            target = r["shared_admission"]
            if r["state"] == "UNKNOWN":
                r.update(state="FAILED", result="independent_release_local_outcome_unknown",
                         exit=None, finished_at=self.clock().isoformat())
            target.update(phase="RELEASED", receipt=proof)
            target["pending"]["inflight"] = False
            validate_local(r)
        return self._shared_update(record, apply)

    def cancel(self, attempt):
        def action():
            record = self.store.read()
            if not record or record["attempt"] != attempt or record["state"] in TERMINAL:
                raise ValueError("wrong or terminal attempt")
            if record.get("completion_pending"):
                raise RuntimeError("build already exited; use recover")
            if not record.get("invocation"):
                raise RuntimeError("unconfirmed invocation")
            record.update(state="STOPPING", cancel_requested=True)
            self.store.write(record)
            try:
                self.backend.cancel(record["unit"], record["invocation"])
            except Exception:
                record["state"] = "UNKNOWN"
                self.store.write(record)
            return record
        return self.store.transaction(action)

    def recover(self):
        def action():
            record = self.store.read()
            if not record:
                return record
            if record.get("shared_admission", {}).get("pending", {}).get("inflight"):
                record["shared_admission"]["phase"] = "HOLD"
                if record["state"] not in TERMINAL:
                    record["state"] = "UNKNOWN"
                self.store.write(record)
                return record
            if record["state"] in TERMINAL:
                return record
            if record["state"] == "RESERVED":
                if "shared_admission" in record:
                    # An outer grant may have committed even if the client lost
                    # its response. Do not invent a local terminal proof.
                    record["shared_admission"]["phase"] = "HOLD"
                    record["state"] = "UNKNOWN"
                else:
                    record.update(state="FAILED", result="interrupted_before_start", exit=None)
            else:
                try:
                    self.reconcile(record)
                except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError):
                    record["state"] = "UNKNOWN"
            if record["state"] in TERMINAL:
                record["finished_at"] = self.clock().isoformat()
            self.store.write(record)
            return record
        return self.store.transaction(action)

    def reconcile(self, record):
        unit = record["unit"]
        observed = self.backend.inspect(unit)
        if (record.get("completion_pending") is True and observed.get("absent") is True
                and observed.get("unit") == unit):
            record.update(state="SUCCESS", result="success", exit=0)
            return

        invocation = observed.get("invocation")
        handoff = record.get("handoff")
        if (observed.get("unit") != unit or not isinstance(invocation, str)
                or not ATTEMPT.fullmatch(invocation)
                or (handoff and observed.get("binding") != "Arena Android build " + handoff)
                or (record.get("invocation") is None and not handoff)
                or record.get("invocation") not in (None, invocation)):
            record["state"] = "UNKNOWN"
            return
        record["invocation"] = invocation
        if observed["active"] is True:
            if record.get("cancel_requested") is True:
                record["state"] = "STOPPING"
                self.store.write(record)
                self.backend.cancel(unit, invocation)
            else:
                record["state"] = "RUNNING"
            return
        result, code = observed["result"], observed["exit"]
        clean_exit = result == "success" and type(code) is int and code == 0
        clean_exit = clean_exit and observed.get("exit_kind", 1) == 1
        if observed.get("retained") is True:
            if not clean_exit:
                record["state"] = "UNKNOWN"
                return
            # Persist authenticated exit evidence before stopping a successful
            # retained unit, which may be garbage-collected as soon as it stops.
            record.update(state="STOPPING", completion_pending=True)
            self.store.write(record)
            self.backend.stop(unit, invocation)
            observed = self.backend.inspect(unit)
            if observed.get("absent") is True and observed.get("unit") == unit:
                record.update(state="SUCCESS", result="success", exit=0)
                return
            if (observed.get("invocation") != invocation or observed.get("binding") !=
                    "Arena Android build " + handoff or observed.get("retained") is not False
                    or observed.get("active") is not False):
                record["state"] = "UNKNOWN"
                return
            result, code = observed["result"], observed["exit"]
        if observed["empty"] is not True:
            record["state"] = "UNKNOWN"
            return
        state = {
            "oom-kill": "OOM", "timeout": "TIMEOUT", "signal": "FAILED",
            "exit-code": "FAILED", "core-dump": "FAILED", "resources": "FAILED",
        }.get(result, "UNKNOWN")
        if result == "success" and (clean_exit or record.get("completion_pending") is True):
            state = "SUCCESS"
        if result == "signal" and record.get("cancel_requested") is True and code in (9, 10, 15):
            state = "CANCELLED"
        if result == "exit-code":
            state = {70: "PREFLIGHT_DENIED", 73: "TIMEOUT", 74: "OOM"}.get(code, "FAILED")
            if code == 76 and record.get("cancel_requested") is True:
                state = "CANCELLED"
        record.update(state=state, result=result, exit=code)
        if result == "exit-code" and code in WATCHDOG_EXITS:
            record["reason"] = WATCHDOG_EXITS[code]
            if code == 77 and "shared_admission" in record:
                record["shared_admission"]["phase"] = "HOLD"
