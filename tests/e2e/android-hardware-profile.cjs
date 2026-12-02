const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const workerPage = path.resolve(__dirname, '../../remote_worker_gui/public/index.html');

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/usr/bin/chromium',
    headless: true, chromiumSandbox: true,
  });
  try {
    for (const [width, height] of [[360,800],[390,844],[430,932],[844,390],[1348,926]]) {
      const page = await browser.newPage({serviceWorkers:"block", viewport: { width, height } });
      try {
        await page.route('**/*', route => route.request().url() === 'http://worker.test/' ?
          route.fulfill({ path: workerPage }) : route.abort());
        await page.addInitScript(() => {
          window.profileReads = 0;
          window.resourceReads = 0;
          window.resourceEnabled = false;
          window.telemetryChanges = [];
          window.telemetryVisible = [];
          window.telemetryState = 'off_local';
          window.telemetryFences = 0;
          window.__TAURI__ = { core: { invoke: async (command, args) => {
            if (command === 'phone_inference_supported') return true;
            if (command === 'sync_worker_telemetry') {
              window.telemetryVisible.push(args.foreground);
              return {state: args.foreground ? window.telemetryState : 'paused'};
            }
            if (command === 'set_telemetry_sharing') {
              window.telemetryChanges.push(args.enabled);
              window.telemetryState = args.enabled ? 'on' : 'revoke_pending';
              return {state:window.telemetryState};
            }
            if (command === 'reconcile_telemetry_consent') {
              window.telemetryChanges.push('reconcile');
              window.telemetryState = 'off_confirmed';
              return {state:window.telemetryState};
            }
            if (command === 'pause_worker_telemetry') {
              window.telemetryFences++;
              window.telemetryState='uncertain';
              return null;
            }
            if (command === 'worker_status') return { connected: false, running: false };
            if (command === 'inspect_phone_local_model') return { status: 'unavailable' };
            if (command === 'set_local_resource_monitoring') {
              window.resourceEnabled = args.enabled;
              return null;
            }
            if (command === 'inspect_android_resource_snapshot') {
              if (!window.resourceEnabled) throw Error('No opt-in');
              window.resourceReads++;
              return { schema_version: 1, sample_id: 'fixture-' + window.resourceReads,
                observed_at_ms: Date.now(), battery_percent: 0, charging: false, app_storage_available_bytes: 0 };
            }
            if (command === 'inspect_android_hardware_profile') {
              const attempt = ++window.profileReads;
              if (attempt > 1) throw Error('Unavailable');
              return { schema_version: 1,
                declared: { manufacturer: 'Fixture', model: 'TestPhone'.repeat(12),
                  supported_abis: ['arm64-v8a'], android_api: 34, vulkan_advertised: false },
                detected: { process_logical_processors: 8, kernel_memory_total_bytes: 8 * 1073741824,
                  cpu_features: ['neon'] } };
            }
            return null;
          } } };
        });
        await page.goto('http://worker.test/');
        const panel = page.locator('#androidHardwarePanel');
        await panel.waitFor();
        assert.equal(await page.evaluate(() => window.profileReads), 0);
        const button = panel.getByRole('button', { name: 'Odczytaj profil sprzętowy' });
        await button.focus();
        await page.keyboard.press('Enter');
        const values = panel.locator('#hardwareProfileValues');
        await values.waitFor();
        assert.match(await values.textContent(), /Model SoCBrak danych/);
        assert.match(await values.textContent(), /RAM dostępny dla systemu8 GiB/);
        assert.match(await values.textContent(), /Brak deklaracji obsługi/);
        assert.ok(await values.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
        const bounds = await values.boundingBox();
        assert.ok(bounds && bounds.x >= 0 && bounds.x + bounds.width <= width + 1);
        assert.ok(await button.evaluate(node => node === document.activeElement));
        await page.keyboard.press('Enter');
        await values.waitFor({ state: 'hidden' });
        assert.match(await panel.locator('#hardwareProfileStatus').textContent(), /Nie można odczytać/);
        assert.equal(await page.evaluate(() => window.profileReads), 2);
        const consent = panel.getByLabel('Pokazuj bieżące zasoby na tym urządzeniu');
        assert.equal(await consent.isChecked(), false);
        assert.equal(await page.evaluate(() => window.resourceReads), 0);
        await consent.check();
        const readings = panel.locator('#resourceSnapshotValues');
        await readings.waitFor();
        assert.match(await readings.textContent(), /CPU urządzeniaBrak danych/);
        assert.match(await readings.textContent(), /Bateria0%/);
        assert.match(await readings.textContent(), /ŁadowanieNie/);
        await page.reload();
        await readings.waitFor();
        assert.equal(await consent.isChecked(), true);
        await page.evaluate(() => {
          Object.defineProperty(document, 'hidden', { configurable: true, value: true });
          document.dispatchEvent(new Event('visibilitychange'));
        });
        await readings.waitFor({ state: 'hidden' });
        await page.waitForFunction(() => window.resourceEnabled === false);
        await page.evaluate(() => {
          Object.defineProperty(document, 'hidden', { configurable: true, value: false });
          document.dispatchEvent(new Event('visibilitychange'));
        });
        await readings.waitFor();
        await consent.uncheck();
        await readings.waitFor({ state: 'hidden' });
        await page.waitForFunction(() => window.resourceEnabled === false);
        assert.equal(await page.evaluate(() =>
          localStorage.getItem('arena-worker-local-resource-monitoring-v1')), null);
        const sharingStatus = panel.locator('#telemetrySharingStatus');
        await page.waitForFunction(() => window.telemetryVisible.includes(true));
        assert.deepEqual(await page.evaluate(() => window.telemetryChanges), []);
        assert.match(await sharingStatus.textContent(), /wyłączone lokalnie/);
        const enable = panel.getByRole('button', {name:'Włącz udostępnianie'});
        await enable.focus();
        await page.keyboard.press('Enter');
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus').textContent.includes('włączone na pierwszym planie'));
        await panel.getByRole('button', {name:'Wyłącz udostępnianie'}).click();
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus').textContent.includes('odwołanie oczekuje'));
        await panel.getByRole('button', {name:'Uzgodnij i wyłącz zgodę na bieżącym połączeniu'}).click();
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus').textContent.includes('Arena potwierdziła'));
        assert.deepEqual(await page.evaluate(() => window.telemetryChanges), [true,false,'reconcile']);
        await page.locator('#server').fill('https://other.example');
        await page.waitForFunction(() => window.telemetryFences > 0);
        assert.match(await sharingStatus.textContent(), /wstrzymane/);
        await page.evaluate(() => {
          Object.defineProperty(document, 'hidden', {configurable:true,value:true});
          document.dispatchEvent(new Event('visibilitychange'));
        });
        await page.waitForFunction(() => window.telemetryVisible.includes(false));
        assert.deepEqual(await page.evaluate(() => window.telemetryChanges), [true,false,'reconcile']);
        console.log(width + '×' + height + ' · pomiary lokalne, jawna zgoda, odwołanie i lifecycle PASS');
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
