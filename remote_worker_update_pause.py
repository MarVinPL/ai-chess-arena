"""Coordinator-owned durable pause requests for Android Worker updates.

This module does NOT run or stop remote inference. A request is only an
instruction pending delivery, never proof that the Worker stopped. The
scheduler must obtain independent termination evidence and verify the
checkpoint before it can enter the installer path.
"""
from contextlib import closing
import hashlib
import json
import secrets
import sqlite3
import time

from remote_worker_jobs import DurableWorkerJobs
from remote_worker_protocol import FENCED_VERSIONS


class WorkerUpdatePause:
    def __init__(self, path, *, clock=time.time):
        self.jobs = DurableWorkerJobs(path, clock=clock)
        self.path = str(path)
        self.clock = clock
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_update_pause_requests (
                worker_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                phase TEXT NOT NULL CHECK(phase IN ('requested','acknowledged')),
                created_at REAL NOT NULL,
                acknowledged_at REAL
            )""")
            pause_columns = {
                row[1] for row in db.execute("PRAGMA table_info(worker_update_pause_requests)")
            }
            if "stop_lease_sha256" not in pause_columns:
                db.execute("ALTER TABLE worker_update_pause_requests ADD COLUMN stop_lease_sha256 TEXT")
            if "ack_checkpoint_sha256" not in pause_columns:
                db.execute("ALTER TABLE worker_update_pause_requests ADD COLUMN ack_checkpoint_sha256 TEXT")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_native_stop_reports (
                worker_id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
                request_id TEXT NOT NULL, lease_sha256 TEXT NOT NULL, received_at REAL NOT NULL
            )""")
            # Keep historical receipts for the lifetime of the coordinator database.
            # Import legacy evidence once; later live-row changes are not new receipts.
            migrate_receipts = not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_native_stop_receipts'"
            ).fetchone()
            db.execute("""CREATE TABLE IF NOT EXISTS worker_native_stop_receipts (
                worker_id TEXT NOT NULL, job_id TEXT NOT NULL,
                request_id TEXT NOT NULL, lease_sha256 TEXT NOT NULL,
                received_at REAL NOT NULL,
                PRIMARY KEY (worker_id, job_id, request_id, lease_sha256)
            )""")
            if migrate_receipts:
                db.execute("""INSERT INTO worker_native_stop_receipts
                    SELECT worker_id, job_id, request_id, lease_sha256, received_at
                    FROM worker_native_stop_reports""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_native_stop_observers (
                worker_id TEXT PRIMARY KEY, public_key_der BLOB NOT NULL UNIQUE
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_native_stop_handoffs (
                worker_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, lease_sha256 TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_native_stop_executions (
                lease_sha256 TEXT PRIMARY KEY,
                worker_id TEXT NOT NULL, job_id TEXT NOT NULL, instance_id TEXT NOT NULL,
                started_signature BLOB NOT NULL, request_id TEXT,
                checkpoint_sha256 TEXT, terminated_signature BLOB,
                UNIQUE (worker_id, instance_id),
                CHECK ((request_id IS NULL AND checkpoint_sha256 IS NULL AND terminated_signature IS NULL)
                    OR (request_id IS NOT NULL AND checkpoint_sha256 IS NOT NULL AND terminated_signature IS NOT NULL))
            )""")
            execution_columns = {
                row[1] for row in db.execute("PRAGMA table_info(worker_native_stop_executions)")
            }
            if "termination_evidence_event" not in execution_columns:
                db.execute("ALTER TABLE worker_native_stop_executions ADD COLUMN "
                           "termination_evidence_event TEXT CHECK(termination_evidence_event IN ('terminated','completed'))")
                db.execute("UPDATE worker_native_stop_executions SET termination_evidence_event='terminated' "
                           "WHERE terminated_signature IS NOT NULL")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_native_stop_completed_results (
                lease_sha256 TEXT PRIMARY KEY, uci TEXT NOT NULL, signature BLOB NOT NULL
            )""")
            completed_columns = {row[1] for row in db.execute(
                "PRAGMA table_info(worker_native_stop_completed_results)"
            )}
            if "stop_only_request_id" not in completed_columns:
                db.execute("ALTER TABLE worker_native_stop_completed_results ADD COLUMN stop_only_request_id TEXT")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_native_stop_pending_proofs (
                lease_sha256 TEXT PRIMARY KEY, request_id TEXT NOT NULL,
                checkpoint_sha256 TEXT NOT NULL, signature BLOB NOT NULL
            )""")
            proof_columns = {
                row[1] for row in db.execute("PRAGMA table_info(worker_native_stop_pending_proofs)")
            }
            if "evidence_event" not in proof_columns:
                db.execute("ALTER TABLE worker_native_stop_pending_proofs ADD COLUMN "
                           "evidence_event TEXT NOT NULL DEFAULT 'terminated' "
                           "CHECK(evidence_event IN ('terminated','completed'))")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_update_resume (
                worker_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                checkpoint_json TEXT NOT NULL,
                checkpoint_sha256 TEXT NOT NULL,
                created_at REAL NOT NULL
            )""")

            # Durable operation identity, separate from STOP and release receipts.
            # No hold capability or checkpoint payload is duplicated here.
            db.execute("""CREATE TABLE IF NOT EXISTS worker_interrupted_update_receipts (
                request_id TEXT PRIMARY KEY, worker_id TEXT NOT NULL, job_id TEXT NOT NULL,
                lease_sha256 TEXT NOT NULL UNIQUE, checkpoint_sha256 TEXT NOT NULL,
                origin TEXT NOT NULL, release_operation_id TEXT NOT NULL,
                hold_sha256 TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL,
                UNIQUE (worker_id, hold_sha256)
            )""")

    def request(self, worker_id, job_id):
        """Durably queue a pause; do not mutate the running job or fake ACK."""
        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        request_id = secrets.token_hex(16)
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self.jobs._reject_update_hold(db, worker_id)
            row = db.execute(
                "SELECT job_id,state,deadline FROM worker_job_safety WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            if not row or row[0] != job_id or row[1] != "running" or (
                row[2] is None or row[2] <= self.clock()
            ):
                raise ValueError("No active verified job to pause")
            lease_digest = self._stop_lease_digest(db, worker_id, job_id)
            existing = db.execute(
                "SELECT job_id,request_id,phase,stop_lease_sha256 FROM worker_update_pause_requests "
                "WHERE worker_id=?", (worker_id,),
            ).fetchone()
            if existing is not None:
                # Retry after a lost coordinator response: the same running
                # job reuses the durable STOP request, never forges an ACK.
                if existing[0] == job_id and existing[2] == "requested" and existing[3] == lease_digest:
                    self._bind_completed_stop_proof(db, worker_id, job_id, existing[1], lease_digest)
                    return existing[1]
                raise ValueError("Pause is already requested for another state")
            db.execute(
                """INSERT INTO worker_update_pause_requests
                (worker_id,job_id,request_id,phase,created_at,acknowledged_at,stop_lease_sha256)
                VALUES (?,?,?,'requested',?,NULL,?)""",
                (worker_id, job_id, request_id, self.clock(), lease_digest),
            )
            # Normal completion may have won the receipt race, not the Arena
            # checkpoint race. The trusted prior death is still evidence for
            # this exact generation; bind it to the new request in this CAS.
            self._bind_completed_stop_proof(db, worker_id, job_id, request_id, lease_digest)
        return request_id

    def pending(self, worker_id):
        """Read a pending instruction; caller must deliver it over worker transport."""
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            row = db.execute(
                """SELECT job_id,request_id,phase FROM worker_update_pause_requests
                WHERE worker_id=?""",
                (worker_id,),
            ).fetchone()
        return None if row is None else {
            "job_id": row[0], "request_id": row[1], "phase": row[2]
        }

    def poll_stop_instruction(self, worker_id):
        """Read-only instruction for a machine-authenticated Worker poll.

        A request is not proof of delivery or an ACK. Repeated polls may
        return the SAME request_id; the future executor must deduplicate it.
        Expired/mismatched execution state remains blocked, never idle.
        """
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            # One SQLite read snapshot prevents torn STOP and lease reads
            # during concurrent coordinator reconciliation. Polling stays
            # read-only and is never an acknowledgment of model termination.
            db.execute("BEGIN")
            return self._poll_stop_instruction(db, worker_id)

    def _poll_stop_instruction(self, db, worker_id):
        pause = db.execute(
            "SELECT job_id,request_id,phase,stop_lease_sha256 FROM worker_update_pause_requests "
            "WHERE worker_id=?", (worker_id,)
        ).fetchone()
        active = db.execute(
            "SELECT job_id,state,deadline FROM worker_job_safety "
            "WHERE worker_id=?", (worker_id,)
        ).fetchone()
        if pause is None:
            return {"action": "none"}
        job_id, request_id, phase, bound_digest = pause
        if phase == "acknowledged":
            return {"action": "await_reconciliation"}
        if phase != "requested" or not active or (
            active[0] != job_id or active[1] != "running" or
            active[2] is None or active[2] <= self.clock()
        ):
            return {"action": "blocked"}

        try:
            lease_digest = self._stop_lease_digest(db, worker_id, job_id)
            if lease_digest != bound_digest:
                return {"action": "blocked"}
        except ValueError:
            return {"action": "blocked"}
        instruction = {
            "action": "stop_checkpoint",
            "job_id": job_id, "request_id": request_id,
        }
        # Protocol v4: bind the STOP instruction to the exact execution
        # generation without echoing its 256-bit bearer capability. A legacy
        # v1/v2/v3 job keeps the unchanged instruction format.
        if lease_digest is not None:
            instruction["lease_token_sha256"] = lease_digest
        return instruction

    @staticmethod
    def _stop_lease_digest(db, worker_id, job_id):
        """Read the execution lease in the caller's STOP transaction."""
        # Fresh and legacy registries may predate inference assignment storage.
        if not db.execute(
            "SELECT 1 FROM sqlite_schema "
            "WHERE type='table' AND name='worker_inference_assignments'"
        ).fetchone():
            return None
        assignment = db.execute(
            "SELECT job_id,job_json FROM worker_inference_assignments WHERE worker_id=?",
            (worker_id,),
        ).fetchone()
        if assignment is None:
            return None
        job = json.loads(assignment[1])
        if assignment[0] != job_id or not isinstance(job, dict) or job.get("job_id") != job_id:
            raise ValueError("Mismatched STOP assignment")
        version = job.get("version")
        if type(version) is not int or version not in (1, 2, 3, 4, 5):
            raise ValueError("Invalid STOP assignment protocol")
        if version not in FENCED_VERSIONS:
            return None
        token = job.get("lease_token")
        if not isinstance(token, str) or len(token) != 64 or any(
            c not in "0123456789abcdef" for c in token
        ):
            raise ValueError("Invalid STOP assignment lease")
        return hashlib.sha256(token.encode("ascii")).hexdigest()

    @staticmethod
    def _native_stop_identity(worker_id, job_id, request_id, lease_token):
        DurableWorkerJobs._id(worker_id)
        DurableWorkerJobs._id(job_id)
        if not isinstance(request_id, str) or len(request_id) != 32 or any(ch not in "0123456789abcdef" for ch in request_id):
            raise ValueError("Invalid STOP request")
        if not isinstance(lease_token, str) or len(lease_token) != 64 or any(
            ch not in "0123456789abcdef" for ch in lease_token
        ):
            raise ValueError("Invalid execution lease")
        return (worker_id, job_id, request_id,
                hashlib.sha256(lease_token.encode("ascii")).hexdigest())

    @staticmethod
    def _receipt_exists(db, identity):
        # Older databases may not yet have the receipt ledger; recovery is read-only.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_native_stop_receipts'").fetchone():
            return False
        return db.execute("""SELECT 1 FROM worker_native_stop_receipts
            WHERE worker_id=? AND job_id=? AND request_id=? AND lease_sha256=?""",
            identity).fetchone() is not None

    @staticmethod
    def _receipt(identity):
        _, job_id, request_id, digest = identity
        return dict(state="stop_report_received", job_id=job_id, request_id=request_id,
                    lease_sha256=digest, install_allowed=False, dispatch_allowed=False)

    @staticmethod
    def _validate_native_stop(db, worker_id, job_id, request_id, lease_token, now):
        """Validate one transaction snapshot; never write or acknowledge STOP."""
        digest = WorkerUpdatePause._native_stop_identity(worker_id, job_id, request_id, lease_token)[3]
        DurableWorkerJobs._reject_update_hold(db, worker_id)
        pending = db.execute(
            "SELECT p.stop_lease_sha256 FROM worker_update_pause_requests p JOIN worker_job_safety j "
            "ON j.worker_id=p.worker_id AND j.job_id=p.job_id "
            "WHERE p.worker_id=? AND p.job_id=? AND p.request_id=? "
            "AND p.phase='requested' AND j.state='running' AND j.deadline>?",
            (worker_id, job_id, request_id, now),
        ).fetchone()
        expected = WorkerUpdatePause._stop_lease_digest(db, worker_id, job_id)
        if (not pending or pending[0] != expected or expected is None
                or not secrets.compare_digest(expected, digest)):
            raise ValueError("Stale native STOP report")
        return digest

    @staticmethod
    def validate_native_stop(path, worker_id, job_id, request_id, lease_token, token, *, clock=time.time, admit=lambda: None):
        """Authenticate and validate in the same read-only SQLite snapshot."""
        from contextlib import closing
        from pathlib import Path
        from remote_worker_tokens import WorkerTokenStore
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            now = clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                raise PermissionError("Worker authentication failed")
            admit()
            identity = WorkerUpdatePause._native_stop_identity(worker_id, job_id, request_id, lease_token)
            if WorkerUpdatePause._receipt_exists(db, identity):
                return WorkerUpdatePause._receipt(identity)
            WorkerUpdatePause._validate_native_stop(db, worker_id, job_id, request_id, lease_token, now)
            return {"state": "stop_recovery_validated", "job_id": job_id,
                    "request_id": request_id, "install_allowed": False, "dispatch_allowed": False}

    def record_native_stop(self, worker_id, job_id, request_id, lease_token, token, *, admit=lambda: None):
        """Commit a receipt before returning; historical retries never change live state."""
        from remote_worker_tokens import WorkerTokenStore
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                raise PermissionError("Worker authentication failed")
            admit()
            identity = self._native_stop_identity(worker_id, job_id, request_id, lease_token)
            if self._receipt_exists(db, identity):
                return self._receipt(identity)
            digest = self._validate_native_stop(db, worker_id, job_id, request_id, lease_token, now)
            db.execute(
                "INSERT INTO worker_native_stop_reports VALUES (?,?,?,?,?) "
                "ON CONFLICT(worker_id) DO UPDATE SET job_id=excluded.job_id, "
                "request_id=excluded.request_id, lease_sha256=excluded.lease_sha256, "
                "received_at=excluded.received_at WHERE request_id!=excluded.request_id "
                "OR job_id!=excluded.job_id OR lease_sha256!=excluded.lease_sha256",
                (worker_id, job_id, request_id, digest, now),
            )
            db.execute("INSERT INTO worker_native_stop_receipts VALUES (?,?,?,?,?)",
                       (*identity, now))
            proof = self._pending_supervisor_proof(db, digest, request_id)
            if proof is not None:
                try:
                    current = self._supervised_checkpoint_digest(db, worker_id, job_id)
                    self._verify_pending_supervisor_proof(db, worker_id, job_id, request_id, digest, proof)
                except ValueError:
                    current = None
                if current == proof[0] and self._native_stop_handoff(db, worker_id) == (job_id, digest):
                    self._commit_supervisor_ack(db, worker_id, job_id, request_id, digest, *proof)
        return self._receipt(identity)

    def acknowledge(self, worker_id, job_id, request_id, *,
                    worker_stopped, checkpoint_verified, lease_token_sha256=None,
                    checkpoint_sha256=None):
        """Only coordinator-validated worker ACK+checkpoint can mark pause.

        This is a bookkeeping marker, NOT a scheduler idle transition:
        the running job remains running until the real worker's execution
        lease and saved checkpoint are integrated with atomic assignment.
        For v4, the trusted caller must match the stopped execution lease.
        Use the Arena-bound ACK path when the assignment has a saved predecessor.
        """
        self._validate_ack_identity(worker_id, job_id, request_id)
        if worker_stopped is not True or checkpoint_verified is not True:
            raise ValueError("Worker has not stopped with verified checkpoint")
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._arena_checkpoint_binding(db, worker_id, job_id) is not None:
                raise ValueError("Arena-bound STOP requires coordinator checkpoint verification")
            self._acknowledge_in_transaction(
                db, worker_id, job_id, request_id, lease_token_sha256, checkpoint_sha256,
            )

    def pin_native_stop_observer(self, worker_id, public_key_der):
        """Arena provisioning only. The Worker transport has no key enrollment API."""
        from remote_worker_stop_observer import load_observer_key

        self.jobs._id(worker_id)
        load_observer_key(public_key_der)
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO worker_native_stop_observers VALUES (?,?) ON CONFLICT DO NOTHING",
                       (worker_id, public_key_der))
            pinned = db.execute(
                "SELECT public_key_der FROM worker_native_stop_observers WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            if pinned != (public_key_der,):
                raise ValueError("STOP supervisor key is already pinned")

    @staticmethod
    def _verify_native_stop_observation(db, worker_id, message, signature):
        from remote_worker_stop_observer import StopObserverAuthenticationError, verify_observation

        observer = db.execute(
            "SELECT public_key_der FROM worker_native_stop_observers WHERE worker_id=?",
            (worker_id,),
        ).fetchone()
        if observer is None:
            raise StopObserverAuthenticationError("No pinned STOP supervisor for Worker")
        verify_observation(observer[0], message, signature)

    def _active_supervisor_job(self, db, worker_id, now):
        from remote_worker_inference_delivery import WorkerInferenceDelivery

        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='worker_inference_assignments'"
        ).fetchone():
            return None
        snapshot = WorkerInferenceDelivery.poll_assigned_job_in_snapshot(db, worker_id, now)
        job = snapshot.get("job")
        if snapshot["state"] != "assigned" or job["version"] not in FENCED_VERSIONS:
            return None
        if self._bound_arena_checkpoint(db, worker_id, job["job_id"]) is None:
            return None
        return job

    def offer_native_stop_handoff(self, worker_id, job_id, lease_token, token, *, admit=lambda: None):
        """Authorize only the Worker token holder to offer its exact active generation."""
        from remote_worker_tokens import WorkerTokenStore

        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        if not isinstance(lease_token, str) or len(lease_token) != 64 or any(
            c not in "0123456789abcdef" for c in lease_token
        ):
            raise ValueError("Invalid handoff lease")
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                raise PermissionError("Worker authentication failed")
            admit()
            job = self._active_supervisor_job(db, worker_id, now)
            if (job is None or job["variant"] != "standard" or job["job_id"] != job_id
                    or not secrets.compare_digest(job["lease_token"], lease_token)):
                raise ValueError("STOP handoff has no matching active Arena lease")
            if not db.execute(
                "SELECT 1 FROM worker_native_stop_observers WHERE worker_id=?", (worker_id,),
            ).fetchone():
                raise ValueError("STOP handoff requires a pinned supervisor")
            digest = hashlib.sha256(lease_token.encode("ascii")).hexdigest()
            db.execute(
                "INSERT INTO worker_native_stop_handoffs VALUES (?,?,?) "
                "ON CONFLICT(worker_id) DO UPDATE SET job_id=excluded.job_id, lease_sha256=excluded.lease_sha256 "
                "WHERE job_id!=excluded.job_id OR lease_sha256!=excluded.lease_sha256",
                (worker_id, job_id, digest),
            )
        return {"state": "handoff_offered", "job_id": job_id, "lease_sha256": digest}

    def read_supervised_handoff_status(self, worker_id, job_id, lease_digest, token, *, admit=lambda: None):
        """Read historical verified termination, never infer cleanup from missing state.

        This releases only the app-local handoff fence. It does NOT acknowledge
        a STOP, release a server lease, authorize installation or change a job.
        A prior result/ACK remains usable after Arena consumes the assignment.
        """
        from remote_worker_tokens import WorkerTokenStore
        from remote_worker_stop_observer import observation_bytes

        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        if not isinstance(lease_digest, str) or len(lease_digest) != 64 or any(
            c not in "0123456789abcdef" for c in lease_digest
        ):
            raise ValueError("Invalid handoff digest")
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                raise PermissionError("Worker authentication failed")
            admit()
            reply = {"state": "handoff_pending", "job_id": job_id, "lease_sha256": lease_digest}
            execution = db.execute(
                "SELECT worker_id,job_id,instance_id,request_id,checkpoint_sha256,terminated_signature,"
                "termination_evidence_event FROM worker_native_stop_executions WHERE lease_sha256=?",
                (lease_digest,),
            ).fetchone()
            if execution is None or execution[:2] != (worker_id, job_id):
                return reply
            evidence = {"worker_id": worker_id, "job_id": job_id, "lease_sha256": lease_digest,
                        "instance_id": execution[2]}
            completed = db.execute(
                "SELECT uci,signature,stop_only_request_id FROM worker_native_stop_completed_results WHERE lease_sha256=?",
                (lease_digest,),
            ).fetchone()
            if completed is not None:
                self._verify_native_stop_observation(
                    db, worker_id, observation_bytes("completed", {**evidence, "uci": completed[0]}),
                    completed[1],
                )
                if completed[2] is not None:
                    if execution[3] is None:
                        return dict(reply, state="handoff_registered")
                    if (execution[3] != completed[2] or execution[6] != "completed"
                            or execution[4] is None or execution[5] != completed[1]
                            or not self._receipt_exists(db, (worker_id, job_id, execution[3], lease_digest))):
                        raise ValueError("Missing historical STOP-only completion evidence")
                return dict(reply, state="handoff_terminated", evidence_event="completed")
            if execution[3] is None:
                return dict(reply, state="handoff_registered")
            if (execution[6] != "terminated" or execution[4] is None
                    or not self._receipt_exists(db, (worker_id, job_id, execution[3], lease_digest))):
                raise ValueError("Missing historical supervised termination evidence")
            self._verify_native_stop_observation(
                db, worker_id, observation_bytes("terminated", {**evidence, "request_id": execution[3]}),
                execution[5],
            )
            return dict(reply, state="handoff_terminated", evidence_event="terminated")

    @staticmethod
    def _native_stop_handoff(db, worker_id):
        return db.execute(
            "SELECT job_id,lease_sha256 FROM worker_native_stop_handoffs WHERE worker_id=?",
            (worker_id,),
        ).fetchone()

    def read_native_stop_handoff(self, evidence, signature, *, admit=lambda: None):
        """Let the pinned supervisor discover the Worker-authorized assignment."""
        from remote_worker_stop_observer import observation_bytes

        evidence = evidence.copy() if type(evidence) is dict else None
        message = observation_bytes("assignment", evidence)
        worker_id, instance_id = evidence["worker_id"], evidence["instance_id"]
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            self._verify_native_stop_observation(db, worker_id, message, signature)
            admit()
            handoff = self._native_stop_handoff(db, worker_id)
            if handoff is None:
                return {"state": "waiting", "instance_id": instance_id}
            job = self._active_supervisor_job(db, worker_id, self.clock())
            if job is None or handoff != (job["job_id"], hashlib.sha256(job["lease_token"].encode("ascii")).hexdigest()):
                return {"state": "waiting", "instance_id": instance_id}
            existing = db.execute(
                "SELECT instance_id FROM worker_native_stop_executions WHERE lease_sha256=?", (handoff[1],),
            ).fetchone()
            if existing is not None and existing != (instance_id,):
                raise ValueError("STOP handoff already claimed")
            # Project the validated workload from the same authoritative snapshot.
            # The observer never receives the raw lease or Worker credentials.
            from remote_worker_protocol import validate_job

            validated = validate_job(job)
            if validated["variant"] != "standard":
                raise ValueError("STOP observer workload requires standard chess")
            workload = {key: validated[key] for key in (
                "version", "variant", "fen", "legal_moves", "max_tokens", "timeout_seconds",
            )}
            return {"state": "assigned", "instance_id": instance_id, "job_id": handoff[0],
                    "lease_sha256": handoff[1], "model_sha256": job["model_sha256"],
                    "workload": workload}

    def register_native_stop_execution(self, evidence, signature, *, admit=lambda: None, stop_claim=False):
        """Register one observed Binder. A STOP-only claim must never load a model."""
        if type(stop_claim) is not bool:
            raise ValueError("Invalid supervisor registration mode")
        from remote_worker_stop_observer import observation_bytes

        evidence = evidence.copy() if type(evidence) is dict else None
        message = observation_bytes("stop_claim" if stop_claim else "started", evidence)
        worker_id, job_id, lease_digest, instance_id = (
            evidence[name] for name in ("worker_id", "job_id", "lease_sha256", "instance_id")
        )
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self._verify_native_stop_observation(db, worker_id, message, signature)
            admit()
            self.jobs._reject_update_hold(db, worker_id)
            active = db.execute(
                "SELECT 1 FROM worker_job_safety WHERE worker_id=? AND job_id=? "
                "AND state='running' AND deadline>?",
                (worker_id, job_id, self.clock()),
            ).fetchone()
            if (not active or self._arena_checkpoint_binding(db, worker_id, job_id) is None
                    or self._stop_lease_digest(db, worker_id, job_id) != lease_digest):
                raise ValueError("STOP supervisor start has no matching Arena lease")
            execution = db.execute(
                "SELECT worker_id,job_id,instance_id FROM worker_native_stop_executions "
                "WHERE lease_sha256=?", (lease_digest,),
            ).fetchone()
            if self._native_stop_handoff(db, worker_id) != (job_id, lease_digest):
                raise ValueError("STOP execution requires an exact Worker handoff")
            if execution == (worker_id, job_id, instance_id):
                return
            if execution is not None:
                if not stop_claim and self._poll_stop_instruction(db, worker_id).get("action") == "stop_checkpoint":
                    raise ValueError("STOP supervisor cannot register after STOP was requested")
                raise ValueError("STOP supervisor cannot replace the registered execution")
            if stop_claim:
                # The independently trusted supervisor claims an EMPTY isolated
                # Binder, never opens a model, and still must observe its death.
                # This closes offer -> STOP -> first registration without
                # authorizing a replacement of any previously registered owner.
                self.jobs._reject_pending_resume(db, worker_id)
                instruction = self._poll_stop_instruction(db, worker_id)
                if (instruction.get("action") != "stop_checkpoint"
                        or instruction.get("job_id") != job_id
                        or instruction.get("lease_token_sha256") != lease_digest
                        or self._bound_arena_checkpoint(db, worker_id, job_id) is None):
                    raise ValueError("No matching STOP for empty supervisor claim")
            else:
                if db.execute(
                    "SELECT 1 FROM worker_update_pause_requests WHERE worker_id=?",
                    (worker_id,),
                ).fetchone():
                    raise ValueError("STOP supervisor cannot register after STOP was requested")
                if self._active_supervisor_job(db, worker_id, self.clock()) is None:
                    raise ValueError("STOP handoff is no longer active")
            inserted = db.execute(
                "INSERT INTO worker_native_stop_executions "
                "(lease_sha256,worker_id,job_id,instance_id,started_signature) VALUES (?,?,?,?,?) "
                "ON CONFLICT DO NOTHING",
                (lease_digest, worker_id, job_id, instance_id, signature),
            )
            if inserted.rowcount != 1:
                raise ValueError("STOP supervisor instance was already used")

    def poll_native_stop_execution(self, evidence, signature, *, admit=lambda: None):
        """Read a STOP instruction for the exact registered and active executor."""
        from remote_worker_stop_observer import observation_bytes

        evidence = evidence.copy() if type(evidence) is dict else None
        message = observation_bytes("poll", evidence)
        worker_id, job_id, lease_digest, instance_id = (
            evidence[name] for name in ("worker_id", "job_id", "lease_sha256", "instance_id")
        )
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            self._verify_native_stop_observation(db, worker_id, message, signature)
            admit()
            execution = db.execute(
                "SELECT 1 FROM worker_native_stop_executions "
                "WHERE lease_sha256=? AND worker_id=? AND job_id=? AND instance_id=? AND request_id IS NULL",
                (lease_digest, worker_id, job_id, instance_id),
            ).fetchone()
            active = db.execute(
                "SELECT 1 FROM worker_job_safety WHERE worker_id=? AND job_id=? "
                "AND state='running' AND deadline>?",
                (worker_id, job_id, self.clock()),
            ).fetchone()
            if (not execution or not active or self._stop_lease_digest(db, worker_id, job_id) != lease_digest
                    or self._native_stop_handoff(db, worker_id) != (job_id, lease_digest)):
                raise ValueError("STOP supervisor poll has no matching active execution")
            instruction = self._poll_stop_instruction(db, worker_id)
            if instruction["action"] == "none":
                return {"state": "waiting"}
            if (instruction["action"] != "stop_checkpoint" or instruction["job_id"] != job_id
                    or instruction.get("lease_token_sha256") != lease_digest):
                raise ValueError("STOP supervisor instruction does not match the execution")
            return {"state": "stop_requested", "request_id": instruction["request_id"]}

    def record_supervised_completion(self, evidence, signature, *, admit=lambda: None):
        """Independent supervisor receipt, not a chess commit or a STOP ACK.

        The trusted observer signs only after collecting the exact executor's
        result and observing that Binder's planned termination. STOP can win
        before the receipt or later, before Arena applies the move.
        """
        from remote_worker_assignment import credential_for_worker
        from remote_worker_inference_delivery import WorkerInferenceDelivery
        from remote_worker_protocol import validate_job
        from remote_worker_stop_observer import observation_bytes

        evidence = evidence.copy() if type(evidence) is dict else None
        message = observation_bytes("completed", evidence)
        worker_id, job_id, lease_digest, instance_id, uci = (
            evidence[name] for name in ("worker_id", "job_id", "lease_sha256", "instance_id", "uci")
        )
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self._verify_native_stop_observation(db, worker_id, message, signature)
            admit()
            now = self.clock()
            credential = credential_for_worker(db, worker_id)
            if credential is None or credential[2] is not None or not credential[1] > now:
                raise ValueError("Worker credential not current")
            registered = db.execute(
                "SELECT worker_id,job_id,instance_id,request_id,checkpoint_sha256,"
                "terminated_signature,termination_evidence_event FROM worker_native_stop_executions "
                "WHERE lease_sha256=?", (lease_digest,),
            ).fetchone()
            if registered is None or registered[:3] != (worker_id, job_id, instance_id):
                raise ValueError("Completion requires the exact registered execution")
            prior = db.execute(
                "SELECT uci,signature,stop_only_request_id FROM worker_native_stop_completed_results WHERE lease_sha256=?",
                (lease_digest,),
            ).fetchone()
            if prior is not None:
                if prior[0] != uci:
                    raise ValueError("Conflicting supervised result")
                try:
                    self._verify_native_stop_observation(db, worker_id, message, prior[1])
                except ValueError as exc:
                    raise ValueError("Stored completion evidence is invalid") from exc
            if registered[3] is not None:
                # Read-only retry after the exact STOP ACK, even after finalization.
                if (prior is None or registered[6] != "completed" or registered[5] != prior[1]
                        or registered[4] is None or prior[2] not in (None, registered[3])
                        or not self._receipt_exists(db, (worker_id, job_id, registered[3], lease_digest))):
                    raise ValueError("Completion conflicts with historical STOP")
                return self._completion_stop_receipt(job_id, lease_digest, registered[3], registered[4])
            self.jobs._reject_update_hold(db, worker_id)
            self.jobs._reject_pending_resume(db, worker_id)
            if self._native_stop_handoff(db, worker_id) != (job_id, lease_digest):
                raise ValueError("Completion requires the exact Worker handoff")
            active = db.execute(
                "SELECT 1 FROM worker_job_safety WHERE worker_id=? AND job_id=? "
                "AND state='running' AND deadline>?", (worker_id, job_id, now),
            ).fetchone()
            binding = self._arena_checkpoint_binding(db, worker_id, job_id)
            if not active or binding is None or self._bound_arena_checkpoint(db, worker_id, job_id) is None:
                raise ValueError("Completion has no current Arena assignment")
            job = validate_job(json.loads(binding[0]))
            if (job["version"] not in FENCED_VERSIONS or job["variant"] != "standard" or job["job_id"] != job_id
                    or hashlib.sha256(job["lease_token"].encode("ascii")).hexdigest() != lease_digest):
                raise ValueError("Completion lease differs from assignment")
            result = {"version": 2, "job_id": job_id, "lease_token": job["lease_token"], "uci": uci}
            instruction = self._poll_stop_instruction(db, worker_id)
            if instruction["action"] != "none":
                if (instruction["action"] != "stop_checkpoint" or instruction["job_id"] != job_id
                        or instruction.get("lease_token_sha256") != lease_digest):
                    raise ValueError("Completion has no matching pending STOP")
                # A completed observation proves death, not permission to commit UCI.
                # Preserve the signed bytes even when STOP won before first delivery.
                from remote_worker_protocol import validate_result
                from elimination_chess import board_for_variant
                validate_result(result, job, board_for_variant(job["fen"], job["variant"]))
                request_id = instruction["request_id"]
                digest = self._supervised_checkpoint_digest(db, worker_id, job_id)
                if prior is None:
                    if db.execute("SELECT 1 FROM worker_inference_results WHERE job_id=?", (job_id,)).fetchone():
                        raise ValueError("Existing result has no supervisor evidence")
                    db.execute(
                        "INSERT INTO worker_native_stop_completed_results "
                        "(lease_sha256,uci,signature,stop_only_request_id) VALUES (?,?,?,?)",
                        (lease_digest, uci, signature, request_id),
                    )
                saved_signature = self._completed_generation_evidence(db, worker_id, job_id, lease_digest, instance_id)
                if saved_signature is None:
                    raise ValueError("Missing completed STOP proof")
                proof = self._pending_supervisor_proof(db, lease_digest, request_id)
                if proof is not None:
                    if proof != (digest, saved_signature, "completed"):
                        raise ValueError("Conflicting pending STOP evidence")
                    self._verify_pending_supervisor_proof(db, worker_id, job_id, request_id, lease_digest, proof)
                if self._receipt_exists(db, (worker_id, job_id, request_id, lease_digest)):
                    self._commit_supervisor_ack(db, worker_id, job_id, request_id, lease_digest,
                                                digest, saved_signature, "completed")
                elif proof is None:
                    db.execute(
                        "INSERT INTO worker_native_stop_pending_proofs "
                        "(lease_sha256,request_id,checkpoint_sha256,signature,evidence_event) VALUES (?,?,?,?,?)",
                        (lease_digest, request_id, digest, saved_signature, "completed"),
                    )
                return self._completion_stop_receipt(job_id, lease_digest, request_id, digest)
            self.jobs._reject_pending_pause(db, worker_id)
            if prior is not None and prior[2] is not None:
                raise ValueError("STOP-only completion cannot become a result")
            receipt = WorkerInferenceDelivery._store_result_in_snapshot(db, worker_id, job, result, now)
            if prior is None:
                if receipt["state"] != "received_not_applied":
                    raise ValueError("Existing result has no supervisor evidence")
                db.execute(
                    "INSERT INTO worker_native_stop_completed_results (lease_sha256,uci,signature) VALUES (?,?,?)",
                    (lease_digest, uci, signature),
                )
            elif receipt["state"] != "already_received":
                raise ValueError("Supervised result receipt is missing")
            return receipt

    @staticmethod
    def _completion_stop_receipt(job_id, lease_digest, request_id, digest):
        return {"state": "stop_proof_recorded", "job_id": job_id, "lease_sha256": lease_digest,
                "request_id": request_id, "checkpoint_sha256": digest}

    def acknowledge_native_stop_from_arena(self, evidence, signature, *, admit=lambda: None):
        """Verify the supervisor, then commit a receipt-bound ACK and its evidence."""
        from remote_worker_stop_observer import observation_bytes

        evidence = evidence.copy() if type(evidence) is dict else None
        message = observation_bytes("terminated", evidence)
        worker_id, job_id, lease_digest, instance_id, request_id = (
            evidence[name] for name in ("worker_id", "job_id", "lease_sha256", "instance_id", "request_id")
        )
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self._verify_native_stop_observation(db, worker_id, message, signature)
            admit()
            execution = db.execute(
                "SELECT worker_id,job_id,instance_id,request_id,checkpoint_sha256 "
                "FROM worker_native_stop_executions WHERE lease_sha256=?", (lease_digest,),
            ).fetchone()
            if execution is None or execution[:3] != (worker_id, job_id, instance_id):
                raise ValueError("STOP supervisor termination has no matching execution")
            if execution[3] is not None:
                if execution[3] != request_id:
                    raise ValueError("STOP supervisor request differs from the accepted termination")
                # Historical retry returns only the digest committed by the original CAS.
                return execution[4]
            if self._native_stop_handoff(db, worker_id) != (job_id, lease_digest):
                raise ValueError("STOP termination requires an exact Worker handoff")
            instruction = self._poll_stop_instruction(db, worker_id)
            if instruction != {"action": "stop_checkpoint", "job_id": job_id,
                               "request_id": request_id, "lease_token_sha256": lease_digest}:
                raise ValueError("Stale pause acknowledgment")
            digest = self._supervised_checkpoint_digest(db, worker_id, job_id)
            proof = self._pending_supervisor_proof(db, lease_digest, request_id)
            if proof is not None:
                if proof[0] != digest:
                    raise ValueError("STOP checkpoint differs from the verified observation")
                self._verify_pending_supervisor_proof(db, worker_id, job_id, request_id, lease_digest, proof)
            if self._receipt_exists(db, (worker_id, job_id, request_id, lease_digest)):
                self._commit_supervisor_ack(
                    db, worker_id, job_id, request_id, lease_digest, *(proof or (digest, signature, "terminated")),
                )
                return digest
            if proof is None:
                db.execute(
                    "INSERT INTO worker_native_stop_pending_proofs "
                    "(lease_sha256,request_id,checkpoint_sha256,signature,evidence_event) VALUES (?,?,?,?,?)",
                    (lease_digest, request_id, digest, signature, "terminated"),
                )
        return None

    @staticmethod
    def _pending_supervisor_proof(db, lease_digest, request_id):
        return db.execute(
            "SELECT checkpoint_sha256,signature,evidence_event FROM worker_native_stop_pending_proofs "
            "WHERE lease_sha256=? AND request_id=?", (lease_digest, request_id),
        ).fetchone()

    def _completed_generation_evidence(self, db, worker_id, job_id, lease_digest, instance_id):
        """Revalidate the durable, independently signed planned-exit observation."""
        from remote_worker_protocol import validate_job, validate_result
        from remote_worker_stop_observer import observation_bytes
        from elimination_chess import board_for_variant

        completed = db.execute(
            "SELECT uci,signature,stop_only_request_id FROM worker_native_stop_completed_results WHERE lease_sha256=?",
            (lease_digest,),
        ).fetchone()
        if completed is None:
            return None
        uci, signature, stop_only_request = completed
        evidence = {"worker_id": worker_id, "job_id": job_id, "lease_sha256": lease_digest,
                    "instance_id": instance_id, "uci": uci}
        self._verify_native_stop_observation(db, worker_id, observation_bytes("completed", evidence), signature)
        binding = self._arena_checkpoint_binding(db, worker_id, job_id)
        if binding is None:
            raise ValueError("Completed generation lost its Arena assignment")
        job = validate_job(json.loads(binding[0]))
        if (job["version"] not in FENCED_VERSIONS or job["job_id"] != job_id
                or hashlib.sha256(job["lease_token"].encode("ascii")).hexdigest() != lease_digest):
            raise ValueError("Completed generation lease changed")
        receipt = db.execute(
            "SELECT result_json FROM worker_inference_results WHERE worker_id=? AND job_id=?",
            (worker_id, job_id),
        ).fetchone()
        if stop_only_request is not None:
            instruction = self._poll_stop_instruction(db, worker_id)
            if (receipt is not None or instruction != {"action": "stop_checkpoint", "job_id": job_id,
                    "request_id": stop_only_request, "lease_token_sha256": lease_digest}):
                raise ValueError("STOP-only completed proof has no exact pending STOP")
            validate_result({"version": 2, "job_id": job_id, "lease_token": job["lease_token"], "uci": uci},
                            job, board_for_variant(job["fen"], job["variant"]))
            return signature
        if receipt is None:
            raise ValueError("Completed generation result receipt missing")
        result = validate_result(json.loads(receipt[0]), job,
                                 board_for_variant(job["fen"], job.get("variant", "standard")))
        if result.uci() != uci:
            raise ValueError("Completed generation result changed")
        return signature

    def _verify_pending_supervisor_proof(self, db, worker_id, job_id, request_id, lease_digest, proof):
        from remote_worker_stop_observer import observation_bytes

        execution = db.execute(
            "SELECT worker_id,job_id,instance_id,request_id FROM worker_native_stop_executions "
            "WHERE lease_sha256=?", (lease_digest,),
        ).fetchone()
        if (execution is None or execution[:2] != (worker_id, job_id) or execution[3] is not None
                or self._native_stop_handoff(db, worker_id) != (job_id, lease_digest)):
            raise ValueError("Pending proof has no exact live supervisor execution")
        evidence = {"worker_id": worker_id, "job_id": job_id, "lease_sha256": lease_digest,
                    "instance_id": execution[2], "request_id": request_id}
        if proof[2] == "terminated":
            self._verify_native_stop_observation(db, worker_id, observation_bytes("terminated", evidence), proof[1])
        elif proof[2] == "completed":
            signature = self._completed_generation_evidence(db, worker_id, job_id, lease_digest, execution[2])
            if signature is None or signature != proof[1]:
                raise ValueError("Completed generation evidence differs from the STOP binding")
        else:
            raise ValueError("Unknown STOP evidence provenance")

    def _bind_completed_stop_proof(self, db, worker_id, job_id, request_id, lease_digest):
        """Bind prior observed death to this exact STOP without inventing a signature.

        The signed completed event predates the request. Arena owns this new
        request/lease/checkpoint binding; the ordinary STOP receipt is still
        mandatory before ACK. No completion evidence means no binding.
        """
        if lease_digest is None or self._pending_supervisor_proof(db, lease_digest, request_id) is not None:
            return
        execution = db.execute(
            "SELECT worker_id,job_id,instance_id,request_id FROM worker_native_stop_executions "
            "WHERE lease_sha256=?", (lease_digest,),
        ).fetchone()
        if (execution is None or execution[:2] != (worker_id, job_id) or execution[3] is not None
                or self._native_stop_handoff(db, worker_id) != (job_id, lease_digest)):
            return
        try:
            signature = self._completed_generation_evidence(db, worker_id, job_id, lease_digest, execution[2])
            if signature is None:
                return
            digest = self._supervised_checkpoint_digest(db, worker_id, job_id)
        except (ValueError, TypeError):
            # STOP must remain requested even if stored evidence cannot be
            # trusted. Neither receipt nor a stale result is proof.
            return
        if self._receipt_exists(db, (worker_id, job_id, request_id, lease_digest)):
            self._commit_supervisor_ack(db, worker_id, job_id, request_id, lease_digest,
                                        digest, signature, "completed")
        else:
            db.execute(
                "INSERT INTO worker_native_stop_pending_proofs "
                "(lease_sha256,request_id,checkpoint_sha256,signature,evidence_event) VALUES (?,?,?,?,?)",
                (lease_digest, request_id, digest, signature, "completed"),
            )

    def _supervised_checkpoint_digest(self, db, worker_id, job_id):
        checkpoint = self._bound_arena_checkpoint(db, worker_id, job_id)
        if checkpoint is None:
            raise ValueError("Stopped assignment has no Arena checkpoint binding")
        return hashlib.sha256(self._canonical_checkpoint(checkpoint).encode("utf-8")).hexdigest()

    def _commit_supervisor_ack(self, db, worker_id, job_id, request_id, lease_digest, digest, signature, event):
        if event not in ("terminated", "completed"):
            raise ValueError("Unknown STOP evidence provenance")
        saved = db.execute(
            "UPDATE worker_native_stop_executions SET request_id=?,checkpoint_sha256=?,terminated_signature=?,"
            "termination_evidence_event=? "
            "WHERE lease_sha256=? AND worker_id=? AND job_id=? AND request_id IS NULL",
            (request_id, digest, signature, event, lease_digest, worker_id, job_id),
        )
        if saved.rowcount != 1:
            raise ValueError("STOP supervisor evidence changed concurrently")
        self._acknowledge_in_transaction(db, worker_id, job_id, request_id, lease_digest, digest)
        db.execute(
            "DELETE FROM worker_native_stop_pending_proofs WHERE lease_sha256=? AND request_id=?",
            (lease_digest, request_id),
        )

    def read_supervised_stop_for_worker(self, worker_id, token, *, admit=lambda: None):
        """Return the exact STOP2 identity to its Worker only after verifying termination."""
        from remote_worker_tokens import WorkerTokenStore

        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            now = self.clock()
            if not WorkerTokenStore.authenticate_in_snapshot(db, worker_id, token, clock=lambda: now):
                raise PermissionError("Worker authentication failed")
            admit()
            instruction = self._poll_stop_instruction(db, worker_id)
            lease_digest = instruction.get("lease_token_sha256")
            if lease_digest is None:
                return {"state": "no_supervised_stop_proof"}
            job_id, request_id = instruction["job_id"], instruction["request_id"]
            if self._native_stop_handoff(db, worker_id) != (job_id, lease_digest):
                return {"state": "no_supervised_stop_proof"}
            proof = self._pending_supervisor_proof(db, lease_digest, request_id)
            if proof is None:
                return {"state": "no_supervised_stop_proof"}
            if proof[0] != self._supervised_checkpoint_digest(db, worker_id, job_id):
                raise ValueError("STOP checkpoint differs from the verified observation")
            self._verify_pending_supervisor_proof(db, worker_id, job_id, request_id, lease_digest, proof)
            binding = self._arena_checkpoint_binding(db, worker_id, job_id)
            lease_token = json.loads(binding[0])["lease_token"]
            self._validate_native_stop(db, worker_id, job_id, request_id, lease_token, now)
            return {"state": "supervised_stop_verified", "job_id": job_id, "request_id": request_id,
                    "lease_token": lease_token, "lease_sha256": lease_digest,
                    "checkpoint_sha256": proof[0]}

    @staticmethod
    def _arena_checkpoint_binding(db, worker_id, job_id):
        # Older databases and v4 assignments without tournament context
        # can still be fenced, but cannot produce an Arena-bound STOP ACK.
        columns = {row[1] for row in db.execute("PRAGMA table_info(worker_inference_assignments)")}
        if "stop_predecessor_sha256" not in columns:
            return None
        row = db.execute(
            "SELECT job_json, stop_tournament_id, stop_pairing_id, stop_predecessor_sha256 "
            "FROM worker_inference_assignments WHERE worker_id=? AND job_id=?",
            (worker_id, job_id),
        ).fetchone()
        if row is None or all(field is None for field in row[1:]):
            return None
        return row

    def _bound_arena_checkpoint(self, db, worker_id, job_id):
        row = self._arena_checkpoint_binding(db, worker_id, job_id)
        if row is None:
            return None
        from remote_worker_checkpoint_verifier import native_stop_checkpoint_from_arena

        return native_stop_checkpoint_from_arena(
            db, json.loads(row[0]), tournament_id=row[1],
            pairing_id=row[2], predecessor_sha256=row[3],
        )

    def _validate_ack_identity(self, worker_id, job_id, request_id):
        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        if not isinstance(request_id, str) or len(request_id) != 32 or (
            not all(ch in "0123456789abcdef" for ch in request_id)
        ):
            raise ValueError("Invalid pause request")

    def _acknowledge_in_transaction(self, db, worker_id, job_id, request_id,
                                    lease_token_sha256, checkpoint_sha256):
        self.jobs._reject_update_hold(db, worker_id)
        row = db.execute(
            """SELECT job_id,request_id,phase,stop_lease_sha256,ack_checkpoint_sha256
            FROM worker_update_pause_requests WHERE worker_id=?""",
            (worker_id,),
        ).fetchone()
        active = db.execute(
            """SELECT job_id,state,deadline FROM worker_job_safety WHERE worker_id=?""",
            (worker_id,),
        ).fetchone()
        if (not row or row[:2] != (job_id, request_id)
                or not active or active[:2] != (job_id, "running")
                or active[2] is None or active[2] <= self.clock()):
            raise ValueError("Stale pause acknowledgment")
        lease_digest = self._stop_lease_digest(db, worker_id, job_id)
        if lease_digest != row[3]:
            raise ValueError("STOP acknowledgment has a stale or missing lease")
        if lease_digest is not None:
            if (not isinstance(lease_token_sha256, str)
                    or len(lease_token_sha256) != 64 or not lease_token_sha256.isascii()
                    or not secrets.compare_digest(lease_digest, lease_token_sha256)):
                raise ValueError("STOP acknowledgment has a stale or missing lease")
            report = db.execute(
                "SELECT job_id,request_id,lease_sha256 FROM worker_native_stop_reports "
                "WHERE worker_id=?", (worker_id,),
            ).fetchone()
            if report != (job_id, request_id, lease_digest):
                raise ValueError("Missing or mismatched native STOP report")
            if (not isinstance(checkpoint_sha256, str) or len(checkpoint_sha256) != 64
                    or not all(ch in "0123456789abcdef" for ch in checkpoint_sha256)):
                raise ValueError("A canonical checkpoint digest is required for v4 STOP acknowledgment")
            if row[2] == "acknowledged":
                if row[4] != checkpoint_sha256:
                    raise ValueError("STOP acknowledgment checkpoint digest differs")
                return
        elif lease_token_sha256 is not None:
            raise ValueError("STOP acknowledgment lease does not match the job protocol")
        elif checkpoint_sha256 is not None:
            raise ValueError("STOP acknowledgment checkpoint digest requires v4")
        if row[2] != "requested":
            raise ValueError("Stale pause acknowledgment")
        changed = db.execute(
            """UPDATE worker_update_pause_requests
            SET phase='acknowledged',acknowledged_at=?,ack_checkpoint_sha256=?
            WHERE worker_id=? AND job_id=? AND request_id=? AND phase='requested'
            AND stop_lease_sha256 IS ?""",
            (self.clock(), checkpoint_sha256, worker_id, job_id, request_id, lease_digest),
        )
        if changed.rowcount != 1:
            raise ValueError("Pause acknowledgment changed concurrently")

    @staticmethod
    def _canonical_checkpoint(checkpoint):
        try:
            return json.dumps(checkpoint, sort_keys=True, ensure_ascii=False,
                              separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError("Checkpoint cannot be serialized safely") from error

    def finalize_verified_pause(self, worker_id, job_id, request_id, *,
                                hold_token, checkpoint, worker_stopped_verified,
                                checkpoint_verifier):
        """Atomically preserve resume state and reserve a stopped Worker.

        INTERNAL trusted coordinator API, not an HTTP worker endpoint.
        The execution transport must establish actual STOP and pass a
        trusted application-level checkpoint verifier. Digest integrity
        alone never authenticates a remote Worker or validates legal moves.
        """
        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        if not isinstance(request_id, str) or not (
            len(request_id) == 32 and all(c in "0123456789abcdef" for c in request_id)
        ):
            raise ValueError("Invalid pause request ID")
        if not isinstance(hold_token, str) or not (
            len(hold_token) == 64 and all(c in "0123456789abcdef" for c in hold_token)
        ):
            raise ValueError("Invalid client-journaled update hold token")
        if worker_stopped_verified is not True:
            raise ValueError("Trusted STOP acknowledgment is required")
        if not isinstance(checkpoint, dict) or (
            checkpoint.get("schema_version") != 1 or
            checkpoint.get("job_id") != job_id or
            checkpoint.get("resume_mode") not in ("resume", "restart") or
            not isinstance(checkpoint.get("payload"), dict)
        ):
            raise ValueError("Invalid resume checkpoint")
        if not callable(checkpoint_verifier) or checkpoint_verifier(checkpoint) is not True:
            raise ValueError("Checkpoint not verified by coordinator")
        canonical = self._canonical_checkpoint(checkpoint)
        if not 0 < len(canonical.encode("utf-8")) <= 1024 * 1024:
            raise ValueError("Checkpoint exceeds safe limit")
        sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self._finalize_pause_in_transaction(
                db, worker_id, job_id, request_id, hold_token=hold_token,
                checkpoint=checkpoint, canonical=canonical, sha256=sha256, now=self.clock(),
            )
        return {"worker_id": worker_id, "job_id": job_id,
                "request_id": request_id, "sha256": sha256}

    def _finalize_pause_in_transaction(self, db, worker_id, job_id, request_id, *,
                                       hold_token, checkpoint, canonical, sha256, now):
        """Shared finalization; caller owns the immediate transaction."""
        if not db.in_transaction:
            raise RuntimeError("Pause finalization requires a transaction")
        self.jobs._reject_update_hold(db, worker_id)
        self.jobs._reject_released_update_hold(db, worker_id, hold_token)
        if db.execute(
            "SELECT 1 FROM worker_update_resume WHERE worker_id=?", (worker_id,)
        ).fetchone():
            raise ValueError("Existing resume checkpoint must be reconciled")
        pause = db.execute(
            "SELECT job_id,request_id,phase,stop_lease_sha256,ack_checkpoint_sha256 FROM worker_update_pause_requests "
            "WHERE worker_id=?", (worker_id,)
        ).fetchone()
        job = db.execute(
            "SELECT job_id,state,deadline FROM worker_job_safety WHERE worker_id=?",
            (worker_id,)
        ).fetchone()
        if not pause or pause[:3] != (job_id, request_id, "acknowledged") or not job or (
            job[0] != job_id or job[1] != "running" or
            job[2] is None or job[2] <= now
        ):
            raise ValueError("Pause ACK or execution lease no longer valid")
        lease_digest = self._stop_lease_digest(db, worker_id, job_id)
        if lease_digest != pause[3]:
            raise ValueError("STOP finalization has a stale or missing lease")
        if lease_digest is not None:
            report = db.execute(
                "SELECT job_id,request_id,lease_sha256 FROM worker_native_stop_reports "
                "WHERE worker_id=?", (worker_id,),
            ).fetchone()
            if report != (job_id, request_id, lease_digest):
                raise ValueError("Missing or mismatched native STOP report")
            if pause[4] != sha256:
                raise ValueError("Final checkpoint does not match the v4 STOP acknowledgment")
            predecessor = self._bound_arena_checkpoint(db, worker_id, job_id)
            if predecessor is not None and predecessor != checkpoint:
                raise ValueError("Final checkpoint no longer matches the Arena assignment")
        db.execute(
            """INSERT INTO worker_update_resume
            (worker_id,job_id,request_id,checkpoint_json,checkpoint_sha256,created_at)
            VALUES (?,?,?,?,?,?)""",
            (worker_id, job_id, request_id, canonical, sha256, now)
        )
        db.execute(
            """INSERT INTO worker_update_holds
            (worker_id,hold_token,created_at,expires_at)
            VALUES (?,?,?,?)""",
            (worker_id, hold_token, now, now + 300)
        )
        changed = db.execute(
            """UPDATE worker_job_safety
            SET state='unknown',job_id=NULL,deadline=NULL,updated_at=?
            WHERE worker_id=? AND state='running' AND job_id=?""",
            (now, worker_id, job_id)
        )
        if changed.rowcount != 1:
            raise ValueError("Pause finalization changed concurrently")
        persisted = db.execute(
            "SELECT checkpoint_json,checkpoint_sha256 FROM worker_update_resume "
            "WHERE worker_id=?", (worker_id,)
        ).fetchone()
        if persisted != (canonical, sha256) or (
            hashlib.sha256(persisted[0].encode("utf-8")).hexdigest() != persisted[1]
        ):
            raise RuntimeError("Durable resume checkpoint readback failed")

    def _verify_committed_update_stop(self, db, worker_id, job_id, request_id,
                                      lease_sha256, checkpoint_sha256):
        from remote_worker_stop_observer import observation_bytes
        from remote_worker_protocol import validate_job, validate_result
        from elimination_chess import board_for_variant

        pause = db.execute(
            "SELECT job_id,request_id,phase,stop_lease_sha256,ack_checkpoint_sha256,acknowledged_at "
            "FROM worker_update_pause_requests WHERE worker_id=?", (worker_id,),
        ).fetchone()
        if (not pause or pause[:5] != (job_id, request_id, "acknowledged",
                                       lease_sha256, checkpoint_sha256)
                or pause[5] is None
                or self._native_stop_handoff(db, worker_id) != (job_id, lease_sha256)
                or not self._receipt_exists(db, (worker_id, job_id, request_id, lease_sha256))):
            raise ValueError("Exact supervised STOP ACK required")
        execution = db.execute(
            "SELECT worker_id,job_id,instance_id,request_id,checkpoint_sha256,"
            "terminated_signature,termination_evidence_event "
            "FROM worker_native_stop_executions WHERE lease_sha256=?", (lease_sha256,),
        ).fetchone()
        if (not execution or execution[:2] != (worker_id, job_id)
                or execution[3:5] != (request_id, checkpoint_sha256)):
            raise ValueError("Committed STOP observation does not match ACK")
        evidence = {"worker_id": worker_id, "job_id": job_id,
                    "lease_sha256": lease_sha256, "instance_id": execution[2]}
        event = execution[6]
        if event == "terminated":
            evidence["request_id"] = request_id
        elif event == "completed":
            completed = db.execute(
                "SELECT uci,signature,stop_only_request_id FROM worker_native_stop_completed_results "
                "WHERE lease_sha256=?", (lease_sha256,),
            ).fetchone()
            binding = self._arena_checkpoint_binding(db, worker_id, job_id)
            if (not completed or completed[1] != execution[5] or binding is None
                    or completed[2] not in (None, request_id)):
                raise ValueError("Committed completion observation does not match ACK")
            job = validate_job(json.loads(binding[0]))
            if (job["version"] not in FENCED_VERSIONS or job["job_id"] != job_id
                    or hashlib.sha256(job["lease_token"].encode("ascii")).hexdigest() != lease_sha256):
                raise ValueError("Completed generation lease changed")
            receipt = db.execute(
                "SELECT result_json FROM worker_inference_results WHERE worker_id=? AND job_id=?",
                (worker_id, job_id),
            ).fetchone()
            if completed[2] is not None:
                if receipt is not None:
                    raise ValueError("STOP-only completion has a result receipt")
                result = {"version": 2, "job_id": job_id, "lease_token": job["lease_token"],
                          "uci": completed[0]}
            else:
                if receipt is None:
                    raise ValueError("Completed generation lost its result receipt")
                result = json.loads(receipt[0])
            move = validate_result(result, job, board_for_variant(job["fen"], job["variant"]))
            if move.uci() != completed[0]:
                raise ValueError("Completed generation result changed")
            evidence["uci"] = completed[0]
        else:
            raise ValueError("Unknown committed STOP evidence provenance")
        self._verify_native_stop_observation(db, worker_id, observation_bytes(event, evidence), execution[5])

    def read_interrupted_update_offer(self, worker_id, *, machine_token):
        """Read exact eligible STOP identity, not a reservation or authorization."""
        self.jobs._id(worker_id)
        if not isinstance(machine_token, str) or not machine_token:
            raise PermissionError("Current Worker credential required")
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            self.jobs._authenticate_update_worker(db, worker_id, machine_token)
            self.jobs._reject_update_hold(db, worker_id)
            self.jobs._reject_pending_resume(db, worker_id)
            pause = db.execute(
                "SELECT job_id,request_id,stop_lease_sha256,ack_checkpoint_sha256 "
                "FROM worker_update_pause_requests WHERE worker_id=? AND phase='acknowledged'",
                (worker_id,),
            ).fetchone()
            if pause is None or any(value is None for value in pause):
                raise ValueError("Exact supervised STOP ACK required")
            job_id, request_id, lease_sha256, checkpoint_sha256 = pause
            self._verify_committed_update_stop(db, worker_id, *pause)
            checkpoint = self._bound_arena_checkpoint(db, worker_id, job_id)
            active = db.execute(
                "SELECT job_id,state,deadline FROM worker_job_safety WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            if (checkpoint is None or self._stop_lease_digest(db, worker_id, job_id) != lease_sha256
                    or hashlib.sha256(self._canonical_checkpoint(checkpoint).encode("utf-8")).hexdigest()
                    != checkpoint_sha256 or not active or active[:2] != (job_id, "running")
                    or active[2] is None or active[2] <= self.clock()):
                raise ValueError("Exact Arena checkpoint or stopped lease differs")
            self.jobs._authenticate_update_worker(db, worker_id, machine_token)
            return {"job_id": job_id, "request_id": request_id,
                    "lease_sha256": lease_sha256, "checkpoint_sha256": checkpoint_sha256}

    def finalize_supervised_update(self, worker_id, job_id, request_id, *,
                                   machine_token, origin, lease_sha256, checkpoint_sha256,
                                   release_operation_id, hold_token, require_existing=False):
        """Internal B1 contract, NOT an HTTP endpoint or installation authorization.

        The trusted coordinator caller supplies its canonical origin, never an
        untrusted Host/header. B2 must durably journal the exact operation before
        transport and enforce native origin/credential binding. No caller-supplied
        STOP boolean, checkpoint bytes or verification callback is accepted.
        """
        import re
        from urllib.parse import urlsplit
        from remote_worker_checkpoint_verifier import verify_chess_checkpoint

        if type(require_existing) is not bool:
            raise ValueError("Invalid interrupted update check mode")
        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        for value, length in ((request_id, 32), (lease_sha256, 64),
                              (checkpoint_sha256, 64), (release_operation_id, 64), (hold_token, 64)):
            if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{%d}" % length, value):
                raise ValueError("Invalid interrupted update identity")
        if not isinstance(machine_token, str) or not machine_token:
            raise PermissionError("Current Worker credential required")
        if not isinstance(origin, str):
            raise ValueError("Expected canonical coordinator origin")
        host = urlsplit(origin).hostname
        if (not host or origin != f"https://{host}" or len(host) > 253
                or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                       for label in host.split("."))):
            raise ValueError("Expected canonical coordinator origin")
        hold_sha256 = hashlib.sha256(hold_token.encode("ascii")).hexdigest()
        identity = (worker_id, job_id, lease_sha256, checkpoint_sha256, origin,
                    release_operation_id, hold_sha256)
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self.jobs._authenticate_update_worker(db, worker_id, machine_token)
            now = self.clock()
            receipt = db.execute(
                "SELECT worker_id,job_id,lease_sha256,checkpoint_sha256,origin,"
                "release_operation_id,hold_sha256,created_at,expires_at "
                "FROM worker_interrupted_update_receipts WHERE request_id=?", (request_id,),
            ).fetchone()
            if receipt is not None:
                if receipt[:7] != identity:
                    raise ValueError("Interrupted update operation identity differs")
                # Historical retry never reacquires a hold or refreshes its TTL.
                created, expires = receipt[7:]
            else:
                if require_existing:
                    raise ValueError("Interrupted update receipt missing")
                self._verify_committed_update_stop(
                    db, worker_id, job_id, request_id, lease_sha256, checkpoint_sha256,
                )
                checkpoint = self._bound_arena_checkpoint(db, worker_id, job_id)
                if checkpoint is None or not verify_chess_checkpoint(checkpoint):
                    raise ValueError("Verified Arena checkpoint required")
                canonical = self._canonical_checkpoint(checkpoint)
                if (not 0 < len(canonical.encode("utf-8")) <= 1024 * 1024
                        or hashlib.sha256(canonical.encode("utf-8")).hexdigest() != checkpoint_sha256
                        or self._stop_lease_digest(db, worker_id, job_id) != lease_sha256):
                    raise ValueError("Exact Arena checkpoint or stopped lease differs")
                # Existing helper enforces current lease, ACK, hold, resource and
                # journal fences and performs checkpoint/hold/unknown atomically.
                self.jobs._authenticate_update_worker(db, worker_id, machine_token)
                now = self.clock()
                self._finalize_pause_in_transaction(
                    db, worker_id, job_id, request_id, hold_token=hold_token,
                    checkpoint=checkpoint, canonical=canonical, sha256=checkpoint_sha256, now=now,
                )
                created, expires = now, now + 300
                db.execute(
                    "INSERT INTO worker_interrupted_update_receipts VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (request_id, *identity, created, expires),
                )
            hold = db.execute(
                "SELECT hold_token,created_at,expires_at FROM worker_update_holds WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            released = db.execute(
                "SELECT released_at_unix_ms FROM worker_update_release_receipts "
                "WHERE worker_id=? AND hold_sha256=?", (worker_id, hold_sha256),
            ).fetchone()
            if released:
                if hold and secrets.compare_digest(hold[0], hold_token):
                    raise ValueError("Released hold was reused")
                state = "released"
            else:
                if hold != (hold_token, created, expires):
                    raise ValueError("Interrupted update hold does not match receipt")
                saved = self._decode_resume_checkpoint(db.execute(
                    "SELECT job_id,request_id,checkpoint_json,checkpoint_sha256 FROM worker_update_resume "
                    "WHERE worker_id=?", (worker_id,),
                ).fetchone())
                safety = db.execute(
                    "SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?", (worker_id,),
                ).fetchone()
                if (saved is None or (saved["job_id"], saved["request_id"], saved["sha256"])
                        != (job_id, request_id, checkpoint_sha256)
                        or safety != ("unknown", None, None)):
                    raise ValueError("Interrupted update checkpoint or safety state changed")
                self._verify_committed_update_stop(
                    db, worker_id, job_id, request_id, lease_sha256, checkpoint_sha256,
                )
                if (self._stop_lease_digest(db, worker_id, job_id) != lease_sha256
                        or self._bound_arena_checkpoint(db, worker_id, job_id) != saved["checkpoint"]):
                    raise ValueError("Interrupted update Arena binding changed")
                from remote_worker_assignment import reject_resource_reservation
                reject_resource_reservation(db, worker_id)
                self.jobs._reject_model_maintenance_hold(db, worker_id)
                if self.jobs._journal_init_fenced(db, worker_id):
                    raise ValueError("Worker journal initialization fenced")
                now = self.clock()
                state = "reserved" if created <= now < expires else "expired"
            self.jobs._authenticate_update_worker(db, worker_id, machine_token)
            return {"worker_id": worker_id, "job_id": job_id, "request_id": request_id,
                    "lease_sha256": lease_sha256, "checkpoint_sha256": checkpoint_sha256,
                    "release_operation_id": release_operation_id, "hold_sha256": hold_sha256,
                    "origin": origin, "created_at": created, "expires_at": expires,
                    "state": state, "install_allowed": False, "resume_available": False}

    def read_resume_checkpoint(self, worker_id):
        """Integrity-checked read for a future trusted resume dispatcher.

        Does not clear the hold, resume inference or expose a secret.
        """
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            row = db.execute(
                "SELECT job_id,request_id,checkpoint_json,checkpoint_sha256 "
                "FROM worker_update_resume WHERE worker_id=?", (worker_id,)
            ).fetchone()
        return self._decode_resume_checkpoint(row)

    @staticmethod
    def _decode_resume_checkpoint(row):
        if row is None:
            return None
        job_id, request_id, raw, digest = row
        if hashlib.sha256(raw.encode("utf-8")).hexdigest() != digest:
            raise ValueError("Corrupted durable resume checkpoint")
        try:
            checkpoint = json.loads(raw)
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError("Malformed durable resume checkpoint") from error
        if not isinstance(checkpoint, dict) or checkpoint.get("job_id") != job_id or (
            checkpoint.get("schema_version") != 1 or
            checkpoint.get("resume_mode") not in ("resume", "restart")
        ):
            raise ValueError("Mismatched durable resume checkpoint")
        return {"job_id": job_id, "request_id": request_id,
                "checkpoint": checkpoint, "sha256": digest}

    def resume_status(self, worker_id, *, machine_token=None):
        """Read checkpoint, task and reservation evidence in one authorized snapshot."""
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            self.jobs._authenticate_update_worker(db, worker_id, machine_token)
            saved = self._decode_resume_checkpoint(db.execute(
                "SELECT job_id,request_id,checkpoint_json,checkpoint_sha256 "
                "FROM worker_update_resume WHERE worker_id=?", (worker_id,),
            ).fetchone())
            if saved is None:
                return {"state": "no_checkpoint", "resume_available": False}
            worker = db.execute(
                "SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            hold = db.execute(
                "SELECT 1 FROM worker_update_holds WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            pause = db.execute(
                "SELECT job_id,request_id,phase,acknowledged_at FROM worker_update_pause_requests "
                "WHERE worker_id=?", (worker_id,),
            ).fetchone()
        if (worker != ("unknown", None, None) or not pause or pause[3] is None
                or pause[:3] != (saved["job_id"], saved["request_id"], "acknowledged")):
            state = "blocked"
        elif hold:
            state = "waiting_update_reconciliation"
        else:
            state = "awaiting_local_engine"
        return {
            "state": state,
            "resume_available": False,
            "job_id": saved["job_id"],
            "checkpoint_sha256": saved["sha256"],
        }

    def reconcile_resume(self, worker_id, job_id, request_id, *,
                         checkpoint_sha256, timeout_seconds,
                         worker_ready_verified, resume_accepted_verified,
                         checkpoint_verifier):
        """Commit a trusted worker's acceptance of the interrupted job.

        No remote transport is implemented here. The authenticated dispatcher
        must check installed version/signature, send exactly this checkpoint
        to the same worker, and obtain a durable, idempotent acceptance ACK
        before passing trusted evidence. Merely being online is insufficient.
        This CAS transaction simultaneously restores the active job lease and
        removes both pause/resume gates. Replays cannot reassign twice.
        """
        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        if not isinstance(request_id, str) or not (
            len(request_id) == 32 and all(c in "0123456789abcdef" for c in request_id)
        ):
            raise ValueError("Invalid pause request ID")
        if not isinstance(checkpoint_sha256, str) or not (
            len(checkpoint_sha256) == 64 and
            all(c in "0123456789abcdef" for c in checkpoint_sha256)
        ):
            raise ValueError("Invalid checkpoint digest")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 86400:
            raise ValueError("Invalid resumed execution lease")
        if worker_ready_verified is not True or resume_accepted_verified is not True:
            raise ValueError("Trusted Worker resume acceptance required")
        if not callable(checkpoint_verifier):
            raise ValueError("Trusted checkpoint verifier missing")
        now = self.clock()
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self.jobs._reject_update_hold(db, worker_id)
            row = db.execute(
                "SELECT job_id,request_id,checkpoint_json,checkpoint_sha256 "
                "FROM worker_update_resume WHERE worker_id=?", (worker_id,)
            ).fetchone()
            if row is None or row[:2] != (job_id, request_id) or (
                not secrets.compare_digest(row[3], checkpoint_sha256)
            ):
                raise ValueError("Resume checkpoint mismatch or already consumed")
            if hashlib.sha256(row[2].encode("utf-8")).hexdigest() != row[3]:
                raise ValueError("Corrupted resume checkpoint")
            try:
                checkpoint = json.loads(row[2])
            except (TypeError, json.JSONDecodeError) as error:
                raise ValueError("Invalid resume checkpoint JSON") from error
            if not isinstance(checkpoint, dict) or (
                checkpoint.get("schema_version") != 1 or
                checkpoint.get("job_id") != job_id or
                checkpoint.get("resume_mode") not in ("resume", "restart") or
                not isinstance(checkpoint.get("payload"), dict)
            ):
                raise ValueError("Wrong resume checkpoint identity")
            if checkpoint_verifier(checkpoint) is not True:
                raise ValueError("Coordinator rejected resume checkpoint")
            pause = db.execute(
                "SELECT job_id,request_id,phase,stop_lease_sha256 "
                "FROM worker_update_pause_requests WHERE worker_id=?",
                (worker_id,)
            ).fetchone()
            worker = db.execute(
                "SELECT job_id,state FROM worker_job_safety WHERE worker_id=?",
                (worker_id,)
            ).fetchone()
            if not pause or pause[:3] != (job_id, request_id, "acknowledged") or worker != (None, "unknown"):
                raise ValueError("Worker state not reconciled after update")
            if pause[3] is not None or self._stop_lease_digest(db, worker_id, job_id) is not None:
                raise ValueError("Fenced resume requires fresh lease and trusted acceptance")
            updated = db.execute(
                "UPDATE worker_job_safety SET job_id=?,state='running',"
                "deadline=?,updated_at=? "
                "WHERE worker_id=? AND job_id IS NULL AND state='unknown'",
                (job_id, now + timeout_seconds, now, worker_id)
            )
            if updated.rowcount != 1:
                raise ValueError("Worker execution lease was concurrently changed")
            db.execute(
                "DELETE FROM worker_update_resume WHERE worker_id=? "
                "AND job_id=? AND request_id=? AND checkpoint_sha256=?",
                (worker_id, job_id, request_id, checkpoint_sha256)
            )
            db.execute(
                "DELETE FROM worker_update_pause_requests WHERE worker_id=? "
                "AND job_id=? AND request_id=? AND phase='acknowledged'",
                (worker_id, job_id, request_id)
            )
        return {"worker_id": worker_id, "job_id": job_id, "state": "running"}

    def clear(self, worker_id, request_id):
        """Explicit cleanup after completed reconciliation; not automatic resume."""
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT request_id,stop_lease_sha256 FROM worker_update_pause_requests WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            if not row or not secrets.compare_digest(row[0], request_id):
                raise ValueError("Pause request mismatch")
            if row[1] is not None:
                raise ValueError("Fenced pause requires trusted reconciliation")
            if db.execute(
                "SELECT 1 FROM worker_update_resume WHERE worker_id=?", (worker_id,)
            ).fetchone():
                raise ValueError("Resume checkpoint pending; cleanup blocked")
            db.execute(
                "DELETE FROM worker_update_pause_requests WHERE worker_id=?", (worker_id,)
            )
