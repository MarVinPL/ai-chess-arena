"""Coordinator-owned assignment delivery for an Android chess inference Worker.

Arena retains sole ownership of chess positions, legal-move validation and
checkpoints. This module gives an authenticated worker a read-only copy of a
specifically assigned inference request; it never runs an LLM or moves pieces.
"""
from contextlib import closing
import hashlib
import json
import secrets
import sqlite3
import time

import chess
from elimination_chess import board_for_variant
from model_allowlist import resolve_admitted_artifact

from remote_worker_assignment import check_assignment, check_assignment_blockers, record_liveness, table_exists, resource_reserved
from remote_worker_jobs import DurableWorkerJobs
from remote_worker_tokens import WorkerTokenStore
from remote_worker_protocol import (
    DEFAULT_ENGINE, ENGINES, FENCED_VERSIONS, validate_job, validate_result,
)
import remote_worker_restart_recovery
from remote_worker_result_journal import WorkerResultJournal, encode_assignment_admission_history

MAX_JOB_BYTES = 16_384


def _capture_assignment_admission(db, *, model_id, version_id, decision_id,
                                  scope, model_sha256):
    """Internal V3 evidence, not an authorization or an assignment operation.

    The caller must own the assignment transaction and supply the trusted
    selector. Only the existing exact admission resolver makes the decision.
    """
    if not db.in_transaction:
        raise ValueError("Admission evidence requires an active transaction")
    if type(decision_id) is not int or decision_id < 1 or scope != "PURE_AI":
        raise ValueError("Missing exact assignment admission selector")
    try:
        approved = resolve_admitted_artifact(
            db, model_id=model_id, version_id=version_id, scope=scope,
        )
    except sqlite3.Error as exc:
        raise ValueError("Assignment admission authority unavailable") from exc
    if approved["decision_id"] != decision_id or approved["sha256"] != model_sha256:
        raise ValueError("Assignment admission identity changed")
    return json.dumps(approved, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _revalidate_assignment_admission(db, stored, *, model_sha256):
    """Compare persisted evidence with the same authority, without mutating it.

    Legacy, malformed and stale evidence cannot be treated as a new decision.
    This helper does not complete jobs, release leases or modify a checkpoint.
    """
    if not isinstance(stored, str):
        raise ValueError("Missing assignment admission evidence")
    try:
        identity = json.loads(stored)
        if not isinstance(identity, dict):
            raise ValueError("Invalid assignment admission evidence")
        current = _capture_assignment_admission(
            db, model_id=identity["model_id"], version_id=identity["version_id"],
            decision_id=identity["decision_id"], scope=identity["scope"],
            model_sha256=model_sha256,
        )
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid assignment admission evidence") from exc
    if current != stored:
        raise ValueError("Assignment admission evidence does not match authority")
    return current


class WorkerInferenceDelivery:
    def __init__(self, path, *, clock=time.time):
        self.jobs = DurableWorkerJobs(path, clock=clock)
        self.path = str(path)
        self.clock = clock
        with closing(self.jobs._db()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS worker_inference_assignments (
                worker_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL UNIQUE,
                job_json TEXT NOT NULL,
                created_at REAL NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_inference_results (
                worker_id TEXT NOT NULL,
                job_id TEXT PRIMARY KEY,
                result_json TEXT NOT NULL,
                received_at REAL NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS worker_inference_capabilities (
                worker_id TEXT PRIMARY KEY,
                model_sha256 TEXT NOT NULL,
                checked_at REAL NOT NULL
            )""")

            # Serialize schema upgrade with other coordinator connections.
            db.execute("BEGIN IMMEDIATE")
            if 'protocol_version' not in {row[1] for row in db.execute('PRAGMA table_info(worker_inference_capabilities)')}:
                db.execute('ALTER TABLE worker_inference_capabilities ADD COLUMN protocol_version INTEGER NOT NULL DEFAULT 2')
            if 'engine_id' not in {row[1] for row in db.execute('PRAGMA table_info(worker_inference_capabilities)')}:
                # #869: NULL = legacy v2-v4 readiness, which is llama.cpp only.
                db.execute('ALTER TABLE worker_inference_capabilities ADD COLUMN engine_id TEXT')

            assignment_columns = {
                row[1] for row in db.execute('PRAGMA table_info(worker_inference_assignments)')
            }
            for name, sql_type in (
                ('stop_tournament_id', 'INTEGER'),
                ('stop_pairing_id', 'INTEGER'),
                ('stop_predecessor_sha256', 'TEXT'),
                # V3: legacy rows remain NULL; never infer or backfill admission.
                ('admission_json', 'TEXT'),
            ):
                if name not in assignment_columns:
                    db.execute(f'ALTER TABLE worker_inference_assignments ADD COLUMN {name} {sql_type}')
            WorkerResultJournal.ensure_schema_in_transaction(db)

    def register_local_ready(self, worker_id, model_sha256, protocol_version=2, *, machine_token, engine_id=None):
        """Machine-token authenticated, fail-closed readiness from a phone.

        Only an idle client without existing assignments, holds or checkpoints
        may announce a model. The alias is a routing hint, not cryptographic
        verification of the GGUF bytes.
        """
        self.jobs._id(worker_id)
        if not isinstance(model_sha256, str) or len(model_sha256) != 64 or not all(
            c in "0123456789abcdef" for c in model_sha256
        ):
            raise ValueError("Invalid model digest")
        if type(protocol_version) is not int or protocol_version not in (2, 3, 4, 5):
            raise ValueError("Unsupported Worker protocol")
        # #869: v5 must name its engine; older protocols must not.
        if protocol_version == 5:
            if not isinstance(engine_id, str) or engine_id not in ENGINES:
                raise ValueError("Unsupported inference engine")
        elif engine_id is not None:
            raise ValueError("Engine requires Worker protocol v5")
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            if not table_exists(db, 'worker_tokens') or not WorkerTokenStore.authenticate_in_snapshot(
                db, worker_id, machine_token, clock=lambda: now,
            ):
                raise PermissionError("Invalid worker credentials")
            check_assignment_blockers(db, worker_id, for_readiness=True)
            if db.execute(
                "SELECT 1 FROM worker_inference_assignments WHERE worker_id=?", (worker_id,),
            ).fetchone():
                return "blocked"
            row = db.execute(
                "SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            if row == ("unknown", None, None):
                recovery = db.execute(
                    "SELECT released_at FROM worker_idle_update_recovery WHERE worker_id=?",
                    (worker_id,),
                ).fetchone()
                if recovery and (0 <= now - recovery[0] <= 86400):
                    restored = db.execute(
                        """UPDATE worker_job_safety SET state='idle_confirmed',
                        updated_at=? WHERE worker_id=? AND state='unknown'
                        AND job_id IS NULL AND deadline IS NULL""",
                        (now, worker_id),
                    )
                    if restored.rowcount != 1:
                        raise ValueError("Worker state changed during idle-update recovery")
                    db.execute(
                        "DELETE FROM worker_idle_update_recovery WHERE worker_id=?",
                        (worker_id,),
                    )
                else:
                    from remote_worker_jobs import consume_clean_restart_recovery
                    if not consume_clean_restart_recovery(db, worker_id, now):
                        # Unknown crash state or expired proof: never take over
                        # another job merely because the phone claims readiness.
                        return "blocked"
            elif row is not None and row != ("idle_confirmed", None, None):
                # A running job, UNKNOWN with another job, or crash without
                # the verified update receipt must NOT become idle.
                return "blocked"
            elif row is None:
                # First authenticated registration with no previous lease.
                db.execute(
                    """INSERT INTO worker_job_safety
                    (worker_id,job_id,state,deadline,updated_at)
                    VALUES (?,NULL,'idle_confirmed',NULL,?)""",
                    (worker_id, now),
                )
            else:
                db.execute(
                    """UPDATE worker_job_safety SET updated_at=?
                    WHERE worker_id=? AND state='idle_confirmed' AND job_id IS NULL
                    AND deadline IS NULL""",
                    (now, worker_id),
                )
            db.execute(
                """INSERT INTO worker_inference_capabilities (worker_id,model_sha256,checked_at,protocol_version,engine_id) VALUES (?,?,?,?,?)
                ON CONFLICT(worker_id) DO UPDATE SET
                model_sha256=excluded.model_sha256, checked_at=excluded.checked_at,
                protocol_version=excluded.protocol_version, engine_id=excluded.engine_id""",
                (worker_id, model_sha256, now, protocol_version, engine_id),
            )
            record_liveness(db, worker_id, machine_token, 'ready')
        return "ready"

    def find_ready_worker(self, model_sha256, protocol_version=2, engine_id=DEFAULT_ENGINE):
        """Select an idle phone for an exact, recent model alias.

        Read-only hint; assign_from_arena must recheck the same evidence
        under BEGIN IMMEDIATE, so a race cannot claim an already busy phone.
        """
        if not isinstance(model_sha256, str) or len(model_sha256) != 64 or not all(
            c in "0123456789abcdef" for c in model_sha256
        ):
            raise ValueError("Invalid requested model")
        if engine_id not in ENGINES or (engine_id != DEFAULT_ENGINE and protocol_version < 5):
            raise ValueError("Engine requires Worker protocol v5")
        now = self.clock()
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            candidates = db.execute(
                """SELECT worker_id FROM worker_inference_capabilities
                WHERE model_sha256=? AND checked_at BETWEEN ? AND ? AND protocol_version>=?
                AND COALESCE(engine_id, ?)=?
                ORDER BY checked_at DESC, worker_id ASC""",
                (model_sha256, now - 30, now, protocol_version, DEFAULT_ENGINE, engine_id),
            )
            job = {'model_sha256': model_sha256, 'version': protocol_version}
            if protocol_version == 5:
                job['engine_id'] = engine_id
            for worker_id, in candidates:
                try:
                    check_assignment(db, worker_id, now, phone_job=job)
                except ValueError:
                    continue
                return worker_id
        return None

    def assign_from_arena(self, worker_id, job, *, admission=None, stop_checkpoint=None):
        """Trusted Arena-only transaction; NOT exposed as a worker HTTP method.

        Insert the payload, exact admission evidence and execution lease in ONE
        SQLite transaction, guarded by all existing update/pause/resume barriers.
        Admission is the trusted Arena selector, separate from the Worker payload.
        A STOP-capable v4 caller supplies its trusted tournament ID, pairing
        ID and predecessor digest. Those values stay off the Worker wire.
        """
        self.jobs._id(worker_id)
        if isinstance(job, dict) and job.get("version") in FENCED_VERSIONS:
            if "lease_token" in job:
                raise ValueError("Arena generates the fencing token at assignment")
            job = dict(job, lease_token=secrets.token_hex(32))
        validated = validate_job(job)
        encoded = json.dumps(validated, separators=(",", ":"), sort_keys=True,
                             ensure_ascii=True, allow_nan=False)
        if len(encoded.encode("utf-8")) > MAX_JOB_BYTES:
            raise ValueError("Inference job is too large")
        timeout = validated["timeout_seconds"]
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            check_assignment(db, worker_id, now, phone_job=validated)
            # A retained terminal or legacy journal key must not be reused.
            if db.execute("SELECT 1 FROM worker_result_journal WHERE job_id=?",
                          (validated["job_id"],)).fetchone():
                raise ValueError("Job identity already recorded in result journal")
            # Admission is a trusted coordinator selector, never a wire field.
            if not isinstance(admission, dict) or set(admission) != {
                "model_id", "version_id", "decision_id", "scope",
            }:
                raise ValueError("Missing exact assignment admission selector")
            admission_json = _capture_assignment_admission(
                db, **admission, model_sha256=validated["model_sha256"],
            )
            binding = (None, None, None)
            if stop_checkpoint is not None:
                from remote_worker_checkpoint_verifier import native_stop_checkpoint_from_arena

                if not isinstance(stop_checkpoint, tuple) or len(stop_checkpoint) != 3:
                    raise ValueError("Invalid Arena STOP checkpoint binding")
                tournament_id, pairing_id, predecessor_sha256 = stop_checkpoint
                native_stop_checkpoint_from_arena(
                    db, validated, tournament_id=tournament_id,
                    pairing_id=pairing_id, predecessor_sha256=predecessor_sha256,
                )
                binding = stop_checkpoint
            db.execute(
                """INSERT INTO worker_inference_assignments
                (worker_id,job_id,job_json,created_at,stop_tournament_id,
                 stop_pairing_id,stop_predecessor_sha256,admission_json) VALUES (?,?,?,?,?,?,?,?)""",
                (worker_id, validated["job_id"], encoded, now, *binding, admission_json),
            )
            result = db.execute(
                """UPDATE worker_job_safety
                SET job_id=?,state='running',deadline=?,updated_at=?
                WHERE worker_id=? AND job_id IS NULL AND deadline IS NULL AND state='idle_confirmed'""",
                (validated["job_id"], now+timeout, now, worker_id),
            )
            if result.rowcount != 1:
                raise ValueError("Concurrent worker assignment changed")
            # Any exception rolls back BOTH payload and running lease.
        return validated["job_id"]

    def poll_assigned_job(self, worker_id):
        """Trusted in-process coordinator/test read, never a Worker HTTP entry."""
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            return self.poll_assigned_job_in_snapshot(db, worker_id, self.clock())

    def poll_authenticated_assignment(self, worker_id, *, machine_token):
        """Authenticate and read the assignment in one SQLite snapshot.

        The first poll after the lease of a move has run out also voids that
        move, with (#1020) or without (#1040) a server restart in between.
        """
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            due = remote_worker_restart_recovery.is_due(db, worker_id, self.clock())
            db.execute("BEGIN IMMEDIATE" if due else "BEGIN")
            if not table_exists(db, 'worker_tokens') or not WorkerTokenStore.authenticate_in_snapshot(
                db, worker_id, machine_token, clock=self.clock,
            ):
                raise PermissionError("Invalid worker credentials")
            if due:
                remote_worker_restart_recovery.void_interrupted_move(db, worker_id, self.clock())
            return self.poll_assigned_job_in_snapshot(db, worker_id, self.clock())

    @staticmethod
    def poll_assigned_job_in_snapshot(db, worker_id, now):
        if not db.in_transaction:
            raise ValueError("Assignment read requires an active SQLite snapshot")
        row = db.execute(
            "SELECT job_id,job_json FROM worker_inference_assignments WHERE worker_id=?",
            (worker_id,),
        ).fetchone()
        lease = db.execute(
            "SELECT job_id,state,deadline FROM worker_job_safety WHERE worker_id=?",
            (worker_id,),
        ).fetchone()
        completed = db.execute(
            "SELECT 1 FROM worker_inference_results WHERE worker_id=? AND job_id=?",
            (worker_id, row[0] if row else ""),
        ).fetchone()
        barriers = resource_reserved(db, worker_id) or any(db.execute(
            f"SELECT 1 FROM {table} WHERE worker_id=?", (worker_id,),
        ).fetchone() for table in (
            "worker_update_holds", "worker_update_pause_requests",
            "worker_update_resume", "worker_model_maintenance_holds", "worker_journal_init_fences"
        ))
        if barriers:
            return {"state": "blocked"}
        if row is None:
            return {"state": "none"}
        if not lease or lease[0] != row[0] or lease[1] != "running":
            return {"state": "blocked"}
        if completed:
            # Model already sent its legal UCI move. Only the Arena runner
            # may apply it and release the lease. Do not infer again.
            return {"state": "awaiting_arena"}
        if not isinstance(lease[2], (int, float)) or lease[2] <= now:
            return {"state": "expired"}
        if len(row[1].encode("utf-8")) > MAX_JOB_BYTES:
            return {"state": "blocked"}
        try:
            payload = validate_job(json.loads(row[1]))
        except (TypeError, ValueError):
            return {"state": "blocked"}
        if payload["job_id"] != row[0]:
            return {"state": "blocked"}
        # New execution delivery requires the original durable admission.
        # Legacy or uncertain evidence cannot authorize replay. STOP and
        # already-received results keep their existing independent lifecycle.
        try:
            binding = db.execute(
                "SELECT admission_json FROM worker_inference_assignments WHERE worker_id=? AND job_id=?",
                (worker_id, row[0]),
            ).fetchone()
            _revalidate_assignment_admission(
                db, binding[0] if binding else None,
                model_sha256=payload["model_sha256"],
            )
        except (ValueError, sqlite3.Error):
            return {"state": "blocked"}
        return {"state": "assigned", "job": payload}

    def read_arena_result(self, worker_id, job_id):
        """Trusted coordinator consumer. Read result without applying chess."""
        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN")
            blocked = resource_reserved(db, worker_id) or any(db.execute(
                f"SELECT 1 FROM {table} WHERE worker_id=?", (worker_id,),
            ).fetchone() for table in (
                "worker_update_holds", "worker_update_pause_requests", "worker_update_resume", "worker_model_maintenance_holds", "worker_journal_init_fences",
            ))
            row = db.execute(
                "SELECT job_json FROM worker_inference_assignments WHERE worker_id=? AND job_id=?",
                (worker_id, job_id),
            ).fetchone()
            result = db.execute(
                "SELECT result_json FROM worker_inference_results WHERE worker_id=? AND job_id=?",
                (worker_id, job_id),
            ).fetchone()
            lease = db.execute(
                "SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
        if blocked:
            raise ValueError("Worker result fenced by STOP or update reconciliation")
        if row is None or not lease or lease[0] != "running" or lease[1] != job_id:
            raise ValueError("Worker job lease is not active")
        if lease[2] is None or lease[2] <= self.clock():
            raise ValueError("Worker result deadline expired")
        if result is None:
            return None
        job = validate_job(json.loads(row[0]))
        move = validate_result(json.loads(result[0]), job, board_for_variant(job["fen"], job.get("variant", "standard")))
        return move.uci()

    def finalize_arena_result(self, worker_id, job_id, uci, *,
                              tournament_id, checkpoint):
        """Atomically persist Arena's move checkpoint AND release phone lease.

        The phone never writes a board/checkpoint. A crash before this
        transaction commits leaves the original checkpoint, receipt and lease
        intact. A crash after it commits leaves the new checkpoint and an idle
        worker. Repeated finalizations are rejected instead of replayed.
        """
        import hashlib
        import tournament_checkpoint

        self.jobs._id(worker_id)
        self.jobs._id(job_id)
        if not isinstance(uci, str) or len(uci) not in (4, 5):
            raise ValueError("Invalid UCI finalization")
        if type(tournament_id) is not int or tournament_id <= 0:
            raise ValueError("Invalid Arena tournament ID")
        if not isinstance(checkpoint, dict) or (
            checkpoint.get("schema_version") != tournament_checkpoint.SCHEMA_VERSION
            or checkpoint.get("tournament_id") != tournament_id
        ):
            raise ValueError("Invalid next Arena checkpoint")
        now = self.clock()
        with closing(self.jobs._db()) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self.jobs._reject_update_hold(db, worker_id)
            self.jobs._reject_pending_pause(db, worker_id)
            self.jobs._reject_pending_resume(db, worker_id)
            row = db.execute(
                "SELECT job_json,admission_json FROM worker_inference_assignments WHERE worker_id=? AND job_id=?",
                (worker_id, job_id),
            ).fetchone()
            received = db.execute(
                "SELECT result_json FROM worker_inference_results WHERE worker_id=? AND job_id=?",
                (worker_id, job_id),
            ).fetchone()
            lease = db.execute(
                "SELECT state,job_id,deadline FROM worker_job_safety WHERE worker_id=?",
                (worker_id,),
            ).fetchone()
            if not row or not received or not lease or lease[0] != "running" or (
                lease[1] != job_id or lease[2] is None or lease[2] <= now
            ):
                raise ValueError("No live remote result to finalize")
            job = validate_job(json.loads(row[0]))
            if job["job_id"] != job_id:
                raise ValueError("Inference job identity changed")
            admission_json = _revalidate_assignment_admission(
                db, row[1], model_sha256=job["model_sha256"],
            )
            if db.execute("SELECT 1 FROM worker_result_journal WHERE job_id=?", (job_id,)).fetchone():
                raise ValueError("Conflicting existing result journal identity")
            if job["version"] in FENCED_VERSIONS:
                binding = db.execute(
                    "SELECT stop_tournament_id,stop_pairing_id,stop_predecessor_sha256 "
                    "FROM worker_inference_assignments WHERE worker_id=? AND job_id=?",
                    (worker_id, job_id),
                ).fetchone()
                if binding is not None and any(value is not None for value in binding):
                    from remote_worker_checkpoint_verifier import native_stop_checkpoint_from_arena
                    if binding[0] != tournament_id:
                        raise ValueError("Arena result belongs to another tournament")
                    native_stop_checkpoint_from_arena(db, job, tournament_id=binding[0],
                        pairing_id=binding[1], predecessor_sha256=binding[2])
            before_board = board_for_variant(job["fen"], job.get("variant", "standard"))
            move = validate_result(json.loads(received[0]), job, before_board)
            if move.uci() != uci:
                raise ValueError("Arena attempted to finalize a different UCI")
            before_board.push(move)
            expected_fen = before_board.fen()

            # Validate continuation of the *persisted* Arena checkpoint,
            # not merely a fresh board proposed by any caller.
            old = db.execute(
                "SELECT payload_json,sha256 FROM tournament_checkpoints WHERE tournament_id=?",
                (tournament_id,),
            ).fetchone()
            if old is None or hashlib.sha256(old[0].encode("utf-8")).hexdigest() != old[1]:
                raise ValueError("Missing or corrupted predecessor checkpoint")
            predecessor = json.loads(old[0])
            # The new checkpoint is allowed to change ONLY per-move fields.
            # Tournament metadata, pairing, player definitions and phase must
            # be identical to the persisted predecessor. Otherwise a remote
            # result could accidentally bless a stale/rewritten tournament
            # snapshot while still carrying the same FEN and legal UCI.
            mutable_fields = frozenset({
                "moves", "move_times", "fen", "side_to_move", "updated_at",
            })
            unchanged_before = {
                k: v for k, v in predecessor.items() if k not in mutable_fields
            }
            unchanged_after = {
                k: v for k, v in checkpoint.items() if k not in mutable_fields
            }
            if unchanged_before != unchanged_after:
                raise ValueError("Arena checkpoint metadata changed during inference")
            previous_moves = predecessor.get("moves")
            next_moves = checkpoint.get("moves")
            previous_times = predecessor.get("move_times")
            next_times = checkpoint.get("move_times")
            if (predecessor.get("variant", "standard") != job.get("variant", "standard")
                or predecessor.get("fen") != job["fen"]
                or predecessor.get("pairing") != checkpoint.get("pairing")
                or predecessor.get("white") != checkpoint.get("white")
                or predecessor.get("black") != checkpoint.get("black")
                or not isinstance(previous_moves, list)
                or not isinstance(next_moves, list)
                or len(next_moves) != len(previous_moves) + 1
                or next_moves[:-1] != previous_moves
                or not isinstance(previous_times, list)
                or not isinstance(next_times, list)
                or len(next_times) != len(previous_times) + 1
                or next_times[:-1] != previous_times
                or not isinstance(next_moves[-1], dict)
                or next_moves[-1].get("uci") != uci
                or next_moves[-1].get("fen") != expected_fen
                or next_moves[-1].get("ply") != len(next_moves)
                or checkpoint.get("fen") != expected_fen
                or checkpoint.get("side_to_move") != (
                    "white" if before_board.turn else "black"
                )):
                raise ValueError("Arena checkpoint does not extend the assigned chess move")

            saved = tournament_checkpoint.save_in_transaction(
                db, tournament_id, checkpoint, expected_sha256=old[1],
            )
            # Store a non-secret projection only AFTER the original result
            # (including the v4 lease fence) and checkpoint have been validated.
            # History is evidence of this transaction, never an authorization.
            result_json = json.dumps(
                {"version": 1, "job_id": job_id, "uci": move.uci()},
                sort_keys=True, separators=(",", ":"), allow_nan=False,
            )
            history = encode_assignment_admission_history({
                "schema_version": 1, "job_id": job_id, "worker_id": worker_id,
                "admission": json.loads(admission_json),
                "completion": {
                    "state": "applied",
                    "result_sha256": hashlib.sha256(result_json.encode("utf-8")).hexdigest(),
                },
                "checkpoint": {
                    "tournament_id": tournament_id,
                    "pairing_id": predecessor.get("pairing", {}).get("id"),
                    "ply": len(next_moves),
                    "predecessor_sha256": old[1],
                    "successor_sha256": saved["sha256"],
                },
            })
            db.execute(
                """INSERT INTO worker_result_journal
                (job_id,worker_id,result_json,state,created_at,admission_history_json)
                VALUES (?,?,?,'applied',?,?)""",
                (job_id, worker_id, result_json, now, history),
            )
            removed = db.execute(
                "DELETE FROM worker_inference_results WHERE worker_id=? AND job_id=?",
                (worker_id, job_id),
            )
            if removed.rowcount != 1:
                raise ValueError("Concurrent Worker terminal record change")
            removed = db.execute(
                "DELETE FROM worker_inference_assignments WHERE worker_id=? AND job_id=?",
                (worker_id, job_id),
            )
            if removed.rowcount != 1:
                raise ValueError("Concurrent Worker terminal record change")
            status = db.execute(
                """UPDATE worker_job_safety SET state='idle_confirmed',
                job_id=NULL,deadline=NULL,updated_at=?
                WHERE worker_id=? AND job_id=? AND state='running' AND deadline>?""",
                (now, worker_id, job_id, now),
            )
            if status.rowcount != 1:
                raise ValueError("Concurrent Worker lease change")
        return move

    def submit_inference_result(self, worker_id, result):
        """Trusted in-process coordinator/test submission, never Worker HTTP."""
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return self._submit_inference_result_in_snapshot(
                db, worker_id, result, self.clock(),
            )

    def submit_authenticated_inference_result(self, worker_id, result, *, machine_token):
        """Authenticate after taking the writer lock, then validate/store atomically."""
        self.jobs._id(worker_id)
        with closing(self.jobs._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            if not table_exists(db, 'worker_tokens') or not WorkerTokenStore.authenticate_in_snapshot(
                db, worker_id, machine_token, clock=lambda: now,
            ):
                raise PermissionError("Invalid worker credentials")
            return self._submit_inference_result_in_snapshot(db, worker_id, result, now)

    def _submit_inference_result_in_snapshot(self, db, worker_id, result, now):
        """Validate UCI and store only a receipt; Arena owns checkpoint/lease completion."""
        if not db.in_transaction:
            raise ValueError("Inference result requires an active coordinator transaction")
        if not isinstance(result, dict):
            raise ValueError("Invalid inference result")
        self.jobs._reject_update_hold(db, worker_id)
        self.jobs._reject_pending_pause(db, worker_id)
        self.jobs._reject_pending_resume(db, worker_id)
        row = db.execute(
            "SELECT job_id,job_json FROM worker_inference_assignments WHERE worker_id=?",
            (worker_id,),
        ).fetchone()
        lease = db.execute(
            "SELECT job_id,state,deadline FROM worker_job_safety WHERE worker_id=?",
            (worker_id,),
        ).fetchone()
        if not row or not lease or lease[0] != row[0] or (
            lease[1] != "running" or lease[2] is None or lease[2] <= now
        ):
            raise ValueError("Inference result has no valid execution lease")
        job = validate_job(json.loads(row[1]))
        if job["job_id"] != row[0]:
            raise ValueError("Inference job was changed")
        if job["version"] in FENCED_VERSIONS and table_exists(db, "worker_native_stop_handoffs") and db.execute(
            "SELECT 1 FROM worker_native_stop_handoffs WHERE worker_id=? AND job_id=? AND lease_sha256=?",
            (worker_id, job["job_id"], hashlib.sha256(job["lease_token"].encode("ascii")).hexdigest()),
        ).fetchone():
            raise ValueError("Inference was handed off to the STOP supervisor")
        return self._store_result_in_snapshot(db, worker_id, job, result, now)

    @staticmethod
    def _store_result_in_snapshot(db, worker_id, job, result, now):
        """Shared legal-UCI receipt write after caller's active lease/auth checks."""
        if not db.in_transaction:
            raise ValueError("Result requires an active coordinator transaction")
        move = validate_result(result, job, board_for_variant(job["fen"], job.get("variant", "standard")))
        receipt = {"version": 1, "job_id": job["job_id"], "uci": move.uci()}
        if job["version"] in FENCED_VERSIONS:
            receipt.update(version=2, lease_token=job["lease_token"])
        canonical = json.dumps(
            receipt,
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        )
        existing = db.execute(
            "SELECT worker_id,result_json FROM worker_inference_results WHERE job_id=?",
            (job["job_id"],),
        ).fetchone()
        if existing:
            if existing != (worker_id, canonical):
                raise ValueError("Conflicting inference result for same job")
            return {"state": "already_received", "job_id": job["job_id"]}
        db.execute(
            "INSERT INTO worker_inference_results VALUES (?,?,?,?)",
            (worker_id, job["job_id"], canonical, now),
        )
        return {"state": "received_not_applied", "job_id": job["job_id"]}
