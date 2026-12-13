'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const { responseFor } = require('./visual-preview.cjs');
const { verifyBrowserSandbox } = require('./sandbox-check.cjs');
const ROOT = path.resolve(__dirname, '../..');
const ORIGIN = 'http://arena.test';
const sizes = [[359,800],[360,800],[390,844],[430,932],[844,390],[1348,926]];
const fen = '4k3/8/8/8/8/8/4P3/4K3 w - - 0 1';
const longName = 'Model-'+'LongName1234567890'.repeat(8);
const pair = {pairing_id:9,white:longName,black:'Model B',model:longName,fen,moves:[],events:[]};
const states = [
  [{stage:'idle',moves:[],events:[]}, 'Brak aktywnej partii','—'],
  [{...pair,stage:'game_prepare',game_state:'preparing'},'Przygotowywana para:','—'],
  [{...pair,stage:'game_running',game_state:'active'},'Aktywna para:',longName],
  [{...pair,stage:'game_finished',game_state:'finished'},'Ostatnia para:','—'],
  [null,'Stan pary nieznany','—'],
  [{stage:'idle',moves:[],events:[]},'Brak aktywnej partii','—']
];
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    headless:true,chromiumSandbox:true,args:['--enable-automation','--host-resolver-rules=MAP * ~NOTFOUND','--disable-background-networking']});
  try {
    await verifyBrowserSandbox(browser);
    for(const [width,height] of sizes){
      let current=states[0][0];
      const ctx=await browser.newContext({viewport:{width,height},isMobile:width<500,hasTouch:width<500,serviceWorkers:'block',acceptDownloads:false});
      const page=await ctx.newPage(); const errors=[], blocked=[];
      try{
        page.on('pageerror',e=>errors.push(e.message));
        await ctx.routeWebSocket('**/*',ws=>{blocked.push('websocket');ws.close()});
        await ctx.route('**/*',async route=>{
          const req=route.request();
          if(req.url()===ORIGIN+'/api/live'&&req.method()==='GET')return current===null?route.fulfill({status:503,json:{}}):route.fulfill({json:current});
          const reply=responseFor(req.url(),req.method());
          if(!reply){blocked.push('outside fixture');return route.abort();}
          if(reply.asset)return route.fulfill({contentType:reply.asset[1],body:fs.readFileSync(path.join(ROOT,reply.asset[0]))});
          return route.fulfill({json:reply.json});
        });
        await page.goto(ORIGIN+'/');
        await page.locator('#view-live').waitFor();
        const headingIcon=page.locator('#live-match-summary-title svg[data-arena-icon="activity"]');
        await headingIcon.waitFor({state:'attached'});
        assert.equal(await headingIcon.getAttribute('aria-hidden'),'true');
        for(const [data,expected,model] of states){
          current=data;
          await page.waitForFunction(([expected,model])=>document.querySelector('#active-players').textContent.startsWith(expected)&&document.querySelector('#generating-model').textContent===model,[expected,model]);
          if(data===null)assert.match(await page.locator('#live-stage').textContent(),/Błąd odczytu statusu/);
          else await page.waitForFunction(stage=>document.querySelector('#live-stage').textContent.endsWith(' · '+stage),data.stage);
          if(data?.pairing_id){
            assert.equal(await page.locator('#board .sq').count(),64);
            assert.ok((await page.locator('#white').textContent()).includes(longName));
          }
          const layout=await page.evaluate(()=>{
            const selectors=['.live-match-summary','.player-summary--black','#board','.player-summary--white','#view-live .layout .controls','#moves'];
            const nodes=selectors.map(s=>document.querySelector(s)), rects=nodes.map(n=>n.getBoundingClientRect());
            const compact=matchMedia('(orientation:portrait),(max-width:760px)').matches;
            const order=nodes.slice(1).every((n,i)=>Boolean(nodes[i].compareDocumentPosition(n)&Node.DOCUMENT_POSITION_FOLLOWING));
            const visualOrder=rects.slice(1,compact?6:5).every((r,i)=>rects[i].bottom<=r.top+1);
            const contentFits=nodes.slice(0,5).every((n,i)=>rects[i].left>=-1&&rects[i].right<=innerWidth+1&&n.scrollWidth<=n.clientWidth+1);
            const unique=['active-players','generating-model','match-kind','live-stage','board','moves','step','run','stop','reset'].every(id=>document.querySelectorAll('#'+id).length===1);
            const playerColumns=[nodes[1],nodes[3]].map(n=>getComputedStyle(n).gridTemplateColumns.split(/\s+/).length);
            return {compact,order,visualOrder,contentFits,unique,playerColumns,docWidth:document.documentElement.scrollWidth,innerWidth,boardY:Math.round(rects[2].top+scrollY),stateY:Math.round(rects[0].top+scrollY)};
          });
          assert.ok(layout.order&&layout.visualOrder&&layout.contentFits&&layout.unique&&layout.docWidth<=layout.innerWidth+1,JSON.stringify(layout));
          assert.deepEqual(layout.playerColumns,width<=359?[1,1]:[2,2]);
          console.log(width+'x'+height+' '+(data?.stage??'unavailable')+' PASS; summary y='+layout.stateY+', board y='+layout.boardY);
        }
        assert.deepEqual(errors,[]);
        assert.deepEqual(blocked,[]);
      }finally{await ctx.close();}
    }
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
