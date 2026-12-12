"""ADM-B: narrow synthetic client of the frozen host admission v1 contract.

No transport installation, privileged commands, host ledger or release API.
The injected transport is not an authenticated production client by itself.
The reviewed external controller supplies it; standalone execution has no
operational transport. The unit consumes only protected checkpoint records.
"""
from dataclasses import asdict
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import stat
import re
import time
import uuid

from build_handoff import ATTEMPT, SHA, Handoff, PUBLICATION_ROOT
from build_preflight import (GIB, WRITE_ROOTS, Filesystem, filesystem_failures,
                             SHARED_MAX_BUDGET as MAX_BUDGET, SHARED_RESERVE as RESERVE,
                             SHARED_INODE_RESERVE as INODE_RESERVE,
                             SHARED_INODE_BUDGET as INODE_BUDGET)

CONTRACT_COMMIT = "c1949b102cddf9a6bbb8769585b5f8bb3a61f09d"
CONTRACT_BLOB = "ccad82d7e48eb60605c16ef83a8a10bc435bb2e9"
CLASS = "arena-local-build"
DIGEST = re.compile(r"[a-f0-9]{64}")
CHECKPOINT_SECONDS = 4
MAX_CHECKPOINT_GAP = 5
STATES = {"RESERVED", "RUNNING", "FINALIZING", "HOLD"}
CODES = {"OK", "BUSY", "HOLD", "CONSUMED", "INVALID_APPROVAL",
         "OBSERVATION_UNKNOWN", "RESOURCE_DENIED", "STALE_GENERATION",
         "CAS_MISMATCH", "INVALID_TRANSITION"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def identity(handoff, attempt, sha, *, host=True):
    if not isinstance(handoff, Handoff):
        raise ValueError("Exact handoff required")
    if set(handoff.budgets) != WRITE_ROOTS or any(
            type(n) is not int or n <= 0 for n in handoff.budgets.values()):
        raise ValueError("Invalid shared budget")
    if sum(handoff.budgets.values()) > MAX_BUDGET:
        raise ValueError("Shared session budget exceeds 5 GiB")
    return dict(source_sha=sha, attempt_id=attempt,
                handoff_sha256=sha256(handoff.encode(attempt, sha, host=host)).hexdigest(),
                profile_sha256=sha256(canonical(asdict(handoff.profile))).hexdigest())


def validate_identity(value):
    if (type(value) is not dict or set(value) != {"source_sha", "attempt_id",
            "handoff_sha256", "profile_sha256"}
            or any(type(v) is not str for v in value.values())
            or not SHA.fullmatch(value["source_sha"]) or not ATTEMPT.fullmatch(value["attempt_id"])
            or not DIGEST.fullmatch(value["handoff_sha256"])
            or not DIGEST.fullmatch(value["profile_sha256"])):
        raise ValueError("Invalid admission identity")
    return value


def resource_failures(profile, filesystems, *, emergency=False):
    """Add shared floors, without weakening local checks or assuming actual usage."""
    failures = list(filesystem_failures(profile, filesystems, emergency=emergency))
    if failures and any(not x.startswith("filesystem:") for x in failures):
        return tuple(failures)
    grouped = {}
    for fs in filesystems:
        if not isinstance(fs, Filesystem):
            return ("filesystems_unknown",)
        old = grouped.get(fs.device)
        grouped[fs.device] = (fs.available, fs.inodes, fs.primary, fs.budget) if old is None else (
            min(old[0], fs.available), min(old[1], fs.inodes),
            old[2] or fs.primary, old[3] + fs.budget)
    if sum(v[3] for v in grouped.values()) > MAX_BUDGET:
        failures.append("shared_budget")
    for available, inodes, primary, budget in grouped.values():
        if primary and (available < max(profile.emergency_disk, RESERVE) +
                        (0 if emergency else budget) or inodes < INODE_RESERVE):
            failures.append("shared_primary_reserve")
    # Actual per-device allocation and planned inode use are broker observations,
    # never manufactured from the local free-inode count.
    return tuple(dict.fromkeys(failures))


def validate_lease(value):
    if (type(value) is not dict or set(value) != {"reservation_id", "fencing_generation", "revision", "state"}
            or type(value["reservation_id"]) is not str or not ATTEMPT.fullmatch(value["reservation_id"])
            or any(type(value[k]) is not int or not 1 <= value[k] < 2**63
                   for k in ("fencing_generation", "revision"))
            or type(value["state"]) is not str or value["state"] not in STATES):
        raise ValueError("Invalid shared lease")
    return value


def validate_receipt(proof, ident, lease=None):
    fields = {"reservation_id", "generation", "identity_sha256", "receipt_sha256",
              "evidence_sha256", "local_outcome", "released_revision",
              "released_boot_id", "terminal_observation_sha256"}
    if (type(proof) is not dict or set(proof) != fields
            or any(type(proof[k]) is not str or not DIGEST.fullmatch(proof[k])
                   for k in ("identity_sha256", "receipt_sha256", "evidence_sha256",
                             "terminal_observation_sha256"))
            or any(type(proof[k]) is not str or not ATTEMPT.fullmatch(proof[k])
                   for k in ("reservation_id", "released_boot_id"))
            or any(type(proof[k]) is not int or not 1 <= proof[k] < 2**63
                   for k in ("generation", "released_revision"))
            or proof["local_outcome"] not in {"success", "failure", "cancelled", "blocked", "unknown"}
            or proof["identity_sha256"] != sha256(canonical(validate_identity(ident))).hexdigest()):
        raise ValueError("Invalid independent release receipt")
    if lease is not None:
        validate_lease(lease)
        if (proof["reservation_id"] != lease["reservation_id"]
                or proof["generation"] != lease["fencing_generation"]
                or proof["released_revision"] <= lease["revision"]):
            raise ValueError("Stale release receipt")
    return proof


class CheckpointCadence:
    """Synthetic unit-side pacing; a new phase always needs a fresh CAS."""
    def __init__(self, check, clock=time.monotonic):
        self.check, self.clock = check, clock
        self.last = self.seen = None
        self.failed = False

    def allowed(self, *, force=False):
        if self.failed:
            return False
        try:
            now = self.clock()
            if (type(now) not in (int, float) or not math.isfinite(now)
                    or (self.seen is not None and now < self.seen)
                    or (self.last is not None and now - self.last > MAX_CHECKPOINT_GAP)):
                raise ValueError("Checkpoint clock/gap")
            self.seen = now
            if force or self.last is None or now - self.last >= CHECKPOINT_SECONDS:
                if self.check() is not True:
                    raise ValueError("Checkpoint refused")
                after = self.clock()
                if (type(after) not in (int, float) or not math.isfinite(after)
                        or not now <= after <= now + CHECKPOINT_SECONDS):
                    raise ValueError("Checkpoint too slow")
                self.last, self.seen = now, after
            return True
        except Exception:
            self.failed = True
            return False


class Adapter:
    def __init__(self, transport):
        self.transport = transport

    def request(self, operation, ident, request_id, lease=None, *, outcome=None, evidence=None):
        validate_identity(ident)
        if operation not in {"reserve", "checkpoint", "bind_started", "begin_finalize", "status"}:
            raise ValueError("Client operation not allowed")
        if type(request_id) is not str or not ATTEMPT.fullmatch(request_id):
            raise ValueError("Invalid request id")
        req = dict(schema=1, operation=operation, request_id=request_id,
                   workload_class=CLASS, identity=ident)
        if operation != "reserve":
            validate_lease(lease)
            req.update(reservation_id=lease["reservation_id"],
                       fencing_generation=lease["fencing_generation"],
                       expected_revision=lease["revision"])
        if operation == "begin_finalize":
            if outcome not in {"success", "failure", "cancelled", "blocked", "unknown"}:
                raise ValueError("Invalid outcome")
            if evidence is not None and (type(evidence) is not str or not DIGEST.fullmatch(evidence)):
                raise ValueError("Invalid evidence digest")
            req.update(outcome=outcome, evidence_sha256=evidence)
        reply = self.transport(canonical(req))
        if (type(reply) is not dict or type(reply.get("schema")) is not int or reply["schema"] != 1
                or type(reply.get("code")) is not str or reply["code"] not in CODES):
            raise ValueError("Malformed admission response")
        base = {"schema", "code"} if operation == "status" else {"schema", "code", "replayed"}
        if operation != "status" and type(reply.get("replayed")) is not bool:
            raise ValueError("Missing replay marker")
        fields = {"reservation_id", "fencing_generation", "revision", "state"}
        if set(reply) not in (base, base | fields):
            raise ValueError("Unexpected response fields")
        observed = validate_lease({k: reply[k] for k in fields}) if fields <= set(reply) else None
        if observed is not None and lease is not None:
            if any(observed[k] != lease[k] for k in ("reservation_id", "fencing_generation")):
                raise ValueError("Fence mismatch")
        if reply["code"] == "OK":
            if observed is None:
                raise ValueError("Missing successful lease")
            if operation == "reserve" and (observed["state"] != "RESERVED" or observed["revision"] != 1):
                raise ValueError("Unexpected reserve response")
            if operation not in {"reserve", "status"} and (
                    observed["revision"] != lease["revision"] + 1
                    or observed["state"] != {"checkpoint": lease["state"],
                       "bind_started": "RUNNING", "begin_finalize": "FINALIZING"}[operation]):
                raise ValueError("Unexpected transition")
        return reply["code"], observed, reply.get("replayed", False)

    def receipt(self, ident, lease=None):
        """Read only from the injected trusted authority channel; never release."""
        validate_identity(ident)
        req = dict(schema=1, operation="receipt", request_id=self.request_id(),
                   workload_class=CLASS, identity=ident)
        response = self.transport(canonical(req))
        if (type(response) is not dict or type(response.get("schema")) is not int
                or response["schema"] != 1):
            raise ValueError("Malformed receipt response")
        if response == {"schema": 1, "code": "STALE_GENERATION"}:
            return None
        if set(response) != {"schema", "code", "receipt"} or response["code"] != "RELEASED":
            raise ValueError("No authoritative release receipt")
        return validate_receipt(response["receipt"], ident, lease)

    @staticmethod
    def request_id():
        return uuid.uuid4().hex


def validate_local(record):
    shared = record["shared_admission"]
    if (type(shared) is not dict or set(shared) not in ({"identity", "lease", "pending", "phase"},
                                   {"identity", "lease", "pending", "phase", "receipt"})
            or type(shared["phase"]) is not str
            or shared["phase"] not in {"PENDING", "ACTIVE", "HOLD", "DENIED", "FINALIZING", "RELEASED"}):
        raise ValueError("Invalid local shared admission record")
    pending = shared["pending"]
    if (type(pending) is not dict or set(pending) != {"id", "operation", "inflight", "args"}
            or type(pending["id"]) is not str or not ATTEMPT.fullmatch(pending["id"])
            or type(pending["operation"]) is not str
            or pending["operation"] not in {"reserve", "checkpoint", "bind_started", "begin_finalize"}
            or type(pending["inflight"]) is not bool or type(pending["args"]) is not dict):
        raise ValueError("Invalid pending admission operation")
    if pending["operation"] == "begin_finalize":
        args = pending["args"]
        if (set(args) != {"outcome", "evidence"} or args["outcome"] not in
                {"success", "failure", "cancelled", "blocked", "unknown"}
                or (args["evidence"] is not None and
                    (type(args["evidence"]) is not str or not DIGEST.fullmatch(args["evidence"])))):
            raise ValueError("Invalid pending finalization")
    elif pending["args"]:
        raise ValueError("Unexpected pending arguments")
    ident = validate_identity(shared["identity"])
    if (ident["attempt_id"], ident["source_sha"]) != (record["attempt"], record["sha"]):
        raise ValueError("Shared admission attempt mismatch")
    if record.get("handoff") != ident["handoff_sha256"]:
        raise ValueError("Shared admission handoff mismatch")
    if shared["lease"] is not None:
        validate_lease(shared["lease"])
    elif shared["phase"] in {"ACTIVE", "FINALIZING"}:
        raise ValueError("Missing shared lease")
    if shared["phase"] == "DENIED" and (shared["lease"] is not None
            or pending["inflight"] or record["state"] != "PREFLIGHT_DENIED"):
        raise ValueError("Denied record has unresolved reservation")
    if shared["phase"] == "FINALIZING" and (shared["lease"]["state"] != "FINALIZING"
            or pending["inflight"] or pending["operation"] != "begin_finalize"):
        raise ValueError("Invalid shared finalization binding")
    if shared["phase"] == "RELEASED":
        if ("receipt" not in shared or pending["inflight"]
                or record["state"] not in {"SUCCESS", "FAILED", "CANCELLED", "OOM", "TIMEOUT", "PREFLIGHT_DENIED"}):
            raise ValueError("Invalid released local record")
        validate_receipt(shared["receipt"], ident, shared["lease"])
        args = pending["args"]
        if pending["operation"] == "begin_finalize" and (
                shared["receipt"]["local_outcome"] != args["outcome"]
                or (args["evidence"] is not None and shared["receipt"]["evidence_sha256"] != args["evidence"])):
            raise ValueError("Receipt does not bind terminal report")
    elif "receipt" in shared:
        raise ValueError("Unexpected release receipt")
    return shared


# Same checkpoint fields as Admin Tools #16 (805b9c5), plus the exact
# Arena systemd invocation ID. This is a read-only publication, not a ledger.
PUBLISHED_FIELDS = {"schema","identity_sha256","grant_sha256","boot_id",
                    "sampled_ns","valid_until_ns","reservation_id",
                    "fencing_generation","revision","state","invocation_id"}
MAX_AGE_NS = 5_000_000_000
PARK_NS = 10_000_000_000


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate publication key")
        result[key] = value
    return result


def read_publication(attempt):
    """Fixed root-owned, read-only path. No socket, RPC or writer."""
    if type(attempt) is not str or not ATTEMPT.fullmatch(attempt):
        raise ValueError("Invalid publication identity")
    path = PUBLICATION_ROOT / (attempt + ".json")
    for parent in path.parents:
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or info.st_gid != 0 or info.st_mode & 0o022):
            raise ValueError("Unprotected publication directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_gid != 0 or info.st_mode & 0o022
                or info.st_nlink != 1 or info.st_size > 65536):
            raise ValueError("Unprotected publication")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Publication exceeds bound")
    return json.loads(raw, object_pairs_hook=unique_pairs)


