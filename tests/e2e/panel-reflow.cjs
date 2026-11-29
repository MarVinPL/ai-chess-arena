const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const viewports = [[360, 800], [390, 844], [430, 932], [844, 390], [1348, 926]];
const views = ['live', 'tournaments', 'models', 'history', 'settings'];
const tabs = {
  tournaments: ['standings', 'fixtures', 'bracket'],
  models: ['registry', 'catalog', 'audits', 'downloads', 'cache', 'history'],
};
const assets = new Map([
  ['arena.css', 'css'], ['navigation.css', 'css'], ['board-redesign.css', 'css'],
  ['arena.js', 'js'], ['navigation.js', 'js'], ['panel-icons.js', 'js'],
]);

async function serveFixture(route) {
  const url = new URL(route.request().url());
  if (url.origin !== 'http://arena.test' || route.request().method() !== 'GET') {
    return route.abort();
  }
  if (url.pathname === '/') {
    return route.fulfill({ path: path.join(root, 'index.html'), contentType: 'text/html' });
  }
  const file = url.pathname.replace(/^\/assets\//, '');
  const assetType = assets.get(file);
  if (assetType) {
    return route.fulfill({ path: path.join(root, 'web', assetType, file) });
  }
  if (url.pathname.startsWith('/api/')) {
    const fixtures = {
      '/api/live': { stage: 'idle', moves: [], events: [], local_resources: { observed_at: Date.now()/1000, host_cpu_percent: 18.4 } },
      '/api/remote-workers/registry': { workers: [{ worker_id: 'android_' + 'a'.repeat(70), telemetry_ref: { enabled: true, resources: { fresh: true, payload: { battery_percent: 0 } } } }] },
      '/api/tournament-events': { events: [{ at: new Date().toISOString(), tournament_id: 7, pairing_id: 9, stage: 'game_running' }], next_before: null },
      '/api/tournament-notifications': { unread_groups: 1, more: false, notifications: [{ id: 'notice-1', title: 'Błąd wykonania turnieju', severity: 'error', view: 'tournaments', tournament_id: 7, pairing_id: 9, count: 1, unread: 1 }] },
      '/api/tournaments': [{ id: 7, name: 'Test E2E', status: 'stopped' }],
      '/api/tournaments/7/view': { tournament: { id: 7, name: 'Test E2E', status: 'stopped' }, progress: { league: { completed: 0, planned: 2 }, draft: { completed: 0, planned: 0 }, total: { completed: 0, planned: 2 } }, dispatch_queue: { state: 'paused', pairings: [{ pairing_id: 9, stage: 'league', source: 'checkpoint', executor: null, white_name: 'Model'.repeat(20), black_name: 'B', white_model: {cache: 'available', blockers: []}, black_model: {cache: 'unavailable', blockers: []} }] }, eta: { state: 'after_resume', quality: 'limited', lower_seconds: 120, upper_seconds: 360, computed_at: Date.now()/1000, sample_counts: {league: 3} } },
      '/api/tournaments/7/statistics': { calendar_game_seconds: { samples: 0 }, players: [{ name: 'Model'.repeat(20), wins: 0, draws: 0, losses: 0, failed: 0, adjudicated: 0, win_rate: null, configurations: [] }] },
      '/api/state': { moves: [], models: [] },
      '/api/storage': { free_bytes: 1024 ** 3, managed_models: [] },
      '/api/model-admission': {},
    };
    return route.fulfill({ json: fixtures[url.pathname] ?? [] });
  }
  return route.abort();
}

async function checkGeometry(page, label) {
  const failures = await page.evaluate(() => {
    const width = document.documentElement.clientWidth;
    const failures = [];
    if (document.documentElement.scrollWidth > width + 1) failures.push('document overflows');
    const selector = '#arena-nav a, main .arena-view:not([hidden]), main [role="tab"], main [role="tabpanel"]:not([hidden]), #board';
    for (const node of document.querySelectorAll(selector)) {
      if (!node.getClientRects().length) continue;
      const rect = node.getBoundingClientRect();
      if (rect.left < -1 || rect.right > width + 1) failures.push(node.id || node.textContent.trim());
      if (node.matches('#arena-nav a, [role="tab"]') && (rect.width < 24 || rect.height < 24)) {
        failures.push('small target: ' + node.textContent.trim());
      }
    }
    for (const list of document.querySelectorAll('#arena-nav, main [role="tablist"]')) {
      const controls = Array.from(list.querySelectorAll('a, [role="tab"]')).filter(node => node.getClientRects().length);
      const rectangles = controls.map(node => node.getBoundingClientRect());
      for (const [index, rect] of rectangles.entries()) {
        for (const other of rectangles.slice(index + 1)) {
          if (rect.left < other.right && rect.right > other.left &&
              rect.top < other.bottom && rect.bottom > other.top) {
            failures.push('overlapping targets: ' + controls[index].textContent.trim());
          }
        }
      }
    }
    return failures;
  });
  assert.deepEqual(failures, [], label);
}

async function checkViewport(browser, width, height) {
  const page = await browser.newPage({ viewport: { width, height }, hasTouch: width <= 430 });
  const label = width + '×' + height;
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  try {
    await page.route('**/*', serveFixture);
    await page.addInitScript(() => localStorage.setItem('arena.piece-style', 'unicode'));
    await page.goto('http://arena.test/');
    await page.locator('#arena-view-root').waitFor();
    let combinations = 0;
    for (const view of views) {
      const link = page.locator('[data-view-link="' + view + '"]');
      await link.focus();
      const outline = await link.evaluate(node => getComputedStyle(node).outlineStyle);
      assert.notEqual(outline, 'none', label + ' visible navigation focus');
      await page.keyboard.press('Enter');
      assert.equal(await link.getAttribute('aria-current'), 'page');
      assert.ok(await link.evaluate(node => node === document.activeElement), label + ' focus after ' + view);
      assert.equal(await page.locator('.arena-view:visible').count(), 1);
      assert.ok(await page.locator('#view-' + view).isVisible());
      await checkGeometry(page, label + ' ' + view);
      combinations++;

      if (!tabs[view]) continue;
      const tablist = page.locator('#view-' + view + ' [role="tablist"]');
      await tablist.getByRole('tab', { selected: true }).focus();
      await page.keyboard.press('Home');
      for (const [index, key] of tabs[view].entries()) {
        if (index) await page.keyboard.press('ArrowRight');
        const selected = tablist.getByRole('tab', { selected: true });
        const panelId = await selected.getAttribute('aria-controls');
        assert.ok(panelId.endsWith('-' + key), label + ' active tab ' + key);
        assert.ok(await selected.evaluate(node => node === document.activeElement));
        assert.ok(await page.locator('#' + panelId).isVisible());
        assert.equal(await page.locator('#view-' + view + ' [role="tabpanel"]:visible').count(), 1);
        await checkGeometry(page, label + ' ' + view + '/' + key);
        combinations++;
      }
    }
    async function activate(control) {
      await control.focus();
      assert.ok(await control.evaluate(node => node.matches(':focus-visible')), label + ' keyboard focus');
      await page.keyboard.press('Enter');
    }
    async function checkContent(selector, expected) {
      const node = page.locator(selector);
      await node.waitFor({state: 'visible'});
      await page.waitForFunction(({selector, expected}) => document.querySelector(selector).textContent.includes(expected), {selector, expected});
      assert.ok(await node.evaluate(el => {
        const width = document.documentElement.clientWidth;
        const rect = el.getBoundingClientRect();
        return rect.left >= -1 && rect.right <= width + 1 && el.scrollWidth <= el.clientWidth + 1;
      }), label + ' content reflow ' + selector);
      combinations++;
    }
    await activate(page.locator('[data-view-link="live"]'));
    await checkContent('#live-panel [data-execution-resources]', 'CPU hosta: 18.4%');
    await checkContent('#live-worker-resources', 'Bateria 0%');
    await page.getByLabel('Numer turnieju').fill('7');
    await activate(page.getByRole('button', {name: 'Pokaż zdarzenia'}));
    await checkContent('#event-journal-list', 'Partia rozpoczęta');
    await activate(page.locator('#tournament-notifications summary'));
    await checkContent('#tournament-notification-list', 'Błąd wykonania turnieju');
    await activate(page.locator('#tournament-notifications summary'));
    await activate(page.locator('[data-view-link="tournaments"]'));
    await checkContent('#tournament-eta', '2 min – 6 min od wznowienia');
    await activate(page.getByRole("tab", {name: "Tabela", exact: true}));
    await activate(page.getByRole('button', {name: 'Pokaż statystyki'}));
    await checkContent('#tournament-statistics-list', 'Brak pomiarów ruchu.');
    await activate(page.getByRole('tab', {name: 'Terminarz'}));
    await checkContent('#tournament-queue', 'brak potwierdzonego wykonawcy');
    assert.deepEqual(pageErrors, [], label + ' uncaught browser errors');
    console.log(label + ' · ' + combinations + ' view and tab checks passed');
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
    for (const [width, height] of viewports) await checkViewport(browser, width, height);
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
