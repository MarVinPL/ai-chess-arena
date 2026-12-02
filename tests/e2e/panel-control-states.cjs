const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {fixture} = require('./panel-interaction.cjs');

async function check(page) {
  let state = {moves:[], memory_mb:{}, running:false, game_over:false, llm_online:true, active_model:'Fixture', turn:'white'};
  let posts = [];
  await page.route('**/*', async route=>{
    const u = new URL(route.request().url());
    if(u.origin === 'http://arena.test') {
      if(u.pathname === '/api/state' && route.request().method()==='GET') return route.fulfill({json:state});
      if(['/api/run','/api/stop','/api/step'].includes(u.pathname) && route.request().method()==='POST') {
        posts.push(u.pathname);
        if(u.pathname==='/api/run') state.running=true;
        if(u.pathname==='/api/stop') state.running=false;
        return route.fulfill({json:{}});
      }
    }
    return fixture(route);
  });
  await page.addInitScript(()=>localStorage.setItem('arena.piece-style','unicode'));
  await page.goto('http://arena.test');
  const run=page.locator('#run'), stop=page.locator('#stop'), step=page.locator('#step');
  await page.waitForFunction(()=>document.querySelector('#stop').disabled && !document.querySelector('#run').disabled);
  assert.equal(await stop.getAttribute('title'),'Brak uruchomionej partii');
  const style = await stop.evaluate(e=>({opacity:Number(getComputedStyle(e).opacity),cursor:getComputedStyle(e).cursor}));
  assert.ok(style.opacity<1 && style.cursor==='not-allowed');
  await stop.focus();
  assert.ok(await stop.evaluate(e=>document.activeElement!==e));
  await stop.scrollIntoViewIfNeeded();
  const box=await stop.boundingBox();
  await page.mouse.click(box.x+box.width/2,box.y+box.height/2);
  assert.deepEqual(posts,[]);
  await run.focus();
  await page.keyboard.down('Space');
  assert.ok(await run.evaluate(e=>e.matches(':active')));
  assert.deepEqual(posts,[]);
  await page.keyboard.up('Space');
  await page.waitForFunction(()=>document.querySelector('#run').disabled && !document.querySelector('#stop').disabled);
  assert.deepEqual(posts,['/api/run']);
  assert.ok(await step.isDisabled());
  assert.equal(await run.getAttribute('title'),'Partia już trwa');
  assert.match(await page.locator('#controls-note').textContent(),/Partia już trwa/);
  await run.scrollIntoViewIfNeeded();
  const rb=await run.boundingBox();
  await page.mouse.click(rb.x+rb.width/2,rb.y+rb.height/2);
  assert.deepEqual(posts,['/api/run']);
  await stop.focus();
  await page.keyboard.press('Enter');
  await page.waitForFunction(()=>!document.querySelector('#run').disabled && document.querySelector('#stop').disabled);
  assert.deepEqual(posts,['/api/run','/api/stop']);
  state.llm_online=false;
  await page.waitForFunction(()=>document.querySelector('#run').disabled && document.querySelector('#step').disabled);
  assert.match(await page.locator('#controls-note').textContent(),/offline/);
  assert.equal(await run.getAttribute('title'),'Lokalny model jest offline');
  console.log(page.viewportSize().width+'px native active/disabled, keyboard activation, duplicate suppression and offline PASS');
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||'/usr/bin/chromium',headless:true,chromiumSandbox:true});
  try {for(const width of [320,1280]) {const page=await browser.newPage({serviceWorkers:"block",viewport:{width,height:800}});try{await check(page);}finally{await page.close();}}}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
