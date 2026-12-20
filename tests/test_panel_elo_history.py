"""Issue #675: Client-side Elo rating history chart and 1-vs-1 model comparator tests."""
import io
import pathlib
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET

import server

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/elo-history.js"
CSS_PATH = ROOT / "web/css/elo-history.css"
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


class PanelEloHistoryTests(unittest.TestCase):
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
            ("/assets/elo-history.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/elo-history.js", JS_PATH, "text/javascript; charset=utf-8"),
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
        self.assertIn('<link rel="stylesheet" href="/assets/elo-history.css">', head)
        self.assertIn('<script src="/assets/elo-history.js"></script>', HTML)
        self.assertLess(
            HTML.index('<script src="/assets/elo-history.js"></script>'),
            HTML.index('<script src="/assets/arena.js"></script>'),
        )
        self.assertTrue(
            HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>')
        )
        for dom_id in (
            "elo-history-panel",
            "elo-history-status",
            "elo-history-chart",
            "elo-h2h-comparator",
            "elo-compare-a",
            "elo-compare-b",
            "elo-compare-swap",
            "elo-h2h-result",
        ):
            self.assertEqual(HTML.count(f'id="{dom_id}"'), 1, f"Expected unique id={dom_id}")

        css = CSS_PATH.read_text(encoding="utf-8")
        self.assertIn("body.kiosk-mode #elo-history-panel", css)
        self.assertIn("min-height: 44px", css)
        self.assertIn("min-width: 44px", css)

        js = JS_PATH.read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("outerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)

    def test_e2e_asset_allowlists_include_elo_history(self):
        for rel_path in E2E_ALLOWLIST_FILES:
            with self.subTest(file=rel_path):
                content = (ROOT / rel_path).read_text(encoding="utf-8")
                self.assertIn("elo-history", content)

    def test_js_syntax_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available")
        for target in (JS_PATH, *(ROOT / rel for rel in E2E_ALLOWLIST_FILES)):
            with self.subTest(file=str(target)):
                result = subprocess.run([node, "--check", str(target)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_compute_elo_history_deterministic_ordering_and_math(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const elo = require('./web/js/elo-history.js');

const gamesUnsorted = [
  // Out-of-order timestamps + ids: should be processed chronologically (id 1 -> id 2 -> id 3)
  { id: 3, created_at: '2026-01-03T10:00:00Z', white_model: 'Gamma', black_model: 'Alpha', result: '1/2-1/2', move_count: 52 },
  { id: 1, created_at: '2026-01-01T10:00:00Z', white_model: 'Alpha', black_model: 'Beta', result: '1-0', move_count: 40 },
  { id: 2, created_at: '2026-01-02T10:00:00Z', white_model: 'Beta', black_model: 'Gamma', result: '0-1', move_count: 48 },
  // Ignored games: self-play, unfinished, unresolved
  { id: 4, created_at: '2026-01-04T10:00:00Z', white_model: 'Alpha', black_model: 'Alpha', result: '1-0', move_count: 30 },
  { id: 5, created_at: '2026-01-05T10:00:00Z', white_model: 'Alpha', black_model: 'Beta', result: '*', move_count: 10 },
  { id: 6, created_at: '2026-01-06T10:00:00Z', white_model: 'Alpha', black_model: 'Beta', result: '1-0', adjudication_status: 'unresolved', move_count: 22 },
];

const h1 = elo.computeEloHistory(gamesUnsorted);
const h2 = elo.computeEloHistory([...gamesUnsorted].reverse());

assert.deepEqual(h1, h2, 'Simulation must be deterministic regardless of input array order');
assert.equal(h1.initialElo, 1500);
assert.equal(h1.kFactor, 32);
assert.equal(h1.totalGames, 3);
assert.equal(h1.models.length, 3);

// Game 1: Alpha(1500) beats Beta(1500) -> Alpha=1516, Beta=1484
assert.equal(h1.timeline[0].gameId, 1);
assert.equal(h1.timeline[0].whiteEloAfter, 1516);
assert.equal(h1.timeline[0].blackEloAfter, 1484);

// Game 2: Beta(1484) loses to Gamma(1500) -> Gamma rises, Beta drops further
assert.equal(h1.timeline[1].gameId, 2);
assert.ok(h1.timeline[1].blackEloAfter > 1514 && h1.timeline[1].blackEloAfter < 1516);
assert.ok(h1.timeline[1].whiteEloAfter < 1470);

// Game 3: Gamma draws Alpha
assert.equal(h1.timeline[2].gameId, 3);

// Ranking sorted by Elo descending; Beta is last
assert.equal(h1.ranking[2].model, 'Beta');
assert.equal(h1.ranking[2].rank, 3);
assert.equal(h1.seriesByModel['Alpha'].points.length, 3); // start + 2 games
assert.equal(h1.seriesByModel['Beta'].points.length, 3);
assert.equal(h1.seriesByModel['Gamma'].points.length, 3);

// Custom options (initialElo=1200, kFactor=16) and id-only chronological sorting
const custom = elo.computeEloHistory([
  { id: 20, white: 'B', black: 'A', result: '0-1' },
  { id: 10, white: 'A', black: 'B', result: '1-0' },
], { initialElo: 1200, kFactor: 16 });
assert.equal(custom.timeline[0].gameId, 10);
assert.equal(custom.timeline[0].whiteEloAfter, 1208);
assert.equal(custom.timeline[0].blackEloAfter, 1192);
assert.equal(custom.ranking[0].model, 'A');
assert.ok(custom.ranking[0].elo > 1215);

// Malformed / empty input safety
for (const bad of [null, undefined, [], [null, {}, { white_model: 'A' }]]) {
  const res = elo.computeEloHistory(bad);
  assert.equal(res.totalGames, 0);
  assert.deepEqual(res.series, []);
  assert.deepEqual(res.ranking, []);
}
""")

    def test_compare_models_head_to_head(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const elo = require('./web/js/elo-history.js');

const games = [
  { id: 1, started_at: '2026-01-01T10:00:00Z', white_model: 'Qwen', black_model: 'Llama', result: '1-0', move_count: 40, avg_seconds: 1.5 },
  { id: 2, started_at: '2026-01-02T10:00:00Z', white_model: 'Llama', black_model: 'Qwen', result: '1/2-1/2', move_count: 60, avg_seconds: 2.5 },
  { id: 3, started_at: '2026-01-03T10:00:00Z', white_model: 'Qwen', black_model: 'Llama', result: '0-1', move_count: 50, avg_seconds: 2.0 },
  { id: 4, started_at: '2026-01-04T10:00:00Z', white_model: 'Llama', black_model: 'Qwen', result: '0-1', move_count: 70, avg_seconds: 3.0 },
  // Unrelated opponent should not affect direct H2H count
  { id: 5, started_at: '2026-01-05T10:00:00Z', white_model: 'Qwen', black_model: 'Bielik', result: '1-0', move_count: 34 },
  // Unfinished game ignored
  { id: 6, started_at: '2026-01-06T10:00:00Z', white_model: 'Qwen', black_model: 'Llama', result: '*', move_count: 12 },
];

const h2h = elo.compareModelsHeadToHead(games, 'Qwen', 'Llama');
assert.equal(h2h.valid, true);
assert.equal(h2h.games, 4);
assert.equal(h2h.winsA, 2);
assert.equal(h2h.draws, 1);
assert.equal(h2h.winsB, 1);
assert.equal(h2h.scoreA, 2.5);
assert.equal(h2h.scoreB, 1.5);
assert.equal(h2h.scorePctA, 62.5);
assert.equal(h2h.scorePctB, 37.5);

// White split for Qwen: game #1 (win), game #3 (loss) -> 1-0-1 (50%)
assert.deepEqual(h2h.asWhiteA, { games: 2, wins: 1, draws: 0, losses: 1, scorePct: 50 });
// Black split for Qwen: game #2 (draw), game #4 (win) -> 1-1-0 (75%)
assert.deepEqual(h2h.asBlackA, { games: 2, wins: 1, draws: 1, losses: 0, scorePct: 75 });

// Average moves: (40+60+50+70)/4 = 55.0
assert.equal(h2h.avgMoves, 55);
assert.equal(h2h.avgSeconds, 2.3);
assert.ok(h2h.eloA > h2h.eloB);
assert.ok(h2h.eloDeltaA > 0);
assert.equal(h2h.eloDeltaA, -h2h.eloDeltaB);

// Recent games newest first
assert.equal(h2h.recentGames.length, 4);
assert.equal(h2h.recentGames[0].id, 4);
assert.equal(h2h.recentGames[3].id, 1);

// Same model / empty pair edge cases
const same = elo.compareModelsHeadToHead(games, 'Qwen', 'Qwen');
assert.equal(same.valid, false);
assert.equal(same.games, 0);

const neverMet = elo.compareModelsHeadToHead(games, 'Llama', 'Bielik');
assert.equal(neverMet.valid, true);
assert.equal(neverMet.games, 0);
assert.equal(neverMet.scorePctA, null);
assert.equal(neverMet.avgMoves, null);
""")

    def test_build_elo_history_svg_and_xss_protection(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const elo = require('./web/js/elo-history.js');

const maliciousA = '<script>alert("xss")</script>';
const maliciousB = 'Model "B" & <img src=x onerror=alert(1)> \'test\'';

const games = [
  { id: 1, created_at: '2026-01-01T10:00:00Z', white_model: maliciousA, black_model: maliciousB, result: '1-0' },
  { id: 2, created_at: '2026-01-02T10:00:00Z', white_model: maliciousB, black_model: maliciousA, result: '1/2-1/2' },
];
const history = elo.computeEloHistory(games);
const svg = elo.buildEloHistorySvg(history, { highlightModels: [maliciousA, maliciousB] });

assert.ok(svg.startsWith('<svg '));
assert.ok(svg.endsWith('</svg>'));
assert.ok(svg.includes('viewBox="0 0 640 '));
assert.ok(svg.includes('role="img"'));
assert.ok(svg.includes('aria-label="'));
assert.ok(svg.includes('elo-chart__line'));
assert.ok(svg.includes('elo-chart__legend'));
// #752: series differ by line style too, and the legend shows that style.
assert.ok(svg.includes('elo-chart__legend-line'));
assert.ok(svg.includes('stroke-dasharray="8 5"'));
assert.ok(!svg.includes('<rect x="48"'));
assert.ok(svg.includes('Elo (start 1500)'));
assert.ok(svg.includes('Kolejne partie'));
assert.ok(!svg.includes('NaN'));
assert.ok(!svg.includes('undefined'));

// Strict XSS neutralization checks (no raw tags, no attribute breakout)
assert.ok(!svg.includes('<script'));
assert.ok(!svg.includes('<img'));
assert.ok(svg.includes('data-model="&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;"'));
assert.ok(svg.includes('&lt;img src=x onerror=alert(1)&gt;'));
assert.ok(svg.includes('&#39;test&#39;'));
assert.ok(svg.includes('&amp;'));

// Empty history produces clean placeholder SVG
const emptySvg = elo.buildEloHistorySvg(elo.computeEloHistory([]));
assert.ok(emptySvg.startsWith('<svg '));
assert.ok(emptySvg.includes('Brak zakończonych partii'));
assert.ok(!emptySvg.includes('NaN'));
""")

    def test_passive_fetch_observer_clones_api_games_without_interfering(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

let clonedCalled = 0;
let callerReadCalled = 0;
const payload = [
  { id: 1, white_model: 'Model A', black_model: 'Model B', result: '1-0', move_count: 42 },
];

const fakeWin = {
  location: { origin: 'http://arena.test' },
  fetch: async (url) => ({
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

const ctx = { window: fakeWin, globalThis: fakeWin, URL, Promise, Math, Date, Number, String, Array, Object, Set, Error };
vm.runInNewContext(fs.readFileSync('./web/js/elo-history.js', 'utf8'), ctx);

(async () => {
  const res = await fakeWin.fetch('/api/games');
  const data = await res.json();
  assert.equal(data.length, 1);
  assert.equal(callerReadCalled, 1);
  // Allow microtask queue to process passive clone observer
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


    def test_generated_svg_is_well_formed_xml(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not available")
        script = r"""
const elo = require('./web/js/elo-history.js');
const games = [
  { id: 1, created_at: '2026-01-01T10:00:00Z', white_model: '<script>A</script>', black_model: 'B & "C"', result: '1-0' },
  { id: 2, created_at: '2026-01-02T10:00:00Z', white_model: 'B & "C"', black_model: '<script>A</script>', result: '1/2-1/2' },
];
process.stdout.write(elo.buildEloHistorySvg(elo.computeEloHistory(games)));
"""
        result = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        svg_root = ET.fromstring(result.stdout)
        self.assertTrue(svg_root.tag.endswith("svg"))
        self.assertEqual(svg_root.attrib.get("role"), "img")
        for elem in svg_root.iter():
            self.assertFalse(elem.tag.lower().endswith("script"))

if __name__ == "__main__":
    unittest.main()
