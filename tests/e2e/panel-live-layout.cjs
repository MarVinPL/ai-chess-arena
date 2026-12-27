'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const { responseFor } = require('./visual-preview.cjs');
const { verifyBrowserSandbox } = require('./sandbox-check.cjs');
const ROOT = path.resolve(__dirname, '../..');
const ORIGIN = 'http://arena.test';
// The shared fixture serves these existing modules; verify actual route entries.
for(const module of ['kiosk-mode','move-telemetry','replay-player','board-shortcuts','leaderboard-tools']){
  for(const ext of ['css','js']) assert.ok(responseFor(ORIGIN+'/assets/'+module+'.'+ext,'GET')?.asset);
}
const sizes = [[359,800],[360,800],[390,844],[430,932],[844,390],[1348,926]];
const fen = '4k3/8/8/8/8/8/4P3/4K3 w - - 0 1';
const longName = 'Model-'+'LongName1234567890'.repeat(8);
const pair = {pairing_id:9,white:longName,black:'Model B',model:longName,fen,moves:[],events:[]};
const states = [
  [{stage:'idle',moves:[],events:[]}, 'Brak aktywnej partii','—'],
  [{...pair,stage:'game_prepare',game_state:'preparing'},'Przygotowywana para:','—'],
  [{...pair,stage:'game_running',game_state:'active'},'Aktywna para:',longName,'white','teraz ruch'],
  // Right after a move s.model is still the player who made it; the FEN already names the other one.
  [{...pair,stage:'move_played',game_state:'active',fen:fen.replace(' w ',' b ')},'Aktywna para:','Model B','black','teraz ruch'],
  [{...pair,stage:'waiting_for_phones',game_state:'preparing'},'Przygotowywana para:',longName,'white','czeka na telefon'],
  [{...pair,stage:'game_finished',game_state:'finished'},'Ostatnia para:','—'],
  [null,'Stan pary nieznany','—'],
  [{stage:'idle',moves:[],events:[]},'Brak aktywnej partii','—']
];

