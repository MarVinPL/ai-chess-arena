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
     const asset={'/assets/arena.js':'web/js/arena.js','/assets/navigation.js':'web/js/navigation.js','/assets/panel-icons.js':'web/js/panel-icons.js','/assets/arena.css':'web/css/arena.css','/assets/navigation.css':'web/css/navigation.css','/assets/board-redesign.css':'web/css/board-redesign.css'}[u.pathname];
     if(asset)return r.fulfill({contentType:asset.endsWith('.css')?'text/css':'application/javascript',body:readFileSync(path.join(root,asset))});
     let data=[];
     if(u.pathname==='/api/remote-workers/registry')data={workers:[
      {worker_id:'android_fresh',telemetry_ref:{enabled:true,resources:{
       fresh:true,payload:{system_cpu_busy_percent:10,system_ram_available_bytes:10485760}}}},
      {worker_id:'android_stale',telemetry_ref:{enabled:true,resources:{
       fresh:false,payload:{battery_percent:0}}}},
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
    assert.match(await workerResources.textContent(), /android_fresh.*Bieżąca próbka.*CPU 10%/);
    assert.match(await workerResources.textContent(), /android_stale.*Nieświeża próbka.*Bateria 0%/);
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
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    console.log(name+': START/STOP/RESUME, error, tab switch, viewport PASS');
   }finally{await ctx.close();}
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
