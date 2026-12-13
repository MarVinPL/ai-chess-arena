'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require('playwright');
const {responseFor}=require('./visual-preview.cjs');
const {verifyBrowserSandbox}=require('./sandbox-check.cjs');
const ROOT=path.resolve(__dirname,'../..');
const ORIGIN='http://arena.test';
const sizes=[[320,800,true],[360,800,true],[390,844,true],[430,932,true],[844,390,true],[761,500,false],[844,390,false],[1348,926,false]];
const long='Model-'+('Qwen1234567890'.repeat(12));
const entries=Array.from({length:16},(_,i)=>({model_id:i+1,name:i<2?long:'Model '+(i+1),points:12345-i,played:12345,wins:1234,draws:2345,losses:8766}));
const progress=n=>({league:{completed:n,planned:12345},draft:{completed:0,planned:0},total:{completed:n,planned:12345}});
const match={id:1,white_model_id:1,black_model_id:2,white_name:long,black_name:'Model B',white_seed:1,black_seed:2,status:'completed',stage:'draft',saved_game_id:42,game_url:'/api/games/42/pgn',result:'1-0',winner_model_id:1};
const bracket=[{round_no:2,matches:[{...match,id:2,status:'pending',saved_game_id:null,winner_model_id:null}],byes:[]},{round_no:1,matches:[match],byes:[]}];
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,headless:true,chromiumSandbox:true,args:['--enable-automation','--host-resolver-rules=MAP * ~NOTFOUND','--disable-background-networking']});
 try{
  await verifyBrowserSandbox(browser);
  for(const [width,height,touch] of sizes){
   let rows=entries,completed=1;
   const ctx=await browser.newContext({viewport:{width,height},isMobile:touch,hasTouch:touch,serviceWorkers:'block',acceptDownloads:false});
   const page=await ctx.newPage(),errors=[],blocked=[];
   try{
    page.on('pageerror',e=>errors.push(e.message));
    await ctx.routeWebSocket('**/*',ws=>{blocked.push('websocket');ws.close()});
    await ctx.route('**/*',async r=>{
     const req=r.request(),reply=responseFor(req.url(),req.method());
     if(req.url()===ORIGIN+'/api/tournaments/7/view'&&req.method()==='GET'){
      return r.fulfill({json:{...reply.json,standings:rows,progress:progress(completed),bracket_status:'available',bracket}});
     }
     if(!reply){blocked.push('outside fixture');return r.abort();}
     return reply.asset?r.fulfill({contentType:reply.asset[1],body:fs.readFileSync(path.join(ROOT,reply.asset[0]))}):r.fulfill({json:reply.json});
    });
    await page.goto(ORIGIN+'/');
    await page.locator('[data-view-link="tournaments"]').click();
    const table=page.locator('#tournament-standings table');
    await table.locator('tbody tr').nth(15).waitFor();
    const compact=width<=760||height>width||(touch&&width<=950);
    const tab=page.locator('#tournament-tab-standings');
    const host=page.locator('#tournament-standings');
    const checkFocus=async(locator,inTable=false)=>{
     const state=await locator.evaluate((n,inTable)=>{
      const r=n.getBoundingClientRect(),h=document.querySelector('#tournament-standings'),b=h.getBoundingClientRect();
      return {focused:n===document.activeElement,visible:r.width>0&&r.height>0&&r.top>=-1&&r.bottom<=innerHeight+1&&r.left>=-1&&r.right<=innerWidth+1,
       inScrollport:!inTable||(r.top>=b.top-1&&r.bottom<=b.bottom+1&&r.left>=b.left-1&&r.right<=b.right+1),top:r.top,bottom:r.bottom,portTop:b.top,portBottom:b.bottom};
     },inTable);
     assert.ok(state.focused&&state.visible&&state.inScrollport,'focus continuity '+JSON.stringify(state));
    };
    assert.equal(await table.locator('thead th:visible').count(),compact?4:7);
    assert.deepEqual(await table.locator('tbody tr').evaluateAll(rs=>rs.map(r=>[r.cells[0].textContent,r.cells[1].firstChild.textContent,r.cells[2].textContent,r.cells[3].textContent])),entries.map((r,i)=>[String(i+1),r.name,String(r.points),String(r.played)]));
    assert.equal(await table.locator('tbody tr').count(),16);
    assert.equal(await table.getAttribute('aria-labelledby'),'tournament-heading-standings');
    const checkGeometry=async()=>{
      const result=await table.evaluate(t=>{
       const b=t.getBoundingClientRect();
       return {fits:b.left>=-1&&b.right<=innerWidth+1&&t.scrollWidth<=t.clientWidth+1&&document.documentElement.scrollWidth<=innerWidth+1,
        cells:[...t.querySelectorAll('th,td')].filter(n=>n.getClientRects().length).every(n=>n.scrollWidth<=n.clientWidth+1),
        numeric:[...t.querySelectorAll('tbody :is(.standing-rank,.standing-points,.standing-played,.standing-extra)')].filter(n=>n.getClientRects().length).every(n=>{
         const r=document.createRange();r.selectNodeContents(n);
         return r.getClientRects().length===1;
        })};
      });
      assert.ok(result.fits&&result.cells&&result.numeric,JSON.stringify(result));
    };
    await checkGeometry();
    const first=table.locator('details[data-model-id="1"]'),second=table.locator('details[data-model-id="2"]'),summary=first.locator('summary');
    if(compact){
     assert.equal(await table.locator('summary:visible').count(),16);
     assert.equal(await table.locator('.standing-extra:visible').count(),0);
     await summary.scrollIntoViewIfNeeded();
     const rect=await summary.boundingBox();
     assert.ok(rect.width>=44&&rect.height>=44);
     await summary.focus();await page.keyboard.press('Enter');
     assert.equal(await first.evaluate(n=>n.open),true);
     assert.equal(await second.evaluate(n=>n.open),false);
     assert.deepEqual(await first.locator('dl dd').allTextContents(),['1234','2345','8766']);
     await checkGeometry();
     rows=[entries[1],{...entries[0],points:12346},...entries.slice(2)];
     await page.evaluate(()=>loadTournamentView(7));
     assert.equal(await first.evaluate(n=>n.open),true);
     assert.equal(await second.evaluate(n=>n.open),false);
     assert.equal(await summary.evaluate(n=>n===document.activeElement),true);
     assert.equal(await table.locator('tbody tr').nth(1).locator('.standing-points').textContent(),'12346');
     await summary.tap();
     assert.equal(await first.evaluate(n=>n.open),false);
     // A8: a large rank change must keep keyboard focus actually visible.
     rows=entries;await page.evaluate(()=>loadTournamentView(7));
     await summary.focus();await page.keyboard.press('Enter');
     await checkFocus(summary,true);
     rows=[...entries.slice(1),entries[0]];await page.evaluate(()=>loadTournamentView(7));
     assert.equal(await first.evaluate(n=>n.open),true);
     assert.equal(await second.evaluate(n=>n.open),false);
     await checkFocus(summary,true);
     await page.keyboard.press('Enter');
     assert.equal(await first.evaluate(n=>n.open),false);
     // Removal: another row with the identical display name is not the same model.
     rows=entries.slice(1);await page.evaluate(()=>loadTournamentView(7));
     await checkFocus(tab);assert.equal(await second.evaluate(n=>n.open),false);
     // Empty and unranked states must restore a stable visible tab, not BODY.
     rows=entries;await page.evaluate(()=>loadTournamentView(7));
     await summary.focus();await page.keyboard.press('Enter');
     rows=[];await page.evaluate(()=>loadTournamentView(7));
     await checkFocus(tab);assert.equal(await host.textContent(),'Brak danych.');
     rows=entries;await page.evaluate(()=>loadTournamentView(7));
     await summary.focus();await page.keyboard.press('Enter');
     completed=0;await page.evaluate(()=>loadTournamentView(7));
     await checkFocus(tab);assert.equal(await table.locator('summary').count(),0);
     completed=1;rows=entries;await page.evaluate(()=>loadTournamentView(7));
     // Ambiguous model identity cannot be used to restore focus.
     await summary.focus();await page.keyboard.press('Enter');
     rows=[entries[0],{...entries[1],model_id:1},...entries.slice(2)];
     await page.evaluate(()=>loadTournamentView(7));
     await checkFocus(tab);assert.equal(await table.locator('details[data-model-id="1"]').count(),0);
     // Focus on an ambiguous row also needs a fallback when that row is rebuilt.
     const ambiguous=table.locator('tbody tr').first().locator('summary');
     await ambiguous.focus();await page.keyboard.press('Enter');
     await page.evaluate(()=>loadTournamentView(7));
     await checkFocus(tab);
     // Refresh must not steal focus from an unrelated control.
     const outside=page.locator('#tournament-statistics-form button[type="submit"]');
     await outside.focus();rows=[];await page.evaluate(()=>loadTournamentView(7));
     await checkFocus(outside);
     rows=entries;await page.evaluate(()=>loadTournamentView(7));await checkFocus(outside);
     if(width===390){
       await page.setViewportSize({width:1348,height:926});
       assert.equal(await table.locator('thead th:visible').count(),7);
       assert.equal(await table.locator('summary:visible').count(),0);
       await page.setViewportSize({width,height});
       assert.equal(await table.locator('thead th:visible').count(),4);
     }
    }else{
     assert.equal(await table.locator('summary:visible').count(),0);
     assert.deepEqual(await table.locator('tbody tr').first().locator('.standing-extra').allTextContents(),['1234','2345','8766']);
    }
    await page.locator('#tournament-tab-bracket').click();
    assert.deepEqual(await page.locator('.tournament-bracket-round h6').allTextContents(),['Runda 1','Runda 2']);
    assert.equal(await page.locator('[data-bracket-key="match-1"] a').getAttribute('href'),'/api/games/42/pgn');
    await page.locator('#tournament-tab-standings').click();
    completed=0;rows=entries;
    await page.evaluate(()=>loadTournamentView(7));
    assert.equal(await table.locator('thead th:visible').count(),3);
    assert.equal(await table.locator('summary').count(),0);
    assert.equal(await table.locator('tbody tr').first().locator('.standing-points').textContent(),'—');
    assert.equal(await table.locator('tbody tr').first().locator('.standing-played').textContent(),'0');
    rows=[];await page.evaluate(()=>loadTournamentView(7));
    assert.equal(await page.locator('#tournament-standings').textContent(),'Brak danych.');
    assert.deepEqual(errors,[]);assert.deepEqual(blocked,[]);
    console.log(width+'x'+height+' '+(touch?'touch':'fine-pointer')+' ranked/unranked/empty, order, stats, geometry, bracket'+(compact?', disclosure and refresh':'')+' PASS');
   }finally{await ctx.close();}
  }
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