class PublishedGate:
    """Park before build allocation; require fresh fenced observations.

    The external #4 controller publishes committed observations and enforces
    stop independently. Loss of publication, expiry or fence change latches
    refusal. This consumer never calls the authority or updates Store.
    """
    def __init__(self, ident, reservation, generation, reserved_revision,
                 boot, invocation, *, read=read_publication,
                 clock=time.monotonic_ns, sleep=time.sleep):
        self.ident = validate_identity(ident)
        self.identity_sha = sha256(canonical(ident)).hexdigest()
        self.reservation, self.generation = reservation, generation
        self.revision = reserved_revision
        self.boot, self.invocation = boot, invocation
        if (not all(type(v) is str and ATTEMPT.fullmatch(v) and v != "0"*32
                    for v in (reservation,boot,invocation))
                or not all(type(v) is int and 1 <= v < 2**63
                           for v in (generation,reserved_revision))
                or reserved_revision < 2):
            raise ValueError("Invalid parked binding")
        self.read,self.clock,self.sleep = read,clock,sleep
        self.opened = self.clock()
        self.last_clock = self.opened
        self.last = None
        self.seen = None
        self.failed = False

    def _checked(self, p, now):
        if (type(p) is not dict or set(p) != PUBLISHED_FIELDS
                or type(p["schema"]) is not int or p["schema"] != 1
                or p["identity_sha256"] != self.identity_sha
                or p["reservation_id"] != self.reservation
                or type(p["fencing_generation"]) is not int
                or p["fencing_generation"] != self.generation
                or p["boot_id"] != self.boot or p["invocation_id"] != self.invocation
                or p["state"] != "RUNNING"
                or type(p["grant_sha256"]) is not str or not DIGEST.fullmatch(p["grant_sha256"])
                or not all(type(p[k]) is int and 0 <= p[k] < 2**63
                           for k in ("revision","sampled_ns","valid_until_ns"))
                or (p["revision"] <= self.revision and p != self.last)
                or not p["sampled_ns"] <= now < p["valid_until_ns"]
                           <= p["sampled_ns"]+MAX_AGE_NS+1):
            raise ValueError("Checkpoint binding or freshness refused")
        if self.seen is not None and (
                p["grant_sha256"] != self.seen["grant_sha256"]
                or p["sampled_ns"] < self.seen["sampled_ns"]
                or p["revision"] < self.seen["revision"]
                or (p["revision"] == self.seen["revision"] and p != self.seen)):
            raise ValueError("Checkpoint stream changed")
        self.seen = dict(p)
        return p

    def valid(self):
        """Check cached expiry and protected publication on every monitor poll."""
        if self.failed or self.last is None:
            return False
        try:
            p = self.read(self.ident["attempt_id"])
            now = self.clock()
            if not self.last_clock <= now < self.last["valid_until_ns"]:
                raise ValueError("Cached checkpoint expired")
            self._checked(p,now)
            self.last_clock = now
            return True
        except Exception:
            self.failed = True
            return False

    def check(self):
        if self.failed:
            return False
        # First call parks for at most 10s; after bind, each call must see
        # a newer revision within the still-valid previous permit.
        try:
            end = (self.opened+PARK_NS if self.last is None else
                   min(self.last["valid_until_ns"],self.clock()+4_000_000_000))
            for _ in range(102):
                now = self.clock()
                if not self.last_clock <= now < end:
                    raise ValueError("Checkpoint deadline")
                try:
                    p = self.read(self.ident["attempt_id"])
                except FileNotFoundError:
                    if self.last is not None:
                        raise
                    p = None
                now = self.clock()
                if not self.last_clock <= now < end:
                    raise ValueError("Checkpoint read expired")
                self.last_clock = now
                if p is not None:
                    p = self._checked(p,now)
                    if p["revision"] > self.revision:
                        self.revision,self.last = p["revision"],dict(p)
                        return True
                self.sleep(min(0.1,(end-now)/1_000_000_000))
            raise ValueError("No newer checkpoint")
        except Exception:
            self.failed = True
            return False
