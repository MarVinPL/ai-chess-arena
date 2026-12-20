'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const { responseFor } = require('./visual-preview.cjs');
const { verifyBrowserSandbox } = require('./sandbox-check.cjs');
const { views, tabs } = require('./panel-reflow.cjs');
const ROOT = path.resolve(__dirname, '../..');
const sizes = [[320,800],[360,800],[390,844],[430,932],[844,390]];
const ORIGIN = 'http://arena.test';
const selectors = [
  '#arena-nav a', '.wrap .top button',
  '#arena-view-root button', '#arena-view-root select', '#arena-view-root textarea',
  '#arena-view-root input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"])',
  '#arena-view-root summary', '#arena-view-root a[href][data-icon]',
  '#arena-view-root label:has(> input:is([type="checkbox"],[type="radio"]))',
  '#tournament-notifications button', '#tournament-notifications summary', '#tournament-notifications a[href]'
].join(',');
async function measure(page, name) {
  const result = await page.evaluate(selector => {
    const visible = n => {
      if (!n.getClientRects().length || getComputedStyle(n).visibility !== 'visible' ||
          n.closest('[hidden]')) return false;
      // Closed native details may expose layout rectangles for non-painted children.
      for (let d=n.closest('details:not([open])');d;d=d.parentElement?.closest('details:not([open])')) {
        const summary=d.querySelector(':scope > summary');
        if(!summary?.contains(n)) return false;
      }
      return true;
    };
    const nodes = [...document.querySelectorAll(selector)].filter(visible);
    // A scrollable list can expose rectangles extending beyond its scrollport;
    // only painted intersections are relevant to accidental overlap.
    const clipped = (n,r) => {
      const c={left:r.left,right:r.right,top:r.top,bottom:r.bottom};
      for(let p=n.parentElement;p && p!==document.body && p!==document.documentElement;p=p.parentElement){
        const css=getComputedStyle(p), b=p.getBoundingClientRect();
        if(/^(auto|scroll|hidden|clip)$/.test(css.overflowX)){
          c.left=Math.max(c.left,b.left+p.clientLeft);
          c.right=Math.min(c.right,b.left+p.clientLeft+p.clientWidth);
        }
        if(/^(auto|scroll|hidden|clip)$/.test(css.overflowY)){
          c.top=Math.max(c.top,b.top+p.clientTop);
          c.bottom=Math.min(c.bottom,b.top+p.clientTop+p.clientHeight);
        }
      }
      return c;
    };
    const targets = nodes.map(n => {
      const r=n.getBoundingClientRect();
      return {n,r,c:clipped(n,r),label:n.id || n.textContent.trim().slice(0,60) || n.tagName};
    });
    const problems=[];
    for (const {r,label} of targets) {
      if(r.width<43.99 || r.height<43.99) problems.push(label+' size '+r.width+'x'+r.height);
      if(r.left< -1 || r.right>innerWidth+1) problems.push(label+' outside viewport width');
    }
    for (let i=0;i<targets.length;i++) for(const b of targets.slice(i+1)){
      const a=targets[i];
      if(a.n.contains(b.n)||b.n.contains(a.n)) continue;
      // #750: the phone bottom tab bar is position:fixed, so page content
      // scrolls under it; only targets inside the same layer can collide.
      if(!!a.n.closest('#arena-nav')!==!!b.n.closest('#arena-nav') &&
         getComputedStyle(document.getElementById('arena-nav')).position==='fixed') continue;
      if(Math.min(a.c.right,b.c.right)-Math.max(a.c.left,b.c.left)>1 &&
         Math.min(a.c.bottom,b.c.bottom)-Math.max(a.c.top,b.c.top)>1)
        problems.push(a.label+' overlaps '+b.label);
    }
    return {count:targets.length,problems,overflow:document.documentElement.scrollWidth>innerWidth+1};
  },selectors);
  assert.ok(result.count>0,name);
  assert.deepEqual(result.problems,[],name);
  assert.equal(result.overflow,false,name);
  return result.count;
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    headless:true,chromiumSandbox:true,args:['--enable-automation','--host-resolver-rules=MAP * ~NOTFOUND','--disable-background-networking']});
  try {
    await verifyBrowserSandbox(browser);
    for(const [width,height] of sizes){
      const ctx=await browser.newContext({viewport:{width,height},isMobile:true,hasTouch:true,serviceWorkers:'block',acceptDownloads:false});
      const page=await ctx.newPage(),errors=[],blocked=[];
      try{
        page.on('pageerror',e=>errors.push(e.message));
        await ctx.routeWebSocket('**/*',ws=>{blocked.push('websocket');ws.close()});
        await ctx.route('**/*',async r=>{
          if(r.request().url()===ORIGIN+'/api/tournament-notifications' && r.request().method()==='GET'){
            return r.fulfill({json:{unread_groups:1,more:false,notifications:[{id:'touch-fixture',title:'Powiadomienie testowe',severity:'info',view:'tournaments',count:1,unread:1}]}});
          }
          const reply=responseFor(r.request().url(),r.request().method());
          if(!reply){blocked.push('outside fixture');return r.abort();}
          return reply.asset?r.fulfill({contentType:reply.asset[1],body:fs.readFileSync(path.join(ROOT,reply.asset[0]))}):r.fulfill({json:reply.json});
        });
        await page.goto(ORIGIN+'/');
        await page.waitForFunction(()=>document.querySelector('#active-players').textContent.startsWith('Aktywna para:'));
        assert.ok(await page.evaluate(()=>matchMedia('(pointer:coarse)').matches));
        let total=0, checks=0;
        for(const view of views){
          await page.locator('[data-view-link="'+view+'"]').tap();
          await page.locator('#view-'+view).waitFor();
          if(view==='tournaments')await page.waitForFunction(()=>document.querySelector('#tournament-detail-title').textContent.includes('Turniej demonstracyjny'));
          total+=await measure(page,view);checks++;
          for(const tab of tabs[view]||[]){
            const prefix=view==='models'?'model':'tournament';
            await page.locator('#'+prefix+'-tab-'+tab).tap();
            assert.equal(await page.locator('#'+prefix+'-tab-'+tab).getAttribute('aria-selected'),'true');
            total+=await measure(page,view+'/'+tab);checks++;
          }
        }
        await page.locator('#tournament-notifications summary').tap();
        assert.ok(await page.locator('#tournament-notifications').evaluate(n=>n.open));
        await page.locator('#tournament-notification-list a').waitFor();
        total+=await measure(page,'notifications');checks++;
        await page.locator('#tournament-notifications summary').tap();
        await page.locator('[data-view-link="live"]').tap();
        const field=page.locator('#event-tournament');
        await field.tap();
        assert.ok(await field.evaluate(n=>n===document.activeElement));
        await field.fill('7');
        assert.equal(await field.inputValue(),'7');
        await page.locator('[data-view-link="history"]').focus();
        await page.keyboard.press('Tab');
        assert.ok(await page.locator('[data-view-link="settings"]').evaluate(n=>n===document.activeElement && n.matches(':focus-visible')));
        assert.notEqual(await page.locator('[data-view-link="settings"]').evaluate(n=>getComputedStyle(n).outlineStyle),'none');
        await page.keyboard.press('Enter');
        assert.equal(await page.locator('[data-view-link="settings"]').getAttribute('aria-current'),'page');
        const consent=page.locator('#permission-confirm');
        const label=page.locator('label:has(> #permission-confirm)');
        assert.equal(await consent.isChecked(),false);
        // Activate the label text, not the small native glyph; never submit.
        await label.tap({position:{x:Math.floor((await label.boundingBox()).width)-10,y:22}});
        assert.equal(await consent.isChecked(),true);
        await label.tap({position:{x:Math.floor((await label.boundingBox()).width)-10,y:22}});
        assert.equal(await consent.isChecked(),false);
        assert.deepEqual(errors,[]);
        assert.deepEqual(blocked,[]);
        console.log(width+'x'+height+' '+checks+' view/state checks, '+total+' target observations PASS');
      }finally{await ctx.close();}
    }
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
