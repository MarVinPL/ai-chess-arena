// #512: the phone Worker page from 320 dp, also with system text enlarged to
// 200%: no sideways scroll, 48 px targets, a bottom bar that hides nothing,
// tabs that work from the keyboard and a header that tells the states apart.
// ARENA_WORKER_LAYOUT_SHOTS=<folder> also saves screenshots.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const { source: axeSource } = require('axe-core');
const { verifyBrowserSandbox } = require('./sandbox-check.cjs');

const publicDir = path.resolve(__dirname, '../../remote_worker_gui/public');
const shots = process.env.ARENA_WORKER_LAYOUT_SHOTS;

// Synthetic native side: no network, no real token.
function fixture() {
  window.fixtureJob = { state: 'none' };
  window.__TAURI__ = { core: { invoke: async command => {
    if (command === 'phone_inference_supported') return true;
    if (command === 'worker_token_state') return 'missing';
    if (command === 'worker_status') return { connected: false, running: false, message: 'Test' };
    if (command === 'poll_my_inference_job') {
      if (!window.fixtureJob) throw Error('offline');
      return window.fixtureJob;
    }
    throw Error('Niedostępne w teście: ' + command);
  } } };
}

const measure = () => {
  const shown = element => element.checkVisibility() && element.getBoundingClientRect().width > 0;
  const name = element => element.id || element.dataset.tabLink || element.textContent.trim().slice(0, 30);
  const all = selector => [...document.querySelectorAll(selector)].filter(shown);
  const links = all('#workerTabs a').map(link => link.getBoundingClientRect());
  return {
    overflow: document.documentElement.scrollWidth - innerWidth,
    outside: all('body *').filter(e => { const r = e.getBoundingClientRect(); return r.right > innerWidth + 1 || r.left < -1; }).map(name),
    clipped: all('button,a,h1,h2,h3,p,label,strong').filter(e => getComputedStyle(e).display !== 'inline' && e.scrollWidth > e.clientWidth + 1).map(name),
    small: all('button,a,input,select,summary').filter(e => {
      const r = ((e.type === 'checkbox' && e.closest('label')) || e).getBoundingClientRect();
      return r.width < 47.5 || r.height < 47.5;
    }).map(name),
    overlapping: links.some((a, i) => links.some((b, j) => i < j && a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5)),
  };
};

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/usr/bin/chromium',
    headless: true, chromiumSandbox: true, args: ['--enable-automation'],
  });
  try {
    await verifyBrowserSandbox(browser);
    for (const [width, height, zoom, compare] of [[320, 640, 1], [320, 640, 1, true], [320, 640, 2], [320, 640, 2, true], [412, 915, 1], [412, 915, 1.5, true]]) {
      const label = `${width}×${height}, tekst ${zoom * 100}%${compare ? ', pięć zakładek' : ''}`;
      const page = await browser.newPage({ serviceWorkers: 'block', reducedMotion: 'reduce', viewport: { width, height }, deviceScaleFactor: shots ? 2 : 1 });
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      try {
        await page.route('**/*', route => {
          const url = new URL(route.request().url());
          const file = path.join(publicDir, url.pathname === '/' ? 'index.html' : url.pathname);
          return url.host === 'worker.test' && fs.existsSync(file) ? route.fulfill({ path: file }) : route.abort();
        });
        await page.addInitScript(fixture);
        await page.goto('http://worker.test/');
        await page.evaluate(({ zoom, compare }) => {
          // Everything a phone can show at once; the native side reveals these.
          for (const id of ['panelControl', 'backgroundWork', 'workerEngines', 'phoneModelDownload', 'nativePreferencesPanel', 'androidHardwarePanel', 'nativeDiagnostics', 'updateFallback', 'notificationCenter', 'androidAlerts', 'androidAlertsAllow'])
            document.getElementById(id).hidden = false;
          for (const details of document.querySelectorAll('details')) details.open = true;
          if (compare) for (const id of ['compareTabLink', 'worker-tab-compare']) document.getElementById(id).hidden = false;
          // Android WebView multiplies every computed text size the same way.
          const sizes = [...document.querySelectorAll('body *')].map(e => [e, parseFloat(getComputedStyle(e).fontSize)]);
          if (zoom !== 1) for (const [element, size] of sizes) element.style.setProperty('font-size', size * zoom + 'px', 'important');
        }, { zoom, compare });
        await page.evaluate(() => document.fonts.ready);
        await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));

        const layout = await page.evaluate(measure);
        assert.deepEqual(layout, { overflow: 0, outside: [], clipped: [], small: [], overlapping: false }, label);

        // The end of the page stays above the bar, whatever height the bar has.
        await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
        const [end, bar] = await page.evaluate(() => [document.querySelector('.notice').getBoundingClientRect().bottom, document.getElementById('workerTabs').getBoundingClientRect().top]);
        assert.ok(end <= bar, `${label}: pasek zakładek zasłania koniec strony`);

        const tabs = await page.locator('#workerTabs a:visible').evaluateAll(links => links.map(link => link.dataset.tabLink));
        assert.equal(tabs.length, compare ? 5 : 4);
        for (const tab of tabs) {
          await page.locator(`#workerTabs [data-tab-link="${tab}"]`).focus();
          await page.keyboard.press('Enter');
          await page.waitForFunction(name => {
            const current = document.querySelectorAll('#workerTabs [aria-current="page"]');
            const section = document.querySelector(`[data-worker-tab="${name}"]`);
            return current.length === 1 && current[0].dataset.tabLink === name && section.contains(document.activeElement);
          }, tab);
        }
        await page.evaluate(() => scrollTo(0, 0));

        const pill = page.locator('#status'), task = page.locator('#taskStatus');
        assert.match(await pill.textContent(), /Niepołączony/);
        assert.equal(await task.isVisible(), false);
        await page.evaluate(() => setConnectionFeedback('error', 'Test'));
        assert.match(await pill.textContent(), /Błąd połączenia/);
        assert.equal(await page.locator('#connectionStatus').textContent(), 'Błąd połączenia');
        const show = async (name, job, expected) => {
          await page.evaluate(async state => {
            setConnectionFeedback('ok', 'Test'); phonePaired = true; window.fixtureJob = state;
            await refreshMyInferenceAssignment();
          }, job);
          assert.match(await pill.textContent(), /Połączony/);
          assert.equal(await task.textContent(), expected);
          assert.equal(await task.isVisible(), true);
          if (shots) await page.screenshot({ path: path.join(shots, `${width}-${zoom * 100}${compare ? '-5' : ''}-${name}.png`) });
        };
        await show('bez-zadania', { state: 'none' }, 'Bez zadania');
        await show('zadanie', { state: 'assigned', job: { job_id: 'move_1', model_sha256: 'a'.repeat(64) } }, 'Zadanie przydzielone');
        await show('nieznany', null, 'Stan zadania nieznany');
        // A changed address or token drops the old task along with the connection.
        await page.evaluate(() => invalidateJobPreview());
        assert.equal(await task.isVisible(), false);
        assert.match(await pill.textContent(), /Niepołączony/);

        await page.evaluate(axeSource);
        const violations = await page.evaluate(async () => (await axe.run(document, { runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'] })).violations.map(v => [v.id, v.nodes.map(n => n.target.join(' '))]));
        assert.deepEqual(violations, [], `${label}: axe`);
        assert.deepEqual(errors, [], label);
        console.log(`${label} · układ, zakładki i stany PASS`);
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
