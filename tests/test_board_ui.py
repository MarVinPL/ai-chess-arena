import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8") + '\n' + (ROOT / "web/css/arena.css").read_text(encoding="utf-8") + '\n' + (ROOT / "web/js/arena.js").read_text(encoding="utf-8") + '\n' + (ROOT / "web/css/board-redesign.css").read_text(encoding="utf-8")


class ChessBoardUiTests(unittest.TestCase):
    def test_board_has_arena_pro_player_cards_and_accessible_label(self):
        self.assertIn('class="board-topline"', HTML)
        self.assertIn('class="player-summary player-summary--black"', HTML)
        self.assertIn('class="player-summary player-summary--white"', HTML)
        self.assertIn('id="white" class="player-badge player-badge--white"', HTML)
        self.assertIn('id="black" class="player-badge player-badge--black"', HTML)
        self.assertIn('id="board" class="board" role="img"', HTML)

    def test_elimination_chess_rules_are_visible_above_the_board(self):
        self.assertIn('id="variant-rules"', HTML)
        self.assertIn('Szachy Eliminacyjne', HTML)
        self.assertIn('zbije króla przeciwnika', HTML)
        self.assertIn('Szach i szach-mat nie kończą partii', HTML)

    def test_coordinates_are_rendered_for_all_board_squares(self):
        self.assertIn('data-file="${String.fromCharCode(97+c)}"', HTML)
        self.assertIn('data-rank="${8-r}"', HTML)
        self.assertIn('.sq[data-file="a"]::before', HTML)
        self.assertIn('.sq[data-rank="1"]::after', HTML)

    def test_analysis_svg_remains_above_board_and_non_interactive(self):
        self.assertIn('class="board-arrows"', HTML)
        self.assertIn('pointer-events:none', HTML)
        self.assertIn('id="arrow-white"', HTML)
        self.assertIn('id="arrow-black"', HTML)
        self.assertIn('marker-end="url(#${marker})"', HTML)

    def test_turquoise_accent_and_responsive_layout_are_defined(self):
        # Issue #749: the accent comes from the shared design tokens.
        self.assertIn('--arena-accent:var(--ac)', HTML)
        self.assertIn('--ac:#3fd0bd', (ROOT / "web/css/theme-tokens.css").read_text(encoding="utf-8"))
        self.assertIn('background:var(--arena-light)', HTML)
        self.assertIn('background:var(--arena-dark)', HTML)
        self.assertRegex(HTML, r'@media\(orientation:portrait\),\(max-width:760px\)')
        self.assertIn('overflow-x:hidden', HTML)

    def test_piece_inventory_is_above_board_and_updates_for_both_views(self):
        self.assertIn('class="piece-count piece-count--black"', HTML)
        self.assertIn('id="last-move-note"', HTML)
        self.assertIn('id="white-piece-types"', HTML)
        self.assertIn('id="black-piece-types"', HTML)
        self.assertIn('id="white-piece-summary"', HTML)
        self.assertIn('id="black-piece-summary"', HTML)
        self.assertIn("function pieceInventory(fen,color)", HTML)
        self.assertIn("function renderPieceInventory(fen)", HTML)
        self.assertIn("data.figures+' figur · '+data.pawns+' pionków", HTML)
        self.assertIn("bierek · wartość materialna: '+data.material", HTML)
        self.assertIn("renderPieceInventory(s.fen||START_FEN)", HTML)
        self.assertIn("renderPieceInventory(s.fen||START_FEN);const material=materialAdvantage", HTML)
        self.assertIn('aria-live="polite"', HTML)
        self.assertIn(".player-summary{grid-template-columns:minmax(0,1fr)}", HTML)

    def test_material_and_registry_name_rendering_are_unchanged(self):
        self.assertIn('function materialAdvantage(fen)', HTML)
        self.assertIn('function formatMaterialScore(score)', HTML)
        self.assertIn('s.white', HTML)
        self.assertIn('s.black', HTML)
        self.assertIn('formatMaterialScore(material.white)', HTML)
        self.assertIn('formatMaterialScore(material.black)', HTML)

    def test_piece_inventory_is_derived_from_fen_and_counts_material(self):
        self.assertIn('aria-label=\"Zawodnik czarnymi\"', HTML)
        self.assertIn('id=\"white-piece-types\"', HTML)
        self.assertIn('id=\"black-piece-types\"', HTML)
        self.assertIn('renderPieceInventory(s.fen||START_FEN)', HTML)
        live_refresh = HTML[HTML.index('async function refreshLive()'):]
        self.assertIn('renderPieceInventory(s.fen||START_FEN)', live_refresh)
        if not shutil.which('node'):
            self.skipTest('Node.js is not installed')
        start = HTML.index('function pieceInventory(fen,color)')
        end = HTML.index('const PIECE_STYLE_KEY', start)
        functions = HTML[start:end]
        script = functions + "\n" + "const initial=pieceInventory('rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1','white');" + "\n" + "const promoted=pieceInventory('r3k3/8/8/8/8/8/4Q3/4K3 w - - 0 1','white');" + "\n" + "const black=pieceInventory('r3k3/8/8/8/8/8/4Q3/4K3 w - - 0 1','black');" + "\n" + "const capturedFen='4k3/8/8/8/8/8/4Q3/4K3 b - - 0 1';" + "\n" + "const capturedWhite=pieceInventory(capturedFen,'white');" + "\n" + "const capturedBlack=pieceInventory(capturedFen,'black');" + "\n" + "const restoredWhite=pieceInventory('r3k3/8/8/8/8/8/4Q3/4K3 w - - 0 1','white');" + "\n" + "const restoredBlack=pieceInventory('r3k3/8/8/8/8/8/4Q3/4K3 w - - 0 1','black');" + "\n" + "console.log(JSON.stringify({initial,promoted,black,capturedWhite,capturedBlack,restoredWhite,restoredBlack}));"
        result = subprocess.run(['node', '-e', script], check=True, capture_output=True, text=True)
        data = json.loads(result.stdout)
        self.assertEqual(data['initial']['total'], 16)
        self.assertEqual(data['initial']['material'], 39)
        self.assertEqual(data['initial']['counts'], {'k': 1, 'q': 1, 'r': 2, 'b': 2, 'n': 2, 'p': 8})
        self.assertEqual(data['promoted']['counts']['q'], 1)
        self.assertEqual(data['promoted']['material'], 9)
        self.assertEqual(data['promoted']['total'], 2)
        self.assertEqual(data['black']['counts']['r'], 1)
        self.assertEqual(data['black']['material'], 5)
        self.assertEqual(data['black']['total'], 2)

        # A capture removes the captured pawn from its owner's material total.
        self.assertEqual(data['capturedWhite']['material'], 9)
        self.assertEqual(data['capturedBlack']['material'], 0)
        self.assertEqual(data['capturedBlack']['pawns'], 0)

        # A promoted pawn is valued as the promoted queen; kings remain excluded.
        self.assertEqual(data['promoted']['material'], 9)
        self.assertEqual(data['black']['material'], 5)
        self.assertEqual(data['promoted']['total'], 2)
        self.assertEqual(data['black']['total'], 2)

        # Restoring a persisted FEN reconstructs identical values for both sides.
        self.assertEqual(data['restoredWhite']['material'], data['promoted']['material'])
        self.assertEqual(data['restoredBlack']['material'], data['black']['material'])


if __name__ == "__main__":
    unittest.main(verbosity=2)
