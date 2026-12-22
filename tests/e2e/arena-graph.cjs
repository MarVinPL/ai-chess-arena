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
  '/favicon.svg': ['web/icons/favicon.svg', 'image/svg+xml'],
  '/favicon.ico': ['web/icons/favicon.ico', 'image/x-icon'],
};
for (const family of ['inter', 'space-grotesk', 'jetbrains-mono']) {
  for (const subset of ['latin', 'latin-ext']) {
    const name = `${family}-${subset}-wght-normal.woff2`;
    assets[`/assets/fonts/${name}`] = [`web/vendor/fonts/${name}`, 'font/woff2'];
  }
}
// AG-06 (#710): the page must send the same CSP as web_panel_assets.py and show hostile text as text.
const csp = /GRAPH_CSP = \(("[^"]*")\s*\n\s*("[^"]*")\)/.exec(readFileSync(path.join(root, 'web_panel_assets.py'), 'utf8'));
assert.ok(csp, 'GRAPH_CSP not found in web_panel_assets.py');
const graphCsp = JSON.parse(csp[1]) + JSON.parse(csp[2]);
const XSS = ['<img src=x onerror="window.__xss=1">', '"><script>window.__xss=2</script>', 'javascript:window.__xss=3'];
// #843: a long title, a hostile title and (nodes 4, 5) model files without titles.
const TITLES = {1: 'EPIC: Graf zależności — zażółć gęślą jaźń ' + 'bardzo długi tytuł '.repeat(8).trim(),
  2: 'Krótki tytuł', 3: '<img src=x onerror="window.__xss=4"> tytuł'};
const hold = value => ({value, markers: value === 'HOLD' ? ['HOLD'] : []});
const node = (number, extra) => Object.assign({number, kind: 'ISSUE', classification: 'ISSUE', state: 'OPEN', draft: null,
  hold: hold('UNKNOWN'), blocked: 'NO', labels: ['alpha'], queues: [], open_blockers: []}, extra);
