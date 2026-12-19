const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

const root = path.resolve(__dirname, '../..');
const assets = {
  '/graph': ['graph.html', 'text/html'],
  '/assets/theme-tokens.css': ['web/css/theme-tokens.css', 'text/css'],
  '/assets/theme.js': ['web/js/theme.js', 'text/javascript'],
  '/assets/arena.css': ['web/css/arena.css', 'text/css'],
  '/assets/arena-graph.css': ['web/css/arena-graph.css', 'text/css'],
  '/assets/arena-graph.js': ['web/js/arena-graph.js', 'text/javascript'],
};
for (const family of ['inter', 'space-grotesk', 'jetbrains-mono']) {
  for (const subset of ['latin', 'latin-ext']) {
    const name = `${family}-${subset}-wght-normal.woff2`;
    assets[`/assets/fonts/${name}`] = [`web/vendor/fonts/${name}`, 'font/woff2'];
  }
}
const hold = value => ({value, markers: value === 'HOLD' ? ['HOLD'] : []});
const node = (number, extra) => Object.assign({number, kind: 'ISSUE', classification: 'ISSUE', state: 'OPEN', draft: null,
  hold: hold('UNKNOWN'), blocked: 'NO', labels: ['alpha'], queues: [], open_blockers: []}, extra);
const model = {schema: 'AG03-MODEL-V1', status: 'COMPLETE', counts: {}, closing_references: 'PARTIAL/UNKNOWN',
  nodes: [node(1, {classification: 'EPIC'}), node(2), node(3, {blocked: 'YES', open_blockers: [2], hold: hold('HOLD'), queues: ['q1']}),
    node(4, {state: 'CLOSED', labels: ['beta']}), node(5, {kind: 'PR', classification: 'PR', draft: true, blocked: 'UNKNOWN', labels: []})],
  edges: [
    {type: 'PARENT_OF', from: 1, to: 2, evidence: ['E10:sub_issues']},
    {type: 'PARENT_OF', from: 1, to: 3, evidence: ['E10:sub_issues']},
    {type: 'BLOCKS', from: 2, to: 3, evidence: ['E11:blocked_by', 'E12:blocking']},
    {type: 'QUEUE_NEXT', from: 2, to: 3, evidence: ['BLOCKS'], queue: 'q1'},
    {type: 'PARENT_OF', from: 1, to: 4, evidence: ['E10:sub_issues']}]};

