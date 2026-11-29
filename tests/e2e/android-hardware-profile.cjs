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
          window.__TAURI__ = { core: { invoke: async command => {
            if (command === 'phone_inference_supported') return true;
            if (command === 'worker_status') return { connected: false, running: false };
            if (command === 'inspect_phone_local_model') return { status: 'unavailable' };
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
        const values = panel.locator('dl');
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
        assert.match(await panel.getByRole('status').textContent(), /Nie można odczytać/);
        assert.equal(await page.evaluate(() => window.profileReads), 2);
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
