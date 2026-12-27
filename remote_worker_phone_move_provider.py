"""Arena-owned move provider for on-phone inference.

The phone generates only a UCI proposal. This provider awaits a coordinator-
validated result while engine_runner and tournament_checkpoint remain the
single authority for board state, move history and checkpoint persistence.

The production tournament does not select this provider automatically.
"""
from __future__ import annotations

import os
import secrets
import time
from typing import Callable

import chess
from elimination_chess import EliminationBoard, board_for_variant

from remote_worker_inference_delivery import WorkerInferenceDelivery


class PhoneMoveUnavailable(RuntimeError):
    """An assigned phone move could not be safely completed."""


class PhoneMoveLost(PhoneMoveUnavailable):
    """This job will bring no move; the same position may be given to a phone again."""


NORD_DISPATCH_ENV = "ARENA_NORD_DISPATCH_ENABLED"


def player_engine(runtime) -> str:
    """#869: engine from model_versions.runtime; every other value is llama.cpp."""
    return "nord" if runtime == "nord" else "llama.cpp"


def required_readiness(engine: str, variant: str) -> tuple[int, str]:
    """(minimum protocol, engine) a phone must have announced for this player.

    nord is v5 only and stays off until the owner sets ARENA_NORD_DISPATCH_ENABLED=1
    after the phone test (#869 E4). No fallback to another engine.
    """
    if variant not in ("standard", "elimination"):
        raise ValueError("Unknown game variant")
    if engine == "nord":
        if os.environ.get(NORD_DISPATCH_ENV) != "1":
            raise ValueError("nord dispatch is disabled")
        return 5, "nord"
    if engine != "llama.cpp":
        raise ValueError("Unknown inference engine")
    return (3 if variant == "elimination" else 2), "llama.cpp"


