const assert = require('node:assert/strict');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require('playwright');
const {fixture} = require('./panel-interaction.cjs');

(async()=>{
  assert.ok(process.env.DISPLAY, 'Run with xvfb-run -a');
  const browser = await chromium.launch({
    executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||'/usr/bin/chromium',
    headless:false,chromiumSandbox:true,args:['--window-size=1280,900','--window-position=0,0'],
  });
  try {
    const context=await browser.newContext({viewport:null});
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
    }
    console.log(JSON.stringify({before,after}));
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
