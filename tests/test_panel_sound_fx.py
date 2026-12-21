"""Regression tests for Issue #835: Optional synthesized chess move sound effects (Web Audio API)."""
import io
import pathlib
import shutil
import subprocess
import unittest

import web_panel_assets

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
JS_PATH = ROOT / "web/js/sound-fx.js"
CSS_PATH = ROOT / "web/css/sound-fx.css"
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


class PanelSoundFxTests(unittest.TestCase):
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
        self.assertIn("'/assets/sound-fx.css':", ASSETS)
        self.assertIn("'/assets/sound-fx.js':", ASSETS)
        for url_path, file_path, content_type in (
            ("/assets/sound-fx.css", CSS_PATH, "text/css; charset=utf-8"),
            ("/assets/sound-fx.js", JS_PATH, "text/javascript; charset=utf-8"),
        ):
            with self.subTest(url=url_path):
                handler = _FakeHandler()
                web_panel_assets.send_panel_asset(handler, ROOT, url_path)
                self.assertEqual(handler.status, 200)
                self.assertEqual(handler.headers["Content-Type"], content_type)
                self.assertEqual(handler.headers["Cache-Control"], "no-store")
                self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(handler.wfile.getvalue(), file_path.read_bytes())

    def test_e2e_allowlists_include_sound_fx_assets(self):
        for rel_path in E2E_ALLOWLIST_FILES:
            content = (ROOT / rel_path).read_text(encoding="utf-8")
            with self.subTest(file=rel_path):
                self.assertIn("sound-fx", content)

    def test_html_hooks_order_placement_and_accessibility_contract(self):
        head = HTML.split("</head>", 1)[0]
        self.assertIn('<link rel="stylesheet" href="/assets/sound-fx.css">', head)
        self.assertIn('<script src="/assets/sound-fx.js"></script>', HTML)
        self.assertLess(
            HTML.index('<script src="/assets/sound-fx.js"></script>'),
            HTML.index('<script src="/assets/arena.js"></script>'),
        )
        self.assertTrue(
            HTML.rstrip().endswith('<script src="/assets/arena.js"></script></body></html>')
        )
        self.assertEqual(HTML.count('id="sound-fx-toggle"'), 1)
        self.assertIn('id="sound-fx-toggle"', HTML)
        self.assertIn('aria-pressed="false"', HTML)
        self.assertIn(">Dźwięk: wył.</button>", HTML)

        top_actions = HTML.split('<div class="top-actions">', 1)[1].split("</div></div>", 1)[0]
        self.assertNotIn("sound-fx-toggle", top_actions)
        self.assertGreater(
            HTML.index('id="sound-fx-toggle"'),
            HTML.index('id="board-shortcuts-bar"'),
        )

    def test_css_touch_targets_tokens_and_kiosk_compatibility(self):
        for token in (
            ".sound-fx-toggle",
            "min-width: 44px",
            "min-height: 44px",
            "var(--s3)",
            "var(--ln-2)",
            "var(--tx)",
            "var(--ac-bg)",
            "var(--ac-fg)",
            "var(--am-fg)",
            '.sound-fx-toggle[aria-pressed="true"]',
            ".sound-fx-toggle:focus-visible",
            "body.kiosk-mode #view-live #sound-fx-toggle",
        ):
            self.assertIn(token, CSS)

    def test_no_unsafe_sinks_or_external_audio_in_js(self):
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            "https://",
            ".mp3",
            ".wav",
            ".ogg",
            "new Audio(",
        ):
            self.assertNotIn(forbidden, JS)

    def test_js_syntax_with_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run([node, "--check", str(JS_PATH)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_profiles_classification_engine_persistence_and_no_audio_context(self):
        self.run_node(r"""
const assert = require('node:assert/strict');
const soundFx = require('./web/js/sound-fx.js');

// Constants & profiles
assert.equal(soundFx.STORAGE_KEY, 'arena_sound_fx_enabled');
const expectedProfiles = ['move', 'capture', 'check', 'castle', 'gameEnd'];
assert.deepEqual(Object.keys(soundFx.SOUND_PROFILES).sort(), expectedProfiles.slice().sort());
for (const name of expectedProfiles) {
  const p = soundFx.SOUND_PROFILES[name];
  assert.ok(typeof p.type === 'string' && p.type.length > 0, name + ' type');
  assert.ok(typeof p.freq === 'number' && p.freq > 0, name + ' freq');
  assert.ok(typeof p.duration === 'number' && p.duration > 0, name + ' duration');
  assert.ok(Array.isArray(p.notes) && p.notes.length >= 1, name + ' notes');
}

// classifyMoveSound across all 5 categories
assert.equal(soundFx.classifyMoveSound('e4'), 'move');
assert.equal(soundFx.classifyMoveSound({ san: 'Nf3', uci: 'g1f3' }), 'move');
assert.equal(soundFx.classifyMoveSound('exd5'), 'capture');
assert.equal(soundFx.classifyMoveSound({ san: 'Bxc6', uci: 'b5c6' }), 'capture');
assert.equal(soundFx.classifyMoveSound({ uci: 'e4d5', captured: 'p' }), 'capture');
assert.equal(soundFx.classifyMoveSound('O-O'), 'castle');
assert.equal(soundFx.classifyMoveSound('O-O-O'), 'castle');
assert.equal(soundFx.classifyMoveSound('0-0'), 'castle');
assert.equal(soundFx.classifyMoveSound({ uci: 'e1g1' }), 'castle');
assert.equal(soundFx.classifyMoveSound({ uci: 'e1c1' }), 'castle');
assert.equal(soundFx.classifyMoveSound({ uci: 'e8g8' }), 'castle');
assert.equal(soundFx.classifyMoveSound({ uci: 'e8c8' }), 'castle');
assert.equal(soundFx.classifyMoveSound({ san: 'Qg1', uci: 'e1g1' }), 'move');
assert.equal(soundFx.classifyMoveSound('Bb5+'), 'check');
assert.equal(soundFx.classifyMoveSound({ san: 'Qxf7+', uci: 'd5f7' }), 'check');
assert.equal(soundFx.classifyMoveSound({ san: 'e4', check: true }), 'check');
assert.equal(soundFx.classifyMoveSound('Qxf7#'), 'gameEnd');
assert.equal(soundFx.classifyMoveSound('Qh5#'), 'gameEnd');
assert.equal(soundFx.classifyMoveSound({ san: 'e4' }, [], { game_state: 'finished' }), 'gameEnd');
assert.equal(soundFx.classifyMoveSound({ san: 'e4' }, [], { stage: 'game_finished' }), 'gameEnd');
assert.equal(soundFx.classifyMoveSound({ san: 'e4' }, [], { status: 'stalemate' }), 'gameEnd');
assert.equal(soundFx.classifyMoveSound({ san: 'e4' }, [], { result: '1-0' }), 'gameEnd');
assert.equal(soundFx.classifyMoveSound(null, [], { stage: 'game_adjudicated', moves: [] }), 'gameEnd');

// Mock storage & mock AudioContext
function makeStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(k) { return map.has(k) ? map.get(k) : null; },
    setItem(k, v) { map.set(k, String(v)); },
    dump() { return Object.fromEntries(map.entries()); },
  };
}

function makeAudioFactory(state = 'running') {
  let factoryCalls = 0;
  let resumeCalls = 0;
  const scheduled = [];
  const factory = () => {
    factoryCalls += 1;
    return {
      state,
      currentTime: 1.5,
      destination: { id: 'dest' },
      resume() {
        resumeCalls += 1;
        this.state = 'running';
        return Promise.resolve();
      },
      createOscillator() {
        const entry = { type: null, freqEvents: [], startedAt: null, stoppedAt: null, connected: false };
        scheduled.push(entry);
        return {
          get type() { return entry.type; },
          set type(v) { entry.type = v; },
          frequency: {
            setValueAtTime(v, t) { entry.freqEvents.push(['set', v, t]); },
            exponentialRampToValueAtTime(v, t) { entry.freqEvents.push(['exp', v, t]); },
            linearRampToValueAtTime(v, t) { entry.freqEvents.push(['lin', v, t]); },
          },
          connect() { entry.connected = true; },
          start(t) { entry.startedAt = t; },
          stop(t) { entry.stoppedAt = t; },
        };
      },
      createGain() {
        return {
          gain: {
            setValueAtTime() {},
            exponentialRampToValueAtTime() {},
            linearRampToValueAtTime() {},
          },
          connect() {},
        };
      },
    };
  };
  return {
    factory,
    getFactoryCalls: () => factoryCalls,
    getResumeCalls: () => resumeCalls,
    scheduled,
  };
}

// 1. Default muted, no AudioContext created while muted
const store = makeStorage();
const audio = makeAudioFactory('suspended');
const engine = soundFx.createSoundEngine({
  audioContextFactory: audio.factory,
  storage: store,
});
assert.equal(engine.isEnabled(), false);
assert.equal(engine.play('move'), false);
assert.equal(audio.getFactoryCalls(), 0);
assert.equal(audio.scheduled.length, 0);

// 2. Toggle persists to storage and survives reload
assert.equal(engine.toggle(), true);
assert.equal(engine.isEnabled(), true);
assert.equal(store.getItem(soundFx.STORAGE_KEY), 'true');

const reloaded = soundFx.createSoundEngine({
  audioContextFactory: audio.factory,
  storage: store,
});
assert.equal(reloaded.isEnabled(), true);
assert.equal(reloaded.setEnabled(false), false);
assert.equal(store.getItem(soundFx.STORAGE_KEY), 'false');

// 3. Corrupted or throwing storage defaults safely to muted
const corruptEngine = soundFx.createSoundEngine({
  storage: makeStorage({ [soundFx.STORAGE_KEY]: 'unexpected' }),
  audioContextFactory: () => null,
});
assert.equal(corruptEngine.isEnabled(), false);

const throwingStorage = {
  getItem() { throw new Error('blocked'); },
  setItem() { throw new Error('blocked'); },
};
const resilientEngine = soundFx.createSoundEngine({
  storage: throwingStorage,
  audioContextFactory: () => null,
});
assert.equal(resilientEngine.isEnabled(), false);
assert.equal(resilientEngine.toggle(), true);
assert.equal(resilientEngine.play('move'), false, 'graceful no-op when AudioContext missing');

// 4. Throwing audioContextFactory must not throw
const throwingAudioEngine = soundFx.createSoundEngine({
  storage: makeStorage({ [soundFx.STORAGE_KEY]: 'true' }),
  audioContextFactory: () => { throw new Error('audio disabled'); },
});
assert.equal(throwingAudioEngine.play('capture'), false);

// 5. Playing all 5 profiles schedules oscillators & resumes suspended AudioContext
assert.equal(engine.setEnabled(true), true);
for (const kind of expectedProfiles) {
  const before = audio.scheduled.length;
  assert.equal(engine.play(kind), true, 'play ' + kind);
  assert.ok(audio.scheduled.length > before, kind + ' scheduled oscillator(s)');
}
assert.equal(audio.getFactoryCalls(), 1, 'AudioContext reused across plays');
assert.equal(audio.getResumeCalls(), 1, 'Suspended AudioContext resumed');

// 6. handleLiveUpdate: silent on first snapshot, deduplicates polls, plays on new moves & game end
const liveAudio = makeAudioFactory('running');
const liveEngine = soundFx.createSoundEngine({
  storage: makeStorage({ [soundFx.STORAGE_KEY]: 'true' }),
  audioContextFactory: liveAudio.factory,
});

// Initial page load with existing moves -> NO sound!
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 11,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'e4', uci: 'e2e4' }, { san: 'e5', uci: 'e7e5' }],
  }),
  null
);
assert.equal(liveAudio.scheduled.length, 0, 'Must not play sound on initial page load');

// Duplicate poll -> NO sound!
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 11,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'e4', uci: 'e2e4' }, { san: 'e5', uci: 'e7e5' }],
  }),
  null
);
assert.equal(liveAudio.scheduled.length, 0);

// Move 3: regular move
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 11,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'e4' }, { san: 'e5' }, { san: 'Nf3' }],
  }),
  'move'
);

// Move 4: capture
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 11,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'e4' }, { san: 'e5' }, { san: 'Nf3' }, { san: 'exd4' }],
  }),
  'capture'
);

// Move 5: castling
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 11,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'e4' }, { san: 'e5' }, { san: 'Nf3' }, { san: 'exd4' }, { san: 'O-O' }],
  }),
  'castle'
);

// Move 6: check
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 11,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'e4' }, { san: 'e5' }, { san: 'Nf3' }, { san: 'exd4' }, { san: 'O-O' }, { san: 'Qe7+' }],
  }),
  'check'
);

// Game ends without adding a new move (e.g., adjudication/timeout)
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 11,
    stage: 'game_finished',
    game_state: 'finished',
    result: '1-0',
    moves: [{ san: 'e4' }, { san: 'e5' }, { san: 'Nf3' }, { san: 'exd4' }, { san: 'O-O' }, { san: 'Qe7+' }],
  }),
  'gameEnd'
);

// Repeated finished poll -> deduplicated, NO second gameEnd sound
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 11,
    stage: 'game_finished',
    game_state: 'finished',
    result: '1-0',
    moves: [{ san: 'e4' }, { san: 'e5' }, { san: 'Nf3' }, { san: 'exd4' }, { san: 'O-O' }, { san: 'Qe7+' }],
  }),
  null
);

// Muted updates still advance state baseline so unmuting does not replay old moves
liveEngine.setEnabled(false);
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 12,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'd4' }],
  }),
  null
);
liveEngine.setEnabled(true);
assert.equal(
  liveEngine.handleLiveUpdate({
    pairing_id: 12,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'd4' }],
  }),
  null
);
""")

    def test_dom_toggle_and_passive_fetch_observer_in_browser_vm(self):
        self.run_node(r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

class FakeElement {
  constructor(id, tagName = 'BUTTON') {
    this.id = id;
    this.tagName = tagName;
    this.attrs = { 'aria-pressed': 'false' };
    this.textContent = 'Dźwięk: wył.';
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  closest(sel) { return sel === '#' + this.id ? this : null; }
}

const toggleBtn = new FakeElement('sound-fx-toggle', 'BUTTON');
const listeners = {};
const document = {
  readyState: 'complete',
  getElementById(id) { return id === 'sound-fx-toggle' ? toggleBtn : null; },
  addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
};

const storeMap = new Map();
const localStorage = {
  getItem(k) { return storeMap.has(k) ? storeMap.get(k) : null; },
  setItem(k, v) { storeMap.set(k, String(v)); },
};

const playedFrequencies = [];
class FakeAudioContext {
  constructor() {
    this.state = 'running';
    this.currentTime = 0;
    this.destination = {};
  }
  createOscillator() {
    return {
      type: 'sine',
      frequency: {
        setValueAtTime(v) { playedFrequencies.push(v); },
        exponentialRampToValueAtTime() {},
        linearRampToValueAtTime() {},
      },
      connect() {},
      start() {},
      stop() {},
    };
  }
  createGain() {
    return {
      gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {}, linearRampToValueAtTime() {} },
      connect() {},
    };
  }
}

let livePayload = { pairing_id: 5, stage: 'game_running', game_state: 'active', moves: [{ san: 'e4' }] };
let cloneCount = 0;
const originalFetch = async (url, init) => {
  const payload = String(url).includes('/api/live') ? livePayload : { ok: true };
  return {
    ok: true,
    status: 200,
    async json() { return payload; },
    clone() {
      cloneCount += 1;
      return { async json() { return payload; } };
    },
  };
};

const window = {
  localStorage,
  AudioContext: FakeAudioContext,
  location: { origin: 'http://arena.test' },
  fetch: originalFetch,
};

vm.runInNewContext(fs.readFileSync('web/js/sound-fx.js', 'utf8'), {
  document,
  window,
  URL,
});

const api = window.ArenaSoundFx;
assert.ok(api, 'window.ArenaSoundFx must be exposed');
assert.equal(api.isEnabled(), false, 'must default to muted');
assert.equal(toggleBtn.getAttribute('aria-pressed'), 'false');
assert.equal(toggleBtn.textContent, 'Dźwięk: wył.');

// Click toggles ON
listeners.click.forEach(fn => fn({ target: toggleBtn, preventDefault() {} }));
assert.equal(api.isEnabled(), true);
assert.equal(toggleBtn.getAttribute('aria-pressed'), 'true');
assert.equal(toggleBtn.textContent, 'Dźwięk: wł.');
assert.equal(storeMap.get('arena_sound_fx_enabled'), 'true');

(async () => {
  // First GET /api/live snapshot: observed via response.clone(), NO sound played
  const r1 = await window.fetch('/api/live');
  assert.deepEqual(await r1.json(), livePayload);
  await new Promise(r => setImmediate(r));
  assert.equal(cloneCount, 1);
  assert.equal(playedFrequencies.length, 0, 'initial snapshot must not trigger audio');

  // Non-live GET and POST /api/live are ignored by observer
  await window.fetch('/api/games');
  await window.fetch('/api/live', { method: 'POST' });
  await new Promise(r => setImmediate(r));
  assert.equal(cloneCount, 1);

  // Second GET /api/live with a new capture move triggers audio
  livePayload = {
    pairing_id: 5,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'e4' }, { san: 'exd5' }],
  };
  const r2 = await window.fetch('/api/live');
  assert.deepEqual(await r2.json(), livePayload);
  await new Promise(r => setImmediate(r));
  assert.equal(cloneCount, 2);
  assert.ok(playedFrequencies.length > 0, 'new move on /api/live must trigger synthesized sound');

  // Click toggles OFF again
  const countBeforeMute = playedFrequencies.length;
  listeners.click.forEach(fn => fn({ target: toggleBtn, preventDefault() {} }));
  assert.equal(api.isEnabled(), false);
  assert.equal(toggleBtn.getAttribute('aria-pressed'), 'false');
  assert.equal(toggleBtn.textContent, 'Dźwięk: wył.');
  assert.equal(storeMap.get('arena_sound_fx_enabled'), 'false');

  livePayload = {
    pairing_id: 5,
    stage: 'game_running',
    game_state: 'active',
    moves: [{ san: 'e4' }, { san: 'exd5' }, { san: 'Nf3' }],
  };
  await window.fetch('/api/live');
  await new Promise(r => setImmediate(r));
  assert.equal(playedFrequencies.length, countBeforeMute, 'muted engine must not play audio');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
""")


if __name__ == "__main__":
    unittest.main()
