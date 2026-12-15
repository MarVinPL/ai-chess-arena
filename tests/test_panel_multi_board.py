"""Regression tests for Issue #660: Multi-board parallel view (2-4 games simultaneously)."""
import io
import pathlib
import shutil
import subprocess
import unittest

import web_panel_assets

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/multi-board.js"
CSS_PATH = ROOT / "web/css/multi-board.css"
JS = JS_PATH.read_text(encoding="utf-8")
CSS = CSS_PATH.read_text(encoding="utf-8")
ASSETS = (ROOT / "web_panel_assets.py").read_text(encoding="utf-8")


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.headers = {}
        self.wfile = io.BytesIO()
        self.error_code = None

    def send_response(self, code):
        self.status = code

    def send_header(self, name, value):
        self.headers[name] = value

    def end_headers(self):
        pass

    def send_error(self, code):
        self.error_code = code


class PanelMultiBoardTests(unittest.TestCase):
    def test_assets_allowlisted_and_served_with_security_headers(self):
        self.assertIn("'/assets/multi-board.css':", ASSETS)
        self.assertIn("'/assets/multi-board.js':", ASSETS)
        for url_path, file_path, content_type in (
            ("/assets/multi-board.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/multi-board.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            handler = _FakeHandler()
            web_panel_assets.send_panel_asset(handler, ROOT, url_path)
            self.assertEqual(handler.status, 200, url_path)
            self.assertEqual(handler.headers["Content-Type"], content_type)
            self.assertEqual(handler.headers["Cache-Control"], "no-store")
            self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(handler.wfile.getvalue(), file_path.read_bytes())

    def test_html_hooks_script_order_and_closing_contract(self):
        self.assertIn('<link rel="stylesheet" href="/assets/multi-board.css">', HTML)
        self.assertLess(HTML.index('/assets/multi-board.css'), HTML.index('</head>'))
        self.assertIn('<script src="/assets/multi-board.js"></script>', HTML)
        self.assertLess(HTML.index('/assets/navigation.js'), HTML.index('/assets/multi-board.js'))
        self.assertLess(HTML.index('/assets/multi-board.js'), HTML.index('/assets/arena.js'))
        self.assertTrue(HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>'))

        for unique_id in (
            "multi-board-switcher",
            "multi-board-mode-off",
            "multi-board-mode-2",
            "multi-board-mode-4",
            "multi-board-panel",
            "multi-board-grid",
            "multi-board-status",
            "multi-board-refresh",
            "multi-board-close",
        ):
            self.assertEqual(HTML.count(f'id="{unique_id}"'), 1, unique_id)

        self.assertIn("Wyłączony", HTML)
        self.assertIn("2 szachownice", HTML)
        self.assertIn("4 szachownice", HTML)
        self.assertIn('id="multi-board-panel" class="panel history multi-board-panel" aria-labelledby="multi-board-title" hidden', HTML)

    def test_no_unsafe_html_sinks_in_js(self):
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(forbidden, JS, f"Unsafe sink {forbidden} found in multi-board.js")

    def test_css_defines_responsive_grid_and_kiosk_isolation(self):
        for selector in (
            ".multi-board-switcher",
            ".multi-board-grid",
            ".multi-board-grid--2",
            ".multi-board-grid--4",
            ".multi-board-card",
            ".multi-board-chessboard",
            "body.kiosk-mode #multi-board-switcher",
            "body.kiosk-mode #multi-board-panel",
            "@media (orientation: portrait), (max-width: 760px)",
        ):
            self.assertIn(selector, CSS)

    def test_e2e_allowlists_include_multi_board(self):
        for rel in (
            "tests/e2e/panel-interaction.cjs",
            "tests/e2e/panel-reflow.cjs",
            "tests/e2e/piece-inventory.cjs",
            "tests/e2e/piece-styles.cjs",
            "tests/e2e/tournament-control.cjs",
            "tests/e2e/tournament-events.cjs",
            "tests/e2e/tournament-statistics.cjs",
            "tests/e2e/visual-preview.cjs",
        ):
            content = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("multi-board", content, rel)

    def test_js_syntax_with_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_js_exports_selection_dedup_fen_and_xss_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const assert = require('assert');
const mb = require('./web/js/multi-board.js');

assert.strictEqual(typeof mb.selectMultiBoardGames, 'function');
assert.strictEqual(typeof mb.parseFenToBoardGrid, 'function');
assert.strictEqual(typeof mb.renderMultiBoardGrid, 'function');

// 1. Selection & deduplication for 2 and 4 slots
const liveState = {
  stage: 'game_running',
  game_state: 'active',
  pairing_id: 101,
  game_id: 50,
  white: 'Model Live W',
  black: 'Model Live B',
  color: 'white',
  fen: '4k3/8/8/8/8/8/4P3/4K3 w - - 0 1',
  moves: [{ ply: 1, san: 'e4', uci: 'e2e4' }]
};
const recentGames = [
  { id: 50, pairing_id: 101, white_model: 'Duplicate By ID', black_model: 'X', result: '*', move_count: 1 },
  { id: 51, pairing_id: 101, white_model: 'Duplicate By Pairing', black_model: 'Y', result: '1-0', move_count: 12 },
  { id: 49, pairing_id: 100, white_model: 'Alpha', black_model: 'Beta', result: '1-0', move_count: 34, failure_fen: 'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1' },
  { id: 49, pairing_id: 100, white_model: 'Alpha Dup', black_model: 'Beta Dup', result: '1-0', move_count: 34 },
  { id: 48, pairing_id: 99, white_model: 'Gamma', black_model: 'Delta', result: '0-1', move_count: 28 },
  { id: 47, pairing_id: 98, white_model: 'Epsilon', black_model: 'Zeta', result: '1/2-1/2', move_count: 60 },
  { id: 46, pairing_id: 97, white_model: 'Extra', black_model: 'Ignored', result: '1-0', move_count: 10 }
];

const twoSlots = mb.selectMultiBoardGames(liveState, recentGames, 2);
assert.strictEqual(twoSlots.length, 2);
assert.strictEqual(twoSlots[0].isLive, true);
assert.strictEqual(twoSlots[0].gameId, '50');
assert.strictEqual(twoSlots[0].lastMove, 'e4 (e2e4)');
assert.strictEqual(twoSlots[1].gameId, '49');
assert.strictEqual(twoSlots[1].white, 'Alpha');

const fourSlots = mb.selectMultiBoardGames(liveState, recentGames, 4);
assert.strictEqual(fourSlots.length, 4);
assert.deepStrictEqual(fourSlots.map(g => g.gameId), ['50', '49', '48', '47']);

const zeroSlots = mb.selectMultiBoardGames(liveState, recentGames, 0);
assert.strictEqual(zeroSlots.length, 0);

// Idle live state falls back to recent games cleanly
const noLive = mb.selectMultiBoardGames({ stage: 'idle' }, recentGames, 2);
assert.strictEqual(noLive.length, 2);
assert.deepStrictEqual(noLive.map(g => g.gameId), ['50', '51']);

// 2. FEN parsing: valid start, custom endgame, malformed & XSS
const startGrid = mb.parseFenToBoardGrid(mb.START_FEN);
assert.strictEqual(startGrid.valid, true);
assert.strictEqual(startGrid.rows.length, 8);
assert.ok(startGrid.rows.every(r => r.length === 8));
assert.strictEqual(startGrid.pieceCount, 32);
assert.strictEqual(startGrid.turn, 'white');
assert.strictEqual(startGrid.rows[0][0].symbol, '♜');
assert.strictEqual(startGrid.rows[7][4].symbol, '♔');
assert.strictEqual(startGrid.rows[7][4].square, 'e1');
assert.ok(startGrid.ariaLabel.includes('król e1'));
assert.ok(startGrid.ariaLabel.includes('król e8'));

const endgame = mb.parseFenToBoardGrid('4k3/8/8/8/8/8/4P3/4K3 b - - 0 1');
assert.strictEqual(endgame.valid, true);
assert.strictEqual(endgame.turn, 'black');
assert.strictEqual(endgame.pieceCount, 3);
assert.strictEqual(endgame.rows[0][4].symbol, '♚');
assert.strictEqual(endgame.rows[6][4].symbol, '♙');

for (const badFen of [null, undefined, '', 'invalid/fen', '9/8/8/8/8/8/8/8', '<script>alert(1)</script>']) {
  const bad = mb.parseFenToBoardGrid(badFen);
  assert.strictEqual(bad.valid, false, String(badFen));
  assert.strictEqual(bad.rows.length, 8);
  assert.ok(bad.rows.every(r => r.length === 8));
  assert.strictEqual(bad.pieceCount, 0);
}

// 3. DOM rendering & XSS resistance
class FakeNode {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.className = '';
    this.attrs = {};
    this.children = [];
    this.listeners = {};
    this._text = '';
    const classes = new Set();
    this.classList = {
      add(...cs) { cs.forEach(c => classes.add(c)); },
      remove(...cs) { cs.forEach(c => classes.delete(c)); },
      contains(c) { return classes.has(c); }
    };
  }
  get textContent() {
    if (this.children.length) return this.children.map(c => c.textContent).join('');
    return this._text;
  }
  set textContent(val) {
    this.children = [];
    this._text = String(val);
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  appendChild(el) { this.children.push(el); return el; }
  replaceChildren(...els) { this.children = [...els]; this._text = ''; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  findAll(pred, out = []) {
    if (pred(this)) out.push(this);
    for (const c of this.children) c.findAll(pred, out);
    return out;
  }
}

const fakeDoc = { createElement(tag) { return new FakeNode(tag); } };
const container = new FakeNode('div');
const opened = [];

const xssGames = mb.selectMultiBoardGames(
  {
    stage: 'game_running',
    pairing_id: 7,
    white: '<img src=x onerror=alert(1)>',
    black: '<script>evil()</script>',
    fen: '4k3/8/8/8/8/8/4P3/4K3 w - - 0 1',
    last_move: '<svg onload=alert(2)>'
  },
  [
    { id: 90, white_model: 'Safe W', black_model: 'Safe B', result: '1-0', move_count: 20, fen: '<script>bad</script>' }
  ],
  2
);

const count = mb.renderMultiBoardGrid(container, xssGames, {
  slots: 2,
  document: fakeDoc,
  onOpenGame: g => opened.push(g)
});

assert.strictEqual(count, 2);
assert.strictEqual(container.getAttribute('data-slots'), '2');
assert.strictEqual(container.classList.contains('multi-board-grid--2'), true);

const cards = container.findAll(n => n.tagName === 'ARTICLE');
assert.strictEqual(cards.length, 2);

// Verify NO script/img/svg elements were injected
assert.strictEqual(container.findAll(n => ['SCRIPT', 'IMG', 'SVG'].includes(n.tagName)).length, 0);
// Verify hostile strings were preserved strictly as literal text
assert.ok(cards[0].textContent.includes('<img src=x onerror=alert(1)>'));
assert.ok(cards[0].textContent.includes('<script>evil()</script>'));
assert.ok(cards[0].textContent.includes('<svg onload=alert(2)>'));

// Verify each mini-board has 64 squares
const boards = container.findAll(n => n.className === 'multi-board-chessboard');
assert.strictEqual(boards.length, 2);
assert.strictEqual(boards[0].children.length, 64);
assert.strictEqual(boards[0].getAttribute('data-fen-valid'), 'true');
assert.strictEqual(boards[1].children.length, 64);
assert.strictEqual(boards[1].getAttribute('data-fen-valid'), 'false');

// Verify clicking open button invokes callback with game object
const buttons = container.findAll(n => n.tagName === 'BUTTON');
assert.strictEqual(buttons.length, 2);
buttons[0].listeners.click[0]();
buttons[1].listeners.click[0]();
assert.strictEqual(opened.length, 2);
assert.strictEqual(opened[0].isLive, true);
assert.strictEqual(opened[1].gameId, '90');
"""
        result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_js_browser_controller_mode_switching_and_network_resilience(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

class FakeEl {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.className = '';
    this.attrs = {};
    this.dataset = {};
    this.children = [];
    this.listeners = {};
    this.hidden = false;
    this.scrolled = false;
    this._text = '';
    const classes = new Set();
    this.classList = {
      add(...cs) { cs.forEach(c => classes.add(c)); },
      remove(...cs) { cs.forEach(c => classes.delete(c)); },
      contains(c) { return classes.has(c); }
    };
  }
  get textContent() {
    if (this.children.length) return this.children.map(c => c.textContent).join('');
    return this._text;
  }
  set textContent(v) { this.children = []; this._text = String(v); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(el) { this.children.push(el); return el; }
  replaceChildren(...els) { this.children = [...els]; this._text = ''; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  closest(sel) {
    if (sel === '[data-multi-board-mode]' && this.dataset.multiBoardMode) return this;
    if (sel === '#' + this.id) return this;
    return null;
  }
  scrollIntoView() { this.scrolled = true; }
}

const byId = {};
const reg = (tag, id, ds = {}) => {
  const el = new FakeEl(tag, id);
  el.dataset = ds;
  byId[id] = el;
  return el;
};

const panel = reg('section', 'multi-board-panel');
panel.hidden = true;
const grid = reg('div', 'multi-board-grid');
const statusEl = reg('p', 'multi-board-status');
const btnOff = reg('button', 'multi-board-mode-off', { multiBoardMode: 'off' });
const btn2 = reg('button', 'multi-board-mode-2', { multiBoardMode: '2' });
const btn4 = reg('button', 'multi-board-mode-4', { multiBoardMode: '4' });
const btnClose = reg('button', 'multi-board-close', { multiBoardMode: 'off' });
const btnRefresh = reg('button', 'multi-board-refresh');
const boardEl = reg('div', 'board');
const exportPreview = reg('div', 'game-export-preview');
const viewLive = reg('section', 'view-live');
const body = new FakeEl('body', 'body');

const listeners = {};
const doc = {
  body,
  hidden: false,
  getElementById: id => byId[id] || null,
  querySelectorAll: sel => sel === '[data-multi-board-mode]' ? [btnOff, btn2, btn4, btnClose] : [],
  createElement: tag => new FakeEl(tag),
  addEventListener(name, fn) { (listeners[name] ||= []).push(fn); }
};

let fetchMode = 'ok';
const fetchedUrls = [];
const revealedTargets = [];
const openedPreviews = [];

const win = {
  location: { search: '' },
  arenaRevealTarget(id) { revealedTargets.push(id); },
  openGameExportPreview(id) { openedPreviews.push(id); },
  async fetch(url) {
    fetchedUrls.push(url);
    if (fetchMode === 'all-fail') throw new Error('network down');
    if (fetchMode === 'live-fail' && url === '/api/live') {
      return { ok: false, status: 503, async json() { return {}; } };
    }
    if (url === '/api/live') {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            stage: 'game_running',
            game_state: 'active',
            pairing_id: 12,
            white: 'LiveWhite',
            black: 'LiveBlack',
            fen: '4k3/8/8/8/8/8/4P3/4K3 w - - 0 1',
            moves: [{ san: 'e4', uci: 'e2e4' }]
          };
        }
      };
    }
    if (url === '/api/games') {
      return {
        ok: true,
        status: 200,
        async json() {
          return [
            { id: 201, white_model: 'M1', black_model: 'M2', result: '1-0', move_count: 18 },
            { id: 202, white_model: 'M3', black_model: 'M4', result: '0-1', move_count: 25 },
            { id: 203, white_model: 'M5', black_model: 'M6', result: '1/2-1/2', move_count: 40 }
          ];
        }
      };
    }
    return { ok: false, status: 404, async json() { return {}; } };
  }
};

let clearedTimers = 0;
const sandbox = {
  document: doc,
  window: win,
  fetch: win.fetch,
  URLSearchParams,
  setInterval: () => 42,
  clearInterval: () => { clearedTimers += 1; }
};

vm.runInNewContext(fs.readFileSync('web/js/multi-board.js', 'utf8'), sandbox);

(async () => {
  const api = win.ArenaMultiBoard;
  assert.ok(api, 'window.ArenaMultiBoard should be exposed');
  assert.strictEqual(api.getMode(), 'off');
  assert.strictEqual(panel.hidden, true);
  assert.strictEqual(btnOff.getAttribute('aria-pressed'), 'true');
  assert.strictEqual(btn2.getAttribute('aria-pressed'), 'false');

  // Switch to 4-board mode via click event
  listeners.click.forEach(fn => fn({ target: btn4, preventDefault() {} }));
  await new Promise(r => setImmediate(r));
  assert.strictEqual(api.getMode(), '4');
  assert.strictEqual(panel.hidden, false);
  assert.strictEqual(btn4.getAttribute('aria-pressed'), 'true');
  assert.strictEqual(btnOff.getAttribute('aria-pressed'), 'false');
  assert.strictEqual(grid.getAttribute('data-slots'), '4');
  assert.strictEqual(grid.children.length, 4);
  assert.ok(fetchedUrls.includes('/api/live') && fetchedUrls.includes('/api/games'));

  // Partial failure: /api/live fails with 503, /api/games still renders without crashing
  fetchMode = 'live-fail';
  await api.refresh();
  assert.strictEqual(grid.children.length, 3);
  assert.ok(statusEl.textContent.includes('/api/live'));

  // Total network failure: handled gracefully without throwing
  fetchMode = 'all-fail';
  await api.refresh();
  assert.ok(statusEl.textContent.includes('Błąd sieci'));

  // Open saved game -> reveals history preview
  assert.strictEqual(api.openGame({ isLive: false, gameId: '201' }), 'history');
  assert.deepStrictEqual(revealedTargets, ['game-export-preview']);
  assert.deepStrictEqual(openedPreviews, ['201']);

  // Open live game -> exits multi-board back to single board
  assert.strictEqual(api.openGame({ isLive: true, pairingId: '12' }), 'live');
  assert.strictEqual(api.getMode(), 'off');
  assert.strictEqual(panel.hidden, true);
  assert.strictEqual(boardEl.scrolled, true);
  assert.ok(clearedTimers >= 1);

  api.reset();
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
