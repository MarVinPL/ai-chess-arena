"""Regression tests for Issue #684: Board keyboard shortcuts, orientation flip and quick FEN/PGN copy."""
import io
import pathlib
import shutil
import subprocess
import unittest

import web_panel_assets

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/board-shortcuts.js"
CSS_PATH = ROOT / "web/css/board-shortcuts.css"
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


class PanelBoardShortcutsTests(unittest.TestCase):
    def run_node(self, script):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run(
            [node, "-e", script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr + "\n" + result.stdout)

    def test_assets_allowlisted_and_served_with_security_headers(self):
        self.assertIn("'/assets/board-shortcuts.css':", ASSETS)
        self.assertIn("'/assets/board-shortcuts.js':", ASSETS)
        for url_path, file_path, content_type in (
            ("/assets/board-shortcuts.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/board-shortcuts.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            with self.subTest(url=url_path):
                handler = _FakeHandler()
                web_panel_assets.send_panel_asset(handler, ROOT, url_path)
                self.assertEqual(handler.status, 200)
                self.assertEqual(handler.headers["Content-Type"], content_type)
                self.assertEqual(handler.headers["Cache-Control"], "no-store")
                self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(handler.wfile.getvalue(), file_path.read_bytes())

    def test_e2e_allowlists_include_board_shortcuts_assets(self):
        for rel_path in E2E_ALLOWLIST_FILES:
            content = (ROOT / rel_path).read_text(encoding="utf-8")
            with self.subTest(file=rel_path):
                self.assertIn("board-shortcuts", content)

    def test_html_hooks_order_and_accessibility_contract(self):
        self.assertIn('<link rel="stylesheet" href="/assets/board-shortcuts.css">', HTML)
        self.assertIn('<script src="/assets/board-shortcuts.js"></script>', HTML)
        self.assertLess(
            HTML.index('<script src="/assets/board-shortcuts.js"></script>'),
            HTML.index('<script src="/assets/arena.js"></script>'),
        )
        self.assertTrue(
            HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>')
        )
        for element_id in (
            "board-shortcuts-bar",
            "board-flip-btn",
            "board-copy-fen-btn",
            "board-copy-pgn-btn",
            "board-shortcuts-help-btn",
            "board-shortcuts-status",
            "board-shortcuts-help",
            "board-shortcuts-help-close",
        ):
            self.assertEqual(HTML.count(f'id="{element_id}"'), 1, element_id)
        self.assertIn('id="board-flip-btn"', HTML)
        self.assertIn('aria-pressed="false"', HTML)
        self.assertIn('aria-controls="board-shortcuts-help"', HTML)
        self.assertIn('id="board-shortcuts-status" class="board-shortcuts-status" role="status" aria-live="polite"', HTML)

    def test_css_flip_touch_targets_and_kiosk_compatibility(self):
        for selector in (
            "#board.board-flipped",
            "#board.board-flipped .sq .piece",
            "transform: rotate(180deg)",
            "min-width: 44px",
            "min-height: 44px",
            "body.kiosk-mode #view-live #board-shortcuts-bar",
            ".board-shortcuts-help[hidden]",
        ):
            self.assertIn(selector, CSS)

    def test_no_unsafe_html_sinks_in_js(self):
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(sink, JS)

    def test_js_syntax_with_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pure_helpers_editable_target_and_pgn_formatting(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const shortcuts = require('./web/js/board-shortcuts.js');

// isEditableTarget checks
assert.equal(shortcuts.isEditableTarget(null), false);
assert.equal(shortcuts.isEditableTarget(undefined), false);
assert.equal(shortcuts.isEditableTarget({ tagName: 'DIV' }), false);
assert.equal(shortcuts.isEditableTarget({ tagName: 'BUTTON' }), false);
assert.equal(shortcuts.isEditableTarget({ tagName: 'INPUT' }), true);
assert.equal(shortcuts.isEditableTarget({ tagName: 'textarea' }), true);
assert.equal(shortcuts.isEditableTarget({ tagName: 'SELECT' }), true);
assert.equal(shortcuts.isEditableTarget({ tagName: 'DIV', isContentEditable: true }), true);
assert.equal(
  shortcuts.isEditableTarget({
    tagName: 'SPAN',
    getAttribute: (k) => (k === 'contenteditable' ? '' : null),
  }),
  true
);
assert.equal(
  shortcuts.isEditableTarget({
    tagName: 'SPAN',
    parentElement: {
      tagName: 'DIV',
      getAttribute: (k) => (k === 'contenteditable' ? 'true' : null),
    },
  }),
  true
);
assert.equal(
  shortcuts.isEditableTarget({
    tagName: 'DIV',
    getAttribute: (k) => (k === 'contenteditable' ? 'false' : null),
    parentElement: {
      tagName: 'DIV',
      getAttribute: (k) => (k === 'contenteditable' ? 'true' : null),
    },
  }),
  false
);

// formatMovesAsPgn deterministic output and sanitization
const pgn1 = shortcuts.formatMovesAsPgn(
  [
    { san: 'e4', uci: 'e2e4', ply: 1 },
    { san: 'e5', uci: 'e7e5', ply: 2 },
    { uci: 'g1f3', ply: 3 },
    'Nc6',
  ],
  {
    event: 'Test "Cup"\nInjected',
    white: 'Model <script>alert(1)</script>',
    black: 'Model \\B',
    date: '2026-12-18',
    result: '1-0',
  }
);
const pgn2 = shortcuts.formatMovesAsPgn(
  [
    { san: 'e4', uci: 'e2e4', ply: 1 },
    { san: 'e5', uci: 'e7e5', ply: 2 },
    { uci: 'g1f3', ply: 3 },
    'Nc6',
  ],
  {
    event: 'Test "Cup"\nInjected',
    white: 'Model <script>alert(1)</script>',
    black: 'Model \\B',
    date: '2026-12-18',
    result: '1-0',
  }
);
assert.equal(pgn1, pgn2, 'formatMovesAsPgn must be deterministic');
assert.ok(pgn1.includes('[Event "Test \\"Cup\\" Injected"]'));
assert.ok(pgn1.includes('[Date "2026.12.18"]'));
assert.ok(pgn1.includes('[Black "Model \\\\B"]'));
assert.ok(pgn1.includes('[Result "1-0"]'));
assert.ok(pgn1.endsWith('\n\n1. e4 e5 2. g1f3 Nc6 1-0'));

// Empty moves + invalid result fallback + move token sanitization
const pgnEmpty = shortcuts.formatMovesAsPgn([], { result: 'invalid-result' });
assert.ok(pgnEmpty.includes('[Date "????.??.??"]'));
assert.ok(pgnEmpty.includes('[Result "*"]'));
assert.ok(pgnEmpty.endsWith('\n\n*'));

const pgnSanitized = shortcuts.formatMovesAsPgn(['<img src=x>', 'e4', '{comment}d5']);
assert.ok(!pgnSanitized.includes('<'));
assert.ok(!pgnSanitized.includes('>'));
assert.ok(!pgnSanitized.includes('{'));
assert.ok(pgnSanitized.includes('e4'));
""")

    def test_dom_interactions_flip_shortcuts_replay_and_clipboard_fallback(self):
        self.run_node(r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

function makeClassList() {
  const set = new Set();
  return {
    add(c) { set.add(c); },
    remove(c) { set.delete(c); },
    contains(c) { return set.has(c); }
  };
}

class FakeElement {
  constructor(id, tagName = 'DIV') {
    this.id = id;
    this.tagName = tagName;
    this.attrs = {};
    this.dataset = {};
    this.style = {};
    this.classList = makeClassList();
    this.hidden = false;
    this.focused = false;
    this.textContent = '';
    this.value = '';
    this.children = [];
    this.parentNode = null;
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  closest(sel) {
    if (sel === '#' + this.id) return this;
    if (sel === '[hidden]' && this.hidden) return this;
    if (sel === '[role="tablist"]' && this.attrs.role === 'tablist') return this;
    return this.parentNode && this.parentNode.closest ? this.parentNode.closest(sel) : null;
  }
  focus() { this.focused = true; }
  select() { this.selected = true; }
  setSelectionRange() {}
  appendChild(el) { el.parentNode = this; this.children.push(el); return el; }
  removeChild(el) { this.children = this.children.filter(c => c !== el); el.parentNode = null; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
}

const nodes = {
  board: new FakeElement('board', 'DIV'),
  'board-flip-btn': new FakeElement('board-flip-btn', 'BUTTON'),
  'board-copy-fen-btn': new FakeElement('board-copy-fen-btn', 'BUTTON'),
  'board-copy-pgn-btn': new FakeElement('board-copy-pgn-btn', 'BUTTON'),
  'board-shortcuts-help-btn': new FakeElement('board-shortcuts-help-btn', 'BUTTON'),
  'board-shortcuts-help': new FakeElement('board-shortcuts-help', 'SECTION'),
  'board-shortcuts-help-close': new FakeElement('board-shortcuts-help-close', 'BUTTON'),
  'board-shortcuts-status': new FakeElement('board-shortcuts-status', 'P'),
  white: new FakeElement('white', 'SPAN'),
  black: new FakeElement('black', 'SPAN'),
};
nodes['board-shortcuts-help'].hidden = true;
nodes.white.textContent = 'Model Alpha · białe';
nodes.black.textContent = 'Model Beta · czarne';

const body = new FakeElement('body', 'BODY');
const listeners = {};
let execCopyPayload = null;

const document = {
  readyState: 'complete',
  body,
  getElementById(id) { return nodes[id] || null; },
  querySelector() { return null; },
  createElement(tag) { return new FakeElement(tag, tag.toUpperCase()); },
  addEventListener(name, fn) { (listeners[name] ||= []).push(fn); },
  execCommand(cmd) {
    if (cmd === 'copy') {
      const ta = body.children.find(c => c.tagName === 'TEXTAREA');
      if (ta) { execCopyPayload = ta.value; return true; }
    }
    return false;
  },
};

let clipboardPayload = null;
const navigator = {
  clipboard: {
    writeText: async (text) => { clipboardPayload = text; }
  }
};

let drawCalled = 0;
const window = {
  navigator,
  draw(fen, moves) { drawCalled += 1; return { fen, moves }; }
};

vm.runInNewContext(fs.readFileSync('web/js/board-shortcuts.js', 'utf8'), {
  document, window, navigator
});

const api = window.ArenaBoardShortcuts;
assert.ok(api, 'window.ArenaBoardShortcuts should be exposed');

// draw() hook captures FEN and moves without breaking original draw
const testFen = 'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1';
window.draw(testFen, [{ san: 'e4', uci: 'e2e4', ply: 1 }]);
assert.equal(drawCalled, 1);
assert.equal(api.getCurrentFen(), testFen);

// toggleBoardFlip via API and F key
assert.equal(api.toggleBoardFlip(nodes.board), true);
assert.equal(nodes.board.classList.contains('board-flipped'), true);
assert.equal(nodes['board-flip-btn'].getAttribute('aria-pressed'), 'true');

let prevented = 0;
listeners.keydown.forEach(fn => fn({ key: 'f', target: body, preventDefault() { prevented += 1; } }));
assert.equal(nodes.board.classList.contains('board-flipped'), false);
assert.equal(nodes['board-flip-btn'].getAttribute('aria-pressed'), 'false');
assert.equal(prevented, 1);

// Shortcuts ignored inside INPUT / TEXTAREA / SELECT / contenteditable
const inputEl = new FakeElement('search', 'INPUT');
listeners.keydown.forEach(fn => fn({ key: 'f', target: inputEl, preventDefault() { prevented += 1; } }));
assert.equal(nodes.board.classList.contains('board-flipped'), false);
assert.equal(prevented, 1);

// Ctrl+F is ignored
listeners.keydown.forEach(fn => fn({ key: 'f', ctrlKey: true, target: body, preventDefault() { prevented += 1; } }));
assert.equal(nodes.board.classList.contains('board-flipped'), false);
assert.equal(prevented, 1);

// '?' opens help card and Escape closes it with focus restored
listeners.keydown.forEach(fn => fn({ key: '?', target: body, preventDefault() { prevented += 1; } }));
assert.equal(nodes['board-shortcuts-help'].hidden, false);
assert.equal(nodes['board-shortcuts-help-btn'].getAttribute('aria-expanded'), 'true');
nodes['board-shortcuts-help-btn'].focused = false;
listeners.keydown.forEach(fn => fn({ key: 'Escape', target: body, preventDefault() { prevented += 1; } }));
assert.equal(nodes['board-shortcuts-help'].hidden, true);
assert.equal(nodes['board-shortcuts-help-btn'].getAttribute('aria-expanded'), 'false');
assert.equal(nodes['board-shortcuts-help-btn'].focused, true);

// Replay controller delegation
const replayCalls = [];
const replayCtrl = {
  active: true,
  isActive() { return this.active; },
  prev() { replayCalls.push('prev'); return true; },
  next() { replayCalls.push('next'); return true; },
  first() { replayCalls.push('first'); return true; },
  last() { replayCalls.push('last'); return true; },
};
api.registerReplayController(replayCtrl);
for (const k of ['ArrowLeft', 'ArrowRight', 'Home', 'End']) {
  listeners.keydown.forEach(fn => fn({ key: k, target: body, preventDefault() {} }));
}
assert.deepEqual(replayCalls, ['prev', 'next', 'first', 'last']);

// Tablist focus must NOT be intercepted by replay delegation
const tabEl = new FakeElement('tournament-tab-standings', 'BUTTON');
tabEl.setAttribute('role', 'tab');
listeners.keydown.forEach(fn => fn({ key: 'ArrowRight', target: tabEl, preventDefault() { throw new Error('must not intercept tablist'); } }));
assert.deepEqual(replayCalls, ['prev', 'next', 'first', 'last']);

// Inactive replay controller must NOT intercept keys
replayCtrl.active = false;
listeners.keydown.forEach(fn => fn({ key: 'ArrowLeft', target: body, preventDefault() { throw new Error('must not intercept inactive replay'); } }));

// Async clipboard copy + execCommand fallback
(async () => {
  const fenRes = await api.copyCurrentFen();
  assert.equal(fenRes.ok, true);
  assert.equal(fenRes.method, 'clipboard');
  assert.equal(clipboardPayload, testFen);
  assert.ok(nodes['board-shortcuts-status'].textContent.includes('Skopiowano FEN'));

  // Simulate unavailable navigator.clipboard -> fallback to execCommand
  navigator.clipboard = null;
  const pgnRes = await api.copyCurrentPgn();
  assert.equal(pgnRes.ok, true);
  assert.equal(pgnRes.method, 'execCommand');
  assert.ok(execCopyPayload.includes('[White "Model Alpha"]'));
  assert.ok(execCopyPayload.includes('[Black "Model Beta"]'));
  assert.ok(execCopyPayload.includes('1. e4 *'));
  assert.ok(nodes['board-shortcuts-status'].textContent.includes('Skopiowano PGN'));
  assert.equal(body.children.length, 0, 'Temporary fallback textarea must be removed');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
""")


if __name__ == "__main__":
    unittest.main()
