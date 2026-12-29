'use strict';
// Real checked-out UI only. This profile never starts a backend or makes a live API request.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const { verifyBrowserSandbox } = require('./sandbox-check.cjs');
const { views } = require('./panel-reflow.cjs');
const ROOT = path.resolve(__dirname, '../..');
const ORIGIN = 'http://arena.test';
const FIXED = '2026-01-15T12:00:00Z';
const NOW = Date.parse(FIXED) / 1000;
const FEN = 'rnbqkb1r/pppp1ppp/5n2/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3';
const SCENARIOS = [...views, 'workers'];
const SIZES = [{width:1348,height:926}, {width:390,height:844}];
const tournament = {id:7,name:'Turniej demonstracyjny',status:'stopped',players:2,games_planned:2,completed_games:1};
const counts = {completed:1,planned:2};
const model = {id:1,name:'Model demonstracyjny A',format:'PURE_AI',active:0,version_id:1,license:'Apache-2.0',license_verified:false};
const workers = [
  {worker_id:'preview-worker-a',presence:'online',credential_status:'active',heartbeat_at:NOW-5,durable_state:'idle',telemetry_ref:{enabled:false}},
  {worker_id:'preview-worker-b',presence:'offline',credential_status:'expired',telemetry_ref:{enabled:false}},
];
const fixtures = new Map(Object.entries({
  '/api/state':{fen:FEN,moves:[],models:[],memory_mb:{MemAvailable:2048},llm_online:false,active_model:null,turn:'white',illegal_attempts:0,running:false},
  '/api/live':{stage:'game_running',game_state:'active',pairing_id:9,white:'Model demonstracyjny A',black:'Model demonstracyjny B',model:'Model demonstracyjny A',fen:FEN,moves:[],events:[],local_resources:{observed_at:NOW,host_cpu_percent:18.4}},
  '/api/games':[{id:1,white_model:'Model demonstracyjny A',black_model:'Model demonstracyjny B',started_at:FIXED,result:'1/2-1/2',move_count:60,avg_seconds:2,arbiter_interventions:0}],
  '/api/league':[{name:'Model demonstracyjny A',elo:1500,wins:0,draws:1,losses:0}],
  '/api/league/engine':[],
  '/api/models':[model],
  '/api/tournaments':[tournament],
  '/api/tournaments/7/view':{tournament,progress:{league:counts,draft:{completed:0,planned:0},total:counts},dispatch_queue:{state:'paused',pairings:[]},eta:{state:'after_resume',quality:'limited',lower_seconds:120,upper_seconds:360,computed_at:NOW,sample_counts:{league:3}}},
  '/api/tournaments/7/preflight':{ready:false,entrants:[],blocked:[]},
  '/api/tournaments/7/statistics':{calendar_game_seconds:{samples:0},players:[]},
  '/api/tournament-events':{events:[],next_before:null},
  '/api/tournament-notifications':{unread_groups:0,more:false,notifications:[]},
  '/api/storage':{free_bytes:2*1024**3,managed_free_bytes:2*1024**3,managed_models:[]},
  '/api/model-admission':[],
  '/api/model-permissions':[],
  '/api/model-review-submissions':[],
  '/api/hf-candidates':[],
  '/api/hf-candidates/review-queue':[],
  '/api/hf-candidates/download-jobs':{jobs:[]},
  '/api/hf-candidates/download-history':{jobs:[]},
  '/api/hf-candidates/download-plan':{summary:{},items:[]},
  '/api/hf-candidates/hardware':{},
  '/api/hf-candidates/audit-queue':[],
  '/api/hf-candidates/runtime-jobs':{jobs:[]},
  '/api/hf-candidates/runtime-preflight':{ready:false,blockers:[]},
  '/api/remote-workers/registry':{observed_at:NOW,workers},
  '/api/remote-workers/versions':{versions:[{worker_id:workers[0].worker_id,app_version:'0.1.3',installed_version_code:1003,selected_channel:'latest',evidence_kind:'package_manager',received_at:NOW-5}]},
  '/api/remote-workers/metrics':{workers:[]},
}));
const assets = new Map([
  ['/', ['index.html','text/html']],
  ['/remote-workers',['remote_workers.html','text/html']],
  ['/favicon.svg',['web/icons/favicon.svg','image/svg+xml']],
  ['/favicon.ico',['web/icons/favicon.ico','image/x-icon']],
  ...['theme-tokens','arena','navigation','board-redesign','kiosk-mode','eval-bar','multi-board','panel-alerts','move-telemetry','elo-history','eco-openings','replay-player','board-shortcuts','leaderboard-tools','model-analytics','fen-sandbox','sound-fx','remote-workers'].map(n=>['/assets/'+n+'.css',['web/css/'+n+'.css','text/css']]),
  ...['theme','arena','navigation','panel-icons','csrf-client','kiosk-mode','eval-bar','multi-board','panel-notify','panel-alerts','move-telemetry','elo-history','tournament-bundle','eco-openings','replay-player','board-shortcuts','leaderboard-tools','model-analytics','fen-sandbox','sound-fx','remote-workers','worker-credential-admin','worker-commands','worker-limits'].map(n=>['/assets/'+n+'.js',['web/js/'+n+'.js','application/javascript']]),
  ...['inter','space-grotesk','jetbrains-mono'].flatMap(f=>['latin','latin-ext'].map(s=>f+'-'+s+'-wght-normal.woff2')).map(n=>['/assets/fonts/'+n,['web/vendor/fonts/'+n,'font/woff2']]),
]);