// #359 C4: exercise the existing real cards with in-memory fixture input.
// All transport is served from the existing GET-only fixture allowlist.
async function verifyRemoteContract(browser,width,height,acceptance=false){
  const ctx=await browser.newContext({viewport:{width,height},isMobile:width<500,hasTouch:width<500,
    serviceWorkers:'block',acceptDownloads:false,locale:'pl-PL',timezoneId:'UTC'});
  const errors=[],blocked=[],requests=[];
  const journal=[{event_id:'journal-1',at:'2026-01-15T12:00:00Z',tournament_id:7,pairing_id:9,
    game_id:null,worker_id:null,job_id:null,stage:'game_running'}];
  const older=[{...journal[0],event_id:'journal-0',at:'2026-01-15T11:00:00Z',stage:'game_prepare'}];
  const notifications={unread_groups:1,more:false,notifications:[{id:'notify-1',
    title:'Błąd wykonania turnieju',severity:'error',view:'tournaments',tournament_id:7,pairing_id:9,count:2,unread:2}]};
  const identity={tournament_id:7,pairing_id:9,job_id:'fixture-job',worker_id:'fixture-worker',generation:3};
  const options={source:'fixture-source',max_age_seconds:10};
  const observation=(changes={})=>({...identity,source:options.source,evidence_kind:'SYNTHETIC',
    event_id:'remote-1',source_sequence:1,occurred_at:99,observed_at:100,received_at:101,
    execution_state:'ASSIGNED',...changes});
  const local={...pair,stage:'game_running',game_state:'active',execution_phase:'game',executor:'local',tournament_id:7};
  let current=local;
  const page=await ctx.newPage();
  try{
    page.on('pageerror',e=>errors.push(e.message));
    await ctx.routeWebSocket('**/*',ws=>{blocked.push('websocket');ws.close();});
    await ctx.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      const reply=responseFor(req.url(),req.method());
      if(!reply){blocked.push('outside GET fixture');return route.abort();}
      if(reply.asset)return route.fulfill({contentType:reply.asset[1],body:fs.readFileSync(path.join(ROOT,reply.asset[0]))});
      requests.push(url.pathname);
      if(url.pathname==='/api/live')return route.fulfill({json:current});
      if(url.pathname==='/api/tournament-events'){
        const before=url.searchParams.has('before');
        return route.fulfill({json:{events:before?older:journal,next_before:before?null:'fixture-cursor'}});
      }
      if(url.pathname==='/api/tournament-notifications')return route.fulfill({json:notifications});
      return route.fulfill({json:reply.json});
    });
    // Pausing the virtual clock after initial load prevents periodic refresh
    // from replacing a test-only render. No application timers are removed.
    await page.clock.install({time:new Date('2026-01-15T12:00:00Z')});
    await page.goto(ORIGIN+'/');
    await page.waitForFunction(()=>document.querySelector('[data-execution-context]').textContent.includes('lokalny VPS'));
    await page.clock.pauseAt(new Date('2026-01-15T12:00:02Z'));
    const snapshot=()=>page.evaluate(()=>({
      cards:[...document.querySelectorAll('.execution-progress')].map(card=>({
        text:[...card.querySelectorAll('p')].map(n=>n.textContent),
        download:card.querySelector('progress').hidden,
        status:card.querySelector('[data-execution-stage]').getAttribute('role'),
        live:card.querySelector('[data-execution-stage]').getAttribute('aria-live')})),
      journal:document.querySelector('#event-journal-list').textContent,
      journalCount:document.querySelector('#event-journal-list').children.length,
      notifications:document.querySelector('#tournament-notification-list').textContent,
      notificationCount:document.querySelector('#tournament-notification-list').children.length,
      notificationStatus:document.querySelector('#tournament-notification-status').textContent
    }));
    const render=async(sample,previous=null,overrides={},expected=identity,now=105)=>page.evaluate(
      ({local,now,fixture})=>renderExecutionProgress(local,now,fixture),
      {local,now,fixture:{expected,sample,previous,options:{...options,...overrides}}});

    if(acceptance){
      await page.waitForLoadState('networkidle');
      // D: only the remaining matrix and incremental accessibility. C4's
      // earlier cases remain unchanged and are not rerun by this mode.
      const checks=[];
      const check=async(id,fn)=>{await fn();checks.push(id);console.log(width+'x'+height+' '+id+' PASS');};
      const readCards=async()=> (await snapshot()).cards;
      const assertCards=async(fn)=>{const cs=await readCards();assert.equal(cs.length,2);cs.forEach(fn);};
      const localRender=state=>page.evaluate(state=>renderExecutionProgress(state,105),state);
      if(width===390){
        await check('R37',async()=>{
          await localRender({...local,stage:'generating',stage_started_at:100});
          await assertCards(c=>{assert.match(c.text[0],/Oczekiwanie na odpowiedź modelu/);assert.match(c.text[1],/lokalny VPS/);assert.match(c.text[2],/5 s/);});
        });
        await check('R38',async()=>{
          await localRender({...local,stage:'game_prepare',game_state:'preparing'});
          await assertCards(c=>{assert.match(c.text[1],/Partia w przygotowaniu/);assert.doesNotMatch(c.text[1],/Partia aktywna/);});
        });
        await check('R39',async()=>{
          await localRender({stage:'model_downloading',download_received_bytes:50,download_total_bytes:100});
          await assertCards(c=>{assert.equal(c.download,false);assert.match(c.text.join(' '),/50%/);});
          await render(observation());await assertCards(c=>{assert.equal(c.download,true);assert.doesNotMatch(c.text.join(' '),/50%/);});
        });
        await check('R40',async()=>{
          await localRender({stage:'error',message:'Awaria lokalna',model:'Old'});
          await assertCards(c=>{assert.match(c.text[0],/Awaria lokalna/);assert.doesNotMatch(c.text[1],/Old/);});
        });
        await check('R41',async()=>{
          await localRender({...local,remote_worker_status:'unavailable'});
          await assertCards(c=>assert.match(c.text[1],/Zdalny Worker: brak danych/));
        });
        await check('R42',async()=>{
          await localRender(local);const before=await readCards();await render(observation({execution_state:'GENERATING'}));
          await localRender(local);assert.deepEqual(await readCards(),before);
        });
        await page.evaluate(async()=>{await loadEventJournal(false);await loadEventJournal(true);await refreshTournamentNotifications();});
        const base=await snapshot(),count=requests.length;
        let prior;
        await check('R43',async()=>{
          prior=await render(observation());
          assert.equal(prior.observation.event_id,'remote-1');
          prior=await render(observation({received_at:104}),prior);
          assert.equal(prior.observation.event_id,'remote-1');assert.equal(prior.reason_code,'REPLAY');
        });
        await check('R44',async()=>{
          assert.match(base.journal,/Partia rozpoczęta.*Przygotowanie partii/s);
          assert.equal(base.journalCount,2);
          const newer=observation({event_id:'remote-2',source_sequence:2,occurred_at:101,observed_at:102,received_at:103,execution_state:'GENERATING'});
          prior=await render(newer,prior);prior=await render(observation(),prior);
          assert.equal(prior.observation.event_id,'remote-2');
        });
        await check('R45',async()=>{
          const before=await snapshot();prior=await render(prior.observation,prior);
          assert.deepEqual(await snapshot(),before);assert.equal(requests.length,count);
        });
        await check('R46',async()=>{
          // Distinct retry observation in a fixture: same displayed phase,
          // different source identity. No claim about runtime retry emission.
          const retry=observation({event_id:'remote-3',source_sequence:3,occurred_at:102,observed_at:103,received_at:104,execution_state:'GENERATING'});
          prior=await render(retry,prior);
          assert.equal(prior.observation.event_id,'remote-3');assert.equal(prior.reason_code,'CURRENT');
        });
        await check('R47',async()=>{
          for(let i=0;i<5;i++)prior=await render(prior.observation,prior);
          const after=await snapshot();assert.equal(after.notificationCount,base.notificationCount);
          assert.equal(after.notificationStatus,base.notificationStatus);assert.equal(requests.length,count);
        });
        await check('R48',async()=>{
          await render(null,prior,{}, {...identity,generation:4});
          const after=await snapshot();assert.equal(after.journal,base.journal);assert.equal(after.journalCount,2);
        });
        await check('R49',async()=>{
          const before=requests.length;
          await page.evaluate(({local,identity,options,sample})=>{
            const freeze=o=>{for(const v of Object.values(o))if(v&&typeof v==='object')freeze(v);return Object.freeze(o);};
            const input=freeze({expected:identity,sample,options});
            const before=JSON.stringify(input);renderExecutionProgress(local,105,input);
            if(JSON.stringify(input)!==before)throw Error('fixture mutated');
          },{local,identity,options,sample:observation()});
          assert.equal(requests.length,before);
        });
        await check('R50',async()=>{
          await render(observation({lease:'fixture-lease-private',hold_token:'fixture-hold-private'}));
          assert.doesNotMatch(JSON.stringify(await readCards()),/fixture-lease-private|fixture-hold-private/);
        });
        await check('R51',async()=>{
          await render(observation({token:'fixture-token-private',credential:'fixture-credential-private'}));
          assert.doesNotMatch(JSON.stringify(await readCards()),/fixture-token-private|fixture-credential-private/);
        });
        await check('R52',async()=>{
          await render(observation({message:'<b id="fixture-injected">fixture-private</b>',reason_code:'fixture-private'}));
          assert.equal(await page.locator('#fixture-injected').count(),0);
          assert.doesNotMatch(JSON.stringify(await readCards()),/fixture-private/);
        });
        // R53: no new request/auth path. Session authorization itself cannot
        // be tested with responseFor; explicitly preserve NOT VERIFIED.
        assert.equal(requests.length,count);
        console.log('R53 OFFLINE_NO_NEW_TRANSPORT=PASS; AUTHORIZATION=NOT_VERIFIED');
        await check('R54',async()=>{
          await render(observation({execution_state:'unexpected',extra:'fixture-private'}));
          await assertCards(c=>{assert.match(c.text[0],/Brak wiarygodnych danych/);assert.doesNotMatch(c.text.join(' '),/unexpected|fixture-private/);});
        });
      }
      const showView=async name=>{
        await page.locator('[data-view-link="'+name+'"]').focus();
        await page.keyboard.press('Enter');
        await page.locator('#view-'+name+' .execution-progress').waitFor({state:'visible'});
      };
      const geometry=async name=>{
        const result=await page.locator('#view-'+name+' .execution-progress').evaluate(card=>{
          const rect=card.getBoundingClientRect();
          const fields=[...card.querySelectorAll('p:not([hidden]),h4')];
          const fits=fields.every(node=>{
            const r=node.getBoundingClientRect();
            const range=document.createRange();range.selectNodeContents(node);
            return r.width>0&&r.left>=rect.left-1&&r.right<=rect.right+1&&node.scrollWidth<=node.clientWidth+1&&
              [...range.getClientRects()].every(t=>t.left>=rect.left-1&&t.right<=rect.right+1);
          });
          return {fits,left:rect.left,right:rect.right,innerWidth,client:card.clientWidth,scroll:card.scrollWidth};
        });
        assert.ok(result.fits&&result.left>=-1&&result.right<=result.innerWidth+1&&result.scroll<=result.client+1,JSON.stringify(result));
      };
      const matrixId={360:'R55',390:'R56',430:'R57',1348:'R58',844:'R59'}[width];
      await check(matrixId,async()=>{
        for(const name of ['live','tournaments']){
          await showView(name);
          for(const data of [
            observation({execution_state:'RESULT_RECEIVED',stop_state:'STOP_REQUESTED',receipt_state:'PENDING',resume_state:'RESUME_PENDING'}),
            observation({execution_state:'GENERATING'}),
            null]){
            await render(data);await geometry(name);
          }
        }
      });
      if(width===390){
        await showView('live');
        const live=page.locator('[data-view-link="live"]'),tournaments=page.locator('[data-view-link="tournaments"]');
        await check('R60',async()=>{
          await live.focus();await page.keyboard.press('Tab');
          assert.ok(await tournaments.evaluate(n=>document.activeElement===n));
          await page.keyboard.press('Enter');await page.locator('#view-tournaments .execution-progress').waitFor({state:'visible'});
        });
        await check('R61',async()=>{
          await live.focus();await page.keyboard.press('Tab');
          assert.ok(await tournaments.evaluate(n=>{
            const s=getComputedStyle(n);return n.matches(':focus-visible')&&s.outlineStyle!=='none'&&parseFloat(s.outlineWidth)>=2;
          }));
        });
        await check('R62',async()=>{
          await render(observation());
          const s=await snapshot();
          for(const c of s.cards){assert.equal(c.status,'status');assert.equal(c.live,'polite');assert.match(c.text[0],/Zadanie przydzielone/);}
          const card=page.locator('#view-tournaments .execution-progress');
          assert.equal(await card.getAttribute('aria-label'),'Postęp wykonania turnieju');
          assert.match(await card.ariaSnapshot(),/status:.*Dane syntetyczne/);
        });
        await check('R63',async()=>{
          const before=await render(observation({execution_state:'GENERATING'}));
          const active=await readCards();
          await render(before.observation,before,{},identity,111);
          const stale=await readCards();
          for(let i=0;i<2;i++){assert.match(active[i].text[0],/Inferencja potwierdzona/);assert.match(stale[i].text[0],/Dane nieaktualne/);}
          const contrast=await page.locator('#view-tournaments .execution-progress [data-execution-stage]').evaluate(node=>{
            const rgb=s=>Array.from(s.matchAll(/rgba?\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)(?:\s*,\s*([\d.]+))?\s*\)/g),m=>[+m[1],+m[2],+m[3],m[4]===undefined?1:+m[4]]);
            const luminance=c=>c.slice(0,3).map(v=>v/255).map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4).reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
            const fg=rgb(getComputedStyle(node).color)[0], backgrounds=[];
            for(let el=node;el;el=el.parentElement){
              const s=getComputedStyle(el),gradient=rgb(s.backgroundImage),solid=rgb(s.backgroundColor)[0];
              if(gradient.length){backgrounds.push(...gradient);if(gradient.every(c=>c[3]===1))break;}
              if(solid&&solid[3]===1){backgrounds.push(solid);break;}
            }
            if(!fg||fg[3]!==1||!backgrounds.length||backgrounds.some(c=>c[3]!==1))return null;
            return Math.min(...backgrounds.map(c=>{const a=luminance(fg),b=luminance(c);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);}));
          });
          assert.ok(contrast!==null&&contrast>=4.5,'status contrast '+contrast);
          console.log('R63_STATUS_CONTRAST_MIN='+contrast.toFixed(2));
        });
        await check('R64',async()=>{
          await tournaments.focus();
          const handle=await page.locator('#view-tournaments .execution-progress [data-execution-stage]').elementHandle();
          await render(observation({execution_state:'GENERATING'}));await render(null);
          assert.ok(await tournaments.evaluate(n=>document.activeElement===n));
          assert.ok(await handle.evaluate(n=>n===document.querySelector('#view-tournaments .execution-progress [data-execution-stage]')));
          await handle.dispose();
        });
      }
      assert.deepEqual(errors,[]);assert.deepEqual(blocked,[]);
      console.log('D_VIEWPORT='+width+'x'+height+' CASES='+checks.length+' PASS');
      return checks;
    }
    const cases=[];
    const check=async(id,fn)=>{await fn();cases.push(id);console.log(width+'x'+height+' '+id+' PASS');};
    await check('C4-01',async()=>{
      await page.evaluate(async()=>{await loadEventJournal(false);await loadEventJournal(true);await refreshTournamentNotifications();});
      const s=await snapshot();
      assert.equal(s.journalCount,2);assert.match(s.journal,/Partia rozpoczęta.*Przygotowanie partii/s);
      assert.equal(s.notificationCount,1);assert.match(s.notifications,/Zdarzenia: 2/);
      assert.match(s.notificationStatus,/Nieodczytane grupy: 1/);
      assert.equal(s.cards.length,2);
    });
    const baseline=await snapshot();
    const baselineRequests=requests.length;
    let previous;
    await check('C4-02',async()=>{
      previous=await render(observation());
      const s=await snapshot();
      for(const card of s.cards){assert.match(card.text[0],/Dane syntetyczne — Zadanie przydzielone/);
        assert.doesNotMatch(card.text[0],/Inferencja potwierdzona/);assert.equal(card.status,'status');assert.equal(card.live,'polite');}
      assert.deepEqual(s.cards[0],s.cards[1]);
    });
    await check('C4-03',async()=>{
      previous=await render(observation({event_id:'remote-2',source_sequence:2,occurred_at:101,observed_at:102,
        received_at:103,execution_state:'GENERATING',stop_state:'STOP_REQUESTED'}),previous);
      const s=await snapshot();
      for(const card of s.cards){assert.match(card.text[0],/Inferencja potwierdzona.*zatrzymanie niepotwierdzone/);
        assert.doesNotMatch(card.text[0],/STOP\/ACK potwierdzony/);}
    });
    await check('C4-04',async()=>{
      const count=requests.length;
      const s=await snapshot();
      for(let i=0;i<5;i++)previous=await render(previous.observation,previous);
      const after=await snapshot();
      assert.deepEqual(after,s);
      assert.equal(requests.length,count,'fixture rendering caused transport');
      assert.equal(after.journal,baseline.journal);assert.equal(after.journalCount,2);
      assert.equal(after.notifications,baseline.notifications);assert.equal(after.notificationCount,1);
    });
    await check('C4-05',async()=>{
      previous=await render(previous.observation,previous,{},identity,113);
      const s=await snapshot();
      for(const card of s.cards){assert.match(card.text[0],/Dane nieaktualne/);assert.doesNotMatch(card.text[0],/Inferencja potwierdzona/);
        assert.match(card.text[1],/historyczny.*Inferencja potwierdzona/);assert.equal(card.download,true);}
    });
    await check('C4-06',async()=>{
      await render(observation(),previous,{}, {...identity,generation:4});
      const s=await snapshot();
      for(const card of s.cards){assert.match(card.text[0],/Brak wiarygodnych danych/);assert.doesNotMatch(card.text[1],/historyczny/);}
    });
    await check('C4-07',async()=>{
      await render(observation({execution_state:'UNKNOWN',receipt_state:'VERIFIED',message:'fixture-private-value',
        token:'fixture-private-value',lease:'fixture-private-value'}));
      const s=await snapshot();
      for(const card of s.cards){assert.match(card.text[0],/Receipt zweryfikowany/);assert.match(card.text[0],/STOP\/ACK: brak potwierdzenia/);}
      assert.doesNotMatch(JSON.stringify(s.cards),/fixture-private-value|fixture-job|fixture-worker/);
    });
    await check('C4-08',async()=>{
      assert.equal(requests.length,baselineRequests,'isolated state transitions caused transport');
      await page.evaluate(async()=>{await loadEventJournal(false);await loadEventJournal(true);await refreshTournamentNotifications();await refreshTournamentNotifications();});
      const s=await snapshot();
      for(const key of ['journal','journalCount','notifications','notificationCount','notificationStatus'])assert.equal(s[key],baseline[key]);
    });
    await check('C4-09',async()=>{
      current={...local,isolatedFixture:{expected:identity,sample:observation({execution_state:'GENERATING'}),options},
        remote_execution:{expected:identity,sample:observation(),options}};
      await page.evaluate(()=>refreshLive());
      const s=await snapshot();
      for(const card of s.cards){assert.doesNotMatch(card.text.join(' '),/Dane syntetyczne|symulacja/);assert.match(card.text[1],/lokalny VPS/);}
      assert.deepEqual(s.cards[0],s.cards[1]);
    });
    await check('C4-10',async()=>{
      const s=await snapshot();assert.equal(s.journalCount,2);assert.equal(s.notificationCount,1);
      assert.deepEqual(errors,[]);assert.deepEqual(blocked,[]);
      assert.equal(await page.locator('.execution-progress').count(),2);
    });
    assert.equal(cases.length,10);
    console.log('C4_VIEWPORT='+width+'x'+height+' CASES=10/10 PASS; GET-only fixture; no POST; no external traffic allowed');
  }finally{await ctx.close();}
}
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    headless:true,chromiumSandbox:true,args:['--enable-automation','--host-resolver-rules=MAP * ~NOTFOUND','--disable-background-networking']});
  try {
    await verifyBrowserSandbox(browser);
    if(process.argv.includes('--remote-acceptance')){
      const completed=[];
      for(const [width,height] of sizes.slice(1))completed.push(...await verifyRemoteContract(browser,width,height,true));
      assert.deepEqual(completed.sort(),Array.from({length:28},(_,i)=>'R'+(i+37)).filter(id=>id!=='R53'));
      console.log('D_MATRIX=27/27 PASS; R53 AUTHORIZATION NOT_VERIFIED');
      return;
    }
    if(process.argv.includes('--remote-contract')){
      for(const [width,height] of [[390,844],[1348,926]])await verifyRemoteContract(browser,width,height);
      console.log('C4_BROWSER_CASES=20/20 PASS');
      return;
    }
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
        for(const [data,expected,model,turn,note] of states){
          current=data;
          await page.waitForFunction(([expected,model])=>document.querySelector('#active-players').textContent.startsWith(expected)&&document.querySelector('#generating-model').textContent===model,[expected,model]);
          if(data===null)assert.match(await page.locator('#live-stage').textContent(),/Błąd odczytu statusu/);
          else await page.waitForFunction(stage=>document.querySelector('#live-stage').textContent.endsWith(' · '+stage),data.stage);
          const marked=await page.locator('.player-badge--turn, .player-badge:has(.player-badge__turn)').evaluateAll(nodes=>nodes.map(n=>[n.id,n.querySelector('.player-badge__turn').textContent]));
          assert.deepEqual(marked,turn?[[turn,note]]:[]);
          if(data?.pairing_id){
            assert.equal(await page.locator('#board .sq').count(),64);
            assert.ok((await page.locator('#white').textContent()).includes(longName));
          }
          const layout=await page.evaluate(()=>{
            const compact=matchMedia('(orientation:portrait),(max-width:760px)').matches;
            const selectors=compact
              ? ['#variant-rules','.player-summary--black','#board','.player-summary--white','.live-match-summary','#tournament-roster-counters','#view-live .layout .controls','#moves']
              : ['.live-match-summary','#variant-rules','#tournament-roster-counters','.player-summary--black','#board','.player-summary--white','#view-live .layout .controls','#moves'];
            const nodes=selectors.map(s=>document.querySelector(s)), rects=nodes.map(n=>n.getBoundingClientRect());
            const order=nodes.slice(1).every((n,i)=>Boolean(nodes[i].compareDocumentPosition(n)&Node.DOCUMENT_POSITION_FOLLOWING));
            const visualOrder=rects.slice(1,compact?nodes.length:nodes.length-1).every((r,i)=>rects[i].bottom<=r.top+1);
            const contentFits=nodes.slice(0,-1).every((n,i)=>rects[i].left>=-1&&rects[i].right<=innerWidth+1&&n.scrollWidth<=n.clientWidth+1);
            const unique=['active-players','generating-model','match-kind','live-stage','board','moves','step','run','stop','reset'].every(id=>document.querySelectorAll('#'+id).length===1);
            const playerColumns=['.player-summary--black','.player-summary--white'].map(s=>getComputedStyle(document.querySelector(s)).gridTemplateColumns.split(/\s+/).length);
            return {compact,order,visualOrder,contentFits,unique,playerColumns,docWidth:document.documentElement.scrollWidth,innerWidth,boardY:Math.round(document.querySelector('#board').getBoundingClientRect().top+scrollY),stateY:Math.round(document.querySelector('.live-match-summary').getBoundingClientRect().top+scrollY)};
          });
          assert.ok(layout.order&&layout.visualOrder&&layout.contentFits&&layout.unique&&layout.docWidth<=layout.innerWidth+1,JSON.stringify(layout));
          assert.deepEqual(layout.playerColumns,width<=359?[1,1]:[2,2]);
          console.log(width+'x'+height+' '+(data?.stage??'unavailable')+' PASS; summary y='+layout.stateY+', board y='+layout.boardY);
        }
        assert.equal(await page.locator('#league-message').getAttribute('role'),'status');
        if(width===390){
          const control=page.locator('#kiosk-mode-toggle');
          await control.focus();
          const original=await control.elementHandle();
          for(const [w,h,compact] of [[844,390,false],[390,844,true]]){
            await page.setViewportSize({width:w,height:h});
            await page.waitForFunction(compact=>{
              const summary=document.querySelector('.live-match-summary'),board=document.querySelector('#board');
              return Boolean(board.compareDocumentPosition(summary)&Node.DOCUMENT_POSITION_FOLLOWING)===compact;
            },compact);
            assert.ok(await original.evaluate(node=>node===document.querySelector('#kiosk-mode-toggle')&&node===document.activeElement));
            assert.equal(await control.count(),1);
            const expected=await page.evaluate(()=>{
              const nodes=[...document.querySelectorAll('button,a[href],input,select,textarea,[tabindex]')].filter(n=>n.tabIndex>=0&&!n.disabled&&n.getClientRects().length&&getComputedStyle(n).visibility!=='hidden');
              return nodes[nodes.indexOf(document.activeElement)+1]?.id;
            });
            assert.ok(expected);
            await page.keyboard.press('Tab');
            assert.equal(await page.evaluate(()=>document.activeElement.id),expected);
            await control.focus();
          }
          await original.dispose();
          console.log('RESPONSIVE_FOCUS_AND_NODE_IDENTITY PASS');
        }
        assert.deepEqual(errors,[]);
        assert.deepEqual(blocked,[]);
      }finally{await ctx.close();}
    }
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
