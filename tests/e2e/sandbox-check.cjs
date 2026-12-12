'use strict';
const assert = require('node:assert/strict');

function verifySandbox(status, args) {
  assert.ok(Array.isArray(args) && args.length, 'Browser command line unavailable');
  const prohibited = new Set(['--no-sandbox', '--disable-setuid-sandbox',
    '--disable-seccomp-filter-sandbox', '--disable-namespace-sandbox',
    '--disable-gpu-sandbox', '--single-process', '--no-zygote']);
  for (const arg of args) {
    assert.ok(!prohibited.has(arg.split('=')[0]), 'Prohibited browser argument: ' + arg);
  }
  assert.match(status, /You are adequately sandboxed[.!]/i, 'Chromium reports no adequate sandbox');
  for (const label of ['PID namespaces', 'Network namespaces', 'Seccomp-BPF sandbox']) {
    const row = new RegExp('^' + label + '[\\t ]+Yes\\s*$', 'mi');
    assert.match(status, row, 'Missing active sandbox layer: ' + label);
  }
}

async function probe() {
  assert.equal(process.platform, 'linux');
  assert.notEqual(process.getuid(), 0, 'Root browser is not permitted');
  assert.ok(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE, 'Explicit browser path required');
  const { chromium } = require('playwright');
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    headless: true,
    chromiumSandbox: true,
    // CDP Browser.getBrowserCommandLine requires automation mode; this does not disable sandboxing.
    args: ['--enable-automation'],
    timeout: 30000
  });
  try {
    await verifyBrowserSandbox(browser);
  } finally {
    await browser.close();
  }
}

async function verifyBrowserSandbox(browser) {
  const session = await browser.newBrowserCDPSession();
  try {
    const { arguments: args } = await session.send('Browser.getBrowserCommandLine');
    const page = await browser.newPage({ locale: 'en-US' });
    try {
      await page.goto('chrome://sandbox/', { timeout: 15000 });
      const status = await page.locator('body').innerText({ timeout: 15000 });
      console.log(status);
      verifySandbox(status, args);
      console.log('Sandbox PASS; Chromium ' + browser.version());
    } finally { await page.close(); }
  } finally { await session.detach(); }
}

module.exports = { verifySandbox, verifyBrowserSandbox };
if (require.main === module) probe().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
