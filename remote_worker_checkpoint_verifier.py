"""Strict domain validation for a resumable remote chess move checkpoint.

Integrity at rest is checked separately in WorkerUpdatePause. This validator
replays verified UCI moves to reject impossible positions; it is NOT an
authentication or STOP-acknowledgement mechanism.
"""
import json
import re

import chess

_JOB_ID = re.compile(r"[A-Za-z0-9_-]{8,96}\Z")
_UCI = re.compile(r"[a-h][1-8][a-h][1-8][qrbn]?\Z")
_MAX_PLIES = 1024


def verify_chess_checkpoint(checkpoint):
    if not isinstance(checkpoint, dict) or set(checkpoint) != {
        "schema_version", "job_id", "resume_mode", "payload"
    } or type(checkpoint["schema_version"]) is not int or (
        checkpoint["schema_version"] != 1
    ) or not isinstance(checkpoint["job_id"], str) or not (
        _JOB_ID.fullmatch(checkpoint["job_id"])
    ) or checkpoint["resume_mode"] not in ("resume", "restart"):
        return False

    payload = checkpoint["payload"]
    if not isinstance(payload, dict):
        return False

    if checkpoint["resume_mode"] == "restart":
        # Starting fresh must never smuggle an unverified game position.
        return not payload

    if set(payload) != {"initial_fen", "moves_uci", "current_fen"}:
        return False
    if payload["initial_fen"] != chess.STARTING_FEN:
        return False
    moves = payload["moves_uci"]
    if not isinstance(moves, list) or len(moves) > _MAX_PLIES or not (
        isinstance(payload["current_fen"], str) and
        len(payload["current_fen"]) <= 120
    ):
        return False

    board = chess.Board()
    try:
        for raw in moves:
            if not isinstance(raw, str) or not _UCI.fullmatch(raw):
                return False
            move = chess.Move.from_uci(raw)
            if move not in board.legal_moves:
                return False
            board.push(move)
    except (ValueError, AssertionError):
        return False
    return board.fen() == payload["current_fen"]


def native_stop_checkpoint_from_arena(db, worker_id, job_id, *, tournament_id,
                                      pairing_id, predecessor_sha256):
    """Build the resume checkpoint from the trusted Arena predecessor only."""
    from tournament_checkpoint import load_from_connection

    if not db.in_transaction:
        raise ValueError("Arena checkpoint must be read in the STOP transaction")
    if type(tournament_id) is not int or tournament_id <= 0 or (
        type(pairing_id) is not int or pairing_id <= 0
    ):
        raise ValueError("Invalid Arena tournament or pairing identity")
    persisted = db.execute(
        "SELECT sha256 FROM tournament_checkpoints WHERE tournament_id=?", (tournament_id,),
    ).fetchone()
    if not persisted or persisted[0] != predecessor_sha256:
        raise ValueError("Arena predecessor changed before STOP acknowledgment")
    predecessor = load_from_connection(db, tournament_id)
    row = db.execute(
        "SELECT job_json FROM worker_inference_assignments WHERE worker_id=? AND job_id=?",
        (worker_id, job_id),
    ).fetchone()
    job = json.loads(row[0]) if row else None
    pairing = predecessor.get("pairing")
    moves = predecessor.get("moves")
    if (
        not isinstance(job, dict) or job.get("version") != 4
        or job.get("job_id") != job_id or job.get("variant") != "standard"
        or predecessor.get("variant", "standard") != "standard"
        or predecessor.get("phase") != "game"
        or not isinstance(pairing, dict) or pairing.get("id") != pairing_id
        or predecessor.get("fen") != job.get("fen")
        or not isinstance(moves, list) or len(moves) > _MAX_PLIES
        or not all(isinstance(move, dict) and isinstance(move.get("uci"), str) for move in moves)
    ):
        raise ValueError("Arena predecessor does not match the stopped assignment")
    checkpoint = {
        "schema_version": 1,
        "job_id": job_id,
        "resume_mode": "resume",
        "payload": {
            "initial_fen": chess.STARTING_FEN,
            "moves_uci": [move["uci"] for move in moves],
            "current_fen": predecessor["fen"],
        },
    }
    if not verify_chess_checkpoint(checkpoint):
        raise ValueError("Arena predecessor has an invalid move history")
    return checkpoint


def choose_interrupted_game_checkpoint(job_id, last_saved_checkpoint):
    """Resume the last *validated, completed-move* snapshot or restart.

    Caller must first ensure the old execution lease is fenced/revoked and
    no other worker is still executing the same job. This function chooses
    data only: it must never claim STOP, commit a move, or authorize install.
    An untrusted current/in-flight model reply is never a checkpoint.
    """
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise ValueError("Invalid interrupted job ID")
    if (isinstance(last_saved_checkpoint, dict)
            and last_saved_checkpoint.get("job_id") == job_id
            and last_saved_checkpoint.get("resume_mode") == "resume"
            and verify_chess_checkpoint(last_saved_checkpoint)):
        return last_saved_checkpoint.copy() | {
            "payload": {
                "initial_fen": last_saved_checkpoint["payload"]["initial_fen"],
                "moves_uci": list(last_saved_checkpoint["payload"]["moves_uci"]),
                "current_fen": last_saved_checkpoint["payload"]["current_fen"],
            }
        }
    # No usable checkpoint is not an error. Start this specific game anew.
    return {
        "schema_version": 1,
        "job_id": job_id,
        "resume_mode": "restart",
        "payload": {},
    }
