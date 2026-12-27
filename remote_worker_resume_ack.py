"""Durable Resume ACK and one-time activation of a fresh lease (Issue #309).

The reserved generation of #308 becomes the execution lease only after the
independently pinned supervisor signed that an isolated executor verified the
exact GGUF bytes and accepted the exact checkpoint. A Worker token, a downloaded
checkpoint or an online phone is never such proof.

Activation is one SQLite transaction: receipt, fresh lease, running state and
removal of both gates commit together or not at all. A retry reads the receipt
and changes nothing, so one stopped job can never get two generations.
"""
from contextlib import closing
import hashlib
import json
import secrets

from remote_worker_protocol import validate_job, validate_result
from remote_worker_resume_transport import _HEX32, _HEX64, ResumeCheckpointTransport
from remote_worker_stop_observer import resume_observation_bytes


class ResumeAcknowledgement(ResumeCheckpointTransport):
    def __init__(self, path, **clocks):
        super().__init__(path, **clocks)
        with closing(self.jobs._db()) as db, db:
            # request_id: one STOP allows at most one resumed generation, ever.
            db.execute("""CREATE TABLE IF NOT EXISTS worker_resume_receipts (
                resume_generation_id TEXT PRIMARY KEY, worker_id TEXT NOT NULL,
                job_id TEXT NOT NULL, request_id TEXT NOT NULL UNIQUE,
                checkpoint_sha256 TEXT NOT NULL, origin TEXT NOT NULL,
                credential_generation TEXT NOT NULL, model_sha256 TEXT NOT NULL,
                instance_id TEXT NOT NULL, stopped_lease_sha256 TEXT NOT NULL,
                signature BLOB NOT NULL, activated_at REAL NOT NULL,
                UNIQUE (worker_id, instance_id)
            )""")

    @staticmethod
    def _reply(resume_generation_id):
        # The public generation is the digest of the lease; never return the lease.
        return {"state": "resume_acknowledged", "resume_generation_id": resume_generation_id}

    @staticmethod
    def _drop_superseded_result(db, worker_id, job, stopped_lease_sha256):
        """STOP won before Arena applied this move, so it must be computed again.

        The unapplied receipt is bound to the stopped lease and would block the
        fresh one. Remove it only while the supervisor's signed copy remains.
        """
        row = db.execute("SELECT worker_id,result_json FROM worker_inference_results WHERE job_id=?",
                         (job["job_id"],)).fetchone()
        if row is None:
            return
        from elimination_chess import board_for_variant

        evidence = db.execute(
            "SELECT uci FROM worker_native_stop_completed_results "
            "WHERE lease_sha256=? AND stop_only_request_id IS NULL", (stopped_lease_sha256,),
        ).fetchone()
        move = validate_result(json.loads(row[1]), job, board_for_variant(job["fen"], job["variant"]))
        if row[0] != worker_id or evidence != (move.uci(),):
            raise ValueError("Unapplied result has no supervisor evidence")
        db.execute("DELETE FROM worker_inference_results WHERE worker_id=? AND job_id=? AND result_json=?",
                   (worker_id, job["job_id"], row[1]))

    def acknowledge(self, binding, resume_generation_id, *, instance_id, model_sha256,
                    signature, machine_token):
        """Verify the native acceptance and activate the fresh lease exactly once."""
        from remote_worker_inference_delivery import _revalidate_assignment_admission

        self._validate(binding, machine_token)
        for value, pattern in ((resume_generation_id, _HEX64), (instance_id, _HEX32),
                               (model_sha256, _HEX64)):
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise ValueError("Invalid resume acknowledgment identity")
        worker_id, job_id = binding.worker_id, binding.job_id
        message = resume_observation_bytes({
            "worker_id": worker_id, "job_id": job_id, "request_id": binding.request_id,
            "checkpoint_sha256": binding.checkpoint_sha256, "instance_id": instance_id,
            "model_sha256": model_sha256, "resume_generation_id": resume_generation_id,
        })
        identity = (worker_id, job_id, binding.request_id, binding.checkpoint_sha256, binding.origin,
                    binding.credential_generation, model_sha256, instance_id)
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self.jobs._authenticate_update_worker(db, worker_id, machine_token)
            self.pause._verify_native_stop_observation(db, worker_id, message, signature)
            saved = db.execute(
                "SELECT worker_id,job_id,request_id,checkpoint_sha256,origin,credential_generation,"
                "model_sha256,instance_id FROM worker_resume_receipts WHERE resume_generation_id=?",
                (resume_generation_id,),
            ).fetchone()
            if saved is not None:
                # Historical retry: says nothing about the current job state.
                if saved != identity:
                    raise ValueError("Resume acknowledgment differs from the receipt")
                return self._reply(resume_generation_id)

            self._eligible_checkpoint(db, binding)
            current = self._current(db, binding, machine_token)
            if current is None or not secrets.compare_digest(
                    self._public_generation(current[0]), resume_generation_id):
                raise ValueError("Resume authorization expired or replaced")
            if any(db.execute(f"SELECT 1 FROM {table} WHERE worker_id=? AND instance_id=?",
                              (worker_id, instance_id)).fetchone()
                   for table in ("worker_native_stop_executions", "worker_resume_receipts")):
                raise ValueError("A previous executor cannot accept the resume")
            if (db.execute("SELECT 1 FROM worker_idle_update_recovery WHERE worker_id=?",
                           (worker_id,)).fetchone()
                    or db.execute("SELECT 1 FROM worker_result_journal WHERE job_id=? "
                                  "OR (worker_id=? AND state='pending_application')",
                                  (job_id, worker_id)).fetchone()):
                raise ValueError("Worker has unresolved state")

            raw_job, admission = db.execute(
                "SELECT job_json,admission_json FROM worker_inference_assignments "
                "WHERE worker_id=? AND job_id=?", (worker_id, job_id),
            ).fetchone()
            job = validate_job(json.loads(raw_job))
            if job["model_sha256"] != model_sha256:
                raise ValueError("Resume acknowledgment names another model")
            _revalidate_assignment_admission(db, admission, model_sha256=model_sha256)
            stopped = hashlib.sha256(job["lease_token"].encode("ascii")).hexdigest()
            self._drop_superseded_result(db, worker_id, job, stopped)

            now = self.pause.clock()
            resumed = validate_job(dict(job, lease_token=current[0]))
            encoded = json.dumps(resumed, separators=(",", ":"), sort_keys=True,
                                 ensure_ascii=True, allow_nan=False)
            db.execute(
                "INSERT INTO worker_resume_receipts (resume_generation_id,worker_id,job_id,request_id,"
                "checkpoint_sha256,origin,credential_generation,model_sha256,instance_id,"
                "stopped_lease_sha256,signature,activated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (resume_generation_id, *identity, stopped, signature, now),
            )
            for statement, values in (
                ("UPDATE worker_inference_assignments SET job_json=? "
                 "WHERE worker_id=? AND job_id=? AND job_json=?", (encoded, worker_id, job_id, raw_job)),
                ("UPDATE worker_job_safety SET job_id=?,state='running',deadline=?,updated_at=? "
                 "WHERE worker_id=? AND state='unknown' AND job_id IS NULL AND deadline IS NULL",
                 (job_id, now + job["timeout_seconds"], now, worker_id)),
                ("DELETE FROM worker_update_resume WHERE worker_id=? AND request_id=? AND checkpoint_sha256=?",
                 (worker_id, binding.request_id, binding.checkpoint_sha256)),
                ("DELETE FROM worker_update_pause_requests WHERE worker_id=? AND request_id=? "
                 "AND phase='acknowledged'", (worker_id, binding.request_id)),
                ("DELETE FROM worker_resume_authorizations WHERE worker_id=? AND fence_token=?",
                 (worker_id, current[0])),
            ):
                if db.execute(statement, values).rowcount != 1:
                    raise ValueError("Resume state changed concurrently")
            return self._reply(resume_generation_id)
