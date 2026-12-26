const {chromium,devices}=require('playwright');
const {readFileSync}=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../..');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||'/usr/bin/chromium',headless:true,chromiumSandbox:true});
 try{
  for(const [name,options] of [['mobile',devices['Pixel 7']],['desktop',{viewport:{width:1280,height:800}}]]){
   const ctx=await browser.newContext({...options,serviceWorkers:"block"});
   try{
    let state='planned',posts=0,reject=false,fen='4k3/8/8/8/8/8/8/3QK3 w - - 0 1';
    const page=await ctx.newPage();
    page.on('dialog',d=>d.accept());
    await ctx.route('**/*',async r=>{
     const u=new URL(r.request().url());
     if(u.origin!=='http://arena.test')return r.abort();
     if(u.pathname==='/')return r.fulfill({contentType:'text/html',body:readFileSync(path.join(root,'index.html'))});
     const asset={'/assets/arena.js':'web/js/arena.js','/assets/navigation.js':'web/js/navigation.js','/assets/panel-icons.js':'web/js/panel-icons.js','/assets/csrf-client.js':'web/js/csrf-client.js','/assets/theme-tokens.css':'web/css/theme-tokens.css','/assets/theme.js':'web/js/theme.js','/assets/arena.css':'web/css/arena.css','/assets/navigation.css':'web/css/navigation.css','/assets/board-redesign.css':'web/css/board-redesign.css','/assets/kiosk-mode.css':'web/css/kiosk-mode.css','/assets/kiosk-mode.js':'web/js/kiosk-mode.js','/assets/eval-bar.css':'web/css/eval-bar.css','/assets/eval-bar.js':'web/js/eval-bar.js','/assets/multi-board.css':'web/css/multi-board.css','/assets/multi-board.js':'web/js/multi-board.js','/assets/panel-alerts.css':'web/css/panel-alerts.css','/assets/panel-notify.js':'web/js/panel-notify.js','/assets/panel-alerts.js':'web/js/panel-alerts.js','/assets/move-telemetry.css':'web/css/move-telemetry.css','/assets/move-telemetry.js':'web/js/move-telemetry.js','/assets/elo-history.css':'web/css/elo-history.css','/assets/elo-history.js':'web/js/elo-history.js','/assets/tournament-bundle.js':'web/js/tournament-bundle.js','/assets/eco-openings.css':'web/css/eco-openings.css','/assets/replay-player.css':'web/css/replay-player.css','/assets/board-shortcuts.css':'web/css/board-shortcuts.css','/assets/leaderboard-tools.css':'web/css/leaderboard-tools.css','/assets/eco-openings.js':'web/js/eco-openings.js','/assets/replay-player.js':'web/js/replay-player.js','/assets/board-shortcuts.js':'web/js/board-shortcuts.js','/assets/leaderboard-tools.js':'web/js/leaderboard-tools.js','/assets/model-analytics.css':'web/css/model-analytics.css','/assets/model-analytics.js':'web/js/model-analytics.js','/assets/fen-sandbox.css':'web/css/fen-sandbox.css','/assets/fen-sandbox.js':'web/js/fen-sandbox.js','/assets/sound-fx.css':'web/css/sound-fx.css','/assets/sound-fx.js':'web/js/sound-fx.js'}[u.pathname];
     if(asset)return r.fulfill({contentType:asset.endsWith('.css')?'text/css':'application/javascript',body:readFileSync(path.join(root,asset))});
     let data=[];
     if(u.pathname==='/api/tournaments')data=[{id:7,name:'Test E2E',status:state,players:2,games_planned:2,completed_games:0}];
     else if(u.pathname.endsWith('/preflight'))data={ready:true,entrants:[],blocked:[]};
     else if(['/api/tournaments/start','/api/tournaments/stop'].includes(u.pathname)){
      posts++;
      if(reject)return r.fulfill({status:409,json:{error:'Test odmowy'}});
      data={status:u.pathname.endsWith('/stop')?'stop_requested':'starting'};
     }else if(u.pathname==='/api/live')data={stage:'idle',moves:[],events:[]};
     else if(u.pathname==='/api/state')data={fen,moves:[],models:[]};
     else if(u.pathname==='/api/storage')data={free_bytes:1000000000,managed_free_bytes:1000000000,managed_models:[]};
     else if(u.pathname==='/api/model-admission')data={};
     return r.fulfill({json:data});
    });
    await page.addInitScript(()=>localStorage.setItem('arena.piece-style','unicode'));
    await page.goto('http://arena.test/');
    const settings=page.locator('[data-view-link="settings"]'),live=page.locator('[data-view-link="live"]');
    const select=page.locator('#zero-piece-mode');
    const check=async(fn)=>page.waitForFunction(fn,null,{timeout:6000});
    await check(()=>document.querySelectorAll('#white-piece-types [data-piece]').length===2);
    await check(()=>document.querySelectorAll('#black-piece-types [data-piece]').length===1);
    const whiteGroup=page.getByRole('group',{name:'Zawodnik białymi',exact:true});
    const blackGroup=page.getByRole('group',{name:'Zawodnik czarnymi',exact:true});
    await whiteGroup.getByRole('img',{name:'Hetman: 1',exact:true}).waitFor();
    await blackGroup.getByRole('img',{name:'Król: 1',exact:true}).waitFor();
    assert.match(await whiteGroup.ariaSnapshot(),/img "Hetman: 1"/);
    assert.match(await blackGroup.ariaSnapshot(),/img "Król: 1"/);
    assert.match(await whiteGroup.ariaSnapshot(),/wartość materialna/);
    const board=page.getByRole('img',{name:/^Szachownica z aktualną pozycją/});
    const initialName='Szachownica z aktualną pozycją. Białe: Hetman d1, Król e1. Czarne: Król e8.';
    await page.getByRole('img',{name:initialName,exact:true}).waitFor();
    assert.equal(await board.locator('.sq').count(),64);
    assert.equal(await board.locator('.sq[aria-label]').count(),0);
    assert.match(await board.ariaSnapshot(),/Hetman d1, Król e1/);
    await page.locator('[data-view-link="tournaments"]').click();
    assert.equal(await page.getByRole('combobox',{name:'Format turnieju',exact:true}).getAttribute('id'),'tournament-format');
    await page.locator('[data-view-link="models"]').click();
    await page.locator('#model-tab-registry').click();
    assert.equal(await page.getByRole('combobox',{name:'Format zawodnika',exact:true}).getAttribute('id'),'model-format');
    assert.equal(await page.getByRole('combobox',{name:'Tryb rozumowania zawodnika',exact:true}).getAttribute('id'),'model-thinking');
    await settings.click();
    assert.equal(await page.getByRole('combobox',{name:'Zakres uprawnienia modelu',exact:true}).getAttribute('id'),'permission-scope');
    assert.equal(await select.inputValue(),'hide');
    await select.selectOption('strike');
    await check(()=>document.querySelectorAll('#white-piece-types .piece-inventory-item--zero').length===4);
    await live.click();
    // Polling replaces inventory spans; assert the complete computed state atomically.
    await check(()=>{
     const e=document.querySelector('#white-piece-types [data-piece="n"]');
     if(!e)return false;
     const css=getComputedStyle(e);
     const probe=document.createElement('span');probe.style.color='var(--dn-fg)';document.body.append(probe);const want=getComputedStyle(probe).color;probe.remove();
     return e.textContent==='♘0'&&css.textDecorationLine==='line-through'&&css.color===want;
    });
    assert.equal(await page.locator('#black-piece-types [data-piece="k"]').textContent(),'♚✓');
    await whiteGroup.getByRole('img',{name:'Skoczek: 0',exact:true}).waitFor();
    await settings.click();
    await page.locator('#zero-piece-preview').getByRole('img',{name:'Skoczek: 0',exact:true}).waitFor();
    await live.click();
    await page.reload();
    await check(()=>document.querySelectorAll('#white-piece-types .piece-inventory-item--zero').length===4);
    await settings.click();
    assert.equal(await select.inputValue(),'strike');
    await select.selectOption('hide');
    await check(()=>document.querySelectorAll('#white-piece-types [data-piece]').length===2);
    await live.click();
    fen='8/8/8/8/8/8/8/8 w - - 0 1';
    await check(()=>document.querySelector('#white-piece-types').textContent==='Brak bierek'&&document.querySelector('#black-piece-types').textContent==='Brak bierek');
    await page.getByRole('img',{name:'Szachownica z aktualną pozycją. Białe: brak bierek. Czarne: brak bierek.',exact:true}).waitFor();
    assert.equal(await board.locator('.sq').count(),64);
    await settings.click();await select.selectOption('strike');await live.click();
    await check(()=>document.querySelectorAll('#white-piece-types .piece-inventory-item--zero').length===6);
    assert.equal(await page.locator('#white-piece-types [data-piece="k"]').textContent(),'♔0');
    await whiteGroup.getByRole('img',{name:'Król: 0',exact:true}).waitFor();
    fen='rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
    await check(()=>document.querySelectorAll('#white-piece-types .piece-inventory-item--zero').length===0&&document.querySelector('#white-piece-types [data-piece="p"]').textContent==='♙8');
    assert.match(await page.locator('#white-piece-summary').textContent(),/wartość materialna: 39/);
    await whiteGroup.getByRole('img',{name:'Pionek: 8',exact:true}).waitFor();
    assert.equal(await whiteGroup.getByRole('img',{name:'Pionek: 0',exact:true}).count(),0);
    await page.getByRole('img',{name:/Białe: Pionek a2.*Wieża a1.*Król e1.*Czarne: Wieża a8.*Król e8.*Pionek h7/}).waitFor();
    assert.equal(await board.locator('.sq[aria-label]').count(),0);
    assert.equal(await board.locator('.sq').count(),64);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    console.log(name+': hide/strike, persistence, both colors, missing kings, empty board, restored pieces, material, viewport PASS');
   }finally{await ctx.close();}
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
