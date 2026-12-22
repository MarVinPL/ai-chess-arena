#!/usr/bin/env python3
"""Build the fixed 200-position set of the Android Worker engine comparison (#890).

Positions come from seeded Stockfish self-play that picks at random among
reasonable moves. Every legal move then gets a score from a deeper search, so
the phone needs neither Stockfish nor a chess library.
Standard chess only. Offline: no network access and no language model.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import random
import sys
from pathlib import Path

import chess
import chess.engine

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / 'remote_worker_gui' / 'src-tauri' / 'engine_comparison'
SEED = 20261221
QUOTAS = {'opening': 60, 'middlegame': 80, 'endgame': 40, 'tactical': 20}
CAP = 1000            # centipawns; mate scores are capped to this value
PLAY_NODES = 15_000
SCORE_NODES = 1_000_000
MAX_PLIES = 160


def capped(score: chess.engine.PovScore, color: chess.Color) -> int:
    return max(-CAP, min(CAP, score.pov(color).score(mate_score=100_000)))


def phase_of(board: chess.Board) -> str:
    pieces = sum(len(board.pieces(kind, color)) for color in chess.COLORS
                 for kind in (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT))
    if pieces <= 5:
        return 'endgame'
    return 'opening' if board.ply() <= 16 else 'middlegame'


def score_moves(engine: chess.engine.SimpleEngine, board: chess.Board) -> dict[str, int]:
    infos = engine.analyse(board, chess.engine.Limit(nodes=SCORE_NODES),
                           multipv=board.legal_moves.count(), game=object())
    scores = {info['pv'][0].uci(): capped(info['score'], board.turn) for info in infos}
    if set(scores) != {move.uci() for move in board.legal_moves}:
        raise RuntimeError(f'Niepełna ocena ruchów: {board.fen()}')
    return dict(sorted(scores.items()))


def candidates(engine: chess.engine.SimpleEngine, rng: random.Random):
    """Yield (phase, board) from one self-play game."""
    board = chess.Board()
    while not board.is_game_over(claim_draw=True) and board.ply() < MAX_PLIES:
        if board.ply() < 4:
            board.push(rng.choice(list(board.legal_moves)))
            continue
        infos = engine.analyse(board, chess.engine.Limit(nodes=PLAY_NODES), multipv=6, game=object())
        values = [capped(info['score'], board.turn) for info in infos]
        if abs(values[0]) > 900 and board.ply() > 40:
            return
        if board.ply() >= 6 and board.legal_moves.count() >= 6:
            gap = values[0] - values[1]
            if gap >= 250:
                yield 'tactical', board.copy(stack=False)
            elif abs(values[0]) <= 400:
                yield phase_of(board), board.copy(stack=False)
        playable = [info['pv'][0] for info, value in zip(infos, values) if values[0] - value <= 80]
        board.push(rng.choice(playable))


def _play(job: tuple[str, int]) -> list[tuple[str, str]]:
    stockfish, number = job
    with chess.engine.SimpleEngine.popen_uci(stockfish) as engine:
        engine.configure({'Threads': 1, 'Hash': 16})
        rng = random.Random(f'{SEED}-{number}')
        pool = [(phase, board.fen()) for phase, board in candidates(engine, rng)]
    rng.shuffle(pool)
    return pool


def _score(job: tuple[str, str]) -> dict[str, int]:
    stockfish, fen = job
    with chess.engine.SimpleEngine.popen_uci(stockfish) as engine:
        engine.configure({'Threads': 1, 'Hash': 64})
        return score_moves(engine, chess.Board(fen))


def build(stockfish: str) -> list[dict]:
    """The result depends on the seed only, not on the number of processes."""
    chosen: dict[str, list[str]] = {phase: [] for phase in QUOTAS}
    seen: set[str] = set()
    game = 0
    with multiprocessing.Pool() as pool:
        while any(len(chosen[phase]) < quota for phase, quota in QUOTAS.items()):
            batch = pool.map(_play, [(stockfish, game + i) for i in range(16)], chunksize=1)
            game += 16
            for positions in batch:
                taken: set[str] = set()   # one position per phase from one game
                for phase, fen in positions:
                    epd = chess.Board(fen).epd()
                    if phase in taken or epd in seen or len(chosen[phase]) >= QUOTAS[phase]:
                        continue
                    taken.add(phase)
                    seen.add(epd)
                    chosen[phase].append(fen)
            print(f'games={game}', {phase: len(fens) for phase, fens in chosen.items()}, file=sys.stderr, flush=True)
        jobs = [(phase, number, fen) for phase in QUOTAS for number, fen in enumerate(chosen[phase], 1)]
        scores = pool.map(_score, [(stockfish, fen) for _, _, fen in jobs], chunksize=1)
    return [{'id': f'{phase}-{number:03d}', 'phase': phase, 'fen': fen, 'scores_cp': moves}
            for (phase, number, fen), moves in zip(jobs, scores)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stockfish', default='/usr/games/stockfish')
    args = parser.parse_args()
    rows = build(args.stockfish)
    payload = ''.join(json.dumps(row, separators=(',', ':')) + '\n' for row in rows).encode()
    with chess.engine.SimpleEngine.popen_uci(args.stockfish) as engine:
        engine_name = engine.id.get('name', 'unknown')
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / 'positions-v1.jsonl').write_bytes(payload)
    manifest = {
        'dataset_id': 'engine-comparison-v1', 'license': 'CC0-1.0', 'variant': 'standard',
        'rows': len(rows), 'phase_counts': QUOTAS, 'sha256': hashlib.sha256(payload).hexdigest(),
        'generator': 'scripts/build_engine_comparison_dataset.py', 'seed': SEED,
        'score_engine': engine_name, 'score_nodes': SCORE_NODES, 'score_cap_cp': CAP,
        'score_pov': 'side to move', 'purpose': 'compare inference engines, not a training set',
    }
    (OUT_DIR / 'manifest-v1.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
