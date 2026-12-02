'use strict';
const assert = require('node:assert/strict');
const { chromium, devices } = require('playwright');
const { source, version } = require('axe-core');
const { serveFixture, views, tabs } = require('./panel-reflow.cjs');

const tags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22a', 'wcag22aa'];
const results = [];
async function scan(page, label) {
  const result = await page.evaluate(async tags => {
    const result = await axe.run(document, { runOnly: { type: 'tag', values: tags } });
    const details = rules => rules.map(({id, impact, nodes}) => ({
      id, impact, nodes: nodes.map(({target, failureSummary}) => ({target, failureSummary}))
    }));
    return { violations: details(result.violations), incomplete: details(result.incomplete),
      passes: result.passes.map(r => r.id), inapplicable: result.inapplicable.map(r => r.id) };
  }, tags);
  assert.ok(result.passes.length, label + ': no evaluated rules');
  results.push({label, ...result});
  console.log(JSON.stringify({ label, ...result, passes: result.passes.length, inapplicable: result.inapplicable.length }));
}
async function check(browser, name, options) {
  const context = await browser.newContext({...options, serviceWorkers: 'block'});
  try {
    let live = null;
    await context.route('**/*', route => serveFixture(route, live));
    const page = await context.newPage();
    await page.addInitScript(() => localStorage.setItem('arena.piece-style','unicode'));
    await page.goto('http://arena.test/');
    await page.locator('#arena-view-root').waitFor();
    await page.addScriptTag({content: source});
    for (const view of views) {
      await page.locator('[data-view-link="' + view + '"]').click();
      await page.locator('#view-' + view).waitFor();
      await scan(page, name + '/' + view);
      for (const key of tabs[view] || []) {
        const tab = page.locator('#view-' + view + ' [role=tab][aria-controls$="-' + key + '"]');
        await tab.click();
        assert.equal(await tab.getAttribute('aria-selected'), 'true');
        await page.locator('#' + await tab.getAttribute('aria-controls')).waitFor();
        await scan(page, name + '/' + view + '/' + key);
      }
    }
    await page.locator('[data-view-link="live"]').click();
    await page.getByLabel('Numer turnieju').fill('7');
    await page.getByRole('button', {name:'Pokaż zdarzenia'}).click();
    await page.waitForFunction(() => document.querySelector('#event-journal-list').textContent.includes('Partia rozpoczęta'));
    await page.locator('#tournament-notifications summary').click();
    await page.waitForFunction(() => document.querySelector('#tournament-notification-list').textContent.includes('Błąd wykonania turnieju'));
    await scan(page, name + '/live/notifications-events');
    await page.locator('#tournament-notifications summary').click();
    for (const [stage, state, expected] of [['game_running','active','Aktywna para:'], ['game_finished','finished','Ostatnia para:']]) {
      live = {stage, game_state:state, pairing_id:9, white:'Model A', black:'Model B', model:'Model A',
        fen:'4k3/8/8/8/8/8/4P3/4K3 w - - 0 1', moves:[], events:[]};
      await page.waitForFunction(expected => document.querySelector('#active-players').textContent.startsWith(expected), expected);
      await scan(page, name + '/live/' + stage);
    }
    await page.locator('[data-view-link="tournaments"]').click();
    await page.waitForFunction(() => document.querySelector('#tournament-eta').textContent.includes('2 min'));
    await page.getByRole('tab', {name:'Tabela', exact:true}).click();
    await page.getByRole('button', {name:'Pokaż statystyki'}).click();
    await page.waitForFunction(() => document.querySelector('#tournament-statistics-list').textContent.includes('Brak pomiarów ruchu.'));
    await scan(page, name + '/tournaments/statistics');
  } finally { await context.close(); }
}
async function negative(browser) {
  const context = await browser.newContext({serviceWorkers:'block'});
  try {
    await context.route('**/*', route => route.abort());
    const page = await context.newPage();
    await page.setContent('<!doctype html><html lang="pl"><head><title>Fixture</title></head><body><main><button id="unlabelled"></button></main></body></html>');
    await page.addScriptTag({content:source});
    const result = await page.evaluate(tags => axe.run(document, {runOnly:{type:'tag',values:tags}}), tags);
    assert.ok(result.violations.some(r => r.id === 'button-name' && r.nodes.some(n => n.target.includes('#unlabelled'))),
      'Negative fixture must trigger button-name');
    console.log('axe negative regression PASS: button-name #unlabelled');
  } finally { await context.close(); }
}
(async () => {
  const browser = await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    headless:true, chromiumSandbox:true});
  try {
    console.log('axe-core ' + version + '; WCAG tags: ' + tags.join(','));
    await negative(browser);
    await check(browser, 'desktop', {viewport:{width:1280,height:800}});
    await check(browser, 'mobile', devices['Pixel 7']);
    assert.equal(results.length, 36, 'All expected scans must execute');
    const violations = results.reduce((n,r) => n + r.violations.length, 0);
    const incomplete = results.reduce((n,r) => n + r.incomplete.length, 0);
    console.log(JSON.stringify({scans:results.length, violations, incomplete}));
    assert.equal(violations, 0, 'Confirmed axe violations; see per-state reports');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
