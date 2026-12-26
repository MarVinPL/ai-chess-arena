const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../..');
const assets = new Map([
  ['theme.js', 'js'], ['arena.js', 'js'], ['navigation.js', 'js'], ['panel-icons.js', 'js'], ['csrf-client.js', 'js'], ['kiosk-mode.js', 'js'], ['eval-bar.js', 'js'], ['multi-board.js', 'js'], ['panel-notify.js', 'js'], ['panel-alerts.js', 'js'], ['move-telemetry.js', 'js'], ['elo-history.js', 'js'], ['tournament-bundle.js', 'js'], ['eco-openings.js', 'js'], ['replay-player.js', 'js'], ['board-shortcuts.js', 'js'], ['leaderboard-tools.js', 'js'], ['model-analytics.js', 'js'], ['fen-sandbox.js', 'js'], ['sound-fx.js', 'js'],
  ['theme-tokens.css', 'css'], ['arena.css', 'css'], ['navigation.css', 'css'], ['board-redesign.css', 'css'], ['kiosk-mode.css', 'css'], ['eval-bar.css', 'css'], ['multi-board.css', 'css'], ['panel-alerts.css', 'css'], ['move-telemetry.css', 'css'], ['elo-history.css', 'css'], ['eco-openings.css', 'css'], ['replay-player.css', 'css'], ['board-shortcuts.css', 'css'], ['leaderboard-tools.css', 'css'], ['model-analytics.css', 'css'], ['fen-sandbox.css', 'css'], ['sound-fx.css', 'css'],
]);

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/usr/bin/chromium',
    headless: true, chromiumSandbox: true,
  });
  try {
    for (const [width, height] of [[360,800],[390,844],[430,932],[844,390],[1348,926]]) {
      const page = await browser.newPage({serviceWorkers:"block", viewport: { width, height } });
      const requests = [];
      try {
        await page.route('**/*', route => {
          const url = new URL(route.request().url());
          if (url.origin !== 'http://arena.test') return route.abort();
          if (url.pathname === '/') return route.fulfill({ path: path.join(root, 'index.html') });
          const asset = url.pathname.slice(8);
          if (url.pathname.startsWith('/assets/') && assets.has(asset)) {
            return route.fulfill({ path: path.join(root, 'web', assets.get(asset), asset) });
          }
          const tournament = { id: 7, name: 'Test E2E', status: 'planned' };
          const count = { completed: 0, planned: 2 };
          const fixtures = {
            '/api/tournaments': [tournament],
            '/api/tournaments/7/view': { tournament, progress: { league: count, draft: count, total: count },
              eta: { state: 'after_resume', quality: 'limited', lower_seconds: 120, upper_seconds: 360,
                computed_at: Date.now()/1000, sample_counts: { league: 3 } } },
            '/api/state': { moves: [], memory_mb: {} },
          };
          if (url.pathname.endsWith('/statistics')) {
            requests.push(url.search);
            return route.fulfill({ json: { calendar_game_seconds: { samples: 0, mean: null, median: null },
              players: [{ name: 'DługiIdentyfikatorModelu'.repeat(10), wins: 0, draws: 0, losses: 0,
                failed: 0, adjudicated: 0, win_rate: null, configurations: [] }] } });
          }
          return route.fulfill({ json: fixtures[url.pathname] ?? [] });
        });
        await page.goto('http://arena.test/');
        await page.locator('[data-view-link="tournaments"]').click();
        await page.waitForFunction(() => document.querySelector('#tournament-detail-title').textContent.includes('#7'));
        assert.match(await page.locator('#tournament-eta').textContent(), /2 min – 6 min od wznowienia/);
        await page.getByLabel('Faza', { exact: true }).selectOption('draft');
        await page.getByRole('button', { name: 'Pokaż statystyki' }).click();
        const list = page.locator('#tournament-statistics-list');
        await list.getByText('Brak pomiarów ruchu.').waitFor();
        assert.match(await list.textContent(), /skuteczność: brak danych/);
        assert.deepEqual(requests, ['?stage=draft']);
        const box = await list.boundingBox();
        assert.ok(box && box.x >= 0 && box.x + box.width <= width + 1);
        assert.ok(await list.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
        console.log(width + '×' + height + ' · wybór fazy, braki pomiarów i reflow PASS');
      } finally {
        await page.context().close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
