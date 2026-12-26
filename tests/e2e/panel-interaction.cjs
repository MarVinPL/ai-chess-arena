const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');
const root = path.resolve(__dirname,'../..');
async function fixture(route) {
  const u = new URL(route.request().url());
  if(u.origin !== 'http://arena.test' || route.request().method() !== 'GET') return route.abort();
  if(u.pathname === '/') return route.fulfill({path:path.join(root,'index.html'),contentType:'text/html'});
  const m = /^\/assets\/(theme|theme-tokens|arena|navigation|panel-icons|csrf-client|board-redesign|kiosk-mode|eval-bar|multi-board|panel-notify|panel-alerts|move-telemetry|elo-history|tournament-bundle|eco-openings|replay-player|board-shortcuts|leaderboard-tools|model-analytics|fen-sandbox|sound-fx)\.(css|js)$/.exec(u.pathname);
  if(m) return route.fulfill({path:path.join(root,'web',m[2],m[1]+'.'+m[2]),contentType:m[2]==='css'?'text/css':'application/javascript'});
  if(u.pathname.startsWith('/api/')) return route.fulfill({json:u.pathname==='/api/live'?{stage:'idle',moves:[],events:[]}:[]});
  return route.abort();
}
async function inspect(control, kind) {
  return control.evaluate((el,kind)=>{
    const rgb = s => Array.from(s.matchAll(/rgba?\(([^)]+)\)/g),m=>m[1].split(',').map(Number));
    const lum = c => c.slice(0,3).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
    const contrast=(a,b)=>(Math.max(lum(a),lum(b))+.05)/(Math.min(lum(a),lum(b))+.05);
    const backgrounds = node => {
      for(let n=node;n;n=n.parentElement) {
        const s=getComputedStyle(n), stops=rgb(s.backgroundImage), solid=rgb(s.backgroundColor)[0];
        if(stops.length) return stops;
        if(solid && (solid[3]??1)===1) return [solid];
      }
      return [[255,255,255]];
    };
    const s=getComputedStyle(el), outer=backgrounds(el.parentElement), inner=backgrounds(el);
    const color=rgb(kind==='focus'?s.outlineColor:kind==='border'?s.borderTopColor:s.color)[0];
    const against=kind==='text'?inner:outer;
    const rect=el.getBoundingClientRect();
    const points=[[.5,.5],[.25,.25],[.75,.75]].map(([x,y])=>document.elementFromPoint(rect.left+rect.width*x,rect.top+rect.height*y));
    const visible=points.some(n=>n && (n===el||el.contains(n)));
    return {ratio:Math.min(...against.map(bg=>contrast(color,bg))), visible, focused:el.matches(':focus-visible'), outline:s.outlineStyle, width:parseFloat(kind==='border'?s.borderTopWidth:s.outlineWidth), filter:s.filter};
  },kind);
}
async function check(page) {
  await page.route('**/*',fixture);
  await page.addInitScript(()=>localStorage.setItem('arena.piece-style','unicode'));
  await page.goto('http://arena.test');
  let count=0;
  for(const view of ['live','tournaments','models','history','settings']) {
    const nav=page.locator('[data-view-link="'+view+'"]');
    await page.keyboard.press('Tab');
    await nav.focus();
    await page.keyboard.press('Enter');
    const controls=page.locator('#view-'+view+' button:visible:not(:disabled), #view-'+view+' input.field:visible:not(:disabled), #view-'+view+' select.field:visible:not(:disabled), #view-'+view+' a[href]:visible, #view-'+view+' summary:visible');
    for(const c of [nav,...await controls.all()]) {
      await page.keyboard.press('Tab');
      await c.focus();
      await c.scrollIntoViewIfNeeded();
      const f=await inspect(c,'focus');
      const name=(await c.getAttribute('id'))|| (await c.textContent()).trim().slice(0,60);
      assert.ok(f.focused && f.visible && f.outline!=='none' && f.width>=1 && f.ratio>=3,view+' focus '+name+' '+JSON.stringify(f));
      if(await c.evaluate(e=>e.matches('input.field,select.field,[role=tab][aria-selected=true]'))) {
        const b=await inspect(c,'border');
        assert.ok(b.width>=1 && b.ratio>=3,view+' border '+name+' '+JSON.stringify(b));
      }
      if(await c.evaluate(e=>e.matches('button,a') && e.textContent.trim())) {
        await c.hover();
        await page.waitForTimeout(170);
        const t=await inspect(c,'text');
        assert.ok(t.ratio>=4.5,view+' hover text '+name+' '+JSON.stringify(t));
      }
      count++;
    }
  }
  console.log(page.viewportSize().width+'px interaction and focus: '+count+' controls PASS');
}
if (require.main === module) (async()=>{
 const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||'/usr/bin/chromium',headless:true,chromiumSandbox:true});
 try {for(const width of [320,1280]) {const page=await browser.newPage({serviceWorkers:"block",viewport:{width,height:800}});try{await check(page);}finally{await page.close();}}}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

module.exports = {fixture};
