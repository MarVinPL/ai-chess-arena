"""Regression tests for Issue #659: Client-side operational alerts in the Web Panel."""
import io
import pathlib
import shutil
import subprocess
import unittest

import web_panel_assets

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/panel-alerts.js"
CSS_PATH = ROOT / "web/css/panel-alerts.css"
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


class PanelAlertsTests(unittest.TestCase):
    def test_assets_allowlisted_and_served_with_security_headers(self):
        self.assertIn("'/assets/panel-alerts.css':", ASSETS)
        self.assertIn("'/assets/panel-alerts.js':", ASSETS)
        for url_path, file_path, content_type in (
            ("/assets/panel-alerts.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/panel-alerts.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            handler = _FakeHandler()
            web_panel_assets.send_panel_asset(handler, ROOT, url_path)
            self.assertEqual(handler.status, 200, url_path)
            self.assertEqual(handler.headers["Content-Type"], content_type)
            self.assertEqual(handler.headers["Cache-Control"], "no-store")
            self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(handler.wfile.getvalue(), file_path.read_bytes())

    def test_html_hooks_order_and_accessibility_attributes(self):
        self.assertIn('href="/assets/panel-alerts.css"', HTML)
        self.assertIn('src="/assets/panel-alerts.js"', HTML)
        self.assertLess(HTML.index("/assets/panel-alerts.css"), HTML.index("</head>"))
        self.assertLess(HTML.index("/assets/panel-alerts.js"), HTML.index("/assets/arena.js"))
        self.assertTrue(HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>'))
        for element_id in (
            "panel-alerts",
            "panel-alerts-count",
            "panel-alerts-status",
            "panel-alerts-toggle",
            "panel-alerts-mute",
            "panel-alerts-clear",
            "panel-alerts-list",
        ):
            self.assertEqual(HTML.count(f'id="{element_id}"'), 1, element_id)
        self.assertIn('id="panel-alerts-status" class="panel-alerts__status" role="status" aria-live="polite"', HTML)
        self.assertIn('aria-pressed="false"', HTML)
        self.assertIn('aria-expanded="false"', HTML)

    def test_e2e_allowlists_include_panel_alerts(self):
        e2e_files = (
            "tests/e2e/panel-interaction.cjs",
            "tests/e2e/panel-reflow.cjs",
            "tests/e2e/piece-inventory.cjs",
            "tests/e2e/piece-styles.cjs",
            "tests/e2e/tournament-control.cjs",
            "tests/e2e/tournament-events.cjs",
            "tests/e2e/tournament-statistics.cjs",
            "tests/e2e/visual-preview.cjs",
        )
        for rel_path in e2e_files:
            content = (ROOT / rel_path).read_text(encoding="utf-8")
            self.assertIn("panel-alerts", content, rel_path)

    def test_css_and_no_unsafe_dom_html_sinks(self):
        for selector in (
            ".panel-alerts",
            ".panel-alerts__item--error",
            ".panel-alerts__item--warning",
            ".panel-alerts__item--success",
            ".panel-alerts__btn:focus-visible",
            "body.kiosk-mode #panel-alerts",
            "min-height: 44px",
        ):
            self.assertIn(selector, CSS)
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(forbidden, JS)

    def test_js_syntax_with_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_js_transition_engine_all_three_alert_types_and_dedupe(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const assert = require('assert');
const alertsMod = require('./web/js/panel-alerts.js');

assert.strictEqual(alertsMod.DEFAULT_ERROR_STREAK_THRESHOLD, 3);
assert.strictEqual(typeof alertsMod.createAlertMonitor, 'function');

// 1. Worker disconnects: online/busy/idle/ready -> offline/disconnected or disappeared
{
  const mon = alertsMod.createAlertMonitor();
  // Already-offline worker on initial load must NOT alert
  assert.deepStrictEqual(mon.ingestWorkers({
    workers: [
      { worker_id: 'w-old', presence: 'offline' },
      { worker_id: 'w-1', presence: 'online', readiness: { status: 'ready' } },
      { worker_id: 'w-2', status: 'busy', name: 'Pixel-7' },
      { worker_id: 'w-3', status: 'idle' }
    ]
  }, 1000), []);

  // w-1 transitions online -> stale -> offline; w-2 transitions busy -> disconnected; w-3 disappears
  assert.deepStrictEqual(mon.ingestWorkers({
    workers: [
      { worker_id: 'w-old', presence: 'offline' },
      { worker_id: 'w-1', presence: 'stale' },
      { worker_id: 'w-2', status: 'busy', name: 'Pixel-7' },
      { worker_id: 'w-3', status: 'ready' }
    ]
  }, 2000), []);

  const fired = mon.ingestWorkers({
    workers: [
      { worker_id: 'w-old', presence: 'offline' },
      { worker_id: 'w-1', presence: 'offline' },
      { worker_id: 'w-2', status: 'disconnected', name: 'Pixel-7' }
    ]
  }, 3000);
  assert.strictEqual(fired.length, 3);
  assert.ok(fired.every(a => a.type === 'worker_disconnect' && a.severity === 'error'));
  assert.ok(fired.some(a => a.meta.workerId === 'w-1' && a.meta.reason === 'status_change'));
  assert.ok(fired.some(a => a.meta.workerId === 'w-2' && a.title.includes('Pixel-7')));
  assert.ok(fired.some(a => a.meta.workerId === 'w-3' && a.meta.reason === 'disappeared'));

  // Repeated polls with same offline/missing state must NOT duplicate
  assert.deepStrictEqual(mon.ingestWorkers({
    workers: [
      { worker_id: 'w-old', presence: 'offline' },
      { worker_id: 'w-1', presence: 'offline' },
      { worker_id: 'w-2', status: 'disconnected', name: 'Pixel-7' }
    ]
  }, 4000), []);

  // Reconnect w-1 -> then disconnect again -> must alert once more
  assert.deepStrictEqual(mon.ingestWorkers({
    workers: [{ worker_id: 'w-1', presence: 'online' }]
  }, 5000), []);
  const firedAgain = mon.ingestWorkers({
    workers: [{ worker_id: 'w-1', presence: 'offline' }]
  }, 6000);
  assert.strictEqual(firedAgain.length, 1);
  assert.strictEqual(firedAgain[0].meta.workerId, 'w-1');
}

// 2. Error streaks: timeout / illegal / fallback with deduplication & reset
{
  const mon = alertsMod.createAlertMonitor({ errorStreakThreshold: 3 });

  // Only 2 consecutive errors -> no alert
  assert.deepStrictEqual(mon.ingestLive({
    pairing_id: 9,
    model: 'Qwen2.5',
    events: [
      { event_id: 'e1', at: '2026-12-15T08:00:01Z', stage: 'retrying', message: 'timeout waiting for model' },
      { event_id: 'e2', at: '2026-12-15T08:00:02Z', stage: 'retrying', message: 'Nielegalny ruch e2e5' }
    ]
  }, 1000), []);

  // 3rd consecutive error (server.py newest-first order + neutral 'generating' in between) -> 1 alert
  const streak1 = mon.ingestLive({
    pairing_id: 9,
    model: 'Qwen2.5',
    events: [
      { event_id: 'e3', at: '2026-12-15T08:00:04Z', stage: 'retrying', message: 'fallback move selected' },
      { event_id: 'g1', at: '2026-12-15T08:00:03Z', stage: 'generating', message: 'Oczekiwanie na odpowiedź' },
      { event_id: 'e2', at: '2026-12-15T08:00:02Z', stage: 'retrying', message: 'Nielegalny ruch e2e5' },
      { event_id: 'e1', at: '2026-12-15T08:00:01Z', stage: 'retrying', message: 'timeout waiting for model' }
    ]
  }, 2000);
  assert.strictEqual(streak1.length, 1);
  assert.strictEqual(streak1[0].type, 'error_streak');
  assert.strictEqual(streak1[0].severity, 'warning');
  assert.strictEqual(streak1[0].meta.count, 3);
  assert.ok(streak1[0].detail.includes('Qwen2.5'));

  // Polling same events or extending the SAME streak to 4 errors must NOT duplicate
  assert.deepStrictEqual(mon.ingestLive({
    pairing_id: 9,
    model: 'Qwen2.5',
    events: [
      { event_id: 'e4', at: '2026-12-15T08:00:05Z', stage: 'retrying', message: 'timeout again' },
      { event_id: 'e3', at: '2026-12-15T08:00:04Z', stage: 'retrying', message: 'fallback move selected' },
      { event_id: 'e2', at: '2026-12-15T08:00:02Z', stage: 'retrying', message: 'Nielegalny ruch e2e5' },
      { event_id: 'e1', at: '2026-12-15T08:00:01Z', stage: 'retrying', message: 'timeout waiting for model' }
    ]
  }, 3000), []);

  // Legal move resets streak; a NEW streak of 3 errors fires a NEW alert
  const streak2 = mon.ingestLive({
    pairing_id: 9,
    model: 'Qwen2.5',
    events: [
      { event_id: 'e7', at: '2026-12-15T08:00:09Z', type: 'illegal_uci', message: 'illegal' },
      { event_id: 'e6', at: '2026-12-15T08:00:08Z', type: 'timeout', message: 'timeout' },
      { event_id: 'e5', at: '2026-12-15T08:00:07Z', type: 'fallback', message: 'fallback' },
      { event_id: 'ok1', at: '2026-12-15T08:00:06Z', stage: 'move_played', message: 'Ruch 5: e4' },
      { event_id: 'e4', at: '2026-12-15T08:00:05Z', stage: 'retrying', message: 'timeout again' }
    ]
  }, 4000);
  assert.strictEqual(streak2.length, 1);
  assert.strictEqual(streak2[0].type, 'error_streak');

  // Custom threshold (2) on consecutive fallback moves
  const mon2 = alertsMod.createAlertMonitor({ errorStreakThreshold: 2 });
  const moveStreak = mon2.ingestLive({
    game_id: 42,
    moves: [
      { ply: 1, san: 'e4' },
      { ply: 2, san: 'e5', fallback: true },
      { ply: 3, san: 'Nf3', timeout: true }
    ]
  }, 5000);
  assert.strictEqual(moveStreak.length, 1);
  assert.strictEqual(moveStreak[0].meta.count, 2);
}

// 3. Tournament completion: running/in_progress/queued -> completed/finished (with/without champion)
{
  const mon = alertsMod.createAlertMonitor();
  // Pre-existing completed tournament must NOT alert
  assert.deepStrictEqual(mon.ingestTournaments([
    { id: 1, name: 'Stary turniej', status: 'completed', champion: 'OldChamp' },
    { id: 2, name: 'Liga Wiosenna', status: 'running' },
    { id: 3, name: 'Puchar Szybki', status: 'queued' },
    { id: 4, name: 'Turniej Wstrzymany', status: 'in_progress' }
  ], 1000), []);

  const done = mon.ingestTournaments([
    { id: 1, name: 'Stary turniej', status: 'completed', champion: 'OldChamp' },
    { id: 2, name: 'Liga Wiosenna', status: 'completed', champion: { name: 'Qwen2.5 0.5B' } },
    { id: 3, name: 'Puchar Szybki', status: 'finished' },
    { id: 4, name: 'Turniej Wstrzymany', status: 'stopped' }
  ], 2000);
  assert.strictEqual(done.length, 2);
  const t2 = done.find(a => a.meta.tournamentId === '2');
  const t3 = done.find(a => a.meta.tournamentId === '3');
  assert.ok(t2 && t2.type === 'tournament_completed' && t2.severity === 'success');
  assert.ok(t2.title.includes('Liga Wiosenna'));
  assert.ok(t2.detail.includes('Qwen2.5 0.5B'));
  assert.ok(t3 && t3.type === 'tournament_completed');
  assert.strictEqual(t3.meta.champion, null);

  // Repeated completed poll must NOT duplicate
  assert.deepStrictEqual(mon.ingestTournaments([
    { id: 2, name: 'Liga Wiosenna', status: 'completed', champion: { name: 'Qwen2.5 0.5B' } },
    { id: 3, name: 'Puchar Szybki', status: 'finished' }
  ], 3000), []);
}

// 4. Mute, unmute, dismiss, clear
{
  const mon = alertsMod.createAlertMonitor();
  mon.ingestWorkers([{ worker_id: 'w1', status: 'online' }, { worker_id: 'w2', status: 'online' }], 1000);
  mon.setMuted(true);
  assert.strictEqual(mon.isMuted(), true);
  // Disconnect while muted is suppressed and updates baseline
  assert.deepStrictEqual(mon.ingestWorkers([{ worker_id: 'w1', status: 'offline' }, { worker_id: 'w2', status: 'online' }], 2000), []);
  assert.strictEqual(mon.getCount(), 0);

  mon.setMuted(false);
  assert.strictEqual(mon.isMuted(), false);
  // Still-offline w1 does NOT retroactively alert; new disconnect of w2 DOES alert
  const a1 = mon.ingestWorkers([{ worker_id: 'w1', status: 'offline' }, { worker_id: 'w2', status: 'offline' }], 3000);
  assert.strictEqual(a1.length, 1);
  assert.strictEqual(a1[0].meta.workerId, 'w2');

  // Add another alert and test single dismiss + clear
  mon.ingestTournaments([{ id: 9, name: 'Cup', status: 'running' }], 3100);
  const a2 = mon.ingestTournaments([{ id: 9, name: 'Cup', status: 'completed', champion: 'Llama' }], 3200);
  assert.strictEqual(mon.getCount(), 2);
  assert.strictEqual(mon.dismiss(a2[0].id), true);
  assert.strictEqual(mon.getCount(), 1);
  assert.strictEqual(mon.dismiss('non-existent'), false);
  assert.strictEqual(mon.clear(), 1);
  assert.strictEqual(mon.getCount(), 0);
}
"""
        result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_js_dom_ui_passive_fetch_and_xss_safety(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

class FakeElement {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.className = '';
    this.attrs = {};
    this.children = [];
    this.hidden = false;
    this.disabled = false;
    this.focused = false;
    this._text = '';
    this.innerHTMLUsed = false;
  }
  get textContent() { return this._text; }
  set textContent(v) { this._text = String(v); }
  set innerHTML(_v) { this.innerHTMLUsed = true; throw new Error('innerHTML is forbidden'); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  appendChild(el) { this.children.push(el); return el; }
  replaceChildren(...els) { this.children = [...els]; }
  focus() { this.focused = true; }
  closest(sel) {
    if (sel.startsWith('#')) return sel === '#' + this.id ? this : null;
    if (sel === '[data-alert-dismiss]') return 'data-alert-dismiss' in this.attrs ? this : null;
    return null;
  }
}

const byId = {
  'panel-alerts': new FakeElement('section', 'panel-alerts'),
  'panel-alerts-count': new FakeElement('span', 'panel-alerts-count'),
  'panel-alerts-status': new FakeElement('p', 'panel-alerts-status'),
  'panel-alerts-toggle': new FakeElement('button', 'panel-alerts-toggle'),
  'panel-alerts-mute': new FakeElement('button', 'panel-alerts-mute'),
  'panel-alerts-clear': new FakeElement('button', 'panel-alerts-clear'),
  'panel-alerts-list': new FakeElement('ul', 'panel-alerts-list')
};
byId['panel-alerts-clear'].disabled = true;
byId['panel-alerts-list'].hidden = true;

const listeners = {};
const document = {
  getElementById: id => byId[id] || null,
  createElement: tag => new FakeElement(tag),
  addEventListener: (name, fn) => { (listeners[name] ||= []).push(fn); }
};

const storage = new Map();
const localStorage = {
  getItem: k => (storage.has(k) ? storage.get(k) : null),
  setItem: (k, v) => { storage.set(k, String(v)); }
};

const fetchFixtures = {
  workers: { workers: [{ worker_id: 'w-xss', name: '<img src=x onerror=alert(1)>', presence: 'online' }] },
  tournaments: [{ id: 5, name: '<script>evil()</script>', status: 'running' }],
  live: { stage: 'idle', events: [] }
};
let cloneCount = 0;

function makeResponse(data, ok = true) {
  return {
    ok,
    status: ok ? 200 : 503,
    clone() {
      cloneCount += 1;
      return makeResponse(data, ok);
    },
    json() { return Promise.resolve(data); }
  };
}

const window = {
  location: { origin: 'http://arena.test' },
  localStorage,
  fetch(url) {
    if (url === '/api/remote-workers/registry') return Promise.resolve(makeResponse(fetchFixtures.workers));
    if (url === '/api/tournaments') return Promise.resolve(makeResponse(fetchFixtures.tournaments));
    if (url === '/api/live') return Promise.resolve(makeResponse(fetchFixtures.live));
    if (url === '/api/fail') return Promise.resolve(makeResponse({ error: 'down' }, false));
    return Promise.resolve(makeResponse([]));
  }
};

vm.runInNewContext(fs.readFileSync('web/js/panel-alerts.js', 'utf8'), {
  document, window, URL, Date
});

(async () => {
  assert.ok(window.ArenaPanelAlerts, 'window.ArenaPanelAlerts must be exposed');
  assert.strictEqual(byId['panel-alerts-count'].textContent, '0');
  assert.strictEqual(byId['panel-alerts-clear'].disabled, true);

  // Initial baseline fetch calls (caller still gets untouched JSON response!)
  const r1 = await window.fetch('/api/remote-workers/registry');
  const d1 = await r1.json();
  assert.strictEqual(d1.workers[0].worker_id, 'w-xss');
  const r2 = await window.fetch('/api/tournaments');
  assert.strictEqual((await r2.json())[0].id, 5);
  // Non-OK response is passed through untouched and does not crash observer
  const rFail = await window.fetch('/api/fail');
  assert.strictEqual(rFail.ok, false);
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(byId['panel-alerts-count'].textContent, '0');
  assert.ok(cloneCount >= 2, 'Passive fetch observer should use response.clone()');

  // Trigger worker disconnect + tournament completion with XSS payloads via fetch
  fetchFixtures.workers = { workers: [{ worker_id: 'w-xss', name: '<img src=x onerror=alert(1)>', presence: 'offline' }] };
  fetchFixtures.tournaments = [{ id: 5, name: '<script>evil()</script>', status: 'completed', champion: '<b>Winner</b>' }];
  await window.fetch('/api/remote-workers/registry');
  await window.fetch('/api/tournaments');
  await new Promise(r => setTimeout(r, 20));

  assert.strictEqual(byId['panel-alerts-count'].textContent, '2');
  assert.strictEqual(byId['panel-alerts-clear'].disabled, false);
  assert.strictEqual(byId['panel-alerts-list'].hidden, false);
  assert.strictEqual(byId['panel-alerts-list'].children.length, 2);
  // Verify XSS strings are stored strictly as plain textContent
  const titles = byId['panel-alerts-list'].children.map(li => li.children[0].children[0].children[1].textContent);
  assert.ok(titles.some(t => t.includes('<script>evil()</script>')));
  assert.ok(titles.some(t => t.includes('<img src=x onerror=alert(1)>')));

  // Dismiss first alert via click
  const dismissBtn = byId['panel-alerts-list'].children[0].children[1];
  listeners.click.forEach(fn => fn({ target: dismissBtn, preventDefault() {} }));
  assert.strictEqual(byId['panel-alerts-count'].textContent, '1');
  assert.strictEqual(byId['panel-alerts-list'].children.length, 1);

  // Toggle mute button -> persists to localStorage and updates aria-pressed
  listeners.click.forEach(fn => fn({ target: byId['panel-alerts-mute'], preventDefault() {} }));
  assert.strictEqual(window.ArenaPanelAlerts.isMuted(), true);
  assert.strictEqual(byId['panel-alerts-mute'].getAttribute('aria-pressed'), 'true');
  assert.strictEqual(storage.get('arena.panel-alerts.muted'), '1');

  // Clear remaining alert via click
  listeners.click.forEach(fn => fn({ target: byId['panel-alerts-clear'], preventDefault() {} }));
  assert.strictEqual(byId['panel-alerts-count'].textContent, '0');
  assert.strictEqual(byId['panel-alerts-clear'].disabled, true);
  assert.strictEqual(byId['panel-alerts-list'].hidden, true);
})().catch(err => { console.error(err); process.exit(1); });
"""
        result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
