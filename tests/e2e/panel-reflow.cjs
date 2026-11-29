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
      '/api/live': { stage: 'idle', moves: [], events: [] },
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
