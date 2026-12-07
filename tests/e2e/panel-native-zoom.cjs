const assert = require('node:assert/strict');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require('playwright');
const {fixture} = require('./panel-interaction.cjs');
const {verifyBrowserSandbox} = require('./sandbox-check.cjs');

(async()=>{
  assert.ok(process.env.DISPLAY, 'Run with xvfb-run -a');
  const browser = await chromium.launch({
    executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||'/usr/bin/chromium',
    headless:false,chromiumSandbox:true,args:['--enable-automation','--window-size=1280,900','--window-position=0,0'],
  });
  try {
    await verifyBrowserSandbox(browser);
    const context=await browser.newContext({serviceWorkers:"block",viewport:null});
    const page=await context.newPage();
    await page.route('**/*',fixture);
    await page.addInitScript(()=>localStorage.setItem('arena.piece-style','unicode'));
    await page.goto('http://arena.test');
    await page.bringToFront();
    const metrics=()=>page.evaluate(()=>({dpr:devicePixelRatio,width:innerWidth,scale:visualViewport.scale,css:getComputedStyle(document.documentElement).zoom}));
    const before=await metrics();
    execFileSync(process.env.PYTHON||'python3',[path.join(__dirname,'native-zoom-keys.py')]);
    console.log("zoom probe",before,await metrics());
    await page.waitForFunction(dpr=>Math.abs(devicePixelRatio/dpr-2)<.01,before.dpr,{timeout:5000});
    const after=await metrics();
    assert.equal(after.css,before.css,'not CSS zoom');
    assert.equal(after.scale,before.scale,'not pinch zoom');
    assert.ok(Math.abs(after.width*2-before.width)<=4,JSON.stringify({before,after}));
    for(const view of ['live','tournaments','models','history','settings']){
      const nav=page.locator('[data-view-link="'+view+'"]');
      await nav.focus();
      await page.keyboard.press('Enter');
      assert.ok(await page.locator('#view-'+view).isVisible());
      assert.ok(await nav.evaluate(e=>document.activeElement===e));
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),view+' overflow');
      console.log(view+' native 200% PASS');
      if (!['tournaments','models'].includes(view)) continue;
      const tabs=page.locator('#view-'+view+' [role="tablist"]');
      const count=await tabs.getByRole('tab').count();
      assert.equal(count,view==='tournaments'?3:6);
      await tabs.getByRole('tab',{selected:true}).focus();
      await page.keyboard.press('Home');
      for(let i=0;i<count;i++){
        if(i) await page.keyboard.press('ArrowRight');
        const selected=tabs.getByRole('tab',{selected:true});
        assert.equal(await selected.count(),1);
        assert.ok(await selected.evaluate(e=>document.activeElement===e));
        const panel=page.locator('#'+await selected.getAttribute('aria-controls'));
        assert.ok(await panel.isVisible());
        assert.equal(await page.locator('#view-'+view+' [role="tabpanel"]:visible').count(),1);
        assert.ok(await panel.evaluate(e=>{
          const r=e.getBoundingClientRect();
          return r.left>=-1 && r.right<=innerWidth+1 && document.documentElement.scrollWidth<=innerWidth+1;
        }),view+' tab '+i+' overflow');
        console.log(view+' tab '+i+' native 200% PASS');
      }
    }
    console.log(JSON.stringify({before,after}));
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
