"""Issue #752 (EPIC #756): tournaments and Elo ranking look in arena.css."""
from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CSS = (ROOT / "web/css/arena.css").read_text(encoding="utf-8")
BLOCK = CSS[CSS.index("/* #752 (EPIC #756)"):]


class TournamentRankingDesignTests(unittest.TestCase):
    def test_lists_use_body_font_and_chess_text_stays_mono(self):
        self.assertIn("#view-tournaments .moves,#view-models .moves,#view-history .moves{font-family:var(--font-body)", BLOCK)
        self.assertNotRegex(BLOCK, r"(?m)^\.moves\s*\{")
        self.assertIn("#moves,#live-fen,#live-legal,#live-response,#live-events{font-family:var(--font-mono)", BLOCK)

    def test_tables_and_progress_use_tokens_only(self):
        self.assertIn("font-variant-numeric:tabular-nums", BLOCK)
        self.assertIn(".execution-progress{border-color:var(--ln-2)", BLOCK)
        self.assertNotRegex(BLOCK, r":\s*#[0-9a-fA-F]{3,6}\b")
        self.assertNotIn("currentColor", BLOCK)


if __name__ == "__main__":
    unittest.main()
