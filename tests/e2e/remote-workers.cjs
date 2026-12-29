const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

const root = path.resolve(__dirname, '../..');
const assets = {
  '/remote-workers': ['remote_workers.html', 'text/html'],
  '/assets/theme-tokens.css': ['web/css/theme-tokens.css', 'text/css'],
  '/assets/theme.js': ['web/js/theme.js', 'text/javascript'],
  '/assets/arena.css': ['web/css/arena.css', 'text/css'],
  '/assets/remote-workers.css': ['web/css/remote-workers.css', 'text/css'],
  '/assets/panel-icons.js': ['web/js/panel-icons.js', 'text/javascript'],
  '/assets/csrf-client.js': ['web/js/csrf-client.js', 'text/javascript'],
  '/assets/remote-workers.js': ['web/js/remote-workers.js', 'text/javascript'],
  '/assets/panel-notify.js': ['web/js/panel-notify.js', 'text/javascript'],
  '/assets/worker-credential-admin.js': ['web/js/worker-credential-admin.js', 'text/javascript'],
  '/assets/worker-commands.js': ['web/js/worker-commands.js', 'text/javascript'],
  '/assets/worker-limits.js': ['web/js/worker-limits.js', 'text/javascript'],
};
for (const family of ['inter', 'space-grotesk', 'jetbrains-mono']) {
  for (const subset of ['latin', 'latin-ext']) {
    const name = `${family}-${subset}-wght-normal.woff2`;
    assets[`/assets/fonts/${name}`] = [`web/vendor/fonts/${name}`, 'font/woff2'];
  }
}
const now = 1795920000;
const workers = [
  {worker_id: 'android_' + 'a'.repeat(88), presence: 'online', credential_status: 'active',
    heartbeat_at: now - 5, durable_state: 'running', assignment: {job_id: 'job_12345678'},
    capability: {reported_model_sha256: '12345678'.repeat(8), fresh: true},
    telemetry_ref: {enabled: true, profile: {payload: {declared: {manufacturer: 'Arenaphone', model: 'test'}}},
      resources: {fresh: true, observed_at_ms: (now - 2) * 1000, received_at_ms: now * 1000,
        payload: {battery_percent: 0, charging: false, system_cpu_busy_percent: null,
          battery_temperature_c: 36.5, thermal_headroom: 0.7, thermal_status: 0}}}},
    {worker_id: 'worker_stale', presence: 'stale', credential_status: 'revoked',
    telemetry_ref: {enabled: true, resources: {fresh: false, payload: {battery_percent: 12, battery_temperature_c: null, thermal_status: 2}}}},
    {worker_id: 'worker_offline', presence: 'offline', credential_status: 'expired',
    telemetry_ref: {enabled: false}},
  {worker_id: 'worker_without_tasks', presence: 'unknown', credential_status: 'active'},
];

