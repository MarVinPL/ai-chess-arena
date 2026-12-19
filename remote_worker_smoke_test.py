"""One-click FEN smoke test for Remote Workers via WorkerInferenceDelivery.

Strictly fail-closed:
- Validates worker_id, FEN legality/non-terminality, and bounded timeout.
- Uses WorkerInferenceDelivery.assign_from_arena / check_assignment so offline,
  busy, held, paused, fenced, or unready workers are rejected (409) without
  bypassing any safety barrier or touching tournament/game state.
- Verifies any returned UCI move against chess.Board(fen) and always cleans up
  the smoke-test assignment/lease on completion or timeout.
"""
from __future__ import annotations

from contextlib import closing
import json
import math
import secrets
import time

import chess

from remote_worker_assignment import (
    check_assignment_blockers,
    credential_for_worker,
    resource_reserved,
    table_exists,
)
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_jobs import DurableWorkerJobs
from remote_worker_protocol import ProtocolError

DEFAULT_FEN = chess.STARTING_FEN
MAX_FEN_LENGTH = 120
MIN_TIMEOUT_S = 0.5
MAX_TIMEOUT_S = 15.0
DEFAULT_TIMEOUT_S = 8.0
DEFAULT_POLL_INTERVAL_S = 0.05
SMOKE_MAX_TOKENS = 16
MAX_REQUEST_BYTES = 2048
_ALLOWED_KEYS = frozenset({'worker_id', 'fen', 'timeout_s'})
_HEX64 = frozenset('0123456789abcdef')
_BARRIER_TABLES = (
    'worker_update_holds',
    'worker_update_pause_requests',
    'worker_update_resume',
    'worker_model_maintenance_holds',
    'worker_journal_init_fences',
)


class SmokeTestValidationError(ValueError):
    """Client supplied an invalid smoke-test request (HTTP 400)."""


class SmokeTestConflictError(ValueError):
    """Worker is not currently eligible for a smoke test (HTTP 409)."""


def _safe_uci_display(value) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 16:
        return None
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in cleaned):
        return None
    return cleaned


def _friendly_conflict_reason(raw_message: str) -> str:
    msg = (raw_message or '').lower()
    if 'credential' in msg:
        return 'Worker nie ma aktywnych poświadczeń.'
    if 'heartbeat or readiness is not from the current' in msg:
        return 'Gotowość workera nie pochodzi z bieżącego poświadczenia.'
    if 'recently confirm the requested local model' in msg:
        return 'Worker jest offline lub jego gotowość modelu wygasła.'
    if 'protocol is incompatible' in msg:
        return 'Wersja protokołu workera jest niezgodna z zadaniem testowym.'
    if 'inference assignment remains unresolved' in msg or 'concurrent worker assignment' in msg:
        return 'Worker jest obecnie zajęty innym zadaniem.'
    if 'unapplied result' in msg:
        return 'Worker posiada niezastosowany wynik poprzedniego zadania.'
    if 'update recovery pending' in msg:
        return 'Worker oczekuje na zakończenie procedury odzyskiwania po aktualizacji.'
    if 'reserved for update' in msg or 'pause for update' in msg or 'resume checkpoint' in msg:
        return 'Worker jest wstrzymany lub zarezerwowany na czas aktualizacji.'
    if 'model maintenance' in msg:
        return 'Worker jest zablokowany przez konserwację cache modelu.'
    if 'journal initialization fenced' in msg:
        return 'Worker jest zablokowany przez inicjalizację dziennika.'
    if 'resource reservation' in msg:
        return 'Worker ma aktywną rezerwację zasobów.'
    if 'fenced' in msg:
        return 'Zadanie testowe zostało zablokowane przez barierę bezpieczeństwa workera.'
    if 'unresolved job state' in msg or 'confirmed idle' in msg:
        return 'Worker nie ma potwierdzonego stanu bezczynności.'
    return 'Worker nie jest gotowy do wykonania smoke testu.'


