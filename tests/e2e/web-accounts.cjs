// Accounts and roles (#692) in a real browser against the real server: an Admin creates an
// Operator and a Viewer, each sees only their own part of the panel, and a role change ends sessions.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const path = require('node:path');
const {chromium} = require('playwright');

const PASSWORD = 'fixture-only-password';
const NEW_PASSWORD = 'another-fixture-password';
const SHOTS = process.env.WEB_ACCOUNTS_SCREENSHOTS;

async function signIn(browser, origin, user, password, width = 390) {
  const context = await browser.newContext({serviceWorkers: 'block', viewport: {width, height: 844}, deviceScaleFactor: SHOTS ? 2 : 1});
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  const refused = [], errors = [];
  page.on('response', response => { if (response.status() === 403) refused.push(new URL(response.url()).pathname); });
  page.on('pageerror', error => errors.push(String(error)));
  await page.goto(origin + '/login');
  await page.locator('input[autocomplete="username"]').fill(user);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  return {context, page, refused, errors};
}
async function shot(page, name) {
  if (SHOTS) await page.screenshot({path: path.join(SHOTS, name + '.png'), fullPage: true});
}
async function noOverflow(page) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1), 'horizontal overflow');
}

async function run(browser, origin) {
  // Admin: the account section leads to the accounts page.
  const admin = await signIn(browser, origin, 'arena', PASSWORD);
  await admin.page.waitForURL(origin + '/');
  await admin.page.locator('[data-view-link="settings"]').click();
  await admin.page.locator('#account-access').getByText('arena', {exact: true}).waitFor();
  await shot(admin.page, 'admin-ustawienia');
  await admin.page.getByRole('link', {name: 'Konta i role'}).click();
  const page = admin.page;
  await page.locator('[data-account="arena"]').waitFor();
  assert.equal(await page.locator('[data-account="arena"] button').count(), 0, 'the owner account has no actions');

  const create = async (login, role, own) => {
    await page.getByRole('button', {name: 'Dodaj konto'}).click();
    await page.locator('#account-username').fill(login);
    await page.locator('#account-role').selectOption(role);
    await page.locator('#account-password').fill(NEW_PASSWORD);
    await page.locator('#account-own-password').fill(own);
    if (login === 'ola') await shot(page, 'admin-nowe-konto');
    await page.getByRole('button', {name: 'Utwórz konto'}).click();
  };
  await create('ola', 'OPERATOR', 'wrong-admin-password');
  await page.getByText('Twoje hasło jest nieprawidłowe', {exact: false}).waitFor();
  assert.equal(await page.locator('[data-account="ola"]').count(), 0);
  await page.locator('#account-own-password').fill(PASSWORD);
  await page.getByRole('button', {name: 'Utwórz konto'}).click();
  await page.locator('[data-account="ola"]').waitFor();
  await create('widz', 'VIEWER', PASSWORD);
  await page.locator('[data-account="widz"]').waitFor();
  assert.equal(await page.locator('dialog').count(), 0, 'passwords leave the page with the dialog');
  for (const width of [320, 390, 1280]) { await page.setViewportSize({width, height: 844}); await noOverflow(page); }
  await page.setViewportSize({width: 390, height: 844});
  await shot(page, 'admin-konta');

  // Operator: starts tournaments, but no Admin tools.
  const operator = await signIn(browser, origin, 'ola', NEW_PASSWORD);
  await operator.page.waitForURL(origin + '/');
  await operator.page.locator('a[href="/remote-workers"]').first().waitFor();
  await operator.page.waitForTimeout(3000);
  await operator.page.locator('[data-view-link="models"]').click();
  assert.deepEqual(await operator.page.locator('.model-tabs button:visible').allTextContents(), ['Rejestr', 'Audyty']);
  await operator.page.locator('#model-tab-registry').press('ArrowRight');
  assert.equal(await operator.page.locator('#model-tab-audits').getAttribute('aria-selected'), 'true');
  await operator.page.locator('#model-tab-audits').press('ArrowRight');
  assert.equal(await operator.page.locator('#model-tab-registry').getAttribute('aria-selected'), 'true', 'arrows skip hidden tabs');
  assert.equal(await operator.page.locator('#model-form').isVisible(), false);
  await operator.page.locator('[data-view-link="tournaments"]').click();
  assert.equal(await operator.page.locator('#tournament-form').isVisible(), false);
  await operator.page.locator('[data-view-link="settings"]').click();
  assert.ok(await operator.page.locator('#account-access').getByText('Operator:', {exact: false}).isVisible());
  assert.equal(await operator.page.getByRole('link', {name: 'Konta i role'}).isVisible(), false);
  await shot(operator.page, 'operator-ustawienia');
  assert.equal((await operator.page.goto(origin + '/users')).status(), 403);

  // Viewer: a read-only panel that asks for nothing it may not have.
  const viewer = await signIn(browser, origin, 'widz', NEW_PASSWORD);
  await viewer.page.waitForURL(origin + '/');
  await viewer.page.locator('#board').waitFor();
  await viewer.page.waitForTimeout(3000);
  for (const id of ['step', 'run', 'stop', 'reset', 'live-worker-resources', 'hf-quarantine-shortcut']) {
    assert.equal(await viewer.page.locator('#' + id).isVisible(), false, id + ' visible to a Viewer');
  }
  assert.equal(await viewer.page.locator('a[href="/remote-workers"]:visible').count(), 0);
  await shot(viewer.page, 'obserwator-na-zywo');
  await viewer.page.locator('[data-view-link="models"]').click();
  assert.deepEqual(await viewer.page.locator('.model-tabs button:visible').allTextContents(), ['Rejestr']);
  await viewer.page.getByText('Fixture A', {exact: true}).first().waitFor();
  await shot(viewer.page, 'obserwator-modele');
  await viewer.page.locator('[data-view-link="settings"]').click();
  assert.equal(await viewer.page.locator('#model-permissions').isVisible(), false);
  assert.equal(await viewer.page.locator('#league-message').textContent(), '');
  await noOverflow(viewer.page);
  assert.deepEqual(viewer.refused, [], 'a Viewer panel must not poll refused routes');
  assert.deepEqual(operator.refused.filter(name => name !== '/users'), [], 'an Operator panel must not poll refused routes');

  // A role change ends the sessions of that account, and the change is listed.
  const card = page.locator('[data-account="widz"]');
  await page.getByRole('button', {name: 'Odśwież'}).click();
  await card.getByText('aktywne sesje: 1', {exact: false}).waitFor();
  await card.getByRole('button', {name: 'Zmień rolę'}).click();
  await page.locator('#account-role').selectOption('OPERATOR');
  await page.locator('#account-own-password').fill(PASSWORD);
  await page.getByRole('button', {name: 'Zapisz rolę'}).click();
  await card.getByText('Rola: Operator', {exact: false}).waitFor();
  await page.locator('#account-events').getByText('zmieniono rolę widz: Obserwator → Operator', {exact: false}).waitFor();
  await viewer.page.waitForURL(origin + '/login?expired=1');

  // A disabled account cannot sign in.
  await card.getByRole('button', {name: 'Wyłącz konto'}).click();
  await page.locator('#account-own-password').fill(PASSWORD);
  await page.locator('dialog').getByRole('button', {name: 'Wyłącz konto'}).click();
  await card.getByText('Wyłączone', {exact: true}).waitFor();
  const denied = await signIn(browser, origin, 'widz', NEW_PASSWORD);
  await denied.page.waitForTimeout(1500);
  assert.equal(new URL(denied.page.url()).pathname, '/login');
  await shot(page, 'admin-po-zmianach');
  for (const user of [admin, operator, viewer, denied]) {
    assert.deepEqual(user.errors, []);
    await user.context.close();
  }
  console.log('web-accounts PASS');
}

(async () => {
  const child = spawn(process.env.PYTHON || 'python3', [path.join(__dirname, 'accounts-fixture.py')], {stdio: ['ignore', 'pipe', 'inherit']});
  let browser;
  try {
    const port = await Promise.race([
      once(child.stdout, 'data').then(([data]) => Number(data.toString().trim())),
      once(child, 'exit').then(([code]) => { throw Error('fixture exited: ' + code); }),
    ]);
    assert.ok(Number.isInteger(port) && port > 0);
    browser = await chromium.launch({executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/usr/bin/chromium', headless: true, chromiumSandbox: true});
    await run(browser, 'http://localhost:' + port);
  } finally {
    if (browser) await browser.close();
    if (child.exitCode === null && child.signalCode === null) {
      const exited = once(child, 'exit');
      child.kill('SIGINT');
      await exited;
    }
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
