"""Regression tests for Issue #653: Stream / Kiosk fullscreen view mode."""
import io
import pathlib
import shutil
import subprocess
import unittest

import web_panel_assets

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/kiosk-mode.js"
CSS_PATH = ROOT / "web/css/kiosk-mode.css"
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


class PanelKioskModeTests(unittest.TestCase):
    def test_assets_allowlisted_and_served_with_security_headers(self):
        self.assertIn("'/assets/kiosk-mode.css':", ASSETS)
        self.assertIn("'/assets/kiosk-mode.js':", ASSETS)
        for url_path, file_path, content_type in (
            ("/assets/kiosk-mode.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/kiosk-mode.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            handler = _FakeHandler()
            web_panel_assets.send_panel_asset(handler, ROOT, url_path)
            self.assertEqual(handler.status, 200, url_path)
            self.assertEqual(handler.headers["Content-Type"], content_type)
            self.assertEqual(handler.headers["Cache-Control"], "no-store")
            self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(handler.wfile.getvalue(), file_path.read_bytes())

    def test_html_hooks_and_accessibility_attributes(self):
        self.assertIn('href="/assets/kiosk-mode.css"', HTML)
        self.assertIn('src="/assets/kiosk-mode.js"', HTML)
        self.assertLess(HTML.index("/assets/navigation.js"), HTML.index("/assets/kiosk-mode.js"))
        self.assertEqual(HTML.count('id="kiosk-mode-toggle"'), 1)
        self.assertEqual(HTML.count('id="kiosk-mode-exit"'), 1)
        self.assertIn('id="kiosk-mode-toggle"', HTML)
        self.assertIn('aria-pressed="false"', HTML)
        self.assertIn('id="kiosk-mode-exit"', HTML)
        self.assertIn("Wyjdź z trybu Kiosk (Esc)", HTML)

    def test_css_defines_distraction_free_kiosk_layout(self):
        for selector in (
            "body.kiosk-mode",
            "body.kiosk-mode .top",
            "body.kiosk-mode #arena-nav",
            "body.kiosk-mode #live-panel",
            "body.kiosk-mode #view-live .controls",
            "body.kiosk-mode #view-live .board",
            ".kiosk-exit-btn",
            ".kiosk-exit-btn:focus-visible",
            "@media (orientation: portrait), (max-width: 900px)",
        ):
            self.assertIn(selector, CSS)

    def test_js_syntax_with_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_js_kiosk_toggle_escape_and_fullscreen_fallback(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function makeClassList() {
  const set = new Set();
  return {
    add(c) { set.add(c); },
    remove(c) { set.delete(c); },
    contains(c) { return set.has(c); }
  };
}

class FakeElement {
  constructor(id) {
    this.id = id;
    this.attrs = {};
    this.dataset = {};
    this.classList = makeClassList();
    this.hidden = false;
    this.focused = false;
    this.children = [];
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  closest(sel) { return sel === '#' + this.id ? this : null; }
  focus() { this.focused = true; }
  appendChild(el) { this.children.push(el); return el; }
}

const toggleBtn = new FakeElement('kiosk-mode-toggle');
toggleBtn.setAttribute('aria-pressed', 'false');
const exitBtn = new FakeElement('kiosk-mode-exit');
exitBtn.hidden = true;
const liveView = new FakeElement('view-live');
liveView.hidden = true;
let liveLinkClicked = false;
const liveLink = { click() { liveLinkClicked = true; liveView.hidden = false; } };

const body = new FakeElement('body');
let fsRequested = 0;
let fsExited = 0;
const docEl = new FakeElement('html');
docEl.requestFullscreen = () => {
  fsRequested += 1;
  return Promise.reject(new Error('denied'));
};

const listeners = {};
const document = {
  body,
  documentElement: docEl,
  fullscreenElement: null,
  exitFullscreen() { fsExited += 1; document.fullscreenElement = null; return Promise.resolve(); },
  getElementById(id) {
    if (id === 'kiosk-mode-toggle') return toggleBtn;
    if (id === 'kiosk-mode-exit') return exitBtn;
    if (id === 'view-live') return liveView;
    return null;
  },
  querySelector(sel) { return sel === '[data-view-link="live"]' ? liveLink : null; },
  createElement(tag) { return new FakeElement(tag); },
  addEventListener(name, fn) { (listeners[name] ||= []).push(fn); }
};
const window = { location: { search: '' } };

vm.runInNewContext(fs.readFileSync('web/js/kiosk-mode.js', 'utf8'), {
  document, window, URLSearchParams
});

assert.ok(window.ArenaKioskMode, 'ArenaKioskMode should be exposed');
assert.strictEqual(window.ArenaKioskMode.isActive(), false);
assert.strictEqual(toggleBtn.getAttribute('aria-pressed'), 'false');
assert.strictEqual(exitBtn.hidden, true);

// Click toggle button -> enters kiosk mode, switches to live view, survives rejected fullscreen
listeners.click.forEach(fn => fn({ target: toggleBtn, preventDefault() {} }));
assert.strictEqual(window.ArenaKioskMode.isActive(), true);
assert.strictEqual(liveLinkClicked, true);
assert.strictEqual(body.classList.contains('kiosk-mode'), true);
assert.strictEqual(body.dataset.kioskMode, 'true');
assert.strictEqual(toggleBtn.getAttribute('aria-pressed'), 'true');
assert.strictEqual(exitBtn.hidden, false);
assert.strictEqual(fsRequested, 1);

// Pressing Escape exits kiosk mode and restores focus
toggleBtn.focused = false;
listeners.keydown.forEach(fn => fn({ key: 'Escape', preventDefault() {} }));
assert.strictEqual(window.ArenaKioskMode.isActive(), false);
assert.strictEqual(body.classList.contains('kiosk-mode'), false);
assert.strictEqual(body.dataset.kioskMode, undefined);
assert.strictEqual(toggleBtn.getAttribute('aria-pressed'), 'false');
assert.strictEqual(exitBtn.hidden, true);
assert.strictEqual(toggleBtn.focused, true);

// Enter via API with working fullscreen, then exit via exit button
docEl.requestFullscreen = () => {
  fsRequested += 1;
  document.fullscreenElement = docEl;
  return Promise.resolve();
};
assert.strictEqual(window.ArenaKioskMode.toggle(), true);
assert.strictEqual(document.fullscreenElement, docEl);
listeners.click.forEach(fn => fn({ target: exitBtn, preventDefault() {} }));
assert.strictEqual(window.ArenaKioskMode.isActive(), false);
assert.strictEqual(fsExited, 1);

// Enter again and verify fullscreenchange exiting browser fullscreen exits kiosk mode
window.ArenaKioskMode.enter();
assert.strictEqual(window.ArenaKioskMode.isActive(), true);
document.fullscreenElement = null;
listeners.fullscreenchange.forEach(fn => fn());
assert.strictEqual(window.ArenaKioskMode.isActive(), false);

// Reset cleans up active state
window.ArenaKioskMode.enter({ fullscreen: false });
assert.strictEqual(window.ArenaKioskMode.isActive(), true);
window.ArenaKioskMode.reset();
assert.strictEqual(window.ArenaKioskMode.isActive(), false);

// Query param ?kiosk=1 initializes kiosk mode cleanly
const listeners2 = {};
const body2 = new FakeElement('body');
const docEl2 = new FakeElement('html');
const doc2 = {
  body: body2,
  documentElement: docEl2,
  getElementById: () => null,
  querySelector: () => null,
  createElement: tag => new FakeElement(tag),
  addEventListener(name, fn) { (listeners2[name] ||= []).push(fn); }
};
const win2 = { location: { search: '?kiosk=1' } };
vm.runInNewContext(fs.readFileSync('web/js/kiosk-mode.js', 'utf8'), {
  document: doc2, window: win2, URLSearchParams
});
assert.strictEqual(win2.ArenaKioskMode.isActive(), true);
assert.strictEqual(body2.dataset.kioskMode, 'true');
"""
        result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
