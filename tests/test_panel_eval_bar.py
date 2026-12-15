"""Issue #654: Material Eval Bar and SVG advantage chart tests."""
import io
import pathlib
import shutil
import subprocess
import unittest

import server

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/eval-bar.js"
CSS_PATH = ROOT / "web/css/eval-bar.css"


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


class PanelEvalBarTests(unittest.TestCase):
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

    def test_static_assets_are_registered_and_served(self):
        for url, path, content_type in (
            ("/assets/eval-bar.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/eval-bar.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            with self.subTest(url=url):
                response = ResponseCapture()
                server.Handler.send_panel_asset(response, url)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Content-Type"], content_type)
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.wfile.getvalue(), path.read_bytes())

    def test_html_hooks_and_layout_order_preserved(self):
        self.assertIn('<link rel="stylesheet" href="/assets/eval-bar.css">', HTML)
        self.assertIn('<script src="/assets/eval-bar.js"></script>', HTML)
        self.assertEqual(HTML.count('id="arena-eval-bar"'), 1)
        self.assertEqual(HTML.count('id="arena-eval-chart"'), 1)
        self.assertIn('id="arena-eval-bar" class="eval-bar" role="meter"', HTML)
        self.assertIn('id="arena-eval-chart" class="eval-chart"', HTML)
        self.assertLess(HTML.index('id="black"'), HTML.index('id="arena-eval-bar"'))
        self.assertLess(HTML.index('id="arena-eval-bar"'), HTML.index('id="board" class="board"'))
        self.assertLess(HTML.index('id="board" class="board"'), HTML.index('id="white"'))
        self.assertTrue(HTML.rstrip().endswith("</script></body></html>"))

    def test_js_syntax_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_evaluate_fen_material_starting_imbalances_and_malformed_safety(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const evalBar = require('./web/js/eval-bar.js');

// Starting position: equal 39 vs 39 -> 0.0, 50%/50%
const start = evalBar.evaluateFenMaterial(evalBar.START_FEN);
assert.equal(start.valid, true);
assert.equal(start.white, 39);
assert.equal(start.black, 39);
assert.equal(start.balance, 0);
assert.equal(start.whitePct, 50);
assert.equal(start.blackPct, 50);
assert.equal(start.winProbability, 0.5);
assert.equal(start.label, '0.0');
assert.equal(start.leader, 'even');

// White up a Queen (+9.0)
const whiteQueenUp = evalBar.evaluateFenMaterial('4k3/8/8/8/8/8/8/3QK3 w - - 0 1');
assert.equal(whiteQueenUp.valid, true);
assert.equal(whiteQueenUp.white, 9);
assert.equal(whiteQueenUp.black, 0);
assert.equal(whiteQueenUp.balance, 9);
assert.equal(whiteQueenUp.leader, 'white');
assert.equal(whiteQueenUp.label, '+9.0');
assert.ok(whiteQueenUp.whitePct > 85 && whiteQueenUp.whitePct <= 95);
assert.equal(Math.round((whiteQueenUp.whitePct + whiteQueenUp.blackPct) * 10) / 10, 100);

// Black up a Rook (-5.0)
const blackRookUp = evalBar.evaluateFenMaterial('3rk3/8/8/8/8/8/8/4K3 b - - 0 1');
assert.equal(blackRookUp.valid, true);
assert.equal(blackRookUp.balance, -5);
assert.equal(blackRookUp.leader, 'black');
assert.equal(blackRookUp.label, '-5.0');
assert.ok(blackRookUp.whitePct >= 5 && blackRookUp.whitePct < 25);

// Extreme material imbalance clamps cleanly to [5, 95]
const extremeWhite = evalBar.evaluateFenMaterial('4k3/8/8/8/8/8/QQQQQQQQ/QQQ1KQQQ w - - 0 1');
assert.equal(extremeWhite.valid, true);
assert.ok(extremeWhite.whitePct >= 5 && extremeWhite.whitePct <= 95);
const extremeBlack = evalBar.evaluateFenMaterial('qqq1kqqq/qqqqqqqq/8/8/8/8/8/4K3 w - - 0 1');
assert.equal(extremeBlack.valid, true);
assert.ok(extremeBlack.whitePct >= 5 && extremeBlack.whitePct <= 95);

// Malformed FEN safety: never throws, returns neutral invalid result
for (const bad of ['', '   ', null, undefined, 42, {}, 'not-a-fen', '8/8/8/8 w - - 0 1', '9/8/8/8/8/8/8/8 w - - 0 1', '4k3/8/8/8/8/8/8/4X3 w - - 0 1']) {
  const res = evalBar.evaluateFenMaterial(bad);
  assert.equal(res.valid, false, 'Expected invalid for: ' + String(bad));
  assert.equal(res.balance, 0);
  assert.equal(res.whitePct, 50);
  assert.equal(res.blackPct, 50);
  assert.equal(res.label, '0.0');
}
""")

    def test_compute_advantage_series_and_blunder_detection(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const evalBar = require('./web/js/eval-bar.js');

const fens = [
  { fen: evalBar.START_FEN, ply: 0 },
  // 1-pawn capture: delta +1.0 (not a blunder)
  { fen: 'rnbqkbnr/ppp1pppp/8/3P4/8/8/PPPP1PPP/RNBQKBNR b KQkq - 0 2', ply: 1, san: 'exd5' },
  // Black loses a Rook: delta +5.0 -> turning point / blunder!
  { fen: '1nbqkbnr/ppp1pppp/8/3P4/8/8/PPPP1PPP/RNBQKBNR w KQk - 0 3', ply: 2, san: 'Qxa8' },
  // White loses a Queen: delta -9.0 -> turning point / blunder!
  { fen: '1nbqkbnr/ppp1pppp/8/3P4/8/8/PPPP1PPP/RNB1KBNR b KQk - 0 4', ply: 3, san: 'Rxd1' },
];

const series = evalBar.computeAdvantageSeries(fens);
assert.equal(series.points.length, 4);
assert.equal(series.points[0].balance, 0);
assert.equal(series.points[0].isBlunder, false);
assert.equal(series.points[1].balance, 1);
assert.equal(series.points[1].delta, 1);
assert.equal(series.points[1].isBlunder, false);
assert.equal(series.points[2].balance, 6);
assert.equal(series.points[2].delta, 5);
assert.equal(series.points[2].isBlunder, true);
assert.equal(series.points[2].swingDirection, 'white');
assert.equal(series.points[3].balance, -3);
assert.equal(series.points[3].delta, -9);
assert.equal(series.points[3].isBlunder, true);
assert.equal(series.points[3].swingDirection, 'black');
assert.equal(series.turningPoints.length, 2);
assert.equal(series.blunders.length, 2);
assert.equal(series.maxAbsBalance, 6);
assert.equal(series.current.balance, -3);

// Empty / non-array input safety
const empty = evalBar.computeAdvantageSeries([]);
assert.equal(empty.points.length, 0);
assert.equal(empty.turningPoints.length, 0);
const invalidInput = evalBar.computeAdvantageSeries(null);
assert.equal(invalidInput.points.length, 0);

// Reconstruct FENs from UCI moves including capture and promotion
const reconstructed = evalBar.reconstructFensFromMoves([
  { uci: 'e2e4', san: 'e4', ply: 1 },
  { uci: 'd7d5', san: 'd5', ply: 2 },
  { uci: 'e4d5', san: 'exd5', ply: 3 },
  { uci: 'd8d5', san: 'Qxd5', ply: 4 },
]);
assert.equal(reconstructed.length, 5);
assert.equal(evalBar.evaluateFenMaterial(reconstructed[3].fen).balance, 1);
assert.equal(evalBar.evaluateFenMaterial(reconstructed[4].fen).balance, 0);

// SVG chart generation includes blunder markers and unique clipPath IDs
const svg1 = evalBar.buildAdvantageSvg(series);
const svg2 = evalBar.buildAdvantageSvg(series);
assert.ok(svg1.includes('<svg '));
assert.ok(svg1.includes('eval-chart__blunder'));
assert.notEqual(
  svg1.match(/id="(eval-clip-\d+-w)"/)[1],
  svg2.match(/id="(eval-clip-\d+-w)"/)[1]
);
""")


if __name__ == "__main__":
    unittest.main()
