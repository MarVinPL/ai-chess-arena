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
      const page = await browser.newPage({ viewport: { width, height } });
      try {
        await page.route('**/*', route => route.request().url() === 'http://worker.test/' ?
          route.fulfill({ path: workerPage }) : route.abort());
        await page.addInitScript(() => {
          window.profileReads = 0;
          window.resourceReads = 0;
          window.resourceEnabled = false;
          window.telemetryShared = false;
          window.telemetryChanges = [];
          localStorage.setItem('arena-worker-installation-id-v1','android_e2e_01');
          window.__TAURI__ = { core: { invoke: async (command, args) => {
            if (command === 'phone_inference_supported') return true;
            if (command === 'worker_status') return { connected: false, running: false };
            if (command === 'inspect_phone_local_model') return { status: 'unavailable' };
            if (command === 'set_worker_telemetry_sharing') {
              window.telemetryChanges.push(args.enabled);
              window.telemetryShared = args.enabled;
              return window.telemetryShared;
            }
            if (command === 'sync_worker_telemetry') return window.telemetryShared;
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
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus')
          .textContent.includes('Udostępnianie wyłączone'));
        assert.deepEqual(await page.evaluate(() => window.telemetryChanges), []);
        const share = panel.getByRole('button', { name: 'Włącz udostępnianie' });
        await share.focus();
        await page.keyboard.press('Enter');
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus')
          .textContent.includes('Udostępnianie włączone'));
        assert.ok(await share.evaluate(node => node === document.activeElement));
        await panel.getByRole('button', { name: 'Wyłącz udostępnianie' }).click();
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus')
          .textContent.includes('Udostępnianie wyłączone'));
        assert.match(await sharingStatus.textContent(), /wyłączone/);
        assert.deepEqual(await page.evaluate(() => window.telemetryChanges), [true, false]);
        console.log(width + '×' + height + ' · ręczny odczyt, brak danych, fokus i błąd PASS');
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