function responseFor(url, method) {
  let u;
  try { u = new URL(url); } catch { return null; }
  if (u.origin !== ORIGIN || u.username || u.password || method !== 'GET') return null;
  let asset = assets.get(u.pathname);
  if (/^\/assets\/pieces\/(cburnett|merida|shapes|chessnut)\/[wb][KQRBNP]\.svg$/.test(u.pathname)) {
    asset = ['web/'+u.pathname.slice('/assets/'.length),'image/svg+xml'];
  }
  if (asset) return {asset};
  if (fixtures.has(u.pathname)) return {json:fixtures.get(u.pathname)};
  return null;
}

async function capture(browser, dir, viewport, scenario) {
  const context = await browser.newContext({viewport,deviceScaleFactor:1,hasTouch:viewport.width<500,
    isMobile:viewport.width<500,locale:'pl-PL',timezoneId:'UTC',colorScheme:'dark',
    serviceWorkers:'block',acceptDownloads:false,reducedMotion:'reduce'});
  const violations = [];
  const page = await context.newPage();
  try {
    page.setDefaultTimeout(12000);
    page.on('pageerror', () => violations.push('uncaught browser error'));
    page.on('dialog', async d => { violations.push('unexpected dialog'); await d.dismiss(); });
    page.on('popup', async p => { violations.push('unexpected popup'); await p.close(); });
    await context.routeWebSocket('**/*', ws => { violations.push('websocket blocked'); ws.close(); });
    await context.route('**/*', async route => {
      const req = route.request();
      const reply = responseFor(req.url(), req.method());
      if (!reply) {
        // Never echo request URLs, headers, query strings or payloads.
        violations.push('request outside fixture allowlist blocked');
        return route.abort();
      }
      if (reply.asset) {
        return route.fulfill({contentType:reply.asset[1],body:fs.readFileSync(path.join(ROOT,reply.asset[0]))});
      }
      return route.fulfill({json:reply.json});
    });
    await page.clock.setFixedTime(new Date(FIXED));
    await page.goto(ORIGIN+(scenario==='workers'?'/remote-workers':'/'), {waitUntil:'load'});
    if (scenario === 'workers') {
      await page.getByText('preview-worker-a',{exact:true}).waitFor();
      await page.getByText('0.1.3',{exact:true}).waitFor();
      assert.equal(await page.locator('#worker-registry > li').count(),2);
    } else {
      await page.locator('#arena-view-root').waitFor();
      await page.locator('[data-view-link="'+scenario+'"]').click();
      await page.locator('#view-'+scenario).waitFor();
      assert.equal(await page.locator('.arena-view:visible').count(),1);
      const ready = {
        live:['#active-players','Aktywna para:'],
        tournaments:['#tournament-detail-title','Turniej demonstracyjny'],
        models:['#model-list','Model demonstracyjny A'],
        history:['#games','Model demonstracyjny A'],
        settings:['#piece-style-preview',''],
      }[scenario];
      await page.locator(ready[0]).waitFor();
      if (ready[1]) await page.waitForFunction(([selector,text])=>document.querySelector(selector)?.textContent.includes(text),ready);
      if (scenario==='live' || scenario==='settings') {
        const selector=scenario==='live'?'#board img.piece-svg':'#piece-style-preview img.piece-svg';
        await page.waitForFunction(sel=>{const imgs=[...document.querySelectorAll(sel)];return imgs.length>0&&imgs.every(i=>i.complete&&i.naturalWidth>0&&!i.hidden&&i.getAttribute('src').startsWith('/assets/pieces/cburnett/'));},selector);
      }
    }
    await page.evaluate(async()=>{await document.fonts.ready; await Promise.all([...document.images].filter(i=>!i.hidden).map(i=>i.decode()));});
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    assert.deepEqual(violations,[],scenario+' isolation/readiness');
    const filename=scenario+'-dark-'+viewport.width+'x'+viewport.height+'.png';
    await page.screenshot({path:path.join(dir,filename),type:'png',animations:'disabled',caret:'hide',scale:'css',timeout:15000});
    assert.deepEqual(violations,[],scenario+' capture');
    console.log('Captured '+filename);
  } finally { await context.close(); }
}

async function run(dir) {
  assert.ok(dir && path.isAbsolute(dir) && fs.statSync(dir).isDirectory());
  assert.equal(process.platform,'linux');
  assert.notEqual(process.getuid(),0);
  assert.ok(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE);
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    headless:true,chromiumSandbox:true,timeout:30000,
    args:['--enable-automation','--host-resolver-rules=MAP * ~NOTFOUND','--disable-background-networking']});
  try {
    await verifyBrowserSandbox(browser);
    for(const viewport of SIZES) for(const scenario of SCENARIOS) await capture(browser,dir,viewport,scenario);
    fs.writeFileSync(path.join(dir,'runtime.json'),JSON.stringify({version:browser.version()}),{flag:'wx',mode:0o600});
  } finally {await browser.close();}
}
module.exports={responseFor,SCENARIOS,SIZES};
if(require.main===module) run(process.argv[2]).catch(e=>{console.error(e);process.exitCode=1;});