const model = {schema: 'AG03-MODEL-V1', status: 'COMPLETE', counts: {}, closing_references: 'PARTIAL/UNKNOWN',
  nodes: [node(1, {classification: 'EPIC', title: TITLES[1]}), node(2, {title: TITLES[2], labels: ['alpha', XSS[0]]}), node(3, {title: TITLES[3], blocked: 'YES', open_blockers: [2], hold: {value: 'HOLD', markers: ['HOLD', XSS[1]]}, queues: ['q1']}),
    node(4, {state: 'CLOSED', labels: ['beta']}), node(5, {kind: 'PR', classification: 'PR', draft: true, blocked: 'UNKNOWN', labels: []})],
  edges: [
    {type: 'PARENT_OF', from: 1, to: 2, evidence: ['E10:sub_issues']},
    {type: 'PARENT_OF', from: 1, to: 3, evidence: ['E10:sub_issues']},
    {type: 'BLOCKS', from: 2, to: 3, evidence: ['E11:blocked_by', 'E12:blocking', XSS[2]]},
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
        // Records what the canvas shows: labels are drawn in CSS pixels, left edge and baseline.
        await page.addInitScript(() => {
          const proto = CanvasRenderingContext2D.prototype, clear = proto.clearRect, fill = proto.fillText;
          window.__labels = [];
          proto.clearRect = function (...a) { window.__labels = []; return clear.apply(this, a); };
          proto.fillText = function (text, x, y) { window.__labels.push({text, x, y}); return fill.call(this, text, x, y); };
        });
        page.on('pageerror', e => problems.push(e.message));
        page.on('console', m => { if (m.type() === 'error') problems.push(m.text()); });
        try {
          await page.route('**/*', route => {
            const url = new URL(route.request().url());
            if (url.origin !== 'http://arena.test') { problems.push('external ' + url.href); return route.abort(); }
            if (url.pathname in assets) {
              const [filename, contentType] = assets[url.pathname];
              const headers = url.pathname === '/graph' ? {'Content-Security-Policy': graphCsp} : {};
              return route.fulfill({contentType, headers, body: readFileSync(path.join(root, filename))});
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
          // #843: every node in the tree has "#<n> <title>"; a title wider than the canvas ends with an ellipsis
          const labels2d = () => page.evaluate(() => window.__labels);
          let drawn = await labels2d();
          assert.deepEqual(drawn.map(l => l.text.split(' ')[0]).sort(), ['#1', '#2', '#3']);
          assert.ok(drawn.some(l => l.text === '#2 ' + TITLES[2]), JSON.stringify(drawn));
          const long = drawn.find(l => l.text.startsWith('#1 ')).text;
          assert.ok(long.endsWith('…') && ('#1 ' + TITLES[1]).startsWith(long.slice(0, -1)), long);
          assert.ok(long.length > 20, 'title cut too short: ' + long);
          // hover shows the whole title as text, leaving hides it
          await page.locator('#ag-canvas').scrollIntoViewIfNeeded();
          for (const n of [1, 3]) {
            const at = (await labels2d()).find(l => l.text.startsWith('#' + n + ' ')), c = await page.locator('#ag-canvas').boundingBox();
            await page.mouse.move(c.x + at.x + 6, c.y + at.y - 3);
            await page.waitForSelector('#ag-tip', {state: 'visible'});
            assert.equal(await page.textContent('#ag-tip'), '#' + n + ' ' + TITLES[n]);
            const tip = await page.locator('#ag-tip').boundingBox();
            assert.ok(tip.x >= 0 && tip.x + tip.width <= width, 'tooltip outside the screen ' + JSON.stringify(tip));
          }
          await page.mouse.move(1, 1);
          await page.waitForSelector('#ag-tip', {state: 'hidden'});
          // details: full title of the node and titles of all its neighbours
          const first = (await labels2d()).find(l => l.text.startsWith('#1 ')), area = await page.locator('#ag-canvas').boundingBox();
          await page.mouse.click(area.x + first.x + 6, area.y + first.y - 3);
          assert.equal(await page.textContent('#ag-info .ag-title'), TITLES[1]);
          const list = await page.$$eval('#ag-info li', ls => ls.map(l => l.textContent));
          assert.equal(list.length, 2);
          assert.ok(list.some(l => l.includes('#2 ' + TITLES[2])) && list.some(l => l.includes('#3 ' + TITLES[3])), list.join('|'));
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
          drawn = await labels2d();   // force layout: every node is labelled, colliding titles shrink to "#<n>"
          assert.deepEqual(drawn.map(l => l.text.split(' ')[0]).sort(), ['#1', '#2', '#3']);
          assert.ok(drawn.some(l => l.text.includes(' ')), 'no title in the force layout');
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
          // AG-06: hostile label/marker/evidence text stays inert text, CSP raised no violation
          const labels = await page.$$eval('[data-group="label"] label', ls => ls.map(l => l.textContent));
          assert.ok(labels.includes(XSS[0]), 'hostile label not shown as text');
          let hostile = false;
          for (let x = 4; x < box.width && !hostile; x += 6) {
            for (let y = 4; y < Math.min(box.height, view.height - box.y - 2) && !hostile; y += 6) {
              await page.mouse.click(box.x + x, box.y + y);
              hostile = await page.evaluate(x => document.getElementById('ag-info').textContent.includes(x), XSS[1]);
            }
          }
          assert.ok(hostile, 'node 3 details (hostile marker) not shown as text');
          assert.ok((await page.textContent('#ag-info')).includes(XSS[2]), 'hostile evidence not shown as text');
          assert.equal(await page.evaluate(() => window.__xss), undefined);
          assert.equal(await page.$$eval('img, script:not([src]), iframe, object', e => e.length), 0);
          const hrefs = await page.$$eval('#ag-info a[href]', as => as.map(a => a.getAttribute('href')));
          assert.ok(hrefs.every(h => /^https:\/\/github\.com\/MarVinPL\/ai-chess-arena\/issues\/[1-9][0-9]*$/.test(h)), hrefs.join(' '));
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
