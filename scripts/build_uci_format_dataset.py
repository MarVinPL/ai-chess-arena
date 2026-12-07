#!/usr/bin/env python3
"""Generate the CC0 Elimination Chess UCI-format-only corpus for #449.

The target is a seeded legal move, not an engine choice or strategy label.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter
from pathlib import Path

import chess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elimination_chess import EliminationBoard, board_for_variant

DATASET_ID = "uci-format-only-v2"
VARIANT = "elimination"
PROMPT_SCHEMA = "uci-elimination-messages-v1"
SYSTEM = (
    "Return exactly one legal Elimination Chess move in UCI format. "
    "Check does not constrain moves; capturing the opposing king ends the game. "
    "No prose, punctuation, or markdown."
)
SPLITS = (("train", 500, 19001), ("validation", 50, 29001), ("test", 50, 39001))
MAX_PLIES = 120
MAX_GAMES_PER_SPLIT = 100


def position_key(fen: str) -> str:
    """Conservatively deduplicate board layout + side, ignoring FEN counters."""
    return " ".join(fen.split()[:2])


def prompt_messages(row: dict) -> list[dict[str, str]]:
    """Logical chat messages; tokenizer/template and length checked by backend."""
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(
            {key: row[key] for key in ("variant", "fen", "legal_moves")},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False)},
        {"role": "assistant", "content": row["best_move"]},
    ]


def make_rows() -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    for split, wanted, seed in SPLITS:
        rng = random.Random(seed)
        count = 0
        for game in range(1, MAX_GAMES_PER_SPLIT + 1):
            if count == wanted:
                break
            board = EliminationBoard()
            group = f"uci-format-{split}-game-{game:04d}"
            for _ in range(MAX_PLIES):
                if board.is_game_over() or count == wanted:
                    break
                legal = sorted(move.uci() for move in board.legal_moves)
                if not legal:
                    break
                # Preserve en passant even when standard check legality would hide it.
                fen = board.fen(en_passant="fen")
                key = position_key(fen)
                if key not in seen:
                    # Use the same explicit variant reconstruction as the Arena.
                    restored = board_for_variant(fen, VARIANT)
                    if restored.is_game_over() or legal != sorted(
                        move.uci() for move in restored.legal_moves
                    ):
                        raise ValueError("Playout and reconstructed legal moves differ")
                    seen.add(key)
                    target = legal[rng.randrange(len(legal))]
                    count += 1
                    rows.append({
                        "id": f"uci-format-{split}-{count:04d}",
                        "variant": VARIANT,
                        "fen": fen, "legal_moves": legal, "best_move": target,
                        "split": split, "source_group": group,
                        "source": "deterministic_self_authored_elimination_playouts_v2",
                        "license": "CC0-1.0", "task_type": "uci_format_only",
                        "target_rule": "seeded_member_of_legal_moves",
                        "label_method": "EliminationBoard-legal-move-enumeration-plus-seeded-selection",
                    })
                board.push(chess.Move.from_uci(legal[rng.randrange(len(legal))]))
        if count != wanted:
            raise ValueError(f"Unable to generate {wanted} unique positions for {split}")
    return rows


def dataset_bytes(rows: list[dict]) -> bytes:
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                   for row in rows).encode("utf-8")


def manifest_for(rows: list[dict], raw: bytes) -> dict:
    return {
        "schema_version": 2, "dataset_id": DATASET_ID,
        "variant": VARIANT, "prompt_schema": PROMPT_SCHEMA,
        "supersedes": {
            "dataset_id": "uci-format-only-v1",
            "sha256": "34f5ca0eccacd8fb7c137605e2171ce225c14248772ce05c8ba5c3e73150c621",
        },
        "rows": len(rows), "split_counts": dict(Counter(row["split"] for row in rows)),
        "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
        "license": "CC0-1.0", "generator": "scripts/build_uci_format_dataset.py",
        "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "rules": "elimination_chess.py",
        "rules_sha256": hashlib.sha256((ROOT / "elimination_chess.py").read_bytes()).hexdigest(),
        "validator": f"chess {chess.__version__}; EliminationBoard",
        "purpose": "UCI response formatting only; not chess strategy, Elo, or passkey behavior",
        "split_policy": "independent seeded games per split; global board-layout and side-to-move deduplication",
        "fen_policy": "full FEN en passant square, including variant-legal captures",
        "split_seeds": {split: seed for split, _, seed in SPLITS},
        "max_plies_per_game": MAX_PLIES, "max_games_per_split": MAX_GAMES_PER_SPLIT,
        "network_access": False, "model_weights_downloaded": False,
    }


def write_dataset(output: Path, manifest: Path) -> dict:
    rows = make_rows()
    raw = dataset_bytes(rows)
    report = manifest_for(rows, raw)
    output.parent.mkdir(parents=True, exist_ok=True)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(raw)
    manifest.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "datasets/uci_format_only/dataset.jsonl")
    parser.add_argument("--manifest", type=Path, default=ROOT / "datasets/uci_format_only/manifest.json")
    args = parser.parse_args()
    print(json.dumps(write_dataset(args.output, args.manifest), ensure_ascii=False))
