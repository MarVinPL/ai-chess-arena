"""Sequential GGUF chess inference using one local llamafile process at a time."""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

import chess
import arbiter
from elimination_chess import EliminationBoard

LLAMAFILE = Path('/home/debian/ai-agent/bin/llamafile')
API_BASE = 'http://127.0.0.1:8088'


class RunnerError(RuntimeError):
    def __init__(self, message, budget_observations=None, uci_attempts=None):
        super().__init__(message)
        self.budget_observations = list(budget_observations or [])
        self.uci_attempts = list(uci_attempts or [])
        self.model_id = None
        self.model_name = None
        self.inference = None
        self.model_sha256 = None
        self.draft_sha256 = None
        self.color = None
        self.fen = None
        self.legal_moves = []
        self.move_records = []
        self.move_times = []


class LlamafileRuntime:
    """Owns exactly one llamafile child process; never kills unrelated processes."""

    def __init__(self, binary: Path = LLAMAFILE, api_base: str = API_BASE,
                 threads: int = 2, context: int = 2048, startup_timeout: float = 90,
                 popen: Callable = subprocess.Popen, on_status: Callable | None = None,
                 monitor_interval: float = 30, urlopen: Callable | None = None):
        self.binary = Path(binary)
        self.api_base = api_base.rstrip('/')
        self.threads = max(1, int(threads))
        self.context = max(512, int(context))
        self.startup_timeout = startup_timeout
        self._popen = popen
        self._urlopen = urlopen
        self._process = None
        self._model_path: Path | None = None
        self._draft_model_path: Path | None = None
        self._lock = threading.RLock()
        self.on_status = on_status
        self.monitor_interval = max(5.0, float(monitor_interval))
        self._desired_model_path: Path | None = None
        self._desired_draft_model_path: Path | None = None
        self._cancel_requested = threading.Event()
        self._monitor_stop = threading.Event()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop, name='llamafile-watchdog', daemon=True)
        self._monitor_thread.start()

    @property
    def loaded_model(self) -> str | None:
        return str(self._model_path) if self._process and self._process.poll() is None and self._model_path else None

    def _notify(self, stage: str, message: str, **fields) -> None:
        if self.on_status:
            try:
                self.on_status(stage, message, **fields)
            except Exception:
                pass

    def _healthy(self) -> bool:
        try:
            req = urllib.request.Request(self.api_base + '/health')
            with (self._urlopen or urllib.request.urlopen)(req, timeout=1.5) as response:
                return response.status == 200
        except Exception:
            return False

    def _monitor_once(self) -> None:
        """Restart only the child this runtime owns, and only while a model is expected."""
        with self._lock:
            model_path = self._desired_model_path
            draft_path = self._desired_draft_model_path
            if model_path is None or self._cancel_requested.is_set():
                return
            proc = self._process
            process_alive = proc is not None and proc.poll() is None
            if process_alive and self._healthy():
                return
            self._notify('model_watchdog_restart',
                         'Watchdog wykrył niedostępny llamafile; ponawiam uruchomienie',
                         model=model_path.name)
            try:
                # RLock keeps this check/restart atomic relative to an intentional stop().
                self.ensure_loaded(model_path, draft_path)
            except Exception as exc:
                # A failed recovery attempt must remain eligible for the next
                # watchdog cycle. Preserve the desired model unless stop() was
                # explicitly requested after this recovery attempt.
                if self._desired_model_path is None and not self._cancel_requested.is_set():
                    self._desired_model_path = model_path
                    self._desired_draft_model_path = draft_path
                self._notify('model_watchdog_error',
                             'Watchdog nie zdołał uruchomić llamafile: ' + str(exc),
                             model=model_path.name, error=str(exc))

    def _monitor_loop(self) -> None:
        while not self._monitor_stop.wait(self.monitor_interval):
            try:
                self._monitor_once()
            except Exception as exc:
                self._notify('model_watchdog_error',
                             'Błąd watchdog llamafile: ' + str(exc), error=str(exc))

    def request_cancel(self) -> None:
        # Latch before taking the runtime lock: a loading thread can observe
        # cancellation and release the lock without waiting for readiness.
        self._cancel_requested.set()
        self.stop()

    def _check_cancelled(self) -> None:
        if self._cancel_requested.is_set():
            raise RunnerError('Turniej zatrzymany przez operatora')

    def stop(self) -> None:
        with self._lock:
            # Clearing the desired model disables watchdog restarts for intentional stops.
            self._desired_model_path = None
            self._desired_draft_model_path = None
            proc = self._process
            self._model_path = None
            self._draft_model_path = None
            if proc is None:
                return
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            self._process = None

    def shutdown(self) -> None:
        """Stop the owned process and terminate the watchdog thread at runtime end."""
        self._monitor_stop.set()
        self.stop()
        if threading.current_thread() is not self._monitor_thread:
            self._monitor_thread.join(timeout=self.startup_timeout + 2)

    def ensure_loaded(self, model_path: str | Path, draft_model_path: str | Path | None = None) -> None:
        path = Path(model_path).resolve(strict=True)
        draft_path = Path(draft_model_path).resolve(strict=True) if draft_model_path else None
        if not path.is_file() or path.suffix.lower() != '.gguf':
            raise RunnerError(f'Nieprawidłowy plik modelu GGUF: {path}')
        if draft_path and (not draft_path.is_file() or draft_path.suffix.lower() != '.gguf' or draft_path == path):
            raise RunnerError(f'Nieprawidłowy plik pomocniczy draft GGUF: {draft_path}')
        if not self.binary.is_file() or not self.binary.stat().st_mode & 0o111:
            raise RunnerError(f'Brak wykonywalnego llamafile: {self.binary}')
        with self._lock:
            self._check_cancelled()
            if self.loaded_model == str(path) and self._draft_model_path == draft_path and self._healthy():
                return
            self.stop()
            self._check_cancelled()
            self._notify('model_loading', f'Ładowanie modelu: {path.name}', model=path.name)
            # Single server slot and loopback-only binding are intentional.
            # The packaged llamafile on this VPS is a shell-polyglot executable
            # without an ELF header; interactive shells apply ENOEXEC fallback,
            # while subprocess.Popen does not. Invoke that verified wrapper via sh.
            with self.binary.open('rb') as binary_file:
                is_elf = binary_file.read(4) == b'\x7fELF'
            command = [str(self.binary)] if is_elf else ['/bin/sh', str(self.binary)]
            args = command + ['-m', str(path), '--server', '--host', '127.0.0.1',
                    '--port', '8088', '--threads', str(self.threads), '--ctx-size', str(self.context),
                    '--parallel', '1', '--temp', '0', '--no-ui', '--no-warmup']
            if draft_path:
                args += ['--spec-type', 'draft-mtp', '--model-draft', str(draft_path)]
            self._process = self._popen(args, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
            self._model_path = path
            self._draft_model_path = draft_path
            self._desired_model_path = path
            self._desired_draft_model_path = draft_path
            deadline = time.monotonic() + self.startup_timeout
            while time.monotonic() < deadline:
                if self._cancel_requested.is_set():
                    self.stop()
                    self._check_cancelled()
                if self._process.poll() is not None:
                    code = self._process.returncode
                    self._process = None; self._model_path = None; self._draft_model_path = None
                    self._desired_model_path = None; self._desired_draft_model_path = None
                    raise RunnerError(f'llamafile zakończył start kodem {code}')
                if self._healthy():
                    self._check_cancelled()
                    self._notify('model_ready', f'Model gotowy: {path.name}', model=path.name)
                    return
                time.sleep(0.5)
            self.stop()
            raise RunnerError('Przekroczono czas oczekiwania na gotowość llamafile (to nie jest limit czasu ruchu)')

    @staticmethod
    def _allowed_moves(board: chess.Board, recent_moves: list[dict] | None = None) -> tuple[list[chess.Move], list[str]]:
        legal = list(board.legal_moves)
        # Defensive evasions take priority over the anti-oscillation heuristic.
        if board.is_check():
            return legal, []
        blocked = set()
        # Avoid a non-forced immediate reversal by the same piece. Keep a short
        # per-game history so a model cannot alternate a rook/queen between two
        # squares every other turn. Captures and checking moves remain available.
        for record in (recent_moves or [])[-8:]:
            if record.get('color') != ('white' if board.turn == chess.WHITE else 'black'):
                continue
            try:
                previous = chess.Move.from_uci(record.get('uci', ''))
            except (ValueError, TypeError):
                continue
            piece = board.piece_at(previous.to_square)
            if not piece or piece.color != board.turn:
                continue
            expected_piece = record.get('piece')
            if expected_piece and piece.symbol() != expected_piece:
                continue
            reverse = chess.Move(previous.to_square, previous.from_square)
            if reverse in legal and not board.is_capture(reverse) and not board.gives_check(reverse):
                blocked.add(reverse)
        allowed = [move for move in legal if move not in blocked]
        # Never dead-end a position: if every legal move would be a reversal,
        # permit the legal set rather than inventing or forcing an illegal move.
        if not allowed:
            allowed = legal
            blocked.clear()
        return allowed, sorted(move.uci() for move in blocked)

    @staticmethod
    def _uci_grammar(legal_moves: list[str]) -> str:
        """Build a GBNF grammar that permits exactly one supplied UCI move."""
        if not legal_moves:
            raise RunnerError('Nie można zbudować gramatyki bez legalnych ruchów')
        # UCI coordinates contain only ASCII letters/digits, so no GBNF escaping
        # is needed. Constrained decoding prevents a model from sampling an
        # illegal move even when it ignores the natural-language instruction.
        return 'root ::= ' + ' | '.join(json.dumps(move) for move in legal_moves)

    def generate(self, model_path: str | Path, board: chess.Board,
                 stop_event: threading.Event | None = None,
                 draft_model_path: str | Path | None = None,
                 recent_moves: list[dict] | None = None, enable_thinking: bool = False,
                 temperature: float = 0.0, max_tokens: int = 16,
                 arbiter_signal: dict | None = None) -> tuple[chess.Move, dict]:
        self.ensure_loaded(model_path, draft_model_path)
        if stop_event and stop_event.is_set():
            raise RunnerError('Turniej zatrzymany przez operatora')
        allowed_moves, blocked_reversals = self._allowed_moves(board, recent_moves)
        legal = [move.uci() for move in allowed_moves]
        if not legal:
            raise RunnerError('Pozycja nie zawiera legalnych ruchów')
        color = 'white' if board.turn == chess.WHITE else 'black'
        legal_text = ", ".join(legal)
        anti_loop_note = (' Nie cofaj tej samej figury na poprzednie pole, jeśli masz inną legalną możliwość.'
                          if blocked_reversals else '')
        system_prompt = (
            'Jesteś zawodnikiem w Szachach Eliminacyjnych (King-Capture Chess). '
            'You are playing Elimination Chess. Capture the opposing king to win; check/checkmate do not restrict moves or end the game. '
            'Wybierz dokładnie jeden ruch z podanej listy LEGAL MOVES. Choose exactly one move from LEGAL MOVES. '
            'Odpowiedź musi być jednym ruchem UCI i niczym więcej. Reply with exactly one UCI move and no explanation. '
            'Do not invent moves. Nie wymyślaj ruchów.'
        )
        if board.uci_variant != 'chess-elimination':
            system_prompt = ('You are playing standard chess. Wybierz dokładnie jeden legalny ruch UCI. '
                             'Choose exactly one move from LEGAL MOVES, without explanation.')
        initial_prompt = (
            'Wybierz jeden ruch z listy. Select one move from the list.' + anti_loop_note + '\n'
            + f'FEN: {board.fen()}\nLEGAL MOVES: {legal_text}\n'
            + (arbiter.intervention_prompt(arbiter_signal) if arbiter_signal else '') + 'MOVE:')
        retry_prompt = None
        self._notify('generating', 'Model generuje propozycję ruchu', model=Path(model_path).name, color=color, fen=board.fen(), legal_moves=legal, response=None)
        started = time.monotonic()
        content = ''
        move = None
        budget_observations = []
        uci_attempts = []
        # One bounded retry handles malformed model output without inventing a move.
        # No per-move timeout: user-requested timing is measured, not forfeited.
        for attempt in range(2):
            if attempt and stop_event and stop_event.is_set():
                raise RunnerError('Turniej zatrzymany przez operatora')
            prompt = initial_prompt if attempt == 0 else retry_prompt
            payload_data = {'messages': [{'role': 'system', 'content': system_prompt},
                                         {'role': 'user', 'content': prompt}],
                            'temperature': float(temperature), 'max_tokens': int(max_tokens), 'stream': False,
                            'chat_template_kwargs': {'enable_thinking': False}}
            # Constrain both the first answer and the bounded retry to the exact
            # currently allowed UCI set. Reasoning tokens are disabled for grammar mode.
            payload_data['grammar'] = self._uci_grammar(legal)
            payload = json.dumps(payload_data).encode()
            request = urllib.request.Request(self.api_base + '/v1/chat/completions', data=payload,
                                             headers={'Content-Type': 'application/json'})
            with (self._urlopen or urllib.request.urlopen)(request, timeout=None) as response:
                raw_response = response.read()
            # A stop requested during inference invalidates this in-flight answer.
            # Never let it become a committed chess move; resume from the last checkpoint.
            if stop_event and stop_event.is_set():
                raise RunnerError('Turniej zatrzymany przez operatora')
            data = json.loads(raw_response.decode())
            try:
                choice = data['choices'][0]
                content = choice['message'].get('content', '')
                finish_reason = choice.get('finish_reason')
            except (KeyError, IndexError, TypeError) as exc:
                raise RunnerError('Nieprawidłowa odpowiedź API llamafile') from exc
            usage = data.get('usage') if isinstance(data, dict) else None
            completion_tokens = usage.get('completion_tokens') if isinstance(usage, dict) else None
            if isinstance(completion_tokens, bool) or not isinstance(completion_tokens, int) or completion_tokens < 0:
                completion_tokens = None
            if not isinstance(content, str):
                content = str(content or '')
            candidate_text = content.strip().lower()
            match = re.fullmatch(r'([a-h][1-8][a-h][1-8][qrbn]?)', candidate_text)
            illegal_uci = None
            blocked_uci = None
            candidate_valid = False
            if match:
                candidate = chess.Move.from_uci(match.group(1))
                if candidate in allowed_moves:
                    move = candidate
                    candidate_valid = True
                elif candidate in board.legal_moves and candidate.uci() in blocked_reversals:
                    blocked_uci = candidate.uci()
                else:
                    illegal_uci = candidate.uci()
            if candidate_valid:
                classification = 'valid'
            elif blocked_uci:
                classification = 'blocked_reversal'
            elif illegal_uci:
                classification = 'illegal_uci'
            else:
                classification = 'missing_uci'
            candidate_uci = match.group(1) if match else None
            truncated = (not candidate_valid and
                         (str(finish_reason).lower() in ('length','max_tokens','max_output_tokens')
                          or (completion_tokens is not None and completion_tokens >= int(max_tokens))))
            budget_observations.append({'max_tokens':int(max_tokens),'completion_tokens':completion_tokens,
                'finish_reason':finish_reason,'truncated':bool(truncated),
                'valid_move':bool(candidate_valid),'attempt':attempt+1})
            uci_attempts.append({'attempt':attempt+1,'classification':classification,
                'candidate_uci':candidate_uci,'response':content[:300],
                'finish_reason':finish_reason,'completion_tokens':completion_tokens})
            if candidate_valid:
                break
            if attempt == 0:
                if blocked_uci:
                    feedback = (f'Ruch {blocked_uci} jest legalny w szachach, ale powtarza cofnięcie tej samej figury. '
                                'Wybierz inny ruch z listy LEGAL MOVES.')
                elif illegal_uci:
                    feedback = (f'Twój poprzedni ruch {illegal_uci} jest NIELEGALNY w tej pozycji. '
                                'Nie wolno go wykonać. Wybierz inny ruch WYŁĄCZNIE z poniższej listy.')
                else:
                    feedback = ('Twoja poprzednia odpowiedź nie zawierała poprawnego ruchu UCI. '
                                'Zwróć teraz dokładnie jeden legalny ruch z poniższej listy.')
                retry_prompt = (f'{feedback}\n'
                                + f'FEN: {board.fen()}\nLEGAL MOVES: {legal_text}\n'
                                + (arbiter.intervention_prompt(arbiter_signal) if arbiter_signal else '')
                                + 'Nie dodawaj wyjaśnień ani słowa UCI. Odpowiedź musi być jednym z tokenów z listy.\nMOVE:')
                self._notify('retrying', feedback, model=Path(model_path).name,
                             color=color, fen=board.fen(), legal_moves=legal, response=content[:300],
                             illegal_move=illegal_uci, attempt=2)
        elapsed = time.monotonic() - started
        if move is None:
            raise RunnerError(f'Model nie zwrócił legalnego ruchu UCI po 2 próbach: {content[:120]!r}',
                              budget_observations=budget_observations,
                              uci_attempts=uci_attempts)
        self._notify('move_generated', f'Model zaproponował ruch: {move.uci()}', model=Path(model_path).name, color=color, fen=board.fen(), legal_moves=legal, response=content[:300], proposed_move=move.uci(), elapsed_seconds=round(elapsed,4))
        return move, {'seconds': round(elapsed, 4), 'runtime': 'llamafile',
                      'model_path': str(Path(model_path).resolve()),
                      'draft_model_path': str(Path(draft_model_path).resolve()) if draft_model_path else None,
                      'response': content[:160], 'thinking': bool(enable_thinking),
                      'temperature': float(temperature), 'max_tokens': int(max_tokens),
                      'budget_observations': budget_observations,
                      'arbiter_intervention': bool(arbiter_signal),
                      'arbiter_signal': dict(arbiter_signal) if arbiter_signal else None,
                      'arbiter_response': content[:300] if arbiter_signal else None}


class SequentialChessRunner:
    """Play a complete game; model switching happens before each side's turn."""

    def __init__(self, runtime: LlamafileRuntime, *, move_provider: Callable | None = None):
        self.runtime = runtime
        # Optional coordinator-owned inference seam. Default remains local.
        # Provider(board_copy, player, stop_event, kwargs) -> (legal Move, meta).
        # It must persist/validate remote jobs before returning; this runner
        # does not itself authorize or dispatch remote workers.
        self.move_provider = move_provider

    def play_game(self, white: dict, black: dict,
                  stop_event: threading.Event | None = None,
                  progress: Callable[[dict], None] | None = None,
                  resume_moves: list[dict] | None = None,
                  resume_fen: str | None = None,
                  resume_move_times: list[float] | None = None,
                  variant: str = 'elimination') -> dict:
        if variant not in ('standard', 'elimination'):
            raise ValueError('Unknown chess variant')
        board = EliminationBoard() if variant == 'elimination' else chess.Board()
        move_records, times, arbiter_events = [], [], []
        # Reconstruct from verified UCI history only; every ply must remain legal.
        for saved in (resume_moves or []):
            try:
                move = chess.Move.from_uci(saved['uci'])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError('Checkpoint zawiera nieprawidłowy ruch; wznowienie zablokowane') from exc
            expected_color = 'white' if board.turn == chess.WHITE else 'black'
            if saved.get('color') not in (None, expected_color):
                raise ValueError('Kolor ruchu nie zgadza się z pozycją checkpointu; wznowienie zablokowane')
            if saved.get('ply') not in (None, len(move_records) + 1):
                raise ValueError('Numer półruchu nie zgadza się z historią checkpointu; wznowienie zablokowane')
            if move not in board.legal_moves:
                raise ValueError('Checkpoint zawiera nielegalną historię ruchów; wznowienie zablokowane')
            expected_san = board.san(move)
            board.push(move)
            if saved.get('san') and saved['san'] != expected_san:
                raise ValueError('Zapis SAN nie zgadza się z ruchem UCI checkpointu; wznowienie zablokowane')
            if saved.get('fen') and saved['fen'] != board.fen():
                raise ValueError('Pozycja po ruchu nie zgadza się z historią checkpointu; wznowienie zablokowane')
            move_records.append(dict(saved))
            if saved.get('arbiter_intervention'):
                arbiter_events.append(dict(saved))
        if resume_fen and board.fen() != resume_fen:
            raise ValueError('Pozycja FEN nie zgadza się z historią checkpointu; wznowienie zablokowane')
        times = [float(value) for value in (resume_move_times or [])]
        if len(times) != len(move_records):
            times = [float(item.get('seconds') or 0) for item in move_records]
        intervention_count = len(arbiter_events)
        while not board.is_game_over(claim_draw=True):
            if stop_event and stop_event.is_set():
                return {'status': 'stopped', 'fen': board.fen(), 'moves': move_records,
                        'move_times': times}
            player = white if board.turn == chess.WHITE else black
            color = 'white' if board.turn == chess.WHITE else 'black'
            kwargs = {'recent_moves': move_records}
            signal = arbiter.detect_stagnation(board, move_records)
            if signal and intervention_count < arbiter.MAX_INTERVENTIONS_PER_GAME:
                intervention_count += 1
                signal = {**signal, 'intervention_no': intervention_count,
                          'model': player['name'], 'model_id': player.get('model_id'),
                          'color': color}
                kwargs['arbiter_signal'] = signal
            if player.get('draft_path'):
                kwargs['draft_model_path'] = player['draft_path']
            inference = player.get('inference') or {
                'thinking': bool(player.get('thinking', False)),
                'temperature': 0.0,
                'max_tokens': 512 if player.get('thinking') else 16}
            if inference.get('thinking') is True:
                kwargs['enable_thinking'] = True
            if inference.get('temperature', 0.0) != 0.0:
                kwargs['temperature'] = float(inference['temperature'])
            if inference.get('max_tokens', 16) != 16:
                kwargs['max_tokens'] = int(inference['max_tokens'])
            try:
                try:
                    if self.move_provider is None:
                        move, meta = self.runtime.generate(player['path'], board, stop_event, **kwargs)
                    else:
                        move, meta = self.move_provider(board.copy(stack=True), player, stop_event, dict(kwargs))
                        if not isinstance(move, chess.Move) or move not in board.legal_moves:
                            raise RunnerError('Provider returned illegal chess move')
                        if not isinstance(meta, dict) or not isinstance(meta.get('seconds'), (int, float)) or isinstance(meta.get('seconds'), bool) or not 0 <= meta['seconds'] <= 3600:
                            raise RunnerError('Provider returned invalid move metadata')
                    if stop_event and stop_event.is_set():
                        raise RunnerError('Turniej zatrzymany przez operatora')
                except RunnerError:
                    raise
                except Exception as runtime_error:
                    raise RunnerError(
                        f'Błąd wykonania inferencji: {type(runtime_error).__name__}: {runtime_error}'
                    ) from runtime_error
            except RunnerError as exc:
                exc.variant = variant
                exc.model_id = player.get('model_id')
                exc.model_name = player.get('name')
                exc.inference = dict(inference)
                exc.model_sha256 = player.get('model_sha256')
                exc.draft_sha256 = player.get('draft_sha256')
                exc.color = color
                exc.fen = board.fen()
                exc.legal_moves = [move.uci() for move in board.legal_moves]
                exc.move_records = [dict(record) for record in move_records]
                exc.move_times = list(times)
                raise
            san = board.san(move)
            piece = board.piece_at(move.from_square)
            piece_symbol = piece.symbol() if piece else None
            board.push(move)
            record = {'ply': len(move_records) + 1, 'color': color,
                      'model': player['name'], 'model_id': player.get('model_id'),
                      'model_version_id': player.get('version_id'),
                      'thinking': bool(inference.get('thinking', False)),
                      'inference': dict(inference),
                      'budget_observations': meta.get('budget_observations', []),
                      'uci': move.uci(), 'san': san, 'piece': piece_symbol,
                      'seconds': meta['seconds'], 'fen': board.fen(),
                      'model_proposed_uci': meta.get('model_proposed_uci'),
                      'move_override': meta.get('move_override'),
                      'move_override_reason': meta.get('move_override_reason'),
                      'arbiter_intervention': bool(meta.get('arbiter_intervention')),
                      'arbiter_signal': meta.get('arbiter_signal'),
                      'arbiter_response': meta.get('arbiter_response')}
            if meta.get('arbiter_intervention'):
                arbiter_events.append({**(meta.get('arbiter_signal') or {}),
                    'response': meta.get('arbiter_response'),
                    'response_seconds': meta.get('seconds'),
                    'selected_move': move.uci(), 'intervention_outcome': 'legal_move_selected'})
            move_records.append(record); times.append(meta['seconds'])
            if progress:
                progress(record)
        outcome = board.outcome(claim_draw=True)
        return {'status': 'finished', 'result': outcome.result(),
                'termination': outcome.termination.name, 'fen': board.fen(),
                'moves': move_records, 'move_times': times,
                'arbiter_events': arbiter_events,
                'arbiter_intervention_count': len(arbiter_events),
                'avg_move_seconds': round(sum(times) / len(times), 4) if times else 0.0,
                'pgn': self._pgn(board, white['name'], black['name'], outcome.result())}

    @staticmethod
    def _pgn(board: chess.Board, white: str, black: str, result: str) -> str:
        import chess.pgn
        game = chess.pgn.Game.from_board(board)
        game.headers['Event'] = 'Local AI Chess Arena'
        game.headers['White'] = white
        game.headers['Black'] = black
        game.headers['Result'] = result
        return str(game)
