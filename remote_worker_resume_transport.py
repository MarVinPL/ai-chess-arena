"""Authorized, read-only delivery of a preserved v4 checkpoint (Issue #308).

Reserving a resume generation and reading the checkpoint never start inference,
consume the checkpoint, release a pause or change the Worker safety state. The
durable Resume ACK, lease activation and checkpoint consumption belong to #309.

Reservations live in their own table, so older code (including positional
inserts into ``worker_update_resume``) keeps working after a rollback and simply
ignores them. Validity is measured with CLOCK_BOOTTIME bound to the kernel boot
ID: moving the wall clock cannot extend it and a host restart ends it.
"""
from contextlib import closing
from dataclasses import dataclass
import hashlib
import math
import re
import secrets
import time

from remote_worker_update_pause import WorkerUpdatePause

RESUME_TTL_SECONDS = 300
MAX_CHECKPOINT_BYTES = 1024 * 1024
_HEX32 = re.compile(r"[a-f0-9]{32}")
_HEX64 = re.compile(r"[a-f0-9]{64}")
_BOOT_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


class ResumeClockUnavailable(RuntimeError):
    """No trustworthy elapsed-time source; nothing may be authorized."""


def _boot_clock():
    """Return (boot ID, seconds since boot including suspend)."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as source:
            boot_id = source.read(64).strip()
        return boot_id, time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError, UnicodeError) as error:
        raise ResumeClockUnavailable("Boot clock unavailable") from error


@dataclass(frozen=True)
class ResumeBinding:
    """Exact identity repeated by the Worker in both requests."""
    worker_id: str
    job_id: str
    request_id: str
    checkpoint_sha256: str
    origin: str  # Canonical coordinator origin, validated by the HTTP adapter.
    credential_generation: str  # Opaque local vault generation, never a secret.


class ResumeCheckpointTransport:
    def __init__(self, path, *, clock=time.time, boot_clock=_boot_clock):
        self.pause = WorkerUpdatePause(path, clock=clock)
        self.jobs = self.pause.jobs
        self.boot_clock = boot_clock
        with closing(self.jobs._db()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS worker_resume_authorizations (
                worker_id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
                request_id TEXT NOT NULL, checkpoint_sha256 TEXT NOT NULL,
                origin TEXT NOT NULL, credential_generation TEXT NOT NULL,
                credential_digest BLOB NOT NULL, fence_token TEXT NOT NULL UNIQUE,
                boot_id TEXT NOT NULL, reserved_at_boot REAL NOT NULL
            )""")

    def _now(self):
        boot_id, seconds = self.boot_clock()
        if (not isinstance(boot_id, str) or not _BOOT_ID.fullmatch(boot_id)
                or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0):
            raise ResumeClockUnavailable("Boot clock unavailable")
        return boot_id, float(seconds)

    def _validate(self, binding, machine_token):
        self.jobs._id(binding.worker_id)
        self.jobs._id(binding.job_id)
        for value, pattern in ((binding.request_id, _HEX32), (binding.checkpoint_sha256, _HEX64),
                               (binding.credential_generation, _HEX32)):
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise ValueError("Invalid resume identity")
        if not isinstance(binding.origin, str) or not binding.origin:
            raise ValueError("Invalid resume origin")
        # None means "trusted in-process caller" elsewhere; never accept it here.
        if not isinstance(machine_token, str) or not machine_token.isascii() or not machine_token:
            raise PermissionError("Current Worker credential required")

    def _eligible_checkpoint(self, db, binding):
        """Return the exact stored UTF-8 bytes, or refuse; reads only."""
        worker_id, job_id = binding.worker_id, binding.job_id
        # Also covers resource reservations and the journal initialization fence.
        self.jobs._reject_update_hold(db, worker_id)
        self.jobs._reject_model_maintenance_hold(db, worker_id)
        row = db.execute(
            "SELECT job_id,request_id,checkpoint_json,checkpoint_sha256 "
            "FROM worker_update_resume WHERE worker_id=?", (worker_id,),
        ).fetchone()
        saved = self.pause._decode_resume_checkpoint(row)
        if saved is None or (saved["job_id"], saved["request_id"], saved["sha256"]) != (
                job_id, binding.request_id, binding.checkpoint_sha256):
            raise ValueError("Resume checkpoint mismatch")
        raw = row[2].encode("utf-8")
        if not 0 < len(raw) <= MAX_CHECKPOINT_BYTES:
            raise ValueError("Checkpoint exceeds safe limit")
        safety = db.execute(
            "SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?", (worker_id,),
        ).fetchone()
        pause = db.execute(
            "SELECT job_id,request_id,phase,acknowledged_at,stop_lease_sha256,ack_checkpoint_sha256 "
            "FROM worker_update_pause_requests WHERE worker_id=?", (worker_id,),
        ).fetchone()
        if (safety != ("unknown", None, None) or not pause
                or pause[:3] != (job_id, binding.request_id, "acknowledged") or pause[3] is None
                or pause[4] is None or pause[5] != binding.checkpoint_sha256):
            raise ValueError("Worker is not paused on this fenced checkpoint")
        # The stopped lease is evidence only; it is never revived or returned.
        if (self.pause._stop_lease_digest(db, worker_id, job_id) != pause[4]
                or self.pause._bound_arena_checkpoint(db, worker_id, job_id) != saved["checkpoint"]):
            raise ValueError("Arena checkpoint or stopped lease changed")
        return raw

    @staticmethod
    def _credential_digest(machine_token):
        return hashlib.sha256(machine_token.encode("ascii")).digest()

    @staticmethod
    def _public_generation(fence_token):
        return hashlib.sha256(fence_token.encode("ascii")).hexdigest()

    def _current(self, db, binding, machine_token):
        """Return (fence token, remaining seconds) of a live exact reservation."""
        row = db.execute(
            "SELECT job_id,request_id,checkpoint_sha256,origin,credential_generation,"
            "credential_digest,fence_token,boot_id,reserved_at_boot "
            "FROM worker_resume_authorizations WHERE worker_id=?", (binding.worker_id,),
        ).fetchone()
        if row is None or row[:5] != (binding.job_id, binding.request_id, binding.checkpoint_sha256,
                                      binding.origin, binding.credential_generation):
            return None
        if not secrets.compare_digest(bytes(row[5]), self._credential_digest(machine_token)):
            return None
        boot_id, now = self._now()
        elapsed = now - row[8]
        if row[7] != boot_id or not 0 <= elapsed < RESUME_TTL_SECONDS:
            return None
        return row[6], RESUME_TTL_SECONDS - elapsed

    def authorize(self, binding, *, machine_token):
        """Reserve one inactive generation; an exact retry never extends it."""
        self._validate(binding, machine_token)
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self.jobs._authenticate_update_worker(db, binding.worker_id, machine_token)
            raw = self._eligible_checkpoint(db, binding)
            current = self._current(db, binding, machine_token)
            if current is None:
                # Expired, rebooted or rebound: the old generation is gone for good.
                boot_id, now = self._now()
                fence_token = secrets.token_hex(32)
                db.execute(
                    "INSERT OR REPLACE INTO worker_resume_authorizations "
                    "(worker_id,job_id,request_id,checkpoint_sha256,origin,credential_generation,"
                    "credential_digest,fence_token,boot_id,reserved_at_boot) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (binding.worker_id, binding.job_id, binding.request_id, binding.checkpoint_sha256,
                     binding.origin, binding.credential_generation, self._credential_digest(machine_token),
                     fence_token, boot_id, now),
                )
                current = fence_token, RESUME_TTL_SECONDS
            return {"resume_generation_id": self._public_generation(current[0]),
                    "expires_in_ms": int(current[1] * 1000), "checkpoint_size": len(raw)}

    def read_checkpoint(self, binding, resume_generation_id, *, machine_token):
        """Return the original checkpoint bytes in one read-only snapshot."""
        self._validate(binding, machine_token)
        if not isinstance(resume_generation_id, str) or not _HEX64.fullmatch(resume_generation_id):
            raise ValueError("Invalid resume generation")
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            self.jobs._authenticate_update_worker(db, binding.worker_id, machine_token)
            raw = self._eligible_checkpoint(db, binding)
            current = self._current(db, binding, machine_token)
            if current is None or not secrets.compare_digest(
                    self._public_generation(current[0]), resume_generation_id):
                raise ValueError("Resume authorization expired or replaced")
            return raw
