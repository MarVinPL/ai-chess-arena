"""Regression and contract tests for Issue #683: Game replay auto-play, speed selector and move scrubber."""
import io
import pathlib
import shutil
import subprocess
import unittest

import web_panel_assets


ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/replay-player.js"
CSS_PATH = ROOT / "web/css/replay-player.css"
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

    def send_error(self, code, _msg=""):
        self.error_code = code


class PanelReplayPlayerTests(unittest.TestCase):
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
        self.assertIn("'/assets/replay-player.css':", ASSETS)
        self.assertIn("'/assets/replay-player.js':", ASSETS)
        for url_path, file_path, content_type in (
            ("/assets/replay-player.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/replay-player.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            with self.subTest(url=url_path):
                handler = _FakeHandler()
                web_panel_assets.send_panel_asset(handler, ROOT, url_path)
                self.assertEqual(handler.status, 200)
                self.assertEqual(handler.headers["Content-Type"], content_type)
                self.assertEqual(handler.headers["Cache-Control"], "no-store")
                self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(handler.wfile.getvalue(), file_path.read_bytes())

    def test_html_includes_replay_player_before_arena_and_preserves_closing_tags(self):
        head = HTML.split("</head>", 1)[0]
        self.assertIn('<link rel="stylesheet" href="/assets/replay-player.css">', head)
        self.assertIn('<script src="/assets/replay-player.js"></script>', HTML)
        self.assertLess(HTML.index("/assets/replay-player.js"), HTML.index("/assets/arena.js"))
        self.assertTrue(HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>'))

    def test_e2e_allowlists_include_replay_player(self):
        e2e_dir = ROOT / "tests/e2e"
        matched = 0
        for path in sorted(e2e_dir.glob("*.cjs")):
            content = path.read_text(encoding="utf-8")
            if "move-telemetry" in content:
                matched += 1
                self.assertIn("replay-player", content, f"{path.name} missing replay-player allowlist")
        self.assertGreaterEqual(matched, 8)

    def test_css_touch_targets_responsive_and_js_xss_contracts(self):
        for token in (
            ".replay-player",
            ".replay-player__btn",
            ".replay-player__speed",
            ".replay-player__scrubber",
            "min-width: 44px",
            "min-height: 44px",
            "overflow-x: clip",
            ":focus-visible",
            "@media (prefers-reduced-motion: reduce)",
        ):
            self.assertIn(token, CSS)
        self.assertNotIn("innerHTML", JS)
        self.assertNotIn("outerHTML", JS)
        self.assertNotIn("insertAdjacentHTML", JS)

    def test_js_syntax_with_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_controller_speeds_auto_stop_navigation_and_destroy(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const rp = require('./web/js/replay-player.js');

// 1. Speed options and interval calculation (0.5x - 4x)
assert.deepEqual(Array.from(rp.SPEED_OPTIONS), [0.5, 1, 2, 4]);
assert.equal(rp.intervalMsForSpeed(0.5), 2000);
assert.equal(rp.intervalMsForSpeed(1), 1000);
assert.equal(rp.intervalMsForSpeed(2), 500);
assert.equal(rp.intervalMsForSpeed(4), 250);
assert.equal(rp.intervalMsForSpeed(2, 800), 400);
assert.equal(rp.intervalMsForSpeed(0, 1000), 1000);
assert.equal(rp.intervalMsForSpeed(-2, 1000), 1000);
assert.equal(rp.intervalMsForSpeed(NaN, 1000), 1000);
assert.equal(rp.intervalMsForSpeed(99, 1000), 1000);

// 2. Fake timer scheduler for deterministic controller testing
let nextId = 1;
const activeTimers = new Map();
const scheduledIntervals = [];
function fakeSetInterval(fn, ms) {
  const id = nextId++;
  activeTimers.set(id, { fn, ms });
  scheduledIntervals.push(ms);
  return id;
}
function fakeClearInterval(id) {
  activeTimers.delete(id);
}
function tickOnce() {
  for (const [id, entry] of Array.from(activeTimers.entries())) {
    if (activeTimers.has(id)) entry.fn();
  }
}

const steps = [];
const states = [];
const ctrl = rp.createReplayController({
  totalPlies: 3,
  baseMs: 1000,
  onStep: (ply) => steps.push(ply),
  onStateChange: (st) => states.push({ ...st }),
  setIntervalFn: fakeSetInterval,
  clearIntervalFn: fakeClearInterval,
});

// Initial state
assert.equal(ctrl.getState().ply, 0);
assert.equal(ctrl.getState().totalPlies, 3);
assert.equal(ctrl.getState().playing, false);
assert.equal(ctrl.getState().speed, 1);
assert.equal(ctrl.getState().atStart, true);
assert.equal(ctrl.getState().atEnd, false);

// Play -> tick through 1, 2, 3 -> auto-stop at 3 and timer cleared
ctrl.play();
assert.equal(ctrl.getState().playing, true);
assert.equal(activeTimers.size, 1);
assert.equal(scheduledIntervals[scheduledIntervals.length - 1], 1000);

tickOnce();
assert.equal(ctrl.getState().ply, 1);
assert.equal(ctrl.getState().playing, true);

// Speed change while playing reschedules interval immediately
ctrl.setSpeed(4);
assert.equal(ctrl.getState().speed, 4);
assert.equal(ctrl.getState().intervalMs, 250);
assert.equal(activeTimers.size, 1);
assert.equal(scheduledIntervals[scheduledIntervals.length - 1], 250);

// Invalid speed is ignored
ctrl.setSpeed(10);
ctrl.setSpeed(-1);
ctrl.setSpeed(NaN);
assert.equal(ctrl.getState().speed, 4);

tickOnce();
assert.equal(ctrl.getState().ply, 2);
assert.equal(ctrl.getState().playing, true);

tickOnce();
assert.equal(ctrl.getState().ply, 3);
assert.equal(ctrl.getState().playing, false);
assert.equal(ctrl.getState().atEnd, true);
assert.equal(activeTimers.size, 0, 'Timer must be cleared on auto-stop');
assert.deepEqual(steps, [1, 2, 3]);

// Calling play() at end restarts from ply 0
ctrl.play();
assert.equal(ctrl.getState().ply, 0);
assert.equal(ctrl.getState().playing, true);
assert.equal(activeTimers.size, 1);

// toggle() pauses
ctrl.toggle();
assert.equal(ctrl.getState().playing, false);
assert.equal(activeTimers.size, 0);

// seek / next / prev / first / last and clamping
ctrl.seek(2);
assert.equal(ctrl.getState().ply, 2);
ctrl.next();
assert.equal(ctrl.getState().ply, 3);
ctrl.next();
assert.equal(ctrl.getState().ply, 3);
ctrl.prev();
assert.equal(ctrl.getState().ply, 2);
ctrl.first();
assert.equal(ctrl.getState().ply, 0);
ctrl.prev();
assert.equal(ctrl.getState().ply, 0);
ctrl.seek(-50);
assert.equal(ctrl.getState().ply, 0);
ctrl.seek(999);
assert.equal(ctrl.getState().ply, 3);
ctrl.first();
ctrl.last();
assert.equal(ctrl.getState().ply, 3);

// destroy() clears active timer and prevents further play/seek
ctrl.first();
ctrl.play();
assert.equal(activeTimers.size, 1);
ctrl.destroy();
assert.equal(activeTimers.size, 0, 'destroy() must clear active timer');
assert.equal(ctrl.getState().playing, false);
assert.equal(ctrl.getState().destroyed, true);
ctrl.play();
assert.equal(activeTimers.size, 0);
ctrl.seek(2);
assert.equal(ctrl.getState().ply, 0);

// Zero-ply game never starts a timer
const emptyCtrl = rp.createReplayController({
  totalPlies: 0,
  setIntervalFn: fakeSetInterval,
  clearIntervalFn: fakeClearInterval,
});
emptyCtrl.play();
assert.equal(emptyCtrl.getState().playing, false);
assert.equal(activeTimers.size, 0);
""")

    def test_dom_mount_scrubber_speed_xss_safety_and_cleanup_on_close_or_switch(self):
        self.run_node(r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

function makeClassList(el) {
  const set = new Set();
  return {
    add(c) { set.add(c); },
    remove(c) { set.delete(c); },
    contains(c) { return set.has(c); },
  };
}

class FakeElement {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.id = '';
    this.className = '';
    this.type = '';
    this.value = '';
    this.disabled = false;
    this.selected = false;
    this.hidden = false;
    this.attrs = {};
    this.children = [];
    this.parentNode = null;
    this._text = '';
    this._listeners = {};
    this.classList = makeClassList(this);
  }
  get textContent() {
    if (this.children.length) return this.children.map(c => c.textContent).join('');
    return this._text;
  }
  set textContent(v) {
    this.children = [];
    this._text = String(v);
  }
  get nextSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.children.indexOf(this);
    return idx >= 0 && idx + 1 < this.parentNode.children.length ? this.parentNode.children[idx + 1] : null;
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'id') this.id = String(v);
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(name, fn) { (this._listeners[name] ||= []).push(fn); }
  dispatch(name, evt = {}) {
    for (const fn of (this._listeners[name] || [])) fn(evt);
    if (name === 'click' && typeof this.onclick === 'function') this.onclick(evt);
  }
  appendChild(child) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child, ref) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    if (!ref) { this.children.push(child); return child; }
    const idx = this.children.indexOf(ref);
    if (idx === -1) this.children.push(child);
    else this.children.splice(idx, 0, child);
    return child;
  }
  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx >= 0) { this.children.splice(idx, 1); child.parentNode = null; }
    return child;
  }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentNode = null;
    this.children = [];
    this._text = '';
    for (const n of nodes) this.appendChild(n);
  }
  matches(sel) {
    if (sel.startsWith('.')) {
      const cls = sel.slice(1);
      return this.className.split(/\s+/).includes(cls) || this.classList.contains(cls);
    }
    if (sel.startsWith('#')) return this.id === sel.slice(1);
    const attrEq = /^\[([^=\]]+)="([^"]*)"\]$/.exec(sel);
    if (attrEq) return this.getAttribute(attrEq[1]) === attrEq[2];
    const attrHas = /^\[([^=\]]+)\]$/.exec(sel);
    if (attrHas) return this.getAttribute(attrHas[1]) !== null;
    return this.tagName.toLowerCase() === sel.toLowerCase();
  }
  querySelectorAll(sel) {
    const parts = sel.trim().split(/\s+/);
    let current = [this];
    for (const part of parts) {
      const next = [];
      const seen = new Set();
      for (const root of current) {
        const walk = node => {
          for (const c of node.children) {
            if (c.matches(part) && !seen.has(c)) { seen.add(c); next.push(c); }
            walk(c);
          }
        };
        walk(root);
      }
      current = next;
    }
    return current;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

const body = new FakeElement('body');
const host = new FakeElement('div');
host.id = 'game-export-preview';
body.appendChild(host);

const docListeners = {};
const document = {
  readyState: 'loading',
  body,
  createElement(tag) { return new FakeElement(tag); },
  getElementById(id) { return body.querySelector('#' + id); },
  addEventListener(name, fn) { (docListeners[name] ||= []).push(fn); },
};

let timerSeq = 1;
const activeIntervals = new Map();
const sandbox = {
  document,
  window: {},
  setInterval(fn, ms) {
    const id = timerSeq++;
    activeIntervals.set(id, { fn, ms });
    return id;
  },
  clearInterval(id) {
    activeIntervals.delete(id);
  },
};
sandbox.window = sandbox;

vm.runInNewContext(fs.readFileSync('web/js/replay-player.js', 'utf8'), sandbox);
const api = sandbox.ArenaReplayPlayer;
assert.ok(api, 'ArenaReplayPlayer should be attached to window');

// Simulate arena.js declaring renderGameExportPreview before DOMContentLoaded
let closeBtnRef = null;
sandbox.renderGameExportPreview = function(target, data) {
  target.hidden = false;
  target.replaceChildren();
  const header = document.createElement('div');
  header.className = 'game-export-header';
  const actions = document.createElement('div');
  actions.className = 'game-export-actions';
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.textContent = 'Zamknij';
  closeBtn.onclick = () => { target.replaceChildren(); target.hidden = true; };
  closeBtnRef = closeBtn;
  actions.appendChild(closeBtn);
  header.appendChild(actions);
  const pre = document.createElement('pre');
  pre.className = 'game-export-pgn';
  pre.textContent = data.pgn || '';
  target.appendChild(header);
  target.appendChild(pre);
};

(docListeners.DOMContentLoaded || []).forEach(fn => fn());

// Render game with UCI moves + XSS payload in SAN/PGN metadata
sandbox.renderGameExportPreview(host, {
  id: 77,
  pgn: '[Event "<script>alert(1)</script>"]\n\n1. e4 e5 2. Nf3 1-0',
  move_telemetry: [
    { ply: 1, color: 'white', san: 'e4', uci: 'e2e4' },
    { ply: 2, color: 'black', san: '<img src=x onerror=alert(1)>', uci: 'e7e5' },
    { ply: 3, color: 'white', san: 'Nf3', uci: 'g1f3' },
  ],
});

const player = host.querySelector('.replay-player');
assert.ok(player, 'Replay player should mount automatically in renderGameExportPreview');
assert.equal(player.querySelector('[data-replay-counter]').textContent, '0 / 3');
assert.equal(player.querySelector('[data-replay-board]').children.length, 64);
assert.equal(player.querySelector('[data-replay-fen]').textContent, api.START_FEN);

// Verify all speed options (0.5x - 4x)
const speedSelect = player.querySelector('[data-replay-speed]');
assert.deepEqual(speedSelect.children.map(o => o.value), ['0.5', '1', '2', '4']);
assert.deepEqual(speedSelect.children.map(o => o.textContent), ['0.5×', '1×', '2×', '4×']);

// Step forward with Next button and check FEN update
const btnNext = player.querySelector('[data-replay-action="next"]');
const btnPrev = player.querySelector('[data-replay-action="prev"]');
const btnToggle = player.querySelector('[data-replay-action="toggle"]');
const btnLast = player.querySelector('[data-replay-action="last"]');
const btnFirst = player.querySelector('[data-replay-action="first"]');
const scrubber = player.querySelector('[data-replay-scrubber]');

btnNext.dispatch('click');
assert.equal(player.querySelector('[data-replay-counter]').textContent, '1 / 3');
assert.ok(player.querySelector('[data-replay-fen]').textContent.includes('4P3'), 'e2e4 should move white pawn to e4');

// Scrub to ply 2 (contains XSS payload in SAN) -> safe textContent, no injected elements
scrubber.value = '2';
scrubber.dispatch('input');
assert.equal(player.querySelector('[data-replay-counter]').textContent, '2 / 3');
assert.ok(player.querySelector('[data-replay-move]').textContent.includes('<img src=x onerror=alert(1)>'));
assert.equal(player.querySelectorAll('img').length, 0);
assert.equal(player.querySelectorAll('script').length, 0);
assert.equal(player.querySelectorAll('svg').length, 0);

// Speed change via <select> + Play -> auto-stop at ply 3
btnFirst.dispatch('click');
assert.equal(player.querySelector('[data-replay-counter]').textContent, '0 / 3');
speedSelect.value = '2';
speedSelect.dispatch('change');
btnToggle.dispatch('click');
assert.equal(btnToggle.textContent, 'Pauza');
assert.equal(activeIntervals.size, 1);
assert.equal(Array.from(activeIntervals.values())[0].ms, 500);

// Tick 3 times to reach end
for (let i = 0; i < 3; i += 1) {
  for (const [id, entry] of Array.from(activeIntervals.entries())) {
    if (activeIntervals.has(id)) entry.fn();
  }
}
assert.equal(player.querySelector('[data-replay-counter]').textContent, '3 / 3');
assert.equal(btnToggle.textContent, 'Odtwarzaj');
assert.equal(activeIntervals.size, 0);

// Prev & Last buttons
btnPrev.dispatch('click');
assert.equal(player.querySelector('[data-replay-counter]').textContent, '2 / 3');
btnLast.dispatch('click');
assert.equal(player.querySelector('[data-replay-counter]').textContent, '3 / 3');

// Switching game destroys active timer cleanly
btnFirst.dispatch('click');
btnToggle.dispatch('click');
assert.equal(activeIntervals.size, 1);
sandbox.renderGameExportPreview(host, {
  id: 78,
  pgn: '1. d4 d5 1/2-1/2',
});
assert.equal(activeIntervals.size, 0, 'Switching game must clear previous replay timer');
assert.equal(host.querySelector('[data-replay-counter]').textContent, '0 / 2');

// SAN-only PGN advances FEN accurately
host.querySelector('[data-replay-action="next"]').dispatch('click');
assert.ok(host.querySelector('[data-replay-fen]').textContent.includes('3P4'), 'SAN d4 should move white pawn to d4');

// Closing preview stops active timer cleanly
host.querySelector('[data-replay-action="toggle"]').dispatch('click');
assert.equal(activeIntervals.size, 1);
closeBtnRef.dispatch('click');
assert.equal(host.hidden, true);
assert.equal(activeIntervals.size, 0, 'Closing preview must clear replay timer');
""")


if __name__ == "__main__":
    unittest.main()
