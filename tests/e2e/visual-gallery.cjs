'use strict';
// Local offline HTML acceptance. No screenshot, application launch, or external traffic.
const assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');
const path = require('node:path');
const { chromium } = require('playwright');
const { verifyBrowserSandbox } = require('./sandbox-check.cjs');

async function run(input, synthetic) {
  assert.ok(input && process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE);
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    headless: true, chromiumSandbox: true,
    args: ['--enable-automation','--host-resolver-rules=MAP * ~NOTFOUND','--disable-background-networking'],
  });
  try {
    await verifyBrowserSandbox(browser);
    const context = await browser.newContext({serviceWorkers:'block',acceptDownloads:false,viewport:{width:1348,height:926}});
    try {
      const page = await context.newPage(), violations=[];
      page.setDefaultTimeout(10000);
      page.on('pageerror',()=>violations.push('pageerror'));
      page.on('console',m=>{if(m.type()==='error')violations.push(m.text());});
      await context.route(/^https?:/,r=>{violations.push('external request');return r.abort();});
      if(synthetic)await page.clock.setFixedTime(new Date('2026-12-02T20:00:00Z'));
      await page.goto(pathToFileURL(path.resolve(input)).href);
      const count = () => page.locator('img[src]').count();
      await page.waitForFunction(n=>document.querySelectorAll('img[src]').length===n,synthetic?24:12);
      await page.evaluate(async()=>{
        const imgs=[...document.querySelectorAll('img[src]')];
        imgs.forEach(i=>i.loading='eager');
        await Promise.all(imgs.map(i=>i.decode()));
      });
      await page.selectOption('#scenario','workers');
      assert.equal(await count(),synthetic?4:2);
      await page.selectOption('#theme','dark');
      await page.selectOption('#platform','www');
      await page.check('#compare');
      if(synthetic){
        assert.match(await page.locator('#message').innerText(),/Porównanie zgodnych ekranów: 2/);
        const first=await page.locator('#compare-a').inputValue();
        const other=await page.locator('#compare-b').inputValue();
        assert.notEqual(first,other);
        await page.selectOption('#compare-a',other);
        assert.equal(await page.locator('#compare-b').inputValue(),first);
        assert.equal(await count(),4);
        await page.selectOption('#version','0.1.6');
        assert.equal(await count(),2);
      }else{
        assert.match(await page.locator('#message').innerText(),/Brak poprzedniej/);
        const version=await page.locator('#version option').nth(1).getAttribute('value');
        await page.selectOption('#version',version);
        assert.equal(await count(),2);
      }
      await page.selectOption('#version','');
      await page.selectOption('#platform','android');
      assert.equal(await count(),0);
      assert.match(await page.locator('#message').innerText(),/Brak dostępnych/);
      if(synthetic){
        await page.selectOption('#platform','www');
        await page.clock.setFixedTime(new Date('2026-12-10T00:00:00Z'));
        await page.selectOption('#scenario','live');
        assert.equal(await count(),0);
      }
      assert.deepEqual(violations,[]);
      console.log('Offline HTML PASS: '+(synthetic?'synthetic two-series comparison, expiry':'existing twelve original PNG, missing previous series')+', filters, CSP/network');
    } finally {await context.close();}
  } finally {await browser.close();}
}
run(process.argv[2],process.argv[3]==='--synthetic').catch(e=>{console.error(e);process.exitCode=1;});