def validate_smoke_request(payload) -> tuple[str, str, float]:
    """Validate and normalize POST /api/remote-workers/smoke-test JSON body."""
    if not isinstance(payload, dict):
        raise SmokeTestValidationError('Żądanie smoke testu musi być obiektem JSON.')
    unknown_keys = set(payload) - _ALLOWED_KEYS
    if unknown_keys:
        raise SmokeTestValidationError('Żądanie zawiera nieobsługiwane pola.')

    worker_id = payload.get('worker_id')
    try:
        DurableWorkerJobs._id(worker_id)
    except ValueError as exc:
        raise SmokeTestValidationError('Nieprawidłowy identyfikator workera (worker_id).') from exc

    raw_fen = payload.get('fen')
    if raw_fen is None:
        fen_input = DEFAULT_FEN
    else:
        if not isinstance(raw_fen, str):
            raise SmokeTestValidationError('Pozycja FEN musi być tekstem.')
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_fen):
            raise SmokeTestValidationError('Pozycja FEN zawiera niedozwolone znaki kontrolne.')
        fen_input = raw_fen.strip(' ')
        if not fen_input:
            raise SmokeTestValidationError('Pozycja FEN nie może być pusta.')
        if len(fen_input) > MAX_FEN_LENGTH:
            raise SmokeTestValidationError(f'Pozycja FEN przekracza limit {MAX_FEN_LENGTH} znaków.')

    try:
        board = chess.Board(fen_input)
    except ValueError as exc:
        raise SmokeTestValidationError('Niepoprawny zapis pozycji FEN.') from exc
    if not board.is_valid():
        raise SmokeTestValidationError('Pozycja FEN jest nieprawidłowa szachowo.')
    legal_moves = list(board.legal_moves)
    if board.is_game_over() or not legal_moves:
        raise SmokeTestValidationError('Pozycja FEN jest terminalna lub nie posiada legalnych ruchów.')
    canonical_fen = board.fen()
    if len(canonical_fen) > MAX_FEN_LENGTH:
        raise SmokeTestValidationError(f'Pozycja FEN przekracza limit {MAX_FEN_LENGTH} znaków.')

    raw_timeout = payload.get('timeout_s')
    if raw_timeout is None:
        timeout_s = DEFAULT_TIMEOUT_S
    else:
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            raise SmokeTestValidationError('Parametr timeout_s musi być liczbą.')
        timeout_s = float(raw_timeout)
        if not math.isfinite(timeout_s) or not (MIN_TIMEOUT_S <= timeout_s <= MAX_TIMEOUT_S):
            raise SmokeTestValidationError(
                f'Parametr timeout_s musi mieścić się w zakresie {MIN_TIMEOUT_S:g}–{MAX_TIMEOUT_S:g} s.'
            )

    return worker_id, canonical_fen, timeout_s


def _inspect_worker_for_smoke(delivery: WorkerInferenceDelivery, worker_id: str) -> tuple[str, int]:
    """Fail-closed read-only lookup of ready model digest and protocol version."""
    with closing(delivery.jobs._db()) as db, db:
        db.execute('BEGIN')
        now = delivery.clock()
        credential = credential_for_worker(db, worker_id)
        if not credential or credential[2] is not None or not credential[1] > now:
            raise SmokeTestConflictError('Worker nie ma aktywnych poświadczeń.')
        try:
            check_assignment_blockers(db, worker_id)
        except ValueError as exc:
            raise SmokeTestConflictError(_friendly_conflict_reason(str(exc))) from exc
        safety = db.execute(
            'SELECT state, job_id, deadline FROM worker_job_safety WHERE worker_id=?',
            (worker_id,),
        ).fetchone()
        if safety is not None and safety[0] == 'running':
            raise SmokeTestConflictError('Worker jest obecnie zajęty innym zadaniem.')
        if safety != ('idle_confirmed', None, None):
            raise SmokeTestConflictError('Worker nie ma potwierdzonego stanu bezczynności.')
        if not table_exists(db, 'worker_inference_capabilities'):
            raise SmokeTestConflictError('Worker nie zgłosił gotowego modelu do inferencji.')
        capability = db.execute(
            'SELECT model_sha256, checked_at, protocol_version '
            'FROM worker_inference_capabilities WHERE worker_id=?',
            (worker_id,),
        ).fetchone()
        if not capability:
            raise SmokeTestConflictError('Worker nie zgłosił gotowego modelu do inferencji.')
        model_sha256, checked_at, protocol_version = capability
        if (
            not isinstance(model_sha256, str)
            or len(model_sha256) != 64
            or not all(ch in _HEX64 for ch in model_sha256)
        ):
            raise SmokeTestConflictError('Worker nie zgłosił poprawnego skrótu modelu.')
        if not isinstance(checked_at, (int, float)) or not (0 <= now - checked_at <= 30):
            raise SmokeTestConflictError('Worker jest offline lub jego gotowość modelu wygasła.')
        if type(protocol_version) is not int or protocol_version < 1:
            raise SmokeTestConflictError('Wersja protokołu workera jest niezgodna z zadaniem testowym.')
        return model_sha256, protocol_version


