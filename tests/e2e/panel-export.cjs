const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {readFile} = require('node:fs/promises');
const path = require('node:path');
const {chromium} = require('playwright');

const header = 'id,started_at,ended_at,white_model,black_model,result,move_count,illegal_attempts,avg_move_seconds,pgn';
const pgn1 = '[Event "Łódź"]\n[White "Model Ż"]\n[Black "Model B"]\n[Result "1-0"]\n\n1. e4 e5 1-0';
const pgn2 = '[Event "Test 2"]\n[White "Model C"]\n[Black "Model D"]\n[Result "1/2-1/2"]\n\n1. d4 d5 1/2-1/2';
const quote = s => '"' + s.replaceAll('"', '""') + '"';
const csv = header + '\r\n' +
  '3,2026-01-01,2026-01-02,' + quote('Model Ż, "A"') + ',Model B,1-0,2,0,0.42,' + quote(pgn1) + '\r\n' +
  '9,2026-01-02,2026-01-03,Model C,Model D,1/2-1/2,2,1,1.25,' + quote(pgn2) + '\r\n';

async function run(browser, empty) {
  const child = spawn(process.env.PYTHON || 'python3', [path.join(__dirname, 'export-fixture.py'), ...(empty ? ['--empty'] : [])], {stdio:['ignore','pipe','inherit']});
  let context;
  try {
    const port = await Promise.race([
      once(child.stdout, 'data').then(([data]) => Number(data.toString().trim())),
      once(child, 'exit').then(([code]) => {throw Error('fixture exited: '+code);}),
    ]);
    assert.ok(Number.isInteger(port) && port > 0);
    const origin = 'http://127.0.0.1:' + port;
    for (const width of [320,1280]) {
      context = await browser.newContext({serviceWorkers:"block",viewport:{width,height:800},acceptDownloads:true});
      await context.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
      const page = await context.newPage();
      await page.addInitScript(() => localStorage.setItem('arena.piece-style','unicode'));
      await page.goto(origin);
      await page.locator('[data-view-link="history"]').click();
      for (const [ext, mime, expected] of [
        ['pgn','application/x-chess-pgn',Buffer.from(empty ? '' : pgn1+'\n\n'+pgn2+'\n')],
        ['csv','text/csv',Buffer.from('\uFEFF'+(empty ? header+'\r\n' : csv))],
      ]) {
        const link = page.getByRole('link',{name:'Eksport '+ext.toUpperCase()});
        await link.focus();
        const response = await context.request.get(origin+'/api/export/'+ext);
        assert.equal(response.status(),200);
        assert.equal(response.headers()['content-type'],mime+'; charset=utf-8');
        assert.equal(response.headers()['content-disposition'],'attachment; filename="ai-chess-arena.'+ext+'"');
        assert.equal(Number(response.headers()['content-length']),expected.length);
        assert.deepEqual(await response.body(),expected);
        const [download] = await Promise.all([page.waitForEvent('download'),page.keyboard.press('Enter')]);
        assert.equal(download.suggestedFilename(),'ai-chess-arena.'+ext);
        assert.equal(await download.failure(),null);
        assert.deepEqual(await readFile(await download.path()),expected);
        await download.delete();
        console.log(width+'px '+(empty?'empty':'two games')+' '+ext+' PASS');
      }
      await context.close(); context = null;
    }
  } finally {
    if(context) await context.close();
    if(child.exitCode === null && child.signalCode === null) {
      const exited = once(child,'exit');
      child.kill('SIGINT');
      await exited;
    }
  }
}
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||'/usr/bin/chromium',headless:true,chromiumSandbox:true});
  try {await run(browser,false);await run(browser,true);} finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