async function run() {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/usr/bin/chromium',
    headless: true,
    chromiumSandbox: process.env.PLAYWRIGHT_NO_SANDBOX ? false : true,
  });
  try {
    for (const [mode, payload] of [['ok', {state: 'OK', sha256: 'a'.repeat(64), model}], ['empty', {state: 'EMPTY'}],
      ['invalid', {state: 'INVALID', reason: 'SCHEMA_MISMATCH'}]]) {
      for (const [width, height] of [[360, 780], [844, 390], [1348, 900]]) {
        const page = await browser.newPage({serviceWorkers: 'block', viewport: {width, height}});
        const problems = [];
        page.on('pageerror', e => problems.push(e.message));
        page.on('console', m => { if (m.type() === 'error') problems.push(m.text()); });
        try {
          await page.route('**/*', route => {
            const url = new URL(route.request().url());
            if (url.origin !== 'http://arena.test') { problems.push('external ' + url.href); return route.abort(); }
            if (url.pathname in assets) {
              const [filename, contentType] = assets[url.pathname];
              return route.fulfill({contentType, body: readFileSync(path.join(root, filename))});
            }
            if (url.pathname === '/api/arena-graph/model') {
              assert.equal(route.request().method(), 'GET');
              return route.fulfill({json: payload});
            }
            problems.push('unexpected ' + url.pathname);
            return route.abort();
          });
          await page.goto('http://arena.test/graph');
          if (mode !== 'ok') {
            await page.waitForFunction(() => /Brak pliku|nieprawidłowy/.test(document.getElementById('ag-state').textContent));
            continue;
          }
          await page.waitForFunction(() => document.getElementById('ag-tiles').children.length > 0);
          const tiles = () => page.$$eval('.ag-tile', ts => Object.fromEntries(ts.map(t => [t.lastChild.textContent, t.firstChild.textContent])));
          let t = await tiles();
          assert.equal(t['Węzły w widoku'], '4');   // default: open only (1, 2, 3, 5)
          assert.equal(t['Na grafie'], '3');        // node 5 has no selected edge kind
          assert.equal(t['Krawędzie'], '3');        // 2 parent + 1 blocks (4 is closed)
          await page.check('input[data-group="state"][data-value="CLOSED"]');
          t = await tiles();
          assert.equal(t['Węzły w widoku'], '5');
          assert.equal(t['Krawędzie'], '4');
          await page.check('input[data-group="edge"][data-value="QUEUE_NEXT"]');
          t = await tiles();
          assert.equal(t['Krawędzie'], '5');
          await page.check('input[data-group="hold"][data-value="HOLD"]');   // AND across groups, OR inside
          t = await tiles();
          assert.equal(t['Węzły w widoku'], '1');
          await page.click('#ag-reset');
          t = await tiles();
          assert.equal(t['Węzły w widoku'], '4');
          // #727: closed toggle, 2D tree layout, fit button, pinch gesture
          await page.click('#ag-closed');
          assert.equal(await page.getAttribute('#ag-closed', 'aria-pressed'), 'true');
          assert.equal(await page.isChecked('input[data-group="state"][data-value="CLOSED"]'), true);
          t = await tiles();
          assert.equal(t['Węzły w widoku'], '5');
          await page.click('#ag-closed');
          t = await tiles();
          assert.equal(t['Węzły w widoku'], '4');
          await page.click('#ag-tree');
          assert.equal(await page.getAttribute('#ag-tree', 'aria-pressed'), 'true');
          assert.equal(await page.getAttribute('#ag-force', 'aria-pressed'), 'false');
          t = await tiles();
          assert.equal(t['Na grafie'], '3');
          await page.click('#ag-fit');
          await page.evaluate(() => {
            const c = document.getElementById('ag-canvas'), r = c.getBoundingClientRect();
            const ev = (type, id, x) => c.dispatchEvent(new PointerEvent(type, {pointerId: id, clientX: r.left + x, clientY: r.top + 60, bubbles: true}));
            ev('pointerdown', 11, 60); ev('pointerdown', 12, 100);
            ev('pointermove', 11, 40); ev('pointermove', 12, 140);
            ev('pointerup', 11, 40); ev('pointerup', 12, 140);
          });
          await page.click('#ag-force');
          assert.equal(await page.getAttribute('#ag-force', 'aria-pressed'), 'true');
          const canvasH = await page.$eval('#ag-canvas', c => c.getBoundingClientRect().height);
          assert.ok(canvasH <= 561, 'canvas too tall ' + canvasH);
          const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
          assert.ok(overflow <= 1, 'horizontal overflow ' + overflow);
          await page.locator('#ag-canvas').scrollIntoViewIfNeeded();
          const box = await page.locator('#ag-canvas').boundingBox();
          const view = page.viewportSize();
          let found = false;
          for (let x = 4; x < box.width && !found; x += 6) {
            for (let y = 4; y < Math.min(box.height, view.height - box.y - 2) && !found; y += 6) {
              await page.mouse.click(box.x + x, box.y + y);
              found = await page.evaluate(() => !!document.querySelector('#ag-info a'));
            }
          }
          assert.ok(found, 'no node selectable');
          const href = await page.$eval('#ag-info a', a => a.href);
          assert.match(href, /^https:\/\/github\.com\/MarVinPL\/ai-chess-arena\/issues\/[1-9][0-9]*$/);
          assert.equal(await page.$eval('#ag-info a', a => a.rel), 'noopener noreferrer');
        } finally {
          assert.deepEqual(problems, [], `${mode} ${width}: ${problems}`);
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
}
run().then(() => console.log('arena-graph e2e: PASS'), error => { console.error(error); process.exit(1); });
