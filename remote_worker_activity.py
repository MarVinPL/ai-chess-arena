"""Read-only "what is happening now" line for one authenticated Android Worker.

Only closed state codes, small numbers and the name of a model playing in the
tournament leave this module. The position, a job and the identity of another
Worker never do. A Worker whose model does not play in the running tournament
learns only that some tournament is running.
"""
from contextlib import closing
import os
import sqlite3
import time

from remote_worker_assignment import table_exists

_HOLD_TABLES = (
    "worker_update_holds", "worker_update_pause_requests", "worker_update_resume",
    "worker_model_maintenance_holds", "worker_journal_init_fences",
)
_RECOVERY_TABLES = ("worker_idle_update_recovery", "worker_clean_restart_recovery")
_ENDED = {
    "completed": "finished", "stopped": "stopped",
    "error": "failed", "failed": "failed", "blocked": "failed",
}
_CHECK = frozenset({"passkey_question", "passkey_generating"})
_PLAYING = frozenset({"game_running", "game_resumed", "move_played", "model_response", "model_retry"})


def _holds(db, tables, worker_id):
    return any(table_exists(db, table) and db.execute(
        f"SELECT 1 FROM {table} WHERE worker_id=?", (worker_id,),
    ).fetchone() for table in tables)


def _plays(db, worker_id, tournament_id):
    """The model this phone last announced is entered in the tournament."""
    if not all(table_exists(db, table) for table in (
            "worker_inference_capabilities", "tournament_entries", "model_versions")):
        return False
    return db.execute(
        """SELECT 1 FROM worker_inference_capabilities c
        JOIN model_versions v ON v.sha256=c.model_sha256
        JOIN tournament_entries e ON e.version_id=v.id
        WHERE c.worker_id=? AND e.tournament_id=?""", (worker_id, tournament_id),
    ).fetchone() is not None


def _positive(value):
    return value if type(value) is int and value > 0 else None


def _turn(fen):
    """(move number, side to move) of a FEN; the position itself is not returned."""
    fields = fen.split(" ") if isinstance(fen, str) else []
    if len(fields) != 6 or fields[1] not in ("w", "b") or not fields[5].isdecimal():
        return {}
    return {"move": int(fields[5]), "color": "white" if fields[1] == "w" else "black"}


def worker_activity(db_path, worker_id, live, *, now=None):
    now = time.time() if now is None else now
    live = live if isinstance(live, dict) else {}
    stage = live.get("stage")
    tournament_id = _positive(live.get("tournament_id"))
    with closing(sqlite3.connect(str(db_path), timeout=10)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if _holds(db, _HOLD_TABLES, worker_id):
            return {"state": "paused"}
        safety = db.execute(
            "SELECT state FROM worker_job_safety WHERE worker_id=?", (worker_id,),
        ).fetchone() if table_exists(db, "worker_job_safety") else None
        if safety and safety[0] == "unknown" and not _holds(db, _RECOVERY_TABLES, worker_id):
            # Readiness stays refused until this is reconciled in the Arena.
            return {"state": "unconfirmed"}
        if tournament_id is None or stage in (None, "idle"):
            return {"state": "idle"}
        mine = live.get("worker_id") == worker_id
        phones = os.environ.get("ARENA_PHONE_INFERENCE_ENABLED") == "1"
        if not (mine or phones and _plays(db, worker_id, tournament_id)):
            return {"state": "idle" if stage in _ENDED else "other_tournament"}
        result = {"tournament_id": tournament_id}
        if stage in _ENDED:
            return {**result, "state": _ENDED[stage]}
        pairing_id = _positive(live.get("pairing_id"))
        if pairing_id is not None and table_exists(db, "tournament_pairings"):
            total, done = db.execute(
                """SELECT COUNT(*), COALESCE(SUM(status='completed' AND id<>?),0)
                FROM tournament_pairings WHERE tournament_id=?""", (pairing_id, tournament_id),
            ).fetchone()
            if done < total:
                result.update(game=done + 1, games=total)

    if stage == "waiting_for_phones":
        result["state"] = stage
    elif stage in _CHECK:
        result["state"] = "model_check"
        if type(live.get("question_no")) is int and 0 <= live["question_no"] <= 3:
            result["question"] = live["question_no"]
    elif stage == "generating" and live.get("worker_id"):
        result.update(_turn(live.get("fen")), state="my_move" if mine else "opponent_move")
    elif stage in _PLAYING or stage == "generating":
        result.update(_turn(live.get("fen")), state="game")
    else:
        result["state"] = "preparing"
    if result["state"] in ("model_check", "my_move", "opponent_move") and isinstance(live.get("model"), str):
        result["model"] = live["model"][:96]
    started = live.get("stage_started_at")
    if type(started) in (int, float) and 0 <= now - started < 1_000_000:
        result["elapsed_seconds"] = int(now - started)
    return result
