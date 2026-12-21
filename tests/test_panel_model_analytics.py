"""Issue #834: Client-side per-model analytics digest (White/Black bias, terminations, opening repertoire) tests."""
import io
import pathlib
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET

import server

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/model-analytics.js"
CSS_PATH = ROOT / "web/css/model-analytics.css"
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


class PanelModelAnalyticsTests(unittest.TestCase):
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
            ("/assets/model-analytics.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/model-analytics.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            with self.subTest(url=url):
                response = ResponseCapture()
                server.Handler.send_panel_asset(response, url)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Content-Type"], content_type)
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.wfile.getvalue(), path.read_bytes())

    def test_html_hooks_script_order_kiosk_and_touch_contracts(self):
        head = HTML.split("</head>", 1)[0]
        self.assertIn('<link rel="stylesheet" href="/assets/model-analytics.css">', head)
        self.assertIn('<script src="/assets/model-analytics.js"></script>', HTML)
        self.assertLess(
            HTML.index('<script src="/assets/model-analytics.js"></script>'),
            HTML.index('<script src="/assets/arena.js"></script>'),
        )
        self.assertTrue(
            HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>')
        )

        # Collapsible <details id="model-analytics-panel"> resides inside #view-history
        view_history = HTML.split('<section id="view-history"', 1)[1].split('<section id="view-settings"', 1)[0]
        self.assertIn('<details id="model-analytics-panel"', view_history)
        self.assertIn('class="panel history arena-view-section model-analytics-panel"', view_history)
        self.assertIn('<summary id="model-analytics-summary"', view_history)
        self.assertIn('data-icon="chart-bar"', view_history)

        for dom_id in (
            "model-analytics-panel",
            "model-analytics-summary",
            "model-analytics-status",
            "model-analytics-select",
            "model-analytics-digest",
            "model-analytics-chart",
            "model-analytics-openings",
        ):
            self.assertEqual(HTML.count(f'id="{dom_id}"'), 1, f"Expected unique id={dom_id}")

        css = CSS_PATH.read_text(encoding="utf-8")
        self.assertIn("body.kiosk-mode #model-analytics-panel", css)
        self.assertIn("min-height: 44px", css)
        self.assertIn("min-width: 44px", css)
        self.assertIn("var(--", css)

        js = JS_PATH.read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("outerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)

    def test_e2e_asset_allowlists_include_model_analytics(self):
        for rel_path in E2E_ALLOWLIST_FILES:
            with self.subTest(file=rel_path):
                content = (ROOT / rel_path).read_text(encoding="utf-8")
                self.assertIn("model-analytics", content)

    def test_js_syntax_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available")
        for target in (JS_PATH, *(ROOT / rel for rel in E2E_ALLOWLIST_FILES)):
            with self.subTest(file=str(target)):
                result = subprocess.run([node, "--check", str(target)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_classify_termination_categories(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const ma = require('./web/js/model-analytics.js');

assert.equal(ma.classifyTermination({ termination: 'CHECKMATE' }), 'checkmate');
assert.equal(ma.classifyTermination({ termination: 'king_captured' }), 'checkmate');
assert.equal(ma.classifyTermination({ reason: 'Zbicie króla' }), 'checkmate');
assert.equal(ma.classifyTermination({ pgn: '1. f3 e5 2. g4 Qh4# 0-1' }), 'checkmate');

// Stalemate must NOT be misclassified as checkmate
assert.equal(ma.classifyTermination({ termination: 'STALEMATE' }), 'stalemate');
assert.equal(ma.classifyTermination({ reason: 'Pat na planszy' }), 'stalemate');

assert.equal(ma.classifyTermination({ termination: 'THREEFOLD_REPETITION' }), 'repetition');
assert.equal(ma.classifyTermination({ termination: 'fivefold_repetition' }), 'repetition');
assert.equal(ma.classifyTermination({ reason: 'Trzykrotne powtórzenie pozycji' }), 'repetition');

assert.equal(ma.classifyTermination({ termination: 'MOVE_LIMIT' }), 'move_limit');
assert.equal(ma.classifyTermination({ termination: 'FIFTY_MOVES' }), 'move_limit');
assert.equal(ma.classifyTermination({ adjudication_json: JSON.stringify({ reason: 'max_moves reached' }) }), 'move_limit');
assert.equal(ma.classifyTermination({ pgn: '[Termination "Limit ruchów"]\n\n1. e4 e5 1/2-1/2' }), 'move_limit');

assert.equal(ma.classifyTermination({ termination: 'ILLEGAL_MOVE' }), 'illegal_or_timeout');
assert.equal(ma.classifyTermination({ termination: 'TIMEOUT' }), 'illegal_or_timeout');
assert.equal(ma.classifyTermination({ failure_reason: 'worker crashed during inference' }), 'illegal_or_timeout');
assert.equal(ma.classifyTermination({ adjudication_reason: 'illegal_or_forbidden_move_attempt' }), 'illegal_or_timeout');

assert.equal(ma.classifyTermination({ termination: 'INSUFFICIENT_MATERIAL' }), 'other');
assert.equal(ma.classifyTermination({}), 'other');
assert.equal(ma.classifyTermination(null), 'other');
assert.equal(ma.classifyTermination(undefined), 'other');
""")

    def test_compute_model_analytics_white_black_bias_and_terminations(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const ma = require('./web/js/model-analytics.js');

const games = [
  // Alpha as White: 2 wins, 0 draws, 0 losses -> 100.0%
  { id: 1, white_model: 'Alpha', black_model: 'Beta', result: '1-0', move_count: 40, termination: 'CHECKMATE' },
  { id: 2, white_model: 'Alpha', black_model: 'Gamma', result: '1-0', move_count: 60, termination: 'TIMEOUT' },
  // Alpha as Black: 0 wins, 1 draw, 1 loss -> 25.0%
  { id: 3, white_model: 'Beta', black_model: 'Alpha', result: '1/2-1/2', move_count: 80, termination: 'THREEFOLD_REPETITION' },
  { id: 4, white_model: 'Gamma', black_model: 'Alpha', result: '1-0', move_count: 50, termination: 'MOVE_LIMIT' },
  // Beta vs Gamma: draw by stalemate
  { id: 5, white_model: 'Beta', black_model: 'Gamma', result: '1/2-1/2', move_count: 90, termination: 'STALEMATE' },
  // Ignored: self-play, unfinished, unresolved
  { id: 6, white_model: 'Alpha', black_model: 'Alpha', result: '1-0', move_count: 30, termination: 'CHECKMATE' },
  { id: 7, white_model: 'Alpha', black_model: 'Beta', result: '*', move_count: 10 },
  { id: 8, white_model: 'Alpha', black_model: 'Beta', result: '1-0', adjudication_status: 'unresolved', move_count: 22 },
];

const digest = ma.computeModelAnalytics(games);
assert.equal(digest.totalGames, 5);
assert.equal(digest.models.length, 3);
assert.equal(digest.entries[0].model, 'Alpha');

const alpha = digest.byModel['Alpha'];
assert.equal(alpha.games, 4);
assert.equal(alpha.wins, 2);
assert.equal(alpha.draws, 1);
assert.equal(alpha.losses, 1);
assert.equal(alpha.score, 2.5);
assert.equal(alpha.scorePct, 62.5);
assert.equal(alpha.decisiveGames, 3);
assert.equal(alpha.decisiveRatePct, 75);
assert.equal(alpha.drawRatePct, 25);

assert.deepEqual(alpha.asWhite, { games: 2, wins: 2, draws: 0, losses: 0, score: 2, scorePct: 100 });
assert.deepEqual(alpha.asBlack, { games: 2, wins: 0, draws: 1, losses: 1, score: 0.5, scorePct: 25 });
assert.equal(alpha.colorBiasPct, 75); // 100.0 - 25.0
assert.equal(alpha.avgPlies, 57.5); // (40 + 60 + 80 + 50) / 4
assert.equal(alpha.avgMoves, 57.5);

assert.deepEqual(alpha.terminations, {
  checkmate: 1,
  stalemate: 0,
  repetition: 1,
  move_limit: 1,
  illegal_or_timeout: 1,
  other: 0,
});

// Single-color model should yield null colorBiasPct (not NaN)
const singleColor = ma.computeModelAnalytics([
  { id: 10, white_model: 'OnlyWhite', black_model: 'OnlyBlack', result: '1-0', move_count: 30 },
]);
assert.equal(singleColor.byModel['OnlyWhite'].asWhite.scorePct, 100);
assert.equal(singleColor.byModel['OnlyWhite'].asBlack.scorePct, null);
assert.equal(singleColor.byModel['OnlyWhite'].colorBiasPct, null);
assert.equal(singleColor.byModel['OnlyBlack'].colorBiasPct, null);

// Empty and malformed history safety
for (const bad of [null, undefined, [], [null, {}, { white_model: 'A' }]]) {
  const res = ma.computeModelAnalytics(bad);
  assert.equal(res.totalGames, 0);
  assert.deepEqual(res.models, []);
  assert.deepEqual(res.entries, []);
}
""")

    def test_top_openings_with_custom_and_eco_classifier(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const eco = require('./web/js/eco-openings.js');
const ma = require('./web/js/model-analytics.js');

const games = [
  // 3x Italian Game (C50)
  { id: 1, white_model: 'Qwen', black_model: 'Llama', result: '1-0', moves: ['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1c4'] },
  { id: 2, white_model: 'Qwen', black_model: 'Llama', result: '1-0', moves: ['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1c4'] },
  { id: 3, white_model: 'Llama', black_model: 'Qwen', result: '1/2-1/2', moves: ['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1c4'] },
  // 2x Sicilian Defense (B20)
  { id: 4, white_model: 'Qwen', black_model: 'Llama', result: '0-1', moves: ['e2e4', 'c7c5'] },
  { id: 5, white_model: 'Llama', black_model: 'Qwen', result: '0-1', moves: ['e2e4', 'c7c5'] },
  // 2x French Defense (C00)
  { id: 6, white_model: 'Qwen', black_model: 'Llama', result: '1-0', pgn: '1. e4 e6 2. d4 d5 1-0' },
  { id: 7, white_model: 'Qwen', black_model: 'Llama', result: '1-0', pgn: '1. e4 e6 1-0' },
  // 1x London System (D02) -> should be 4th and excluded from top 3
  { id: 8, white_model: 'Qwen', black_model: 'Llama', result: '1-0', moves: ['d2d4', 'd7d5', 'c1f4'] },
];

// 1) Explicit options.classifyOpening using real eco-openings.js
const res = ma.computeModelAnalytics(games, { classifyOpening: eco.classifyOpening });
const qwen = res.byModel['Qwen'];
assert.equal(qwen.topOpenings.length, 3);
assert.equal(qwen.topOpenings[0].eco, 'C50');
assert.equal(qwen.topOpenings[0].games, 3);
assert.equal(qwen.topOpenings[0].scorePct, 83.3); // 2.5 / 3
assert.equal(qwen.topOpenings[1].eco, 'C00');
assert.equal(qwen.topOpenings[1].games, 2);
assert.equal(qwen.topOpenings[1].scorePct, 100);
assert.equal(qwen.topOpenings[2].eco, 'B20');
assert.equal(qwen.topOpenings[2].games, 2);
assert.equal(qwen.topOpenings[2].scorePct, 50);

// 2) Automatic fallback to globalThis.ArenaEcoOpenings.classifyOpening
globalThis.ArenaEcoOpenings = eco;
try {
  const autoRes = ma.computeModelAnalytics(games);
  assert.deepEqual(autoRes.byModel['Qwen'].topOpenings, qwen.topOpenings);
} finally {
  delete globalThis.ArenaEcoOpenings;
}
""")

    def test_build_termination_svg_and_xss_protection(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const ma = require('./web/js/model-analytics.js');

const maliciousModel = '<script>alert("xss")</script> & <img src=x onerror=alert(1)> \'q\'';
const breakdown = {
  checkmate: 4,
  stalemate: 1,
  repetition: 2,
  move_limit: 1,
  illegal_or_timeout: 2,
  other: 0,
};

const svg = ma.buildTerminationSvg(breakdown, {
  model: maliciousModel,
  labels: { other: '<b>Inne & "test"</b>' },
});

assert.ok(svg.startsWith('<svg '));
assert.ok(svg.endsWith('</svg>'));
assert.ok(svg.includes('viewBox="0 0 560 '));
assert.ok(svg.includes('width="100%"'));
assert.ok(svg.includes('role="img"'));
assert.ok(svg.includes('aria-label="'));
assert.ok(svg.includes('model-analytics-svg__bar'));
assert.ok(svg.includes('4 (40.0%)'));
assert.ok(svg.includes('n = 10'));
assert.ok(!svg.includes('NaN'));
assert.ok(!svg.includes('undefined'));

// Strict XSS neutralization checks
assert.ok(!svg.includes('<script'));
assert.ok(!svg.includes('<img'));
assert.ok(!svg.includes('<b>'));
assert.ok(svg.includes('&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;'));
assert.ok(svg.includes('&lt;img src=x onerror=alert(1)&gt;'));
assert.ok(svg.includes('&#39;q&#39;'));
assert.ok(svg.includes('&lt;b&gt;Inne &amp; &quot;test&quot;&lt;/b&gt;'));

// Empty breakdown produces clean placeholder SVG
const emptySvg = ma.buildTerminationSvg({}, { model: 'Empty' });
assert.ok(emptySvg.startsWith('<svg '));
assert.ok(emptySvg.includes('Brak danych o zakończeniach partii.'));
assert.ok(!emptySvg.includes('NaN'));
""")

    def test_generated_svg_is_well_formed_xml(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available")
        script = r"""
const ma = require('./web/js/model-analytics.js');
const svg = ma.buildTerminationSvg(
  { checkmate: 3, stalemate: 1, repetition: 0, move_limit: 2, illegal_or_timeout: 1, other: 1 },
  { model: '<script>A</script> & "B" \'C\'' }
);
process.stdout.write(svg);
"""
        result = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        svg_root = ET.fromstring(result.stdout)
        self.assertTrue(svg_root.tag.endswith("svg"))
        self.assertEqual(svg_root.attrib.get("role"), "img")
        for elem in svg_root.iter():
            self.assertFalse(elem.tag.lower().endswith("script"))

    def test_passive_fetch_observer_clones_api_games_without_interfering(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

let clonedCalled = 0;
let callerReadCalled = 0;
const payload = [
  { id: 1, white_model: 'Model A', black_model: 'Model B', result: '1-0', move_count: 42, termination: 'CHECKMATE' },
];

const fakeWin = {
  location: { origin: 'http://arena.test' },
  fetch: async (_url) => ({
    ok: true,
    clone() {
      clonedCalled += 1;
      return { async json() { return payload; } };
    },
    async json() {
      callerReadCalled += 1;
      return payload;
    },
  }),
};

const ctx = { window: fakeWin, globalThis: fakeWin, URL, Promise, Math, Date, Number, String, Array, Object, Set, Error, RegExp };
vm.runInNewContext(fs.readFileSync('./web/js/model-analytics.js', 'utf8'), ctx);

(async () => {
  const res = await fakeWin.fetch('/api/games');
  const data = await res.json();
  assert.equal(data.length, 1);
  assert.equal(callerReadCalled, 1);
  await new Promise(r => setImmediate(r));
  assert.equal(clonedCalled, 1);

  // Non-/api/games requests must not be cloned
  await fakeWin.fetch('/api/games/1');
  await fakeWin.fetch('/api/state');
  await fakeWin.fetch('/api/games', { method: 'POST' });
  await new Promise(r => setImmediate(r));
  assert.equal(clonedCalled, 1);
})().catch(err => { console.error(err); process.exit(1); });
""")


if __name__ == "__main__":
    unittest.main()
