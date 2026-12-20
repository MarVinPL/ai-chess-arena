"""Issue #753 (EPIC #756): /graph uses the panel tokens and theme choice."""
from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CSS = (ROOT / "web/css/arena-graph.css").read_text(encoding="utf-8")
PAGE = (ROOT / "graph.html").read_text(encoding="utf-8")
GRAPH_JS = (ROOT / "web/js/arena-graph.js").read_text(encoding="utf-8")
THEME_JS = (ROOT / "web/js/theme.js").read_text(encoding="utf-8")


class GraphDesignTests(unittest.TestCase):
    def test_palette_comes_from_tokens_and_follows_theme_choice(self):
        self.assertIn("--ag-open:var(--ok)", CSS)
        self.assertIn("--ag-blk:var(--dn)", CSS)
        self.assertIn(':root[data-theme="light"] .ag{', CSS)
        self.assertIn(':root:not([data-theme="dark"]) .ag{', CSS)
        self.assertNotIn("@media(prefers-color-scheme:dark)", CSS)
        self.assertNotIn("currentColor", CSS)

    def test_page_has_theme_toggle_without_inline_script(self):
        self.assertIn('<button id="ag-theme" type="button" class="secondary" data-theme-toggle>', PAGE)
        self.assertLess(PAGE.index('/assets/theme.js'), PAGE.index('/assets/arena-graph.css'))

    def test_canvas_redraws_on_theme_change(self):
        self.assertIn("new Event('arena-theme-change')", THEME_JS)
        self.assertIn("document.addEventListener('arena-theme-change'", GRAPH_JS)
        self.assertIn("matchMedia('(prefers-color-scheme: light)')", GRAPH_JS)


if __name__ == "__main__":
    unittest.main()
