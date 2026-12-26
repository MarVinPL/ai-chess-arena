"""Issue #915: browser notifications for Admin actions and operational alerts."""
import pathlib
import re
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOTIFY = (ROOT / "web/js/panel-notify.js").read_text(encoding="utf-8")
WORKER = (ROOT / "web/js/panel-notify-sw.js").read_text(encoding="utf-8")
ADMIN = (ROOT / "web/js/worker-credential-admin.js").read_text(encoding="utf-8")

HARNESS = r"""
const assert = require('node:assert/strict');
const {createNotifier, STORAGE_KEY} = require('./web/js/panel-notify.js');
const {createPanelController} = require('./web/js/panel-alerts.js');

function setup({permission = 'granted', enabled = true, secure = true, answer = 'granted', broken = false} = {}) {
  const shown = [], visible = new Map(), timers = [], intervals = [], fetched = [];
  const storage = new Map(enabled ? [[STORAGE_KEY, '1']] : []);
  const localStorage = {getItem: k => storage.has(k) ? storage.get(k) : null, setItem: (k, v) => storage.set(k, v)};
  const button = {attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, closest() { return this; }};
  const clicks = [];
  const toasts = [];
  const registration = {
    active: {},
    getNotifications: async ({tag}) => visible.has(tag) ? [visible.get(tag)] : [],
    showNotification: async (title, options) => { shown.push({title, ...options}); visible.set(options.tag, title); },
  };
  const Notification = {permission, requestPermission: async () => (Notification.permission = answer)};
  const win = {
    isSecureContext: secure, Notification, localStorage, location: {pathname: '/remote-workers', origin: 'http://localhost'},
    navigator: {serviceWorker: {register: async () => { if (broken) throw new Error('404'); return registration; }}},
    setTimeout: (fn, ms) => { timers.push({fn, ms}); return timers.length; }, clearTimeout() {},
    setInterval: (fn, ms) => { intervals.push({fn, ms}); },
    fetch: async url => { fetched.push(url); return {ok: false}; },
    addEventListener() {},
  };
  const doc = {
    hidden: false, getElementById: () => null, querySelectorAll: () => [button],
    addEventListener: (type, fn) => clicks.push(fn),
    body: {appendChild() {}},
    createElement: () => ({setAttribute() {}, set textContent(v) { if (v) toasts.push(v); }}),
  };
  const notify = createNotifier(win, doc);
  win.ArenaPanelNotify = notify;
  return {win, doc, notify, shown, visible, storage, button, timers, intervals, fetched, clicks, toasts, Notification};
}
const settle = () => new Promise(resolve => setImmediate(resolve));

(async () => {
  // Off by default: a toast only, and no permission prompt.
  let s = setup({permission: 'default', enabled: false});
  await s.notify.action('label', 'worker_01', 'Zmieniono nazwę Workera');
  assert.equal(s.shown.length, 0);
  assert.deepEqual(s.toasts, ['Zmieniono nazwę Workera · worker_01']);
  assert.equal(s.Notification.permission, 'default');
  // The button asks, remembers the choice, then turns it off again.
  s.clicks[0]({target: s.button});
  for (let i = 0; i < 5; i += 1) await settle();
  assert.equal(s.notify.isEnabled(), true);
  assert.equal(s.button.textContent, 'Wyłącz powiadomienia');
  s.clicks[0]({target: s.button});
  assert.equal(s.storage.get(STORAGE_KEY), '0');
  assert.equal(s.notify.isEnabled(), false);

  // Refused, unsupported and failing browsers end up off, with a truthful button.
  s = setup({permission: 'default', enabled: false, answer: 'denied'});
  assert.equal(await s.notify.enable(), false);
  assert.equal(s.button.disabled, true);
  assert.match(s.button.textContent, /zablokowane/);
  s = setup({secure: false});
  assert.equal(s.button.hidden, true);
  assert.equal(await s.notify.enable(), false);
  s = setup({enabled: false, broken: true});
  assert.equal(await s.notify.enable(), false);
  assert.match(s.button.textContent, /niedostępne/);
  assert.equal(await s.notify.action('hide', 'worker_01', 'Ukryto Workera'), false);

  // Countdown: one tag, only the first one makes a sound, and it ends with "expired".
  s = setup();
  const realNow = Date.now;
  let now = 1000000;
  Date.now = () => now;
  const ticks = () => s.timers.filter(t => t.ms === 1000);
  void s.notify.countdown('worker_01', now / 1000 + 2);
  await settle();
  assert.equal(s.shown[0].silent, false);
  assert.match(s.shown[0].body, /Zostało 2 s, do \d/);
  now += 1000; ticks().at(-1).fn(); await settle();
  assert.match(s.shown[1].body, /Zostało 1 s/);
  now += 1000; ticks().at(-1).fn(); await settle();
  assert.equal(s.shown[2].title, 'Okno aktualizacji wygasło');
  assert.deepEqual(s.shown.slice(1).map(n => [n.silent, n.renotify]), [[true, false], [true, false]]);
  assert.equal(new Set(s.shown.map(n => n.tag)).size, 1);
  assert.equal(ticks().length, 2);
  // Swiped away: it does not come back.
  s = setup();
  void s.notify.countdown('worker_01', now / 1000 + 30);
  await settle();
  s.visible.clear();
  now += 1000; ticks().at(-1).fn(); await settle();
  assert.equal(s.shown.length, 1);
  assert.equal(ticks().length, 1);
  Date.now = realNow;

  // Operational alerts become notifications; muting the alerts silences both.
  s = setup();
  const panel = createPanelController(s.doc, s.win);
  const online = [{worker_id: 'phone_01', presence: 'online'}], offline = [{worker_id: 'phone_01', presence: 'offline'}];
  panel.ingestWorkers(online); panel.ingestWorkers(offline);
  await settle();
  assert.equal(s.shown.length, 1);
  assert.match(s.shown[0].title, /Rozłączono Remote Workera: phone_01/);
  // A hidden tab keeps reading the Workers, a visible or muted one does not.
  const poll = s.intervals.find(i => i.ms === 30000).fn;
  poll(); assert.equal(s.fetched.length, 0);
  s.doc.hidden = true; poll(); assert.deepEqual(s.fetched, ['/api/remote-workers/registry']);
  panel.setMuted(true); poll(); assert.equal(s.fetched.length, 1);
  panel.ingestWorkers(online); panel.ingestWorkers(offline);
  await settle();
  assert.equal(s.shown.length, 1);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class PanelNotifyTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_behaviour(self):
        result = subprocess.run(["node", "-e", HARNESS], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_service_worker_never_touches_panel_traffic(self):
        for word in ("'fetch'", "caches", "importScripts", "'push'"):
            self.assertNotIn(word, WORKER)

    def test_both_pages_load_the_module_before_its_callers(self):
        for page, caller in (("index.html", "panel-alerts.js"), ("remote_workers.html", "worker-credential-admin.js")):
            html = (ROOT / page).read_text(encoding="utf-8")
            self.assertLess(html.index("/assets/panel-notify.js"), html.index("/assets/" + caller))
            self.assertIn("data-panel-notify", html)

    def test_every_admin_action_reports_without_secrets(self):
        calls = re.findall(r"arenaWorkerActionDone\('(\w+)', ([^;]+)\);", ADMIN)
        self.assertEqual({key for key, _ in calls}, {"label", "create", "hide", "rotate", "release", "idle"})
        self.assertIn("ArenaPanelNotify.countdown(id, expiresAt)", ADMIN)
        for _, arguments in calls:
            self.assertNotRegex(arguments, r"\.token|password")
        self.assertNotRegex(NOTIFY, r"(?i)body\.token|password\.value|innerHTML")


if __name__ == "__main__":
    unittest.main()