class ArenaPhoneMoveProvider:
    def __init__(
        self, database, worker_id, *, clock=time.time, sleep=time.sleep,
        poll_seconds=0.25, timeout_seconds=600,
        on_assignment: Callable | None = None,
        on_heartbeat: Callable | None = None,
        native_v4: bool = False,
        engine_id: str = "llama.cpp",
    ):
        if type(native_v4) is not bool or engine_id not in ("llama.cpp", "nord"):
            raise ValueError("Invalid phone protocol selection")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 600:
            raise ValueError("Invalid phone inference timeout")
        if not 0 < poll_seconds <= 2:
            raise ValueError("Invalid phone polling interval")
        self.delivery = WorkerInferenceDelivery(database, clock=clock)
        self.delivery.jobs._id(worker_id)
        self.worker_id = worker_id
        self.clock = clock
        self.sleep = sleep
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds
        self.on_assignment = on_assignment
        self.on_heartbeat = on_heartbeat
        # #828: v4 (fenced lease) only for a phone that announced protocol 4,
        # i.e. the embedded native llama.cpp executor (#295).
        self.native_v4 = native_v4
        # #869: nord jobs are v5 with an explicit engine (fenced like v4).
        self.engine_id = engine_id
        # In-memory receipt awaiting the ONLY authoritative Arena checkpoint.
        self.pending_result = None

    def __call__(self, board: chess.Board, player: dict, stop_event, kwargs: dict):
        if self.pending_result is not None:
            raise PhoneMoveUnavailable("Previous phone move has no committed Arena checkpoint")
        variant = 'elimination' if isinstance(board, EliminationBoard) else 'standard'
        try:
            if type(board) not in (chess.Board, EliminationBoard):
                raise ValueError('Unsupported board')
            board_for_variant(board.fen(), variant)
        except ValueError as exc:
            raise PhoneMoveUnavailable("Invalid Arena board for phone inference") from exc
        if not isinstance(player, dict) or not isinstance(kwargs, dict):
            raise PhoneMoveUnavailable("Missing trusted player configuration")
        digest = player.get("model_sha256")
        tokens = kwargs.get("max_tokens", 16)
        if type(tokens) is not int or not 1 <= tokens <= 1024:
            raise PhoneMoveUnavailable("Unsupported model token budget")
        job_id = "move_" + secrets.token_hex(16)
        job = {
            "version": 2,
            "job_id": job_id,
            "fen": board.fen(),
            "legal_moves": sorted(move.uci() for move in board.legal_moves),
            "model_sha256": digest,
            "max_tokens": tokens,
            "timeout_seconds": self.timeout_seconds,
        }
        if self.engine_id == "nord":
            job.update(version=5, variant=variant, engine_id="nord")
        elif self.native_v4:
            # assign_from_arena generates the lease_token inside its transaction.
            job.update(version=4, variant=variant)
        elif variant == "elimination":
            job.update(version=3, variant=variant)
        # No remote dispatch until the selected phone has a FRESH verified
        # ready marker matching this model and no update/pause/resume barriers.
        try:
            self.delivery.assign_from_arena(
                self.worker_id, job, admission={
                    "model_id": player.get("model_id"),
                    "version_id": player.get("version_id"),
                    "decision_id": player.get("decision_id"),
                    "scope": "PURE_AI",
                },
            )
        except ValueError as exc:
            raise PhoneMoveLost("Phone not ready for this Arena model") from exc

        if self.on_assignment is not None:
            # Owner-provided callback publishes Arena state. It must not
            # allocate a second board or checkpoint writer on the phone.
            self.on_assignment(self.worker_id, job_id, board.fen(), player)
        started = self.clock()
        next_heartbeat = started + 10
        while True:
            if stop_event is not None and stop_event.is_set():
                # The assignment remains fenced until explicit coordinator
                # reconciliation; never mark a stopped job idle.
                raise PhoneMoveUnavailable("Arena paused the remote inference")
            if self.clock() - started >= self.timeout_seconds:
                raise PhoneMoveLost("Remote inference expired")
            try:
                uci = self.delivery.read_arena_result(self.worker_id, job_id)
            except ValueError as exc:
                raise PhoneMoveLost("Remote result lease invalid") from exc
            if uci is not None:
                # Do not release the phone here. The Arena runner must first
                # build the move record, then atomically commit its checkpoint
                # together with the remote result and lease release.
                move = chess.Move.from_uci(uci)
                if move not in board.legal_moves:
                    raise PhoneMoveUnavailable("Arena rejected illegal phone UCI")
                self.pending_result = (self.worker_id, job_id, uci)
                return move, {
                    "seconds": max(0.0, min(3600.0, self.clock() - started)),
                    "runtime": "android-local-nord" if self.engine_id == "nord" else "android-local-llama-cpp",
                }
            # Refresh the Arena-owned read-only live snapshot during slow
            # inference. Never transfer board/checkpoint ownership to phone.
            if self.on_heartbeat is not None and self.clock() >= next_heartbeat:
                self.on_heartbeat(self.worker_id, job_id, board.fen(), player)
                next_heartbeat = self.clock() + 10
            self.sleep(self.poll_seconds)

    def commit_checkpoint_for_record(self, tournament_id, checkpoint, record):
        """Called ONLY by Arena's checkpoint writer after a move is prepared."""
        pending = self.pending_result
        if pending is None or not isinstance(record, dict) or (
            record.get("uci") != pending[2]
        ):
            raise PhoneMoveUnavailable("No matching remote UCI for Arena checkpoint")
        move = self.delivery.finalize_arena_result(
            pending[0], pending[1], pending[2],
            tournament_id=tournament_id, checkpoint=checkpoint,
        )
        self.pending_result = None
        return move