def _read_raw_result_uci(delivery: WorkerInferenceDelivery, worker_id: str, job_id: str) -> str | None:
    with closing(delivery.jobs._db()) as db, db:
        db.execute('BEGIN')
        row = db.execute(
            'SELECT result_json FROM worker_inference_results WHERE worker_id=? AND job_id=?',
            (worker_id, job_id),
        ).fetchone()
    if not row:
        return None
    try:
        parsed = json.loads(row[0])
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return _safe_uci_display(parsed.get('uci'))


def _cleanup_smoke_job(delivery: WorkerInferenceDelivery, worker_id: str, job_id: str) -> None:
    """Release only this exact smoke-test assignment/lease; never bypass barriers."""
    with closing(delivery.jobs._db()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        now = delivery.clock()
        db.execute(
            'DELETE FROM worker_inference_results WHERE worker_id=? AND job_id=?',
            (worker_id, job_id),
        )
        db.execute(
            'DELETE FROM worker_inference_assignments WHERE worker_id=? AND job_id=?',
            (worker_id, job_id),
        )
        barriers = resource_reserved(db, worker_id) or any(
            table_exists(db, table)
            and db.execute(
                f'SELECT 1 FROM {table} WHERE worker_id=?',
                (worker_id,),
            ).fetchone()
            for table in _BARRIER_TABLES
        )
        next_state = 'unknown' if barriers else 'idle_confirmed'
        db.execute(
            """UPDATE worker_job_safety
               SET state=?, job_id=NULL, deadline=NULL, updated_at=?
               WHERE worker_id=? AND job_id=? AND state='running'""",
            (next_state, now, worker_id, job_id),
        )


def _verify_move_legality(fen: str, uci: str) -> tuple[bool, str | None]:
    board = chess.Board(fen)
    safe_uci = _safe_uci_display(uci)
    if safe_uci is None:
        return False, None
    try:
        move = chess.Move.from_uci(safe_uci)
    except ValueError:
        return False, safe_uci
    return (move in board.legal_moves), move.uci()


def run_fen_smoke_test(
    db_path,
    *,
    worker_id: str,
    fen: str | None = None,
    timeout_s: float | None = DEFAULT_TIMEOUT_S,
    clock=time.time,
    monotonic=None,
    sleep=time.sleep,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    delivery: WorkerInferenceDelivery | None = None,
) -> dict:
    """Execute one FEN inference smoke test against a specific ready worker."""
    validated_worker_id, canonical_fen, validated_timeout_s = validate_smoke_request(
        {'worker_id': worker_id, 'fen': fen, 'timeout_s': timeout_s}
    )
    # SECURITY HOLD (#638 / FC03–FC08): no execution or cleanup until
    # exact admission and independent terminality are qualified.
    raise SmokeTestConflictError("Wykonawczy smoke test wstrzymany (SECURITY HOLD).")

    if monotonic is None:
        mono_clock = time.monotonic if clock is time.time else clock
    else:
        mono_clock = monotonic

    active_delivery = delivery if delivery is not None else WorkerInferenceDelivery(db_path, clock=clock)
    model_sha256, protocol_version = _inspect_worker_for_smoke(active_delivery, validated_worker_id)

    board = chess.Board(canonical_fen)
    job_version = 2 if protocol_version >= 2 else 1
    job_id = 'smoke_' + secrets.token_hex(12)
    job = {
        'version': job_version,
        'job_id': job_id,
        'fen': canonical_fen,
        'model_sha256': model_sha256,
        'max_tokens': SMOKE_MAX_TOKENS,
        'timeout_seconds': max(1, math.ceil(validated_timeout_s)),
    }
    if job_version >= 2:
        job['legal_moves'] = sorted(move.uci() for move in board.legal_moves)

    try:
        active_delivery.assign_from_arena(validated_worker_id, job)
    except ValueError as exc:
        raise SmokeTestConflictError(_friendly_conflict_reason(str(exc))) from exc

    started = mono_clock()
    deadline = started + validated_timeout_s
    try:
        while True:
            try:
                uci = active_delivery.read_arena_result(validated_worker_id, job_id)
            except ProtocolError:
                latency_ms = max(0, int(round((mono_clock() - started) * 1000)))
                raw_uci = _read_raw_result_uci(active_delivery, validated_worker_id, job_id)
                return {
                    'ok': False,
                    'worker_id': validated_worker_id,
                    'fen': canonical_fen,
                    'uci': raw_uci,
                    'legal': False,
                    'latency_ms': latency_ms,
                    'model_sha256': model_sha256,
                    'status': 'illegal_move',
                    'error': 'Worker zwrócił nielegalny ruch UCI dla tej pozycji FEN.',
                }
            except ValueError as exc:
                latency_ms = max(0, int(round((mono_clock() - started) * 1000)))
                reason = str(exc)
                if 'expired' in reason.lower():
                    return {
                        'ok': False,
                        'worker_id': validated_worker_id,
                        'fen': canonical_fen,
                        'uci': None,
                        'legal': False,
                        'latency_ms': latency_ms,
                        'model_sha256': model_sha256,
                        'status': 'timeout',
                        'error': f'Przekroczono limit czasu smoke testu ({validated_timeout_s:g} s).',
                    }
                return {
                    'ok': False,
                    'worker_id': validated_worker_id,
                    'fen': canonical_fen,
                    'uci': None,
                    'legal': False,
                    'latency_ms': latency_ms,
                    'model_sha256': model_sha256,
                    'status': 'fenced',
                    'error': _friendly_conflict_reason(reason),
                }

            if uci is not None:
                latency_ms = max(0, int(round((mono_clock() - started) * 1000)))
                legal, normalized_uci = _verify_move_legality(canonical_fen, uci)
                if legal:
                    return {
                        'ok': True,
                        'worker_id': validated_worker_id,
                        'fen': canonical_fen,
                        'uci': normalized_uci,
                        'legal': True,
                        'latency_ms': latency_ms,
                        'model_sha256': model_sha256,
                        'status': 'ok',
                        'error': None,
                    }
                return {
                    'ok': False,
                    'worker_id': validated_worker_id,
                    'fen': canonical_fen,
                    'uci': normalized_uci,
                    'legal': False,
                    'latency_ms': latency_ms,
                    'model_sha256': model_sha256,
                    'status': 'illegal_move',
                    'error': 'Worker zwrócił nielegalny ruch UCI dla tej pozycji FEN.',
                }

            remaining = deadline - mono_clock()
            if remaining <= 0:
                latency_ms = max(0, int(round((mono_clock() - started) * 1000)))
                return {
                    'ok': False,
                    'worker_id': validated_worker_id,
                    'fen': canonical_fen,
                    'uci': None,
                    'legal': False,
                    'latency_ms': latency_ms,
                    'model_sha256': model_sha256,
                    'status': 'timeout',
                    'error': f'Przekroczono limit czasu smoke testu ({validated_timeout_s:g} s).',
                }
            sleep(min(poll_interval_s, remaining))
    finally:
        _cleanup_smoke_job(active_delivery, validated_worker_id, job_id)