async function run() {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/usr/bin/chromium',
    headless: true,
    chromiumSandbox: true,
  });
  try {
    for (const [width, height] of [[360, 780], [390, 844], [430, 932], [844, 390], [1348, 900]]) {
      const page = await browser.newPage({serviceWorkers:"block",viewport: {width, height}});
      try {
        let registryStatus = 200;
        await page.route('**/*', route => {
          const url = new URL(route.request().url());
          if (url.origin !== 'http://arena.test') return route.abort();
          const pathname = url.pathname;
          if (pathname in assets) {
            const [filename, contentType] = assets[pathname];
            return route.fulfill({contentType, body: readFileSync(path.join(root, filename))});
          }
          if (pathname === '/api/remote-workers/registry') {
            assert.equal(route.request().method(), 'GET');
            return route.fulfill({status: registryStatus, json: {observed_at: now, workers}});
          }
          if (pathname === '/api/remote-workers/versions') {
            return route.fulfill({json: {versions: [
              {worker_id: workers[0].worker_id, app_version: '0.1.3', installed_version_code: 1003,
                selected_channel: 'latest', evidence_kind: 'package_manager', received_at: now - 5},
              {worker_id: 'worker_stale', app_version: '0.1.2', stale: true,
                selected_channel: 'pre-release', evidence_kind: 'declared', received_at: now - 90000},
            ]}});
          }
          if (pathname === '/api/remote-workers/update-history') {
            return route.fulfill({json: {observed_at: now, workers: [{worker_id: workers[0].worker_id, operations: [{
              operation_id: 'a'.repeat(32), previous_version_code: 1006, target_version_code: 1007,
              release_identity: 'b'.repeat(64), channel: 'latest', state: 'succeeded',
              last_phase: 'confirmed_after_restart', reason_code: null, gap: false,
              started_at: now - 120, last_observed_at: now - 60, events: [],
            }]}]}});
          }
          if (pathname === '/api/android-worker/release-candidates/v1') {
            return route.fulfill({json: {schema_version: 1, state: 'verified', verified_at: now - 60,
              expires_at: Math.floor(Date.now() / 1000) + 1800, candidates: [
                {channel: 'Latest', version_code: 1010, version_name: '0.1.9'},
              ]}});
          }
          if (pathname === '/api/remote-workers/metrics') {
            return route.fulfill({json: {workers: [{
              worker_id: 'worker_stale', tasks: 2, successes: 2, errors: 0, cancelled: 0,
              duration_ms: 36000, cpu_ms: 36000, gpu_ms: 0, moves: 2, last_activity: now - 50,
            }]}});
          }
          return route.abort();
        });
        await page.goto('http://arena.test/remote-workers');
        await page.getByText('worker_without_tasks', {exact: true}).waitFor();
        await page.locator('#rows').getByText('worker_stale', {exact: true}).waitFor();
        assert.equal(await page.getByRole('listitem').count(), 4);
        assert(await page.getByText('versionCode 1006 → 1007', {exact: false}).isVisible());
        assert(await page.getByText('Zainstalowano (potwierdzone po restarcie)', {exact: false}).isVisible());
        assert.equal(await page.getByText('Brak zgłoszonych aktualizacji.', {exact: false}).count(), 3);
        assert(await page.getByText('0.1.3', {exact: true}).isVisible());
        assert(await page.getByText('0.1.2 (nieświeży raport)', {exact: true}).isVisible());
        assert(await page.getByText('1003', {exact: true}).isVisible());
        assert(await page.getByText('Dostępna nowsza wersja: 0.1.9 (kod 1010).', {exact: true}).isVisible());
        assert.equal(await page.locator('[data-release-status="outdated"]').count(), 1);
        assert.equal(await page.locator('[data-release-status="unknown"]').count(), 3);
        for (const label of ['Online', 'Sygnał nieświeży', 'Offline', 'Brak sygnału', 'Cofnięte', 'job_12345678', 'Bieżąca próbka', 'Ostatnia próbka jest nieświeża', 'Brak aktywnej zgody', '0%', 'Arenaphone test',
          '36,5 °C (bateria) · nagrzanie 70% · Norma (0)', 'Umiarkowane (2)']) {
          assert(await page.getByText(label, {exact: true}).isVisible());
        }
        const refresh = page.getByRole('button', {name: 'Odśwież'});
        assert.equal(await refresh.locator('svg').count(), 1);
        assert(await page.locator('h1').isVisible());
        assert(await page.evaluate(() => {
          const viewport = document.documentElement.clientWidth;
          const textNodes = [...document.querySelectorAll('.worker-grid h3, .worker-grid dt, .worker-grid dd')];
          return document.documentElement.scrollWidth <= viewport + 1 && textNodes.every(node => {
            const range = document.createRange();
            range.selectNodeContents(node);
            return [...range.getClientRects()].every(rect => rect.left >= 0 && rect.right <= viewport);
          });
        }));
        await page.keyboard.press('Tab');
        await page.keyboard.press('Tab');
        assert(await refresh.evaluate(button => button === document.activeElement && button.matches(':focus-visible')));
        registryStatus = 401;
        await page.keyboard.press('Enter');
        await page.getByText('Sesja wygasła.', {exact: false}).waitFor();
        assert.equal(await page.getByRole('listitem').count(), 0);
        console.log(`PASS ${width}x${height}`);
      } finally {
        await page.close();
      }
    }
    // Admin card: token shown once, never persisted, step-up password cleared.
    {
      const page = await browser.newPage({serviceWorkers: 'block', viewport: {width: 390, height: 844}});
      try {
        let role = 'ADMIN';
        let createBody = null;
        let labelBody = null;
        let rotateBody = null;
        let hideBody = null;
        let releaseBody = null;
        let limitsBody = null;
        const proposals = [];
        await page.route('**/*', route => {
          const url = new URL(route.request().url());
          if (url.origin !== 'http://arena.test') return route.abort();
          const pathname = url.pathname;
          if (pathname in assets) {
            const [filename, contentType] = assets[pathname];
            return route.fulfill({contentType, body: readFileSync(path.join(root, filename))});
          }
          if (pathname === '/api/auth/status') return route.fulfill({json: {authenticated: true, username: 'arena', role}});
          if (pathname === '/api/admin/worker-credentials/create') {
            createBody = JSON.parse(route.request().postData());
            return route.fulfill({status: 201, json: {committed: true, operation_id: createBody.operation_id,
              worker_id: createBody.worker_id, expires_at: now + 86400, credential_revision: 1, replayed: false,
              token: 'tok_' + 'x'.repeat(40)}});
          }
          if (pathname === '/api/admin/worker-credentials/rotate') {
            rotateBody = JSON.parse(route.request().postData());
            return route.fulfill({status: 201, json: {committed: true, operation_id: rotateBody.operation_id,
              worker_id: rotateBody.worker_id, expires_at: now + 86400, credential_revision: 2, replayed: false,
              token: 'new_' + 'y'.repeat(40)}});
          }
          if (pathname === '/api/admin/worker-labels/hide') {
            hideBody = JSON.parse(route.request().postData());
            return route.fulfill({json: {ok: true, worker_id: hideBody.worker_id, hidden: hideBody.hidden}});
          }
          if (pathname === '/api/admin/worker-preparation/release') {
            releaseBody = JSON.parse(route.request().postData());
            return route.fulfill({status: 409, json: {error: 'not_expired', reason_code: 'not_expired'}});
          }
          if (pathname === '/api/admin/worker-limits/propose') {
            limitsBody = JSON.parse(route.request().postData());
            proposals.splice(0, 1, {worker_id: limitsBody.worker_id, proposal_id: 'a'.repeat(32), state: 'pending',
              actor: 'arena', created_at: now, delivered_at: null, finished_at: null, limits: limitsBody.limits});
            return route.fulfill({json: {ok: true, worker_id: limitsBody.worker_id, state: 'pending'}});
          }
          if (pathname === '/api/admin/worker-limits/withdraw') {
            Object.assign(proposals[0], {state: 'withdrawn', finished_at: now});
            return route.fulfill({json: {ok: true, state: 'withdrawn'}});
          }
          if (pathname === '/api/remote-workers/limit-proposals') return route.fulfill({json: {observed_at: now, proposals}});
          if (pathname === '/api/admin/worker-labels/set') {
            labelBody = JSON.parse(route.request().postData());
            return route.fulfill({json: {ok: true, worker_id: labelBody.worker_id, label: labelBody.label}});
          }
          if (pathname === '/api/remote-workers/registry') {
            const hidden = hideBody && hideBody.hidden;
            return route.fulfill({json: {observed_at: now, hidden_workers: hidden ? ['android_new_01'] : [],
              workers: hidden ? [] : [{worker_id: 'android_new_01', presence: 'online', credential_status: 'active'}]}});
          }
          if (pathname.startsWith('/api/remote-workers/')) return route.fulfill({json: {observed_at: now, workers: [], versions: []}});
          return route.abort();
        });
        await page.goto('http://arena.test/remote-workers');
        await page.getByRole('heading', {name: 'Dodaj workera i wygeneruj token'}).waitFor();
        assert.equal(await page.inputValue('#worker-admin-id'), '');
        await page.getByText('skopiuj z aplikacji Worker', {exact: false}).first().waitFor();
        await page.fill('#worker-admin-id', 'android_new_01');
        await page.fill('#worker-admin-confirm', 'android_new_01');
        await page.fill('#worker-admin-label', 'Telefon Marcina');
        await page.fill('#worker-admin-password', 'example-password');
        await page.getByRole('button', {name: 'Wygeneruj token'}).click();
        await page.locator('#worker-admin-token').waitFor();
        assert.equal(await page.inputValue('#worker-admin-token'), 'tok_' + 'x'.repeat(40));
        assert.equal(createBody.worker_id, 'android_new_01');
        await page.waitForFunction(() => document.getElementById('worker-admin-status').textContent.includes('Zapisano nazwę'));
        assert.deepEqual(labelBody, {worker_id: 'android_new_01', label: 'Telefon Marcina'});
        // Per-Worker actions open from the card with the identifier already set.
        const card = page.locator('#worker-registry');
        const dialog = page.locator('dialog.worker-action-dialog');
        const act = async name => {
          if (await dialog.isVisible()) await dialog.getByRole('button', {name: 'Zamknij'}).click();
          const menu = card.locator('details.worker-status-menu').first();
          // A refresh of the list may redraw the card and close the menu between the two clicks.
          for (let attempt = 1; !await dialog.isVisible(); attempt++) {
            try {
              if (!await menu.evaluate(node => node.open)) await menu.locator('summary').click({timeout: 2000});
              await card.getByRole('button', {name, exact: true}).click({timeout: 2000});
            } catch (error) { if (attempt === 5) throw error; }
          }
        };
        await act('Zmień nazwę');
        assert.equal(await page.inputValue('#worker-label-id'), 'android_new_01');
        assert.equal(await page.locator('#worker-label-id').isVisible(), false);
        await page.fill('#worker-label-name', 'Telefon Ania');
        await page.getByRole('button', {name: 'Zapisz nazwę'}).click();
        await page.waitForFunction(() => document.getElementById('worker-label-status').textContent.includes('Telefon Ania'));
        assert.deepEqual(labelBody, {worker_id: 'android_new_01', label: 'Telefon Ania'});
        await dialog.getByRole('button', {name: 'Zamknij'}).click();
        assert.equal(createBody.ttl_seconds, 30 * 86400);
        assert.match(createBody.operation_id, /^[0-9a-f]{32}$/);
        assert.equal(await page.inputValue('#worker-admin-password'), '');
        const stored = await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]) + document.cookie + location.href);
        assert(!stored.includes('tok_xxxx'));
        await page.getByRole('button', {name: 'Gotowe, usuń token z ekranu'}).click();
        assert.equal(await page.locator('#worker-admin-token').count(), 0);
        // #912: only the chosen limits are proposed; a wrong number is not sent.
        await act('Limity');
        await dialog.getByText('Nie wysłano jeszcze żadnej propozycji.').waitFor();
        const send = dialog.getByRole('button', {name: 'Wyślij propozycję'});
        await send.click();
        await dialog.getByText('Wybierz co najmniej jeden limit do zmiany.').waitFor();
        await dialog.getByLabel('Rezerwa dysku', {exact: true}).selectOption('Własna wartość');
        await dialog.getByLabel('Rezerwa dysku, GB, wartość').fill('1.5.0');
        await send.click();
        await dialog.getByText('Nieprawidłowa wartość: Rezerwa dysku.').waitFor();
        assert.equal(limitsBody, null);
        await dialog.getByLabel('Rezerwa dysku, GB, wartość').fill('5,5');
        await dialog.getByLabel('Minimalna bateria', {exact: true}).selectOption('Bez limitu');
        await dialog.getByLabel('Wymagane ładowanie', {exact: true}).selectOption('Tak');
        await send.click();
        await dialog.getByText('czeka, aż telefon ją odbierze', {exact: false}).waitFor();
        assert.deepEqual(limitsBody, {worker_id: 'android_new_01', limits: {
          disk_reserve_bytes: {state: 'configured', value: 5500000000},
          min_battery_percent: {state: 'not_configured'}, require_charging: {state: 'configured', value: true}}});
        assert.deepEqual(await dialog.locator('#worker-limits-list li').allTextContents(),
          ['Rezerwa dysku: 5,5 GB', 'Minimalna bateria: Bez limitu', 'Wymagane ładowanie: Tak']);
        assert(await page.evaluate(() => { const d = document.querySelector('dialog.worker-action-dialog'); return d.scrollWidth <= d.clientWidth + 1; }));
        await dialog.getByRole('button', {name: 'Wycofaj propozycję'}).click();
        await dialog.getByText('Wycofane', {exact: false}).waitFor();
        assert.equal(await dialog.getByRole('button', {name: 'Wycofaj propozycję'}).isVisible(), false);
        // #830: release an expired, unreported GGUF preparation hold.
        await act('Zwolnij rezerwację');
        await page.locator('#worker-prep-release-form').getByRole('button', {name: 'Zwolnij rezerwację'}).click();
        await page.waitForFunction(() => document.getElementById('worker-prep-release-status').textContent.includes('Rezerwacja jeszcze trwa'));
        assert.deepEqual(releaseBody, {worker_id: 'android_new_01', confirm_worker_id: 'android_new_01'});
        // Rotation: new token for an existing id, shown once, never stored.
        await act('Nowy token');
        await page.fill('#worker-rotate-password', 'example-password');
        await page.getByRole('button', {name: 'Wygeneruj nowy token'}).click();
        await page.locator('#worker-rotate-token').waitFor();
        assert.equal(await page.inputValue('#worker-rotate-token'), 'new_' + 'y'.repeat(40));
        assert.equal(rotateBody.worker_id, 'android_new_01');
        assert.equal(rotateBody.confirm_worker_id, 'android_new_01');
        assert.match(rotateBody.operation_id, /^[0-9a-f]{32}$/);
        assert.equal(await page.inputValue('#worker-rotate-password'), '');
        const storedRotate = await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]) + document.cookie + location.href);
        assert(!storedRotate.includes('new_yyyy'));
        // Closing the dialog drops the token from the page.
        await dialog.getByRole('button', {name: 'Zamknij'}).click();
        assert.equal(await page.locator('#worker-rotate-token').count(), 0);
        // Hide from the card, show again from the list of hidden Workers.
        await act('Ukryj');
        await page.locator('#worker-hide-form').getByRole('button', {name: 'Ukryj', exact: true}).click();
        await page.locator('#worker-hidden-list').getByText('android_new_01').waitFor();
        assert.deepEqual(hideBody, {worker_id: 'android_new_01', hidden: true});
        assert.equal(await dialog.isVisible(), false);
        await page.getByRole('button', {name: 'Pokaż ponownie'}).click();
        await page.waitForFunction(() => document.getElementById('worker-hidden-status').textContent.includes('Pokazano android_new_01'));
        assert.deepEqual(hideBody, {worker_id: 'android_new_01', hidden: false});
        // A non-admin session never sees the card.
        role = 'OPERATOR';
        await page.goto('http://arena.test/remote-workers');
        await page.getByText('Zarejestrowane urządzenia').waitFor();
        await page.waitForTimeout(300);
        assert.equal(await page.locator('#worker-credential-admin').isVisible(), false);
        console.log('PASS worker credential admin card');
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
