const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const assets = new Map([
  ['theme.js', 'js'], ['arena.js', 'js'], ['navigation.js', 'js'], ['panel-icons.js', 'js'], ['csrf-client.js', 'js'], ['kiosk-mode.js', 'js'], ['eval-bar.js', 'js'], ['multi-board.js', 'js'], ['panel-notify.js', 'js'], ['panel-alerts.js', 'js'], ['move-telemetry.js', 'js'], ['elo-history.js', 'js'], ['tournament-bundle.js', 'js'], ['eco-openings.js', 'js'], ['replay-player.js', 'js'], ['board-shortcuts.js', 'js'], ['leaderboard-tools.js', 'js'], ['model-analytics.js', 'js'], ['fen-sandbox.js', 'js'], ['sound-fx.js', 'js'],
  ['theme-tokens.css', 'css'], ['arena.css', 'css'], ['navigation.css', 'css'], ['board-redesign.css', 'css'], ['kiosk-mode.css', 'css'], ['eval-bar.css', 'css'], ['multi-board.css', 'css'], ['panel-alerts.css', 'css'], ['move-telemetry.css', 'css'], ['elo-history.css', 'css'], ['eco-openings.css', 'css'], ['replay-player.css', 'css'], ['board-shortcuts.css', 'css'], ['leaderboard-tools.css', 'css'], ['model-analytics.css', 'css'], ['fen-sandbox.css', 'css'], ['sound-fx.css', 'css'],
]);

async function verifyJournal(browser, width, height) {
  const page = await browser.newPage({serviceWorkers:"block", viewport: { width, height } });
  const requests = [];
  let marked = false;
  try {
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== 'http://arena.test') return route.abort();
      if (url.pathname === '/') return route.fulfill({ path: path.join(root, 'index.html') });
      const asset = url.pathname.replace(/^\/assets\//, '');
      if (assets.has(asset)) return route.fulfill({ path: path.join(root, 'web', assets.get(asset), asset) });
      if (url.pathname === '/api/tournament-notifications/read') {
        assert.deepEqual(route.request().postDataJSON(), { id: 'notify-event' });
        marked = true;
        return route.fulfill({ json: { ok: true } });
      }
      if (url.pathname === '/api/tournament-notifications') {
        return route.fulfill({ json: {
          unread_groups: marked ? 0 : 1, more: false,
          notifications: [{ id: 'notify-event', title: 'Błąd wykonania turnieju', severity: 'error',
            view: 'tournaments', tournament_id: 7, pairing_id: 9, count: 2, unread: marked ? 0 : 2 }],
        } });
      }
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
    const notification = page.locator('#tournament-notifications');
    await notification.locator('summary').click();
    const mark = notification.getByRole('button', { name: 'Oznacz jako odczytane' });
    await mark.waitFor();
    assert.match(await notification.getByRole('status').textContent(), /Nieodczytane grupy: 1/);
    await mark.focus();
    await page.keyboard.press('Enter');
    await mark.waitFor({ state: 'hidden' });
    assert.equal(marked, true);
    assert.match(await notification.getByRole('status').textContent(), /Nieodczytane grupy: 0/);
    assert.equal(await notification.getByRole('link', { name: 'Otwórz widok' }).getAttribute('href'), '#view-tournaments');
    assert.ok(await notification.getByRole('button', { name: 'Odśwież powiadomienia' })
      .evaluate(element => element === document.activeElement));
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
