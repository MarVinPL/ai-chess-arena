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
    let state='planned',posts=0,reject=false;
    const page=await ctx.newPage();
    const resources={observed_at:Date.now()/1000,host_cpu_percent:18.4,panel_process_cpu_percent:105,
      memory_available_mib:4096,memory_total_mib:8192,memory_used_mib:4096,
      swap_total_bytes:0,swap_used_bytes:0,model_disk_total_bytes:20*1073741824,
      model_disk_free_bytes:6*1073741824,sample_window_seconds:5};
    page.on('dialog',d=>d.accept());
    await ctx.route('**/*',async r=>{
     const u=new URL(r.request().url());
     if(u.origin!=='http://arena.test')return r.abort();
     if(u.pathname==='/')return r.fulfill({contentType:'text/html',body:readFileSync(path.join(root,'index.html'))});
     const asset={'/assets/arena.js':'web/js/arena.js','/assets/navigation.js':'web/js/navigation.js','/assets/panel-icons.js':'web/js/panel-icons.js','/assets/csrf-client.js':'web/js/csrf-client.js','/assets/theme-tokens.css':'web/css/theme-tokens.css','/assets/theme.js':'web/js/theme.js','/assets/arena.css':'web/css/arena.css','/assets/navigation.css':'web/css/navigation.css','/assets/board-redesign.css':'web/css/board-redesign.css','/assets/kiosk-mode.css':'web/css/kiosk-mode.css','/assets/kiosk-mode.js':'web/js/kiosk-mode.js','/assets/eval-bar.css':'web/css/eval-bar.css','/assets/eval-bar.js':'web/js/eval-bar.js','/assets/multi-board.css':'web/css/multi-board.css','/assets/multi-board.js':'web/js/multi-board.js','/assets/panel-alerts.css':'web/css/panel-alerts.css','/assets/panel-notify.js':'web/js/panel-notify.js','/assets/panel-alerts.js':'web/js/panel-alerts.js','/assets/move-telemetry.css':'web/css/move-telemetry.css','/assets/move-telemetry.js':'web/js/move-telemetry.js','/assets/elo-history.css':'web/css/elo-history.css','/assets/elo-history.js':'web/js/elo-history.js','/assets/tournament-bundle.js':'web/js/tournament-bundle.js','/assets/eco-openings.css':'web/css/eco-openings.css','/assets/replay-player.css':'web/css/replay-player.css','/assets/board-shortcuts.css':'web/css/board-shortcuts.css','/assets/leaderboard-tools.css':'web/css/leaderboard-tools.css','/assets/eco-openings.js':'web/js/eco-openings.js','/assets/replay-player.js':'web/js/replay-player.js','/assets/board-shortcuts.js':'web/js/board-shortcuts.js','/assets/leaderboard-tools.js':'web/js/leaderboard-tools.js','/assets/model-analytics.css':'web/css/model-analytics.css','/assets/model-analytics.js':'web/js/model-analytics.js','/assets/fen-sandbox.css':'web/css/fen-sandbox.css','/assets/fen-sandbox.js':'web/js/fen-sandbox.js','/assets/sound-fx.css':'web/css/sound-fx.css','/assets/sound-fx.js':'web/js/sound-fx.js'}[u.pathname];
     if(asset)return r.fulfill({contentType:asset.endsWith('.css')?'text/css':'application/javascript',body:readFileSync(path.join(root,asset))});
     let data=[];
     if(u.pathname==='/api/remote-workers/registry')data={workers:[
      {worker_id:'android_fresh',presence:'unknown',telemetry_ref:{enabled:true,resources:{
       fresh:true,observed_at_ms:Date.now(),payload:{
        system_cpu_busy_percent:10,system_ram_available_bytes:10485760,process_cpu_percent_of_one_core:125,
        process_pss_bytes:2097152,swap_total_bytes:0,swap_free_bytes:0,app_storage_available_bytes:3145728,
       }}}},
      {worker_id:'android_stale',presence:'offline',telemetry_ref:{enabled:true,resources:{
       fresh:false,payload:{battery_percent:0,battery_temperature_c:-4,thermal_headroom:1.25,swap_total_bytes:1048576}}}},
      {worker_id:'android_missing',presence:'online',telemetry_ref:{enabled:true,resources:null}},
      {worker_id:'android_off',telemetry_ref:{enabled:false}},
     ]};
     else if(u.pathname==='/api/tournaments')data=[{id:7,name:'Test E2E',status:state,players:2,games_planned:2,completed_games:0}];
     else if(u.pathname==='/api/tournaments/7/view'){
      const progress={completed:0,planned:2};
      const model={cache:'available',download_on_demand:false,blockers:[]};
      data={tournament:{id:7,name:'Test E2E',status:state},progress:{league:progress,draft:{completed:0,planned:0},total:progress},
        dispatch_queue:{state:'paused',pairings:[{pairing_id:10,stage:'league',source:'checkpoint',executor:null,
          white_name:'Białe',black_name:'BardzoDługaNazwaModelu'.repeat(10),white_model:model,
          black_model:{cache:'unavailable',download_on_demand:true,blockers:[]}}]}};
     }
     else if(u.pathname.endsWith('/preflight'))data={ready:true,entrants:[],blocked:[]};
     else if(['/api/tournaments/start','/api/tournaments/stop'].includes(u.pathname)){
      assert.equal(r.request().method(),'POST');
      posts++;
      if(reject)return r.fulfill({status:409,json:{error:'Test odmowy'}});
      data={status:u.pathname.endsWith('/stop')?'stop_requested':'starting'};
     }else if(u.pathname==='/api/live')data={stage:'idle',moves:[],events:[],local_resources:resources};
     else if(u.pathname==='/api/state')data={moves:[],models:[]};
     else if(u.pathname==='/api/storage')data={free_bytes:1000000000,managed_free_bytes:1000000000,managed_models:[]};
     else if(u.pathname==='/api/model-admission')data={};
     return r.fulfill({json:data});
    });
    await page.goto('http://arena.test/');
    const reading=page.locator('#live-panel [data-execution-resources]');
    const workerResources=page.locator('#live-worker-resources');
    await workerResources.getByText('android_fresh', {exact:false}).waitFor();
    const freshSample=await workerResources.getByText('android_fresh',{exact:false}).textContent();
    assert.match(freshSample,/brak sygnału.*Bieżąca próbka.*CPU urządzenia: 10%.*CPU procesu .*: 125%/);
    assert.match(freshSample,/RAM dostępny: 10 MiB.*Pamięć procesu \(PSS\): 2 MiB.*SWAP użyty \/ łącznie: 0 MiB \/ 0 MiB/);
    assert.match(freshSample,/Pamięć aplikacji \(wolne miejsce\): 3 MiB.*Czas próbki: \d/);
    const staleSample=await workerResources.getByText('android_stale',{exact:false}).textContent();
    assert.match(staleSample,/offline.*Nieświeża próbka.*CPU urządzenia: brak danych/);
    assert.match(staleSample,/SWAP użyty \/ łącznie: brak danych \/ 1 MiB.*Bateria: 0% · Temperatura baterii: -4 °C · Nagrzanie \(100% = próg ograniczania\): 125%.*Czas próbki: brak danych/);
    assert.match(await workerResources.getByText('android_missing',{exact:false}).textContent(),/online.*Brak próbki/);
    assert.doesNotMatch(await workerResources.textContent(), /android_off/);

    await page.waitForFunction(()=>document.querySelector('#live-panel [data-execution-resources]').textContent.includes('CPU hosta: 18.4%'));
    assert.match(await reading.textContent(), /Dysk modeli \(wolne\): 6 GiB \/ 20 GiB/);
    const initialViewport=page.viewportSize();
    for(const [width,height] of [[360,800],[390,844],[430,932],[844,390],[1348,926]]){
     await page.setViewportSize({width,height});
     const bounds=await reading.boundingBox();
     assert(bounds && bounds.x>=0 && bounds.x+bounds.width<=width+1);
     assert(await reading.evaluate(node=>node.scrollWidth<=node.clientWidth+1));
     const workerBounds=await workerResources.boundingBox();
     assert(workerBounds && workerBounds.x>=0 && workerBounds.x+workerBounds.width<=width+1);
     assert(await workerResources.evaluate(node=>node.scrollWidth<=node.clientWidth+1));
    }
    await page.setViewportSize(initialViewport);
    resources.observed_at=Date.now()/1000-30;
    await page.waitForFunction(()=>document.querySelector('#live-panel [data-execution-resources]').textContent.includes('próbka nieaktualna'));
    await page.locator('[data-view-link="tournaments"]').click();
    const card=page.locator('.tournament-card').first();
    const actions=card.getByRole('group',{name:'Akcje turnieju Test E2E',exact:true});
    await actions.waitFor();
    assert.match(await actions.ariaSnapshot(),/button "Tabela i drabinka"/);
    const waitButton=async label=>{const b=actions.getByRole('button',{name:label,exact:true});await b.waitFor({state:'visible',timeout:6000});return b;};
    await page.getByRole('tab',{name:'Terminarz'}).click();
    const queue=page.locator('#tournament-queue');
    await queue.getByText(/Zapisany checkpoint/).waitFor();
    assert.match(await queue.textContent(),/wstrzymany.*plik lokalny.*plik na żądanie.*brak potwierdzonego wykonawcy/);
    const originalViewport=page.viewportSize();
    for(const [width,height] of [[360,800],[390,844],[430,932],[844,390],[1348,926]]){
     await page.setViewportSize({width,height});
     const box=await queue.boundingBox();
     assert(box && box.x>=0 && box.x+box.width<=width+1);
     assert(await queue.evaluate(node=>node.scrollWidth<=node.clientWidth+1));
    }
    await page.setViewportSize(originalViewport);
    // Pending UI is rendered before the asynchronous POST reaches the fixture.
    // Wait for the exact response as well as the existing disabled-state assertion.
    const action=async(label,pending,endpoint,status,expectedPosts)=>{
     const [response]=await Promise.all([
      page.waitForResponse(r=>r.url()==='http://arena.test'+endpoint && r.request().method()==='POST'),
      (async()=>{
       await (await waitButton(label)).click();
       if(pending) assert(await (await waitButton(pending)).isDisabled());
      })()
     ]);
     assert.equal(response.status(),status);
     assert.equal(posts,expectedPosts);
    };
    await action('Uruchom turniej','Uruchamianie…','/api/tournaments/start',200,1);
    state='running';
    await action('Zatrzymaj turniej','Zatrzymywanie…','/api/tournaments/stop',200,2);
    state='stopped';
    await waitButton('Wznów turniej');
    reject=true;
    await action('Wznów turniej',null,'/api/tournaments/start',409,3);
    await waitButton('Wznów turniej');
    reject=false;
    await action('Wznów turniej','Wznawianie…','/api/tournaments/start',200,4);
    await page.locator('[data-view-link="live"]').click();
    state='running';
    await page.locator('[data-view-link="tournaments"]').click();
    await waitButton('Zatrzymaj turniej');
    assert.equal(posts,4);
    // #752: status chips filter by hiding cards, without rebuilding them.
    const filter=page.getByRole('group',{name:'Filtruj turnieje według statusu'});
    const chip=label=>filter.getByRole('button',{name:label,exact:true});
    await chip('W toku 1').waitFor();
    assert.equal(await chip('Wszystkie 1').getAttribute('aria-pressed'),'true');
    await chip('Zakończone 0').click();
    assert.equal(await chip('Zakończone 0').getAttribute('aria-pressed'),'true');
    assert(await card.isHidden());
    assert.match(await page.locator('#tournament-filter-summary').textContent(),/Brak turniejów o statusie „Zakończone”/);
    await chip('W toku 1').click();
    assert(await card.isVisible());
    assert.match(await page.locator('#tournament-filter-summary').textContent(),/Pokazano 1 z 1/);
    await chip('Wszystkie 1').click();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    console.log(name+': START/STOP/RESUME, error, tab switch, viewport PASS');
   }finally{await ctx.close();}
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
