const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const assets = new Map([
  ['arena.js', 'js'], ['navigation.js', 'js'], ['panel-icons.js', 'js'],
  ['arena.css', 'css'], ['navigation.css', 'css'], ['board-redesign.css', 'css'],
]);

async function verifyJournal(browser, width, height) {
  const page = await browser.newPage({ viewport: { width, height } });
  const requests = [];
  try {
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== 'http://arena.test') return route.abort();
      if (url.pathname === '/') return route.fulfill({ path: path.join(root, 'index.html') });
      const asset = url.pathname.replace(/^\/assets\//, '');
      if (assets.has(asset)) return route.fulfill({ path: path.join(root, 'web', assets.get(asset), asset) });
      if (url.pathname === '/api/tournament-events') {
        requests.push(url.search);
        const before = url.searchParams.has('before');
        const event = { at: new Date().toISOString(), tournament_id: 7, pairing_id: 9,
          game_id: null, worker_id: null, job_id: null, stage: before ? 'game_prepare' : 'game_running' };
        return route.fulfill({ json: { events: [event], next_before: before ? null : 'test-cursor' } });
      }
      const fixtures = {
        '/api/live': { stage: 'idle', events: [], moves: [] },
        '/api/state': { moves: [], memory_mb: {} },
        '/api/storage': { managed_models: [] },
        '/api/model-admission': {},
      };
      return route.fulfill({ json: fixtures[url.pathname] ?? [] });
    });
    await page.goto('http://arena.test/');
    const form = page.locator('#event-journal-filter');
    const list = page.locator('#event-journal-list');
    await form.getByLabel('Numer turnieju').fill('7');
    const show = form.getByRole('button', { name: 'Pokaż zdarzenia' });
    await show.focus();
    await page.keyboard.press('Enter');
    const older = page.getByRole('button', { name: 'Starsze zdarzenia' });
    await older.waitFor();
    assert.match(await list.textContent(), /Partia rozpoczęta.*Turniej #7.*Para #9/);
    await older.focus();
    await page.keyboard.press('Enter');
    await older.waitFor({ state: 'hidden' });
    assert.match(await list.textContent(), /Przygotowanie partii/);
    assert.deepEqual(requests, ['?tournament_id=7', '?tournament_id=7&before=test-cursor']);
    assert.ok(await show.evaluate(node => node === document.activeElement));
    const bounds = await list.boundingBox();
    assert.ok(bounds && bounds.x >= 0 && bounds.x + bounds.width <= width + 1);
    assert.ok(await list.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    console.log(width + '×' + height + ' · filtr, stronicowanie klawiaturą, fokus i reflow PASS');
  } finally {
    await page.context().close();
  }
}

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/usr/bin/chromium',
    headless: true,
    chromiumSandbox: true,
  });
  try {
    for (const [width, height] of [[360, 800], [390, 844], [430, 932], [844, 390], [1348, 926]]) {
      await verifyJournal(browser, width, height);
    }
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
