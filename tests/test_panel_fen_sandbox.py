"""Issue #833: Client-side Interactive FEN/UCI position inspector and analysis sandbox tests."""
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
JS_PATH = ROOT / "web/js/fen-sandbox.js"
CSS_PATH = ROOT / "web/css/fen-sandbox.css"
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


class PanelFenSandboxTests(unittest.TestCase):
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
            ("/assets/fen-sandbox.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/fen-sandbox.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            with self.subTest(url=url):
                response = ResponseCapture()
                server.Handler.send_panel_asset(response, url)
                self.assertIsNone(response.error)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Content-Type"], content_type)
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.wfile.getvalue(), path.read_bytes())

    def test_html_hooks_script_order_and_e2e_allowlists(self):
        css_tag = '<link rel="stylesheet" href="/assets/fen-sandbox.css">'
        sandbox_script = '<script src="/assets/fen-sandbox.js"></script>'
        arena_script = '<script src="/assets/arena.js"></script>'

        self.assertIn(css_tag, HTML)
        self.assertLess(HTML.index(css_tag), HTML.index("</head>"))
        self.assertIn(sandbox_script, HTML)
        self.assertLess(HTML.index(sandbox_script), HTML.index(arena_script))
        self.assertTrue(
            HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>')
        )

        # Collapsed <details id="fen-sandbox-panel"> placed inside #view-live
        view_live_start = HTML.index('<section id="view-live"')
        view_tournaments_start = HTML.index('<section id="view-tournaments"')
        view_live_segment = HTML[view_live_start:view_tournaments_start]
        self.assertEqual(HTML.count('id="fen-sandbox-panel"'), 1)
        self.assertIn('<details id="fen-sandbox-panel" class="panel fen-sandbox-panel">', view_live_segment)
        self.assertNotIn('<details id="fen-sandbox-panel" class="panel fen-sandbox-panel" open', view_live_segment)
        for required_id in (
            'id="fen-sandbox-summary"',
            'id="fen-sandbox-presets"',
            'id="fen-sandbox-input"',
            'id="fen-sandbox-analyze"',
            'id="fen-sandbox-copy"',
            'id="fen-sandbox-board"',
            'id="fen-sandbox-meta"',
        ):
            self.assertIn(required_id, view_live_segment)

        for rel in E2E_ALLOWLIST_FILES:
            with self.subTest(e2e_file=rel):
                content = (ROOT / rel).read_text(encoding="utf-8")
                self.assertIn("fen-sandbox", content)

    def test_css_tokens_kiosk_hide_and_touch_targets(self):
        css = CSS_PATH.read_text(encoding="utf-8")
        self.assertIn("body.kiosk-mode #fen-sandbox-panel", css)
        self.assertIn("min-height: 44px", css)
        self.assertIn("min-width: 44px", css)
        for token in ("var(--tx)", "var(--tx-2)", "var(--s1)", "var(--s2)", "var(--ac)", "var(--dn-bg)", "var(--dn-fg)"):
            self.assertIn(token, css)

    def test_js_syntax_and_no_unsafe_html_sinks(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

        source = JS_PATH.read_text(encoding="utf-8")
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(forbidden, source)

    def test_presets_and_python_chess_parity(self):
        out = self.run_node(r"""
const sandbox = require('./web/js/fen-sandbox.js');
const evalBar = require('./web/js/eval-bar.js');
const eco = require('./web/js/eco-openings.js');
const reports = sandbox.SANDBOX_PRESETS.map(p => ({
  preset: p,
  report: sandbox.inspectPosition(p.value, { evalBar, ecoOpenings: eco }),
}));
console.log(JSON.stringify(reports));
""")
        items = json.loads(out)
        self.assertGreaterEqual(len(items), 4)
        names = [item["preset"]["name"] for item in items]
        for expected_name in (
            "Pozycja startowa",
            "Obrona Sycylijska",
            "Mat szewski",
            "Końcówka królowo-pionowa",
        ):
            self.assertIn(expected_name, names)

        for item in items:
            self.assertTrue(item["report"]["valid"], item)
            self.assertTrue(item["report"]["normalizedFen"])

        try:
            import chess
        except ImportError:
            return

        for item in items:
            preset = item["preset"]
            report = item["report"]
            if preset["kind"] == "uci":
                board = chess.Board()
                for uci in preset["value"].split():
                    move = chess.Move.from_uci(uci)
                    self.assertIn(move, board.legal_moves)
                    board.push(move)
                self.assertEqual(report["normalizedFen"], board.fen())
                self.assertIsNotNone(report["opening"])
                self.assertTrue(report["opening"]["eco"].startswith("B"))
            else:
                board = chess.Board(report["normalizedFen"])
                self.assertEqual(board.fen(), report["normalizedFen"])

    def test_parse_and_validate_fen_valid_and_invalid_cases(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const sandbox = require('./web/js/fen-sandbox.js');

// Valid starting FEN
const start = sandbox.parseAndValidateFen(sandbox.START_FEN);
assert.equal(start.valid, true);
assert.equal(start.error, null);
assert.equal(start.turn, 'w');
assert.equal(start.castling, 'KQkq');
assert.equal(start.enPassant, '-');
assert.equal(start.halfmove, 0);
assert.equal(start.fullmove, 1);
assert.equal(start.board.length, 8);
assert.equal(start.pieceCounts.white.K, 1);
assert.equal(start.pieceCounts.black.k, 1);
assert.equal(start.pieceCounts.total, 32);

// Valid FEN with extra spaces, unordered castling, and en passant square
const messy = sandbox.parseAndValidateFen('  rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR   b   qKkQ   e3   00   01  ');
assert.equal(messy.valid, true);
assert.equal(messy.turn, 'b');
assert.equal(messy.castling, 'KQkq');
assert.equal(messy.enPassant, 'e3');
assert.equal(messy.halfmove, 0);
assert.equal(messy.fullmove, 1);
assert.equal(
  sandbox.buildNormalizedFen(messy),
  'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1'
);

// Invalid FENs
const invalidCases = [
  ['empty', ''],
  ['spaces', '   '],
  ['null', null],
  ['number', 123],
  ['5 fields', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0'],
  ['7 fields', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1 extra'],
  ['7 ranks', 'rnbqkbnr/pppppppp/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['9 ranks', 'rnbqkbnr/pppppppp/8/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['rank sum 7', 'rnbqkbnr/ppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['rank sum 9', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['adjacent digits', 'rnbqkbnr/pppppppp/44/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['unknown char', 'rnbqkbnr/pppppppp/8/8/4X3/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['zero digit', 'rnbqkbnr/pppppppp/8/8/08/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['missing white king', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQ1BNR w KQkq - 0 1'],
  ['missing black king', 'rnbq1bnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['two white kings', 'rnbqkbnr/pppppppp/8/8/4K3/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['two black kings', 'rnbqkbnr/pppppppp/8/8/4k3/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'],
  ['bad turn', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR x KQkq - 0 1'],
  ['bad castling char', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkz - 0 1'],
  ['duplicate castling', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KK - 0 1'],
  ['bad ep rank', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq e4 0 1'],
  ['bad ep file', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq i3 0 1'],
  ['negative halfmove', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - -1 1'],
  ['non-int halfmove', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 1.5 1'],
  ['zero fullmove', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 0'],
  ['negative fullmove', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 -2'],
  ['newline injection', 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR\nw KQkq - 0 1'],
];

for (const [label, candidate] of invalidCases) {
  const res = sandbox.parseAndValidateFen(candidate);
  assert.equal(res.valid, false, 'Expected invalid for: ' + label);
  assert.equal(typeof res.error, 'string', 'Expected error message for: ' + label);
  assert.ok(res.error.length > 0);
  assert.equal(res.board, null);
}

// buildNormalizedFen returns null for invalid inputs
assert.equal(sandbox.buildNormalizedFen(null), null);
assert.equal(sandbox.buildNormalizedFen({ valid: false }), null);
assert.equal(sandbox.buildNormalizedFen({ valid: true, board: [] }), null);
""")

    def test_inspect_position_fen_and_uci_with_integrations_and_fallback(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const evalBar = require('./web/js/eval-bar.js');
const eco = require('./web/js/eco-openings.js');
const sandbox = require('./web/js/fen-sandbox.js');

// 1) FEN inspection with ArenaEvalBar vs fallback
const scholarsFen = 'r1bqkb1r/pppp1Qpp/2n2n2/4p3/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 0 4';
const withIntegrations = sandbox.inspectPosition(scholarsFen, { evalBar, ecoOpenings: eco });
const withFallback = sandbox.inspectPosition(scholarsFen, { evalBar: null, ecoOpenings: null });

assert.equal(withIntegrations.valid, true);
assert.equal(withIntegrations.inputType, 'fen');
assert.equal(withIntegrations.normalizedFen, scholarsFen);
assert.equal(withIntegrations.turn, 'b');
assert.equal(withIntegrations.material.source, 'eval-bar');
assert.equal(withIntegrations.material.balance, 1);
assert.equal(withIntegrations.material.label, '+1.0');
assert.equal(withIntegrations.opening, null);

assert.equal(withFallback.valid, true);
assert.equal(withFallback.material.source, 'fallback');
assert.equal(withFallback.material.balance, withIntegrations.material.balance);
assert.equal(withFallback.material.white, withIntegrations.material.white);
assert.equal(withFallback.material.black, withIntegrations.material.black);
assert.equal(withFallback.material.label, withIntegrations.material.label);

// 2) UCI inspection: Italian Game + castling + en passant + promotion
const italianUci = 'e2e4 e7e5 g1f3 b8c6 f1c4';
const italian = sandbox.inspectPosition(italianUci, { evalBar, ecoOpenings: eco });
const italianFallback = sandbox.inspectPosition(italianUci, { evalBar: null, ecoOpenings: eco });
assert.equal(italian.valid, true);
assert.equal(italian.inputType, 'uci');
assert.equal(italian.plies, 5);
assert.equal(italian.turn, 'b');
assert.equal(italian.castling, 'KQkq');
assert.equal(italian.enPassant, '-');
assert.equal(italian.halfmove, 3);
assert.equal(italian.fullmove, 3);
assert.equal(italian.normalizedFen, italianFallback.normalizedFen);
assert.ok(italian.opening);
assert.equal(italian.opening.eco, 'C50');
assert.equal(italian.opening.name, 'Italian Game');

// 3) UCI sequence with kingside castling and castling-rights tracking
const castleSeq = 'e2e4 e7e5 g1f3 b8c6 f1c4 g8f6 e1g1';
const castled = sandbox.inspectPosition(castleSeq, { evalBar, ecoOpenings: eco });
assert.equal(castled.valid, true);
assert.equal(castled.castling, 'kq');
assert.equal(castled.parsed.board[7][6], 'K');
assert.equal(castled.parsed.board[7][5], 'R');
assert.equal(castled.parsed.board[7][4], '');
assert.equal(castled.parsed.board[7][7], '');

// 4) En passant capture in UCI
const epSeq = 'e2e4 a7a6 e4e5 d7d5 e5d6';
const epRes = sandbox.inspectPosition(epSeq, { evalBar, ecoOpenings: eco });
assert.equal(epRes.valid, true);
assert.equal(epRes.parsed.board[2][3], 'P'); // d6 has white pawn
assert.equal(epRes.parsed.board[3][3], '');  // d5 black pawn removed by ep
assert.equal(epRes.material.balance, 1);

// 5) Promotion in UCI from custom startFen
const promoRes = sandbox.inspectPosition(['a7a8q'], {
  startFen: '4k3/P7/8/8/8/8/8/4K3 w - - 0 1',
  evalBar,
  ecoOpenings: eco,
});
assert.equal(promoRes.valid, true);
assert.equal(promoRes.parsed.board[0][0], 'Q');
assert.equal(promoRes.material.balance, 9);

// 6) Invalid UCI cases
const emptySquareUci = sandbox.inspectPosition('e3e4');
assert.equal(emptySquareUci.valid, false);
assert.equal(emptySquareUci.inputType, 'uci');

const wrongTurnUci = sandbox.inspectPosition('e7e5');
assert.equal(wrongTurnUci.valid, false);

const ownCaptureUci = sandbox.inspectPosition('a1a2');
assert.equal(ownCaptureUci.valid, false);

const gibberish = sandbox.inspectPosition('not a fen or uci');
assert.equal(gibberish.valid, false);
assert.equal(gibberish.inputType, 'unknown');
""")

    def test_xss_safety_and_safe_dom_rendering(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const sandbox = require('./web/js/fen-sandbox.js');

function makeNode(tag) {
  const node = {
    tagName: tag.toUpperCase(),
    className: '',
    textContent: '',
    attrs: Object.create(null),
    children: [],
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    appendChild(child) { this.children.push(child); return child; },
    replaceChildren(...items) { this.children = items.slice(); },
  };
  Object.defineProperty(node, 'innerHTML', {
    get() { return ''; },
    set() { throw new Error('FORBIDDEN: innerHTML sink used'); },
  });
  Object.defineProperty(node, 'outerHTML', {
    get() { return ''; },
    set() { throw new Error('FORBIDDEN: outerHTML sink used'); },
  });
  node.insertAdjacentHTML = function () {
    throw new Error('FORBIDDEN: insertAdjacentHTML sink used');
  };
  return node;
}

const mockDoc = { createElement: (tag) => makeNode(tag) };

function collectTags(node, out = []) {
  out.push(node.tagName);
  for (const child of node.children) collectTags(child, out);
  return out;
}

function collectText(node) {
  let txt = node.textContent || '';
  for (const child of node.children) txt += ' ' + collectText(child);
  return txt;
}

const payloads = [
  '<script>alert(1)</script>',
  '<img src=x onerror=alert(1)>',
  'rnbqkbnr/pppppppp/8/8/<script>/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1',
];

for (const payload of payloads) {
  const report = sandbox.inspectPosition(payload);
  assert.equal(report.valid, false);

  const boardEl = makeNode('div');
  const metaEl = makeNode('div');
  sandbox.renderBoard(boardEl, report.parsed, mockDoc);
  sandbox.renderReport(metaEl, report, mockDoc);

  const tags = collectTags(boardEl).concat(collectTags(metaEl));
  assert.ok(!tags.includes('SCRIPT'), 'SCRIPT element must never be created');
  assert.ok(!tags.includes('IMG'), 'IMG element must never be created');
  assert.equal(boardEl.children.length, 64);
  assert.equal(boardEl.getAttribute('data-valid'), 'false');
}

// Valid position renders 64 squares and full metadata safely
const okReport = sandbox.inspectPosition('e2e4 c7c5');
const okBoard = makeNode('div');
const okMeta = makeNode('div');
sandbox.renderBoard(okBoard, okReport.parsed, mockDoc);
sandbox.renderReport(okMeta, okReport, mockDoc);
assert.equal(okBoard.children.length, 64);
assert.equal(okBoard.getAttribute('data-valid'), 'true');
const renderedText = collectText(okMeta);
assert.ok(renderedText.includes(okReport.normalizedFen));
assert.ok(renderedText.includes('Białe (w)'));
assert.ok(renderedText.includes('c6'));
""")


if __name__ == "__main__":
    unittest.main()