class ArenaPhonePoolProvider:
    """Pick a ready phone per model and never fall back after remote dispatch.

    Explicit opt-in only. Arena remains the one tournament checkpoint writer.

    With ``wait_seconds`` a missing phone or a lost move does not end the game
    (#1040): the provider waits that long for a ready phone, calling ``on_waiting``
    every 10 seconds, and gives one position out at most ``MAX_ATTEMPTS`` times.
    """

    MAX_ATTEMPTS = 3

    def __init__(self, database, *, on_assignment=None, clock=time.time,
                 sleep=time.sleep, timeout_seconds=600,
                 wait_seconds=0, on_waiting=None):
        self.wait_seconds = wait_seconds
        self.on_waiting = on_waiting
        self.database = database
        self.delivery = WorkerInferenceDelivery(database, clock=clock)
        self.on_assignment = on_assignment
        self.on_heartbeat = on_assignment
        self.clock = clock
        self.sleep = sleep
        self.timeout_seconds = timeout_seconds
        self.active_provider = None

    def commit_checkpoint_for_record(self, tournament_id, checkpoint, record):
        """Single-owner Arena checkpoint acknowledgement, not a phone write."""
        if self.active_provider is None:
            raise PhoneMoveUnavailable("No phone result pending Arena checkpoint")
        move = self.active_provider.commit_checkpoint_for_record(
            tournament_id, checkpoint, record,
        )
        self.active_provider = None
        return move

    def __call__(self, board: chess.Board, player: dict, stop_event, kwargs: dict):
        if not isinstance(player, dict):
            raise PhoneMoveUnavailable("Invalid player for phone selection")
        sha256 = player.get("model_sha256")
        engine = player.get("engine_id", "llama.cpp")
        variant = "elimination" if isinstance(board, EliminationBoard) else "standard"
        try:
            protocol, engine = required_readiness(engine, variant)
        except ValueError as exc:
            raise PhoneMoveUnavailable("Player engine is not available for phones") from exc
        attempts = 0
        while True:
            worker_id, native_v4 = self._wait_for_phone(player, sha256, engine, protocol, stop_event)
            try:
                return self._assign(worker_id, native_v4, engine, board, player, stop_event, kwargs)
            except PhoneMoveLost:
                attempts += 1
                if not self.wait_seconds or attempts >= self.MAX_ATTEMPTS:
                    raise

    def _wait_for_phone(self, player, sha256, engine, protocol, stop_event):
        deadline = None
        while True:
            worker_id, native_v4 = self._find_phone(sha256, engine, protocol)
            if worker_id is not None:
                return worker_id, native_v4
            if deadline is None:
                next_notice = self.clock()
                deadline = next_notice + self.wait_seconds
            if self.clock() >= deadline:
                raise PhoneMoveUnavailable(
                    "No ready phone with the required model; remote execution stays blocked"
                )
            if stop_event is not None and stop_event.is_set():
                raise PhoneMoveUnavailable("Arena stopped waiting for a phone")
            if self.on_waiting is not None and self.clock() >= next_notice:
                self.on_waiting(player)
                next_notice = self.clock() + 10
            self.sleep(1)

    def _find_phone(self, sha256, engine, protocol):
        try:
            if engine == "nord":
                # #869: only a phone that announced v5 + nord; no fallback.
                worker_id = self.delivery.find_ready_worker(sha256, 5, "nord")
                native_v4 = False
            else:
                # #828: prefer a phone with the native executor (protocol 4);
                # otherwise the existing v2/v3 path. Once assigned, never fall back.
                worker_id = self.delivery.find_ready_worker(sha256, 4)
                native_v4 = worker_id is not None
                if worker_id is None:
                    worker_id = self.delivery.find_ready_worker(sha256, protocol)
        except ValueError as exc:
            raise PhoneMoveUnavailable("Player model has no verified SHA-256") from exc
        return worker_id, native_v4

    def _assign(self, worker_id, native_v4, engine, board, player, stop_event, kwargs):
        provider = ArenaPhoneMoveProvider(
            self.database, worker_id, clock=self.clock, sleep=self.sleep,
            timeout_seconds=self.timeout_seconds,
            on_assignment=self.on_assignment,
            on_heartbeat=self.on_heartbeat,
            native_v4=native_v4,
            engine_id=engine,
        )
        if self.active_provider is not None:
            raise PhoneMoveUnavailable("Previous remote move not checkpointed by Arena")
        self.active_provider = provider
        try:
            return provider(board, player, stop_event, kwargs)
        except BaseException:
            # The durable remote lease remains fenced for reconciliation.
            self.active_provider = None
            raise
