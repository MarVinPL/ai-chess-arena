"""Regression and contract tests for Issue #658: Per-move telemetry inspector."""
import io
import json
import pathlib
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

import web_panel_assets
import web_panel_read_api


ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/move-telemetry.js"
CSS_PATH = ROOT / "web/css/move-telemetry.css"
JS = JS_PATH.read_text(encoding="utf-8")
CSS = CSS_PATH.read_text(encoding="utf-8")
ASSETS = (ROOT / "web_panel_assets.py").read_text(encoding="utf-8")


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.headers = {}
        self.wfile = io.BytesIO()
        self.error_code = None
        self.json_payload = None

    def send_response(self, code):
        self.status = code

    def send_header(self, name, value):
        self.headers[name] = value

    def end_headers(self):
        pass

    def send_error(self, code, _msg=""):
        self.error_code = code

    def send_json(self, payload, status=200):
        self.status = status
        self.json_payload = payload


class PanelMoveTelemetryTests(unittest.TestCase):
    def test_assets_allowlisted_and_served_with_security_headers(self):
        self.assertIn("'/assets/move-telemetry.css':", ASSETS)
        self.assertIn("'/assets/move-telemetry.js':", ASSETS)
        for url_path, file_path, content_type in (
            ("/assets/move-telemetry.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/move-telemetry.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            handler = _FakeHandler()
            web_panel_assets.send_panel_asset(handler, ROOT, url_path)
            self.assertEqual(handler.status, 200, url_path)
            self.assertEqual(handler.headers["Content-Type"], content_type)
            self.assertEqual(handler.headers["Cache-Control"], "no-store")
            self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(handler.wfile.getvalue(), file_path.read_bytes())

    def test_html_includes_move_telemetry_before_arena_and_preserves_closing_tags(self):
        head = HTML.split("</head>", 1)[0]
        self.assertIn('<link rel="stylesheet" href="/assets/move-telemetry.css">', head)
        self.assertIn('<script src="/assets/move-telemetry.js"></script>', HTML)
        self.assertLess(HTML.index("/assets/move-telemetry.js"), HTML.index("/assets/arena.js"))
        self.assertTrue(HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>'))

    def test_css_and_js_security_contracts(self):
        for selector in (
            ".move-telemetry-list",
            ".move-telemetry-list--replay",
            ".move-telemetry-item",
            ".move-telemetry-item:focus-visible",
            ".move-telemetry-inspector",
            ".move-telemetry-grid",
            ".move-telemetry-replay",
            "@media (max-width: 640px)",
        ):
            self.assertIn(selector, CSS)
        self.assertNotIn("innerHTML", JS)
        self.assertNotIn("outerHTML", JS)
        self.assertNotIn("insertAdjacentHTML", JS)

    def test_e2e_allowlists_include_move_telemetry(self):
        e2e_dir = ROOT / "tests/e2e"
        matched = 0
        for path in sorted(e2e_dir.glob("*.cjs")):
            content = path.read_text(encoding="utf-8")
            if "kiosk-mode" in content:
                matched += 1
                self.assertIn("move-telemetry", content, f"{path.name} missing move-telemetry allowlist")
        self.assertGreaterEqual(matched, 8)

    def test_read_api_live_and_game_detail_expose_optional_move_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = pathlib.Path(tmp) / "arena.db"
            with sqlite3.connect(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE games(
                        id INTEGER PRIMARY KEY, started_at TEXT, ended_at TEXT,
                        white_model TEXT, black_model TEXT, result TEXT, pgn TEXT,
                        move_count INTEGER, illegal_attempts INTEGER, avg_move_seconds REAL,
                        tournament_id INTEGER, pairing_id INTEGER,
                        adjudication_status TEXT, adjudication_json TEXT,
                        inference_metadata_json TEXT, failure_reason TEXT,
                        failure_fen TEXT, failure_color TEXT, failure_side_to_move TEXT, failure_model_id INTEGER,
                        move_times_json TEXT
                    );
                    """
                )
                rich_moves = [
                    {
                        "ply": 1,
                        "color": "white",
                        "model": "Alpha-7B",
                        "worker_id": "android-pixel-1",
                        "san": "e4",
                        "uci": "e2e4",
                        "seconds": 1.25,
                        "budget_observations": [
                            {"attempt": 1, "valid_move": False, "completion_tokens": 12},
                            {"attempt": 2, "valid_move": True, "completion_tokens": 18},
                        ],
                    },
                    {
                        "ply": 2,
                        "color": "black",
                        "model": "Beta-7B",
                        "uci": "e7e5",
                        "seconds": 0.5,
                        "arbiter_intervention": True,
                        "arbiter_signal": {"type": "piece_cycle", "reason": "repeated shuttle"},
                        "arbiter_response": "e7e5",
                    },
                ]
                conn.execute(
                    """INSERT INTO games VALUES (
                        1,'2026-12-15T07:00:00Z','2026-12-15T07:02:00Z','Alpha-7B','Beta-7B','1-0',
                        '[Event "Demo"]\n\n1. e4 e5 2. Nf3 1-0',3,1,0.85,5,9,'not_applicable','{}',
                        ?,NULL,NULL,NULL,NULL,NULL,?
                    )""",
                    (json.dumps(rich_moves), json.dumps([1.25, 0.5, 0.8])),
                )
                # Legacy game with empty metadata and PGN only.
                conn.execute(
                    """INSERT INTO games VALUES (
                        2,'2026-12-10T00:00:00Z','2026-12-10T00:01:00Z','OldWhite','OldBlack','0-1',
                        '[Event "Legacy"]\n\n1. d4 d5 0-1',2,0,0.6,NULL,NULL,'not_applicable','{}',
                        '{}',NULL,NULL,NULL,NULL,NULL,'[0.4, 0.8]'
                    )"""
                )

            live_snapshot = {
                "stage": "move_played",
                "pairing_id": 9,
                "white": "Alpha-7B",
                "black": "Beta-7B",
                "worker_id": "phone-01",
                "moves": [
                    {
                        "ply": 1,
                        "color": "white",
                        "model": "Alpha-7B",
                        "san": "e4",
                        "uci": "e2e4",
                        "seconds": 0.4,
                        "move_override_reason": "timeout_fallback",
                        "tokens_per_second": 24.5,
                        "illegal_attempts": 2,
                    }
                ],
                "events": [],
            }

            def dispatch(path):
                h = _FakeHandler()
                web_panel_read_api.dispatch_panel_read(
                    h, path, path, "tester",
                    DB=str(db_path), lock=None, state=lambda: {}, get_live=lambda: live_snapshot,
                    search_hf_models=lambda q: [], _read_tournament_events=lambda: [],
                    _event_journal=lambda q: {}, tournament_preflight=lambda tid: {},
                )
                return h

            # /api/live preserves existing keys and adds normalized move_telemetry.
            res_live = dispatch("/api/live")
            self.assertEqual(res_live.status, 200)
            self.assertEqual(res_live.json_payload["stage"], "move_played")
            self.assertEqual(len(res_live.json_payload["move_telemetry"]), 1)
            m0 = res_live.json_payload["move_telemetry"][0]
            self.assertEqual(m0["ply"], 1)
            self.assertEqual(m0["response_ms"], 400)
            self.assertEqual(m0["illegal_attempts"], 2)
            self.assertEqual(m0["total_attempts"], 3)
            self.assertEqual(m0["tokens_per_second"], 24.5)
            self.assertEqual(m0["fallback_reason"], "timeout_fallback")
            self.assertEqual(m0["worker"], "phone-01")
            # Original live_snapshot dict was not mutated in-place.
            self.assertNotIn("move_telemetry", live_snapshot)

            # /api/games/1 exposes move_telemetry with derived tok/s, retries, arbiter fallback, and trailing PGN ply.
            res_g1 = dispatch("/api/games/1")
            self.assertEqual(res_g1.status, 200)
            self.assertEqual(len(res_g1.json_payload["arbiter_events"]), 1)
            mt1 = res_g1.json_payload["move_telemetry"]
            self.assertEqual(len(mt1), 3)
            self.assertEqual(mt1[0]["response_ms"], 1250)
            self.assertEqual(mt1[0]["illegal_attempts"], 1)
            self.assertEqual(mt1[0]["total_attempts"], 2)
            self.assertEqual(mt1[0]["tokens_per_second"], 24.0)
            self.assertEqual(mt1[0]["worker"], "android-pixel-1")
            self.assertIsNone(mt1[0]["fallback_reason"])
            self.assertEqual(mt1[1]["san"], "e5")
            self.assertEqual(mt1[1]["response_ms"], 500)
            self.assertIsNone(mt1[1]["tokens_per_second"])
            self.assertEqual(mt1[1]["fallback_reason"], "arbiter: piece_cycle — repeated shuttle")
            self.assertEqual(mt1[2]["ply"], 3)
            self.assertEqual(mt1[2]["san"], "Nf3")
            self.assertEqual(mt1[2]["response_ms"], 800)
            self.assertIsNone(mt1[2]["illegal_attempts"])

            # /api/games/2 legacy game derives plies from PGN and move_times_json cleanly.
            res_g2 = dispatch("/api/games/2")
            self.assertEqual(res_g2.status, 200)
            mt2 = res_g2.json_payload["move_telemetry"]
            self.assertEqual([m["san"] for m in mt2], ["d4", "d5"])
            self.assertEqual([m["response_ms"] for m in mt2], [400, 800])
            self.assertEqual([m["model"] for m in mt2], ["OldWhite", "OldBlack"])
            self.assertIsNone(mt2[0]["tokens_per_second"])
            self.assertIsNone(mt2[0]["fallback_reason"])

    def test_js_syntax_with_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_js_extraction_formatting_live_replay_keyboard_and_xss_safety(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function makeClassList(el) {
  const set = new Set();
  return {
    add(c) { set.add(c); el._classes = set; },
    remove(c) { set.delete(c); el._classes = set; },
    contains(c) { return set.has(c); }
  };
}

class FakeElement {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.id = '';
    this.className = '';
    this.type = '';
    this.attrs = {};
    this.dataset = {};
    this.hidden = false;
    this.children = [];
    this.parentNode = null;
    this.focused = false;
    this._text = '';
    this.classList = makeClassList(this);
  }
  get textContent() {
    if (this.children.length) {
      return this.children.map(c => c.textContent).join('');
    }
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
  appendChild(child) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  append(...nodes) { for (const n of nodes) this.appendChild(n); }
  insertBefore(child, ref) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    if (!ref) {
      this.children.push(child);
      return child;
    }
    const idx = this.children.indexOf(ref);
    if (idx === -1) this.children.push(child);
    else this.children.splice(idx, 0, child);
    return child;
  }
  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx >= 0) {
      this.children.splice(idx, 1);
      child.parentNode = null;
    }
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
  closest(sel) {
    let cur = this;
    while (cur) {
      if (cur.matches(sel)) return cur;
      cur = cur.parentNode;
    }
    return null;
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
            if (c.matches(part) && !seen.has(c)) {
              seen.add(c);
              next.push(c);
            }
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
  focus() { this.focused = true; }
}

const body = new FakeElement('body');
const aside = new FakeElement('aside');
const movesHost = new FakeElement('div');
movesHost.id = 'moves';
aside.appendChild(movesHost);
const exportPreview = new FakeElement('div');
exportPreview.id = 'game-export-preview';
body.append(aside, exportPreview);

const listeners = {};
const document = {
  readyState: 'loading',
  body,
  createElement(tag) { return new FakeElement(tag); },
  getElementById(id) {
    return body.querySelector('#' + id);
  },
  addEventListener(name, fn) { (listeners[name] ||= []).push(fn); }
};

let fetchCalls = 0;
const window = {
  location: { origin: 'http://arena.test' },
  fetch(url) {
    fetchCalls += 1;
    const payload = url.includes('/api/live')
      ? {
          pairing_id: 7,
          white: 'LiveWhite',
          black: 'LiveBlack',
          worker_id: 'worker-live-1',
          moves: [{ ply: 1, color: 'white', san: 'e4', uci: 'e2e4', seconds: 0.35, illegal_attempts: 0, tokens_per_second: 19.2 }]
        }
      : { moves: [] };
    const makeRes = () => ({
      ok: true,
      clone: () => makeRes(),
      json: () => Promise.resolve(payload),
    });
    return Promise.resolve(makeRes());
  }
};

const timers = [];
const sandbox = {
  document,
  window,
  URL,
  setTimeout(fn) { timers.push(fn); return timers.length; },
};

vm.runInNewContext(fs.readFileSync('web/js/move-telemetry.js', 'utf8'), sandbox);

const api = window.ArenaMoveTelemetry;
assert.ok(api, 'ArenaMoveTelemetry should be exposed on window');

// 1. Extraction & formatting with rich record
const rich = api.extractMoveTelemetry({
  ply: 3,
  color: 'white',
  model: 'Qwen-7B',
  worker_id: 'pixel-9',
  san: 'Nf3',
  uci: 'g1f3',
  seconds: 1.5,
  budget_observations: [
    { attempt: 1, valid_move: false, completion_tokens: 10 },
    { attempt: 2, valid_move: true, completion_tokens: 20 },
  ],
  move_override_reason: 'retry_limit_fallback',
}, 2);
const richView = api.formatTelemetryView(rich);
assert.strictEqual(rich.responseMs, 1500);
assert.strictEqual(rich.illegalAttempts, 1);
assert.strictEqual(rich.totalAttempts, 2);
assert.strictEqual(Math.round(rich.tokensPerSecond), 20);
assert.strictEqual(richView.plyLabel, '#3 (2.)');
assert.strictEqual(richView.sanUci, 'Nf3 (g1f3)');
assert.strictEqual(richView.colorLabel, 'Białe');
assert.strictEqual(richView.modelLabel, 'Qwen-7B');
assert.strictEqual(richView.workerLabel, 'pixel-9');
assert.strictEqual(richView.responseMsLabel, '1500 ms');
assert.strictEqual(richView.retriesLabel, '1 (próby: 2)');
assert.strictEqual(richView.tokensPerSecondLabel, '20.0 tok/s');
assert.strictEqual(richView.fallbackLabel, 'retry_limit_fallback');

// 2. Sparse legacy record uses clean fallbacks ('—' and 'brak')
const sparse = api.extractMoveTelemetry({ san: 'e4' }, 0);
const sparseView = api.formatTelemetryView(sparse);
assert.strictEqual(sparseView.sanUci, 'e4');
assert.strictEqual(sparseView.colorLabel, '—');
assert.strictEqual(sparseView.modelLabel, '—');
assert.strictEqual(sparseView.workerLabel, '—');
assert.strictEqual(sparseView.responseMsLabel, '—');
assert.strictEqual(sparseView.retriesLabel, '—');
assert.strictEqual(sparseView.tokensPerSecondLabel, '—');
assert.strictEqual(sparseView.fallbackLabel, 'brak');

// 3. Simulate arena.js declaring renderGameExportPreview before DOMContentLoaded
window.renderGameExportPreview = function(host, data) {
  host.hidden = false;
  host.replaceChildren();
  const pre = document.createElement('pre');
  pre.className = 'game-export-pgn';
  pre.textContent = data.pgn || '';
  host.appendChild(pre);
};
(listeners.DOMContentLoaded || []).forEach(fn => fn());

// 4. Live view: render moves, click opens inspector, polling preserves selection, Escape closes & restores focus
api.renderLiveMoves(movesHost, [
  { ply: 1, color: 'white', model: 'Alpha', san: 'e4', uci: 'e2e4', seconds: 0.42, illegal_attempts: 0, tokens_per_second: 16.4 },
  { ply: 2, color: 'black', model: '<img src=x onerror=alert(1)>', worker_id: '<script>evil()</script>', san: 'e5', uci: 'e7e5', seconds: 0.9, retries: 2, fallback_reason: '"><svg onload=alert(1)>' },
]);
const liveButtons = movesHost.querySelectorAll('[data-telemetry-move]');
assert.strictEqual(liveButtons.length, 2);

const liveInspector = document.getElementById('move-telemetry-live-inspector');
assert.ok(liveInspector, 'Live inspector element should be created');
assert.strictEqual(liveInspector.hidden, true);

// Click second move (with XSS payloads)
listeners.click.forEach(fn => fn({ target: liveButtons[1], preventDefault() {} }));
assert.strictEqual(liveInspector.hidden, false);
assert.strictEqual(liveButtons[1].getAttribute('aria-pressed'), 'true');
assert.strictEqual(liveInspector.querySelector('[data-telemetry-field="model"] dd').textContent, '<img src=x onerror=alert(1)>');
assert.strictEqual(liveInspector.querySelector('[data-telemetry-field="worker"] dd').textContent, '<script>evil()</script>');
assert.strictEqual(liveInspector.querySelector('[data-telemetry-field="fallback"] dd').textContent, '"><svg onload=alert(1)>');
assert.strictEqual(liveInspector.querySelectorAll('script').length, 0);
assert.strictEqual(liveInspector.querySelectorAll('img').length, 0);
assert.strictEqual(liveInspector.querySelectorAll('svg').length, 0);

// Live polling with a 3rd move appended preserves open inspector on move index 1
api.renderLiveMoves(movesHost, [
  { ply: 1, color: 'white', model: 'Alpha', san: 'e4', uci: 'e2e4', seconds: 0.42, illegal_attempts: 0 },
  { ply: 2, color: 'black', model: 'Beta', san: 'e5', uci: 'e7e5', seconds: 0.9, retries: 2 },
  { ply: 3, color: 'white', model: 'Alpha', san: 'Nf3', uci: 'g1f3', seconds: 0.3, illegal_attempts: 0 },
]);
assert.strictEqual(liveInspector.hidden, false);
assert.strictEqual(api.getState('live').selectedIndex, 1);

// Close via Escape restores focus to trigger move button
const currentBtn1 = movesHost.querySelectorAll('[data-telemetry-move]')[1];
currentBtn1.focused = false;
listeners.keydown.forEach(fn => fn({ key: 'Escape', preventDefault() {}, stopPropagation() {} }));
assert.strictEqual(liveInspector.hidden, true);
assert.strictEqual(currentBtn1.focused, true);

// Keyboard Enter opens move 0, Space toggles it closed
const currentBtn0 = movesHost.querySelectorAll('[data-telemetry-move]')[0];
listeners.keydown.forEach(fn => fn({ key: 'Enter', target: currentBtn0, preventDefault() {} }));
assert.strictEqual(liveInspector.hidden, false);
assert.strictEqual(api.getState('live').selectedIndex, 0);
listeners.keydown.forEach(fn => fn({ key: ' ', target: currentBtn0, preventDefault() {} }));
assert.strictEqual(liveInspector.hidden, true);

// 5. Replay view via wrapped renderGameExportPreview (including legacy PGN-only fallback + close button)
window.renderGameExportPreview(exportPreview, {
  id: 42,
  white_model: 'WhiteBot',
  black_model: 'BlackBot',
  pgn: '[Event "Replay"]\n\n1. d4 { 0.50s } d5 2. c4 1-0',
  move_times_json: '[0.5, 0.75]',
});
const replaySection = exportPreview.querySelector('.move-telemetry-replay');
assert.ok(replaySection, 'Replay telemetry section should be inserted into export preview');
assert.strictEqual(exportPreview.children[0], replaySection, 'Replay section should appear before PGN <pre>');
const replayBtns = replaySection.querySelectorAll('[data-telemetry-move]');
assert.strictEqual(replayBtns.length, 3);
listeners.click.forEach(fn => fn({ target: replayBtns[1], preventDefault() {} }));
const replayInspector = replaySection.querySelector('.move-telemetry-inspector');
assert.strictEqual(replayInspector.hidden, false);
assert.strictEqual(replayInspector.querySelector('[data-telemetry-field="move"] dd').textContent, 'd5');
assert.strictEqual(replayInspector.querySelector('[data-telemetry-field="model"] dd').textContent, 'BlackBot');
assert.strictEqual(replayInspector.querySelector('[data-telemetry-field="response-ms"] dd').textContent, '750 ms');
assert.strictEqual(replayInspector.querySelector('[data-telemetry-field="fallback"] dd').textContent, 'brak');

// Click close button inside replay inspector
replayBtns[1].focused = false;
const closeBtn = replayInspector.querySelector('[data-telemetry-close]');
listeners.click.forEach(fn => fn({ target: closeBtn, preventDefault() {} }));
assert.strictEqual(replayInspector.hidden, true);
assert.strictEqual(replayBtns[1].focused, true);

// 6. Passive fetch observer updates live moves without disturbing caller
api.reset();
window.fetch('/api/live').then(r => r.json()).then(async data => {
  assert.strictEqual(data.pairing_id, 7);
  await Promise.resolve();
  await Promise.resolve();
  // Drain scheduled sync timer
  while (timers.length) timers.shift()();
  assert.strictEqual(fetchCalls, 1);
  assert.strictEqual(movesHost.querySelectorAll('[data-telemetry-move]').length, 1);
  assert.strictEqual(api.getState('live').moveCount, 1);
}).catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
