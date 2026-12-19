"""Issue #676: Client-side ECO opening recognition and blunder summary card tests."""
import io
import json
import pathlib
import re
import shutil
import subprocess
import unittest

import server

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/eco-openings.js"
CSS_PATH = ROOT / "web/css/eco-openings.css"
E2E_ALLOWLIST_FILES = (
    "tests/e2e/panel-interaction.cjs",
    "tests/e2e/panel-reflow.cjs",
    "tests/e2e/piece-inventory.cjs",
    "tests/e2e/piece-styles.cjs",
    "tests/e2e/tournament-control.cjs",
    "tests/e2e/tournament-events.cjs",
    "tests/e2e/tournament-statistics.cjs",
    "tests/e2e/visual-preview.cjs",
)


class ResponseCapture:
    def __init__(self):
        self.wfile = io.BytesIO()
        self.status = None
        self.headers = {}
        self.error = None

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.headers[name] = value

    def end_headers(self):
        pass

    def send_error(self, status):
        self.error = status


class PanelEcoOpeningsTests(unittest.TestCase):
    def run_node(self, script):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available")
        result = subprocess.run(
            [node, "-e", script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr + "\n" + result.stdout)
        return result.stdout

    def test_static_assets_are_registered_and_served(self):
        for url, path, content_type in (
            ("/assets/eco-openings.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/eco-openings.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            with self.subTest(url=url):
                response = ResponseCapture()
                server.Handler.send_panel_asset(response, url)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Content-Type"], content_type)
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.wfile.getvalue(), path.read_bytes())

    def test_html_hooks_script_order_and_e2e_allowlists(self):
        css_tag = '<link rel="stylesheet" href="/assets/eco-openings.css">'
        eco_script = '<script src="/assets/eco-openings.js"></script>'
        arena_script = '<script src="/assets/arena.js"></script>'

        self.assertIn(css_tag, HTML)
        self.assertLess(HTML.index(css_tag), HTML.index("</head>"))
        self.assertEqual(HTML.count('id="arena-eco-summary"'), 1)
        self.assertIn('id="arena-eco-summary" class="eco-summary-card"', HTML)
        self.assertIn(eco_script, HTML)
        self.assertLess(HTML.index(eco_script), HTML.index(arena_script))
        self.assertTrue(
            HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>')
        )

        for rel in E2E_ALLOWLIST_FILES:
            with self.subTest(e2e_file=rel):
                content = (ROOT / rel).read_text(encoding="utf-8")
                self.assertIn("eco-openings", content)

    def test_js_syntax_and_no_unsafe_html_sinks(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

        source = JS_PATH.read_text(encoding="utf-8")
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(forbidden, source)

    def test_eco_book_coverage_and_chess_legality(self):
        out = self.run_node(
            "const eco = require('./web/js/eco-openings.js'); console.log(JSON.stringify(eco.ECO_BOOK));"
        )
        book = json.loads(out)
        self.assertGreaterEqual(len(book), 40)

        families = {entry["eco"][0] for entry in book}
        self.assertEqual(families, {"A", "B", "C", "D", "E"})

        seen = set()
        for entry in book:
            self.assertRegex(entry["eco"], r"^[A-E][0-9]{2}$")
            self.assertTrue(entry["name"].strip())
            self.assertTrue(entry["plName"].strip())
            self.assertGreaterEqual(len(entry["uci"]), 1)
            self.assertEqual(len(entry["uci"]), len(entry["san"]))
            key = tuple(entry["uci"])
            self.assertNotIn(key, seen, f"Duplicate ECO sequence: {key}")
            seen.add(key)

        try:
            import chess
        except ImportError:
            return

        for entry in book:
            board = chess.Board()
            for uci, expected_san in zip(entry["uci"], entry["san"]):
                move = chess.Move.from_uci(uci)
                self.assertIn(move, board.legal_moves, f"Illegal UCI {uci} in {entry}")
                self.assertEqual(board.san(move), expected_san)
                board.push(move)

    def test_classify_opening_major_lines_longest_prefix_and_edge_cases(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const eco = require('./web/js/eco-openings.js');

// Major openings across A00-E99
const cases = [
  [['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1c4'], 'C50', 'Italian Game', 5],
  [['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1b5'], 'C60', 'Ruy Lopez', 5],
  [['e2e4', 'c7c5'], 'B20', 'Sicilian Defense', 2],
  [['e2e4', 'c7c5', 'g1f3', 'd7d6', 'd2d4', 'c5d4', 'f3d4', 'g8f6', 'b1c3', 'a7a6'], 'B90', 'Sicilian Defense: Najdorf Variation', 10],
  [['e2e4', 'e7e6'], 'C00', 'French Defense', 2],
  [['e2e4', 'c7c6'], 'B10', 'Caro-Kann Defense', 2],
  [['d2d4', 'd7d5', 'c2c4'], 'D06', "Queen's Gambit", 3],
  [['d2d4', 'd7d5', 'c2c4', 'e7e6'], 'D30', "Queen's Gambit Declined", 4],
  [['d2d4', 'g8f6', 'c2c4', 'g7g6'], 'E60', "King's Indian Defense", 4],
  [['d2d4', 'd7d5', 'c1f4'], 'D02', 'London System', 3],
  [['c2c4'], 'A10', 'English Opening', 1],
  [['e2e4', 'd7d5'], 'B01', 'Scandinavian Defense', 2],
  [['e2e4', 'e7e5', 'g1f3', 'g8f6'], 'C42', "Petrov's Defense", 4],
  [['e2e4', 'e7e5', 'g1f3', 'b8c6', 'd2d4', 'e5d4', 'f3d4'], 'C45', 'Scotch Game', 7],
  [['e2e4', 'e7e5', 'b1c3'], 'C25', 'Vienna Game', 3],
  [['e2e4', 'e7e5', 'g1f3', 'b8c6', 'b1c3', 'g8f6'], 'C47', 'Four Knights Game', 6],
  [['d2d4', 'd7d5', 'c2c4', 'c7c6'], 'D10', 'Slav Defense', 4],
  [['d2d4', 'g8f6', 'c2c4', 'e7e6', 'b1c3', 'f8b4'], 'E20', 'Nimzo-Indian Defense', 6],
  [['d2d4', 'g8f6', 'c2c4', 'g7g6', 'b1c3', 'd7d5'], 'D80', 'Grünfeld Defense', 6],
  [['e2e4', 'd7d6'], 'B07', 'Pirc Defense', 2],
  [['d2d4', 'f7f5'], 'A80', 'Dutch Defense', 2],
  [['f2f4'], 'A02', "Bird's Opening", 1],
  [['g1f3'], 'A04', 'Réti Opening', 1],
];

for (const [moves, expectedEco, expectedName, expectedPlies] of cases) {
  const res = eco.classifyOpening(moves);
  assert.ok(res, 'Expected match for ' + expectedEco);
  assert.equal(res.eco, expectedEco);
  assert.equal(res.name, expectedName);
  assert.equal(typeof res.plName, 'string');
  assert.ok(res.plName.length > 0);
  assert.equal(res.matchedPlies, expectedPlies);
  assert.deepEqual(res.sequence, moves.slice(0, expectedPlies));
}

// Longest prefix wins even when trailing moves leave book
const ruyMorphyLong = eco.classifyOpening([
  { uci: 'e2e4', san: 'e4' },
  { move: 'e7e5' },
  { uci: 'g1f3' },
  { san: 'Nc6' },
  { uci: 'f1b5' },
  { uci: 'a7a6' },
  { uci: 'b5a4' },
  { uci: 'b7b5' },
]);
assert.equal(ruyMorphyLong.eco, 'C70');
assert.equal(ruyMorphyLong.matchedPlies, 6);

// Pure SAN and PGN string support
const fromPgn = eco.classifyOpening('[Event "Arena"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. c3 Nf6 1-0');
assert.equal(fromPgn.eco, 'C53');
assert.equal(fromPgn.matchedPlies, 7);

// Empty, short unrecognized, and malformed inputs return null safely
for (const bad of [[], null, undefined, 0, 42, {}, '', '   ', ['a2a3', 'h7h5'], ['b1a3'], ['<script>alert(1)</script>']]) {
  assert.equal(eco.classifyOpening(bad), null, 'Expected null for: ' + String(bad));
}
""")

    def test_summarize_blunders_with_eval_bar_and_standalone_fallback(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const evalBar = require('./web/js/eval-bar.js');
const eco = require('./web/js/eco-openings.js');

const fens = [
  { fen: evalBar.START_FEN, ply: 0 },
  // 1-pawn capture: delta +1.0 (not a blunder)
  { fen: 'rnbqkbnr/ppp1pppp/8/3P4/8/8/PPPP1PPP/RNBQKBNR b KQkq - 0 2', ply: 1, san: 'exd5' },
  // Black loses a Rook: delta +5.0 -> Black blunder
  { fen: '1nbqkbnr/ppp1pppp/8/3P4/8/8/PPPP1PPP/RNBQKBNR w KQk - 0 3', ply: 2, san: 'Qxa8' },
  // White loses a Queen: delta -9.0 -> White blunder (largest swing)
  { fen: '1nbqkbnr/ppp1pppp/8/3P4/8/8/PPPP1PPP/RNB1KBNR b KQk - 0 4', ply: 3, san: 'Rxd1' },
];

// 1) Using ArenaEvalBar.computeAdvantageSeries
const withEvalBar = eco.summarizeBlunders(fens, { evalBar });
assert.equal(withEvalBar.source, 'eval-bar');
assert.equal(withEvalBar.total, 2);
assert.equal(withEvalBar.white, 1);
assert.equal(withEvalBar.black, 1);
assert.equal(withEvalBar.plies, 3);
assert.equal(withEvalBar.largestSwing.ply, 3);
assert.equal(withEvalBar.largestSwing.delta, -9);
assert.equal(withEvalBar.largestSwing.absDelta, 9);
assert.equal(withEvalBar.largestSwing.side, 'white');
assert.equal(withEvalBar.largestSwing.san, 'Rxd1');
assert.equal(withEvalBar.largestSwing.isBlunder, true);

// 2) Using standalone fallback (evalBar: null) -> identical results
const fallback = eco.summarizeBlunders(fens, { evalBar: null });
assert.equal(fallback.source, 'fallback');
assert.equal(fallback.total, withEvalBar.total);
assert.equal(fallback.white, withEvalBar.white);
assert.equal(fallback.black, withEvalBar.black);
assert.equal(fallback.largestSwing.ply, withEvalBar.largestSwing.ply);
assert.equal(fallback.largestSwing.delta, withEvalBar.largestSwing.delta);
assert.equal(fallback.largestSwing.side, withEvalBar.largestSwing.side);

// 3) UCI move list where Black hangs Queen on ply 5 (Qxd5? ... -> white captures Queen)
const uciMoves = [
  { uci: 'e2e4', san: 'e4', ply: 1 },
  { uci: 'd7d5', san: 'd5', ply: 2 },
  { uci: 'e4d5', san: 'exd5', ply: 3 },
  { uci: 'd8d5', san: 'Qxd5', ply: 4 },
  { uci: 'b1c3', san: 'Nc3', ply: 5 },
  { uci: 'd5e5', san: 'Qe5+', ply: 6 },
  { uci: 'f1e2', san: 'Be2', ply: 7 },
  { uci: 'e5e2', san: 'Qxe2+', ply: 8 },
  { uci: 'g1e2', san: 'Nxe2', ply: 9 },
];
const uciSummary = eco.summarizeBlunders(uciMoves, { evalBar });
assert.equal(uciSummary.total, 2);
assert.equal(uciSummary.white, 1); // White lost Bishop (-3) on ply 8
assert.equal(uciSummary.black, 1); // Black lost Queen (+9) on ply 9
assert.equal(uciSummary.largestSwing.ply, 9);
assert.equal(uciSummary.largestSwing.delta, 9);
assert.equal(uciSummary.largestSwing.side, 'black');

// 4) Quiet opening without captures -> 0 blunders, largestSwing null
const quiet = eco.summarizeBlunders(['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1c4'], { evalBar });
assert.equal(quiet.total, 0);
assert.equal(quiet.white, 0);
assert.equal(quiet.black, 0);
assert.equal(quiet.plies, 5);
assert.equal(quiet.largestSwing, null);

// 5) Empty / invalid safety
for (const bad of [[], null, undefined, 'invalid']) {
  const empty = eco.summarizeBlunders(bad, { evalBar: null });
  assert.equal(empty.total, 0);
  assert.equal(empty.white, 0);
  assert.equal(empty.black, 0);
  assert.equal(empty.largestSwing, null);
}
""")

    def test_dom_rendering_hooks_and_xss_safety(self):
        self.run_node(r"""
const assert = require('node:assert/strict');

// Minimal DOM mock that throws if innerHTML is ever touched
function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(),
    className: '',
    id: '',
    attrs: {},
    children: [],
    parentNode: null,
    _text: '',
    get textContent() {
      if (this.children.length) return this.children.map(c => c.textContent).join(' ');
      return this._text;
    },
    set textContent(v) {
      this.children = [];
      this._text = String(v);
    },
    set innerHTML(_v) {
      throw new Error('innerHTML is forbidden in eco-openings.js');
    },
    setAttribute(k, v) {
      this.attrs[k] = String(v);
    },
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
    },
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      child.parentNode = this;
      const idx = this.children.indexOf(ref);
      if (idx === -1) this.children.push(child);
      else this.children.splice(idx, 0, child);
      return child;
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx !== -1) this.children.splice(idx, 1);
      child.parentNode = null;
      return child;
    },
    replaceChildren(...items) {
      this.children = [];
      this._text = '';
      for (const item of items) this.appendChild(item);
    },
    querySelector(sel) {
      const cls = sel.startsWith('.') ? sel.slice(1) : null;
      for (const c of this.children) {
        if (cls && c.className.split(/\s+/).includes(cls)) return c;
        const nested = c.querySelector(sel);
        if (nested) return nested;
      }
      return null;
    },
  };
  return node;
}

const liveCard = makeNode('section');
liveCard.id = 'arena-eco-summary';

const replayHost = makeNode('div');
const pre = makeNode('pre');
pre.className = 'game-export-pgn';
replayHost.appendChild(pre);

global.document = {
  readyState: 'complete',
  createElement: makeNode,
  getElementById: (id) => (id === 'arena-eco-summary' ? liveCard : null),
  addEventListener: () => {},
};

let drawCalls = 0;
let previewCalls = 0;
global.window = global;
global.window.draw = function () { drawCalls += 1; };
global.window.renderGameExportPreview = function (host) {
  previewCalls += 1;
  host.replaceChildren(pre);
};

const evalBar = require('./web/js/eval-bar.js');
global.window.ArenaEvalBar = evalBar;
const eco = require('./web/js/eco-openings.js');

// Idempotent installHooks
eco.installHooks();
eco.installHooks();

// Live draw hook updates #arena-eco-summary
const xssSan = '<img src=x onerror=alert(1)>';
global.window.draw(evalBar.START_FEN, [
  { uci: 'e2e4', san: 'e4', ply: 1 },
  { uci: 'd7d5', san: 'd5', ply: 2 },
  { uci: 'e4d5', san: 'exd5', ply: 3 },
  { uci: 'd8d5', san: xssSan, ply: 4 },
  { uci: 'b1c3', san: 'Nc3', ply: 5 },
  { uci: 'd5a5', san: 'Qa5', ply: 6 },
  { uci: 'd2d4', san: 'd4', ply: 7 },
  { uci: 'a5a2', san: 'Qxa2', ply: 8 },
  { uci: 'a1a2', san: '<script>alert(1)</script>', ply: 9 },
]);
assert.equal(drawCalls, 1);
assert.equal(liveCard.getAttribute('data-eco'), 'B01');
assert.equal(liveCard.getAttribute('data-blunders'), '1');
assert.equal(liveCard.getAttribute('data-blunders-black'), '1');
assert.ok(liveCard.textContent.includes('B01 · Scandinavian Defense'));
assert.ok(liveCard.textContent.includes('<script>alert(1)</script>'));

// Ensure no script or img element was ever created in DOM tree
function collectTags(node, out = []) {
  out.push(node.tagName);
  for (const c of node.children) collectTags(c, out);
  return out;
}
const liveTags = collectTags(liveCard);
assert.ok(!liveTags.includes('SCRIPT'));
assert.ok(!liveTags.includes('IMG'));

// Replay hook inserts .eco-summary-card--replay before .game-export-pgn
global.window.renderGameExportPreview(replayHost, {
  id: 42,
  move_telemetry: [
    { uci: 'e2e4', san: 'e4', ply: 1 },
    { uci: 'e7e5', san: 'e5', ply: 2 },
    { uci: 'g1f3', san: 'Nf3', ply: 3 },
    { uci: 'b8c6', san: 'Nc6', ply: 4 },
    { uci: 'f1c4', san: 'Bc4', ply: 5 },
  ],
});
assert.equal(previewCalls, 1);
const replayCard = replayHost.querySelector('.eco-summary-card--replay');
assert.ok(replayCard, 'Replay ECO summary card should be rendered');
assert.equal(replayCard.getAttribute('data-eco'), 'C50');
assert.ok(replayCard.textContent.includes('C50 · Italian Game'));
assert.equal(replayHost.children[0], replayCard);
assert.equal(replayHost.children[1], pre);
""")


if __name__ == "__main__":
    unittest.main()
