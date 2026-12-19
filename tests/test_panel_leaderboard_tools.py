"""Regression tests for Issue #685: Leaderboard search/filter, column sorting, and Markdown copy."""
import io
import pathlib
import re
import shutil
import subprocess
import unittest

import web_panel_assets

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/leaderboard-tools.js"
CSS_PATH = ROOT / "web/css/leaderboard-tools.css"
JS = JS_PATH.read_text(encoding="utf-8")
CSS = CSS_PATH.read_text(encoding="utf-8")
ASSETS = (ROOT / "web_panel_assets.py").read_text(encoding="utf-8")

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


class PanelLeaderboardToolsTests(unittest.TestCase):
    def test_assets_allowlisted_and_served_with_security_headers(self):
        self.assertIn("'/assets/leaderboard-tools.css':", ASSETS)
        self.assertIn("'/assets/leaderboard-tools.js':", ASSETS)
        for url_path, file_path, content_type in (
            ("/assets/leaderboard-tools.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/leaderboard-tools.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            handler = _FakeHandler()
            web_panel_assets.send_panel_asset(handler, ROOT, url_path)
            self.assertEqual(handler.status, 200, url_path)
            self.assertEqual(handler.headers["Content-Type"], content_type)
            self.assertEqual(handler.headers["Cache-Control"], "no-store")
            self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(handler.wfile.getvalue(), file_path.read_bytes())

    def test_html_contract_toolbar_placement_and_script_order(self):
        head = HTML.split("</head>", 1)[0]
        self.assertIn('<link rel="stylesheet" href="/assets/leaderboard-tools.css">', head)
        self.assertIn('<script src="/assets/leaderboard-tools.js"></script>', HTML)
        self.assertLess(
            HTML.index('<script src="/assets/leaderboard-tools.js"></script>'),
            HTML.index('<script src="/assets/arena.js"></script>'),
        )
        self.assertTrue(HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>'))

        for elem_id in (
            "leaderboard-tools",
            "leaderboard-filter",
            "leaderboard-sort",
            "leaderboard-copy-md",
            "leaderboard-tools-status",
        ):
            self.assertEqual(HTML.count(f'id="{elem_id}"'), 1, elem_id)

        # Toolbar must be placed before #tournament-standings, never inside it.
        self.assertLess(
            HTML.index('id="leaderboard-tools"'),
            HTML.index('<div id="tournament-standings"'),
        )
        self.assertIn('<div id="tournament-standings" class="moves"></div>', HTML)

        # Accessibility labels, status region, and expected default options.
        self.assertIn('for="leaderboard-filter"', HTML)
        self.assertIn('type="search"', HTML)
        self.assertIn('for="leaderboard-sort"', HTML)
        self.assertIn('role="status"', HTML)
        for label in ("Domyślna kolejność", "Punkty ↓", "Rozegrane ↓", "Nazwa A–Z", "Kopiuj Markdown"):
            self.assertIn(label, HTML)

    def test_css_enforces_touch_targets_focus_and_mobile_reflow(self):
        for snippet in (
            ".leaderboard-tools",
            "min-width: 44px",
            "min-height: 44px",
            "max-width: 100%",
            "box-sizing: border-box",
            ":focus-visible",
            "grid-template-columns: minmax(0, 1fr)",
        ):
            self.assertIn(snippet, CSS)

    def test_all_e2e_allowlists_include_leaderboard_tools(self):
        for rel_path in E2E_ALLOWLIST_FILES:
            content = (ROOT / rel_path).read_text(encoding="utf-8")
            self.assertIn("leaderboard-tools", content, rel_path)

    def test_js_avoids_unsafe_html_sinks_and_passes_node_check(self):
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function("):
            self.assertNotIn(forbidden, JS)
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pure_functions_filter_sort_markdown_and_xss(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const assert = require('node:assert/strict');
const tools = require('./web/js/leaderboard-tools.js');

assert.equal(typeof tools.filterRows, 'function');
assert.equal(typeof tools.sortRows, 'function');
assert.equal(typeof tools.escapeMarkdownCell, 'function');
assert.equal(typeof tools.formatMarkdownTable, 'function');

const rows = [
  { id: 1, name: 'Qwen2.5-0.5B-Instruct', quantization: 'Q4_K_M', points: 10, played: 12, wins: 8, draws: 4, losses: 0, elo: 1620 },
  { id: 2, name: 'SmolLM2-360M', quantization: 'Q8_0', points: 10, played: 14, wins: 9, draws: 2, losses: 3, elo: 1580 },
  { id: 3, name: 'Bielik-7B', quantization: 'Q4_K_M', points: 15.5, played: 16, wins: 14, draws: 3, losses: 1, elo: 1750 },
  { id: 4, name: 'Alpha-Model', quantization: 'FP16', points: '—', played: 0, wins: 0, draws: 0, losses: 0, elo: null },
];
const originalSnapshot = JSON.stringify(rows);

// filterRows: empty query returns all rows unchanged
assert.deepEqual(tools.filterRows(rows, ''), rows);
assert.deepEqual(tools.filterRows(rows, '   '), rows);
assert.deepEqual(tools.filterRows(rows, null), rows);
assert.notEqual(tools.filterRows(rows, ''), rows);

// filterRows: case-insensitive name & quantization + multi-token
assert.deepEqual(tools.filterRows(rows, 'q4_k_m').map(r => r.id), [1, 3]);
assert.deepEqual(tools.filterRows(rows, 'BIELIK').map(r => r.id), [3]);
assert.deepEqual(tools.filterRows(rows, 'qwen q4').map(r => r.id), [1]);
assert.deepEqual(tools.filterRows(rows, 'nonexistent'), []);

// sortRows: default preserves exact original order
assert.deepEqual(tools.sortRows(rows, 'default').map(r => r.id), [1, 2, 3, 4]);
assert.deepEqual(tools.sortRows(rows, 'default', 'desc').map(r => r.id), [1, 2, 3, 4]);

// sortRows: stable numeric sorting (ties preserve original order; non-numeric sorts last)
assert.deepEqual(tools.sortRows(rows, 'points', 'desc').map(r => r.id), [3, 1, 2, 4]);
assert.deepEqual(tools.sortRows(rows, 'points', 'asc').map(r => r.id), [1, 2, 3, 4]);
assert.deepEqual(tools.sortRows(rows, 'played', 'desc').map(r => r.id), [3, 2, 1, 4]);
assert.deepEqual(tools.sortRows(rows, 'played', 'asc').map(r => r.id), [4, 1, 2, 3]);
assert.deepEqual(tools.sortRows(rows, 'wins', 'desc').map(r => r.id), [3, 2, 1, 4]);
assert.deepEqual(tools.sortRows(rows, 'draws', 'desc').map(r => r.id), [1, 3, 2, 4]);
assert.deepEqual(tools.sortRows(rows, 'losses', 'asc').map(r => r.id), [1, 4, 3, 2]);
assert.deepEqual(tools.sortRows(rows, 'elo', 'desc').map(r => r.id), [3, 1, 2, 4]);
assert.deepEqual(tools.sortRows(rows, 'elo', 'asc').map(r => r.id), [2, 1, 3, 4]);

// sortRows: name ascending and descending
assert.deepEqual(tools.sortRows(rows, 'name', 'asc').map(r => r.id), [4, 3, 1, 2]);
assert.deepEqual(tools.sortRows(rows, 'name', 'desc').map(r => r.id), [2, 1, 3, 4]);

// Original array was never mutated
assert.equal(JSON.stringify(rows), originalSnapshot);

// escapeMarkdownCell: pipes, backslashes before pipes, CR/LF, null/undefined
assert.equal(tools.escapeMarkdownCell('A | B'), 'A \\| B');
assert.equal(tools.escapeMarkdownCell('line1\nline2\r\nline3\rline4'), 'line1 line2 line3 line4');
assert.equal(tools.escapeMarkdownCell('foo\\|bar'), 'foo\\\\\\|bar');
assert.equal(tools.escapeMarkdownCell(null), '');
assert.equal(tools.escapeMarkdownCell(undefined), '');
assert.equal(tools.escapeMarkdownCell(42), '42');

// formatMarkdownTable: valid GFM table & XSS payload stays escaped literal text
const md = tools.formatMarkdownTable(
  ['#', 'Zawodnik', 'Pkt'],
  [
    [1, 'Qwen | Q4\n<script>alert(1)</script>', 12],
    [2, 'SmolLM2\r\nQ8_0', 8.5],
  ]
);
const lines = md.split('\n');
assert.equal(lines.length, 4);
assert.equal(lines[0], '| # | Zawodnik | Pkt |');
assert.equal(lines[1], '| --- | --- | --- |');
assert.equal(lines[2], '| 1 | Qwen \\| Q4 <script>alert(1)</script> | 12 |');
assert.equal(lines[3], '| 2 | SmolLM2 Q8_0 | 8.5 |');
assert.equal(tools.formatMarkdownTable([], [[1]]), '');
"""
        result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dom_default_state_zero_mutations_and_interactive_flow(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

class FakeTextNode {
  constructor(text) {
    this.nodeType = 3;
    this.textContent = String(text);
  }
}

class FakeElement {
  constructor(tag, opts = {}) {
    this.nodeType = 1;
    this.tagName = tag.toUpperCase();
    this.id = opts.id || '';
    this.className = opts.className || '';
    this.attrs = Object.assign({}, opts.attrs || {});
    this.children = [];
    this.childNodes = [];
    this.hidden = false;
    this.value = opts.value || '';
    this.listeners = {};
    this._text = opts.text || '';
    this.mutations = 0;
  }
  get textContent() {
    if (this.childNodes.length) {
      return this.childNodes.map(n => n.textContent || '').join('');
    }
    return this._text;
  }
  set textContent(v) {
    this.mutations += 1;
    this._text = String(v);
    this.childNodes = [];
    this.children = [];
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  setAttribute(k, v) { this.mutations += 1; this.attrs[k] = String(v); }
  appendChild(node) {
    this.mutations += 1;
    const idx = this.children.indexOf(node);
    if (idx !== -1) this.children.splice(idx, 1);
    const cidx = this.childNodes.indexOf(node);
    if (cidx !== -1) this.childNodes.splice(cidx, 1);
    if (node.nodeType === 1) this.children.push(node);
    this.childNodes.push(node);
    return node;
  }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  removeEventListener(type, fn) {
    if (!this.listeners[type]) return;
    this.listeners[type] = this.listeners[type].filter(f => f !== fn);
  }
  dispatch(type) { (this.listeners[type] || []).forEach(fn => fn({ target: this })); }
  get rows() { return this.children; }
  get cells() { return this.children; }
}

// Build a standings table matching arena.js ranked output (with <details> inside standing-name!)
const table = new FakeElement('table', { className: 'league-table tournament-standings-table' });
const thead = new FakeElement('thead');
const headRow = new FakeElement('tr');
[
  ['standing-rank', '#', 'Miejsce'],
  ['standing-name', 'Zawodnik', 'Zawodnik'],
  ['standing-points', 'Pkt', 'Punkty'],
  ['standing-played', 'Partie', 'Partie'],
  ['standing-extra', 'W', 'Wygrane'],
  ['standing-extra', 'R', 'Remisy'],
  ['standing-extra', 'P', 'Przegrane'],
].forEach(([cls, text, aria]) => {
  headRow.appendChild(new FakeElement('th', { className: cls, text, attrs: { 'aria-label': aria } }));
});
thead.appendChild(headRow);
table.tHead = thead;

const tbody = new FakeElement('tbody');
const seed = [
  ['1', 'Model B | Q4_K_M', '10', '12', '8', '4', '0'],
  ['2', 'Model A <img src=x onerror=alert(1)> Q8_0', '15', '14', '13', '2', '1'],
  ['3', 'Model C Q4_K_M', '10', '16', '7', '6', '3'],
];
seed.forEach((vals, idx) => {
  const tr = new FakeElement('tr');
  vals.forEach((v, colIdx) => {
    const cls = ['standing-rank', 'standing-name', 'standing-points', 'standing-played', 'standing-extra', 'standing-extra', 'standing-extra'][colIdx];
    const cell = new FakeElement(colIdx === 1 ? 'th' : 'td', { className: cls });
    if (colIdx === 1) {
      cell.appendChild(new FakeTextNode(v));
      const details = new FakeElement('details', { className: 'standing-disclosure', attrs: { 'data-model-id': String(idx + 1) } });
      details.appendChild(new FakeElement('summary', { text: 'Szczegóły' }));
      details.appendChild(new FakeElement('dl', { text: 'Wygrane ' + vals[4] }));
      cell.appendChild(details);
    } else {
      cell._text = v;
    }
    tr.appendChild(cell);
  });
  tbody.appendChild(tr);
});
table.tBodies = [tbody];

// Reset mutation counters after fixture build
table.mutations = 0;
thead.mutations = 0;
tbody.mutations = 0;
const initialRowOrder = tbody.rows.slice();
tbody.rows.forEach(tr => { tr.mutations = 0; tr.cells.forEach(c => { c.mutations = 0; }); });

const host = new FakeElement('div', { id: 'tournament-standings' });
host.querySelector = sel => (sel === 'table' ? table : null);

const filterInput = new FakeElement('input', { id: 'leaderboard-filter', value: '' });
const sortSelect = new FakeElement('select', { id: 'leaderboard-sort', value: 'default' });
const copyButton = new FakeElement('button', { id: 'leaderboard-copy-md' });
const statusEl = new FakeElement('p', { id: 'leaderboard-tools-status' });
const toolbar = new FakeElement('div', { id: 'leaderboard-tools' });
toolbar.querySelector = sel => ({
  '#leaderboard-filter': filterInput,
  '#leaderboard-sort': sortSelect,
  '#leaderboard-copy-md': copyButton,
  '#leaderboard-tools-status': statusEl,
}[sel] || null);

let observerCb = null;
class FakeMutationObserver {
  constructor(cb) { observerCb = cb; }
  observe() {}
  disconnect() {}
}

let copiedClipboard = null;
const windowObj = {};
const documentObj = {
  readyState: 'complete',
  getElementById: id => (id === 'tournament-standings' ? host : (id === 'leaderboard-tools' ? toolbar : null)),
  addEventListener() {},
};
const navigatorObj = {
  clipboard: {
    writeText(text) {
      copiedClipboard = text;
      return Promise.resolve();
    },
  },
};

vm.runInNewContext(fs.readFileSync('web/js/leaderboard-tools.js', 'utf8'), {
  window: windowObj,
  document: documentObj,
  navigator: navigatorObj,
  MutationObserver: FakeMutationObserver,
  Promise,
  Set,
  WeakMap,
  WeakSet,
});

assert.ok(windowObj.ArenaLeaderboardTools, 'window.ArenaLeaderboardTools exposed');

// 1. Default state: ZERO mutations on table/tbody/rows/cells even after MutationObserver fires!
observerCb([]);
assert.equal(table.mutations, 0);
assert.equal(thead.mutations, 0);
assert.equal(tbody.mutations, 0);
assert.deepEqual(tbody.rows, initialRowOrder);
tbody.rows.forEach(tr => {
  assert.equal(tr.hidden, false);
  assert.equal(tr.mutations, 0);
  tr.cells.forEach(c => assert.equal(c.mutations, 0));
});

// 2. Filtering by quantization hides non-matching row without touching cell text
filterInput.value = 'q4_k_m';
filterInput.dispatch('input');
assert.equal(initialRowOrder[0].hidden, false);
assert.equal(initialRowOrder[1].hidden, true);
assert.equal(initialRowOrder[2].hidden, false);
assert.equal(statusEl.textContent, 'Widoczne: 2 / 3.');

// 3. Copy Markdown exports ONLY visible rows, escapes pipes, and excludes <details> text!
copyButton.dispatch('click');
setImmediate(() => {
  assert.ok(copiedClipboard, 'clipboard received markdown');
  assert.ok(!copiedClipboard.includes('Szczegóły'), 'details disclosure text must not leak into Markdown');
  assert.ok(!copiedClipboard.includes('Model A'), 'hidden row must not be exported');
  assert.ok(copiedClipboard.includes('Model B \\| Q4_K_M'), 'pipe escaped in exported Markdown');
  assert.ok(copiedClipboard.includes('Model C Q4_K_M'), 'visible row exported');
  assert.equal(statusEl.textContent, 'Skopiowano tabelę Markdown (2 wiersze).');

  // 4. Sort by points:desc with empty filter reorders rows cleanly
  filterInput.value = '';
  filterInput.dispatch('input');
  sortSelect.value = 'points:desc';
  sortSelect.dispatch('change');
  assert.equal(tbody.rows[0], initialRowOrder[1]); // 15 pts
  assert.equal(tbody.rows[1], initialRowOrder[0]); // 10 pts (stable first)
  assert.equal(tbody.rows[2], initialRowOrder[2]); // 10 pts (stable second)

  // 5. Returning to default restores exact original order and visibility
  sortSelect.value = 'default';
  sortSelect.dispatch('change');
  assert.deepEqual(tbody.rows, initialRowOrder);
  assert.equal(tbody.rows.every(tr => tr.hidden === false), true);
  assert.equal(statusEl.textContent, '');
});
"""
        result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
