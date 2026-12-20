"""Issue #751 (EPIC #756): live view look in board-redesign.css."""
from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CSS = (ROOT / "web/css/board-redesign.css").read_text(encoding="utf-8")
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
BLOCK = CSS[CSS.index("/* #751 (EPIC #756)"):]


class LiveViewDesignTests(unittest.TestCase):
    def test_empty_league_message_keeps_status_region_without_gap(self):
        self.assertIn('id="league-message" class="status" role="status"', HTML)
        self.assertIn("#league-message:empty{min-height:0;margin:0}", BLOCK)
        self.assertNotIn("#league-message:empty{display:none", BLOCK)

    def test_numbers_use_tokens_and_mono_font(self):
        self.assertIn("font-family:var(--font-mono);font-variant-numeric:tabular-nums", BLOCK)
        self.assertNotRegex(BLOCK, r":\s*#[0-9a-fA-F]{3,6}\b")

    def test_narrow_header_hides_theme_label_only_visually(self):
        narrow = BLOCK[BLOCK.index("@media(max-width:480px)"):]
        self.assertIn("#theme-toggle [data-theme-label]{position:absolute;width:1px;height:1px", narrow)
        self.assertNotIn("display:none", narrow)


if __name__ == "__main__":
    unittest.main()
