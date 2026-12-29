const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');
const {source: axeSource} = require('axe-core');
const {execFileSync} = require('node:child_process');
const {verifyBrowserSandbox}=require('./sandbox-check.cjs');
const nativeZoom=process.env.ARENA_ANDROID_NATIVE_ZOOM==='1';

const workerPage = path.resolve(__dirname, '../../remote_worker_gui/public/index.html');

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/usr/bin/chromium',
    headless: !nativeZoom, chromiumSandbox: true,
    args:['--enable-automation',...(nativeZoom?['--window-size=1280,900','--window-position=0,0']:[])]
  });
  try {
    await verifyBrowserSandbox(browser);
    for (const [width, height] of (nativeZoom?[[1280,900]]:[[320,800],[360,800],[390,844],[430,932],[844,390],[1348,926]])) {
      const page = await browser.newPage({serviceWorkers:"block", viewport: nativeZoom?null:{ width, height } });
      try {
        await page.route('**/*', route => route.request().url() === 'http://worker.test/' ?
          route.fulfill({ path: workerPage }) : route.abort());
        await page.addInitScript(() => {
          // Synthetic native storage survives page reload independently of
          // the legacy key. No HTTP, real token or physical runtime is used.
          const storageKey='fixture-native-preferences';
          const legacyKey='arena-worker-local-resource-monitoring-v1';
          const keys=['ram_reserve_bytes','disk_reserve_bytes','max_execution_ram_bytes','max_context_size','max_threads','min_battery_percent','max_thermal_status','require_charging'];
          const unknown=()=>Object.fromEntries(keys.map(k=>[k,{state:'unknown'}]));
          const load=()=>JSON.parse(sessionStorage.getItem(storageKey)||'null');
          let revision=Number(sessionStorage.getItem('fixture-revision')||0);
          const write=desired=>{
            const record={schema_version:1,preferences_revision:(++revision).toString(16).padStart(32,'0'),
              legacy_monitoring_migration_complete:true,background_enabled:false,desired};
            sessionStorage.setItem('fixture-revision',String(revision));
            sessionStorage.setItem(storageKey,JSON.stringify(record));return record;
          };
          const view=record=>({state:record?'saved':'uninitialized',record,background_supported:false,enforcement:'not_verified'});
          if(!sessionStorage.getItem('fixture-seeded')){
            if(innerWidth===320){sessionStorage.setItem('fixture-fail-init','1');}
            // 320: fresh start with the legacy key; others: older saved "off".
            if(innerWidth===320)localStorage.setItem(legacyKey,'1');else write({local_monitoring:false,limits:unknown()});
            sessionStorage.setItem('fixture-seeded','1');
          }
          window.prefCalls=[];window.preferenceFault=sessionStorage.getItem('fixture-fail-init')==='1'?'init':null;window.injectConflict=()=>write({...load().desired,local_monitoring:false});
          window.nativeRecord=load;
          window.profileReads = 0;
          window.resourceReads = 0;
          window.engineReads=0;window.nativeEvidenceMode='valid';
          const resourceEvidence=()=>{
            const now=Date.now(),rev=load()?.preferences_revision||'a'.repeat(32);
            const artifact={model_id:7,version_id:8,decision_id:9,sha256:'d'.repeat(64),size_bytes:4096};
            const limit=(state,desired,observed)=>({state,desired,observed});
            const configured=value=>({state:'configured',value});
            const h={schema_version:1,policy_version:1,owner_kind:'preparation_operation',
              owner:{...artifact,session_id:'1'.repeat(32)},operation:'reuse',checked_revision:rev,
              checked_at_ms:now-1000,energy_observed_at_ms:now-1100,
              disk:{state:'checked',effective_reserve_bytes:3000000000,additional_bytes:0,
                required_bytes:3000000000,usable_bytes:21474836480,observed_at_ms:now-1200},
              desired_disk_reserve_bytes:configured(3000000000),
              min_battery_percent:limit('checked',configured(20),80),
              max_thermal_status:limit('checked',configured(3),2),
              require_charging:limit('not_required',configured(false),null),
              ram_reserve_bytes:limit('not_applicable',configured(0),null),
              max_execution_ram_bytes:limit('not_applicable',configured(0),null),
              max_context_size:limit('not_applicable',{state:'not_configured'},null),
              max_threads:limit('not_applicable',configured(3),null)};
            const r={schema_version:1,scope:'local_preparation_history',desired_revision:rev,
              checked_revision:rev,checked_state:'recent_preparation_history',applied_revision:null,
              applied_state:'unknown',observed_at_ms:now,last_preparation_check:h};
            const c={...artifact,schema_version:1,state:'verified_local',scope:'app_process_cache_observation',
              verification_method:'sha256_size_gguf_magic',verification_id:'2'.repeat(32),
              process_session_id:'3'.repeat(32),cache_generation:4,verified_at_ms:now-2000,
              valid_until_ms:now+13000};
            if(window.nativeEvidenceMode==='expired'){
              h.checked_at_ms=now-16000;h.energy_observed_at_ms=now-16100;h.disk.observed_at_ms=now-16200;
              c.verified_at_ms=now-17000;c.valid_until_ms=now-2000;
            }else if(window.nativeEvidenceMode==='mismatch'){
              r.desired_revision='e'.repeat(32);c.decision_id=10;
            }else if(window.nativeEvidenceMode==='invalid'){
              h.disk.usable_bytes=0;c.sha256='<img onerror=alert(1)>';
            }else if(window.nativeEvidenceMode==='missing'){
              return {resource_revisions:null,cache_observation:null,cache_observed_at_ms:null};
            }
            return {resource_revisions:r,cache_observation:c,cache_observed_at_ms:now};
          };

          window.resourceEnabled = false;
          window.telemetryChanges = [];
          window.telemetryVisible = [];
          window.telemetryState = 'off_local';
          window.telemetryFences = 0;
          window.__TAURI__ = { core: { invoke: async (command, args) => {
            if (command === 'phone_inference_supported') return true;
            if (command === 'read_local_resource_preferences') {
              window.prefCalls.push(['read',localStorage.getItem(legacyKey)]);
              if(window.preferenceFault==='read')throw Error('private storage');
              return view(load());
            }
            if (command === 'initialize_local_resource_preferences') {
              window.prefCalls.push(['init',args.legacyMonitoring]);
              if(window.preferenceFault==='init')throw Error('failed durable write');
              // Native turns an older saved "off" on once; a later choice stays.
              const migrated=sessionStorage.getItem('fixture-default-on')==='1';sessionStorage.setItem('fixture-default-on','1');
              if(load()&&!migrated&&!load().desired.local_monitoring)return view(write({...load().desired,local_monitoring:true}));
              return view(load()||write({local_monitoring:args.legacyMonitoring!=='0',limits:unknown()}));
            }
            if (command === 'poll_limit_proposal') return window.limitOffer||{state:'none'};
            if (command === 'report_limit_proposal') {(window.limitReports||=[]).push([args.proposalId,args.applied]);window.limitOffer=null;return;}
            if (command === 'save_local_resource_preferences') {
              window.prefCalls.push(['save',args.expectedRevision]);
              if(load()?.preferences_revision!==args.expectedRevision)throw Error('conflict');
              if(window.preferenceFault==='save')throw Error('failed write');
              window.resourceEnabled=false;
              const saved=write(JSON.parse(args.document));
              if(window.preferenceFault==='lost_ack')throw Error('lost ACK');
              return view(saved);
            }
            if(command==='inspect_embedded_llama_engine'){window.engineReads++;return {abi_available:true,native_runtime_phase:'loaded',
              runtime_snapshot:{schema_version:1,scope:'app_process',observed_at_ms:Date.now(),history_available:true,observation_gaps:0,
              ...resourceEvidence(),
              native:{phase:'loaded',build_identity:'a'.repeat(40)+':'+ 'b'.repeat(64),configured_backend:'llama.cpp-cpu',
                backend_source:'compiled_cpu_policy',effective_context_source:'last_context_getters',effective_context_observed_at_ms:Date.now()-4000,
                effective_context:{context_tokens:2112,batch_tokens:512,micro_batch_tokens:256,threads:3,batch_threads:4}},
              current_session:{model_id:2,version_id:3,decision_id:4},owner_session_id:'current',
              verified_digest:'c'.repeat(64),verified_digest_source:'local_verified_owner',
              last_outcome:{outcome:'local_generation_cancelled',identity:{session_id:'cancelled'},observed_at_ms:Date.now()-2000},
              last_complete_measurement:{identity:{session_id:'historical'},observed_at_ms:Date.now()-10000,lifecycle:{load_ns:0},
                measurement:{measurements:{schema_version:1,prompt_tokens:5,generated_tokens:4,decoded_tokens:3,generation_total_ns:1000000}}}}};}

            if (command === 'sync_worker_telemetry') {
              window.telemetryVisible.push(args.foreground);
              return {state: args.foreground ? window.telemetryState : 'paused'};
            }
            if (command === 'set_telemetry_sharing') {
              window.telemetryChanges.push(args.enabled);
              window.telemetryState = args.enabled ? 'on' : 'revoke_pending';
              return {state:window.telemetryState};
            }
            if (command === 'reconcile_telemetry_consent') {
              window.telemetryChanges.push('reconcile');
              window.telemetryState = 'off_confirmed';
              return {state:window.telemetryState};
            }
            if (command === 'pause_worker_telemetry') {
              window.telemetryFences++;
              window.telemetryState='uncertain';
              return null;
            }
            if (command === 'worker_status') return { connected: false, running: false };
            if (command === 'set_local_resource_monitoring') {
              if(args.enabled && (!load()?.desired.local_monitoring||args.expectedRevision!==load()?.preferences_revision))throw Error('stale permit');
              window.resourceEnabled = args.enabled;
              return null;
            }
            if (command === 'inspect_android_resource_snapshot') {
              if (!window.resourceEnabled) throw Error('No opt-in');
              window.resourceReads++;
              return { schema_version: 1, sample_id: 'fixture-' + window.resourceReads,
                observed_at_ms: Date.now(), active:false, battery_percent: 0, battery_temperature_c: 36.5, thermal_headroom: 0.7, charging: false, app_storage_available_bytes: 0 };
            }
            if (command === 'inspect_android_hardware_profile') {
              const attempt = ++window.profileReads;
              if (attempt > 1) throw Error('Unavailable');
              return { schema_version: 1,
                declared: { manufacturer: 'Fixture', model: 'TestPhone'.repeat(12),
                  supported_abis: ['arm64-v8a'], android_api: 34, vulkan_advertised: false },
                detected: { process_logical_processors: 8, kernel_memory_total_bytes: 8 * 1073741824,
                  cpu_features: ['neon'] } };
            }
            return null;
          } } };
        });
        await page.goto('http://worker.test/');
        const panel = page.locator('#androidHardwarePanel');
        await panel.waitFor();
        assert.equal(await page.evaluate(() => window.profileReads), 0);
        const button = panel.getByRole('button', { name: 'Odczytaj profil sprzętowy' });
        await button.focus();
        await page.keyboard.press('Enter');
        const values = panel.locator('#hardwareProfileValues');
        await values.waitFor();
        assert.match(await values.textContent(), /Model SoCBrak danych/);
        assert.match(await values.textContent(), /RAM dostępny dla systemu8 GiB/);
        assert.match(await values.textContent(), /Brak deklaracji obsługi/);
        assert.ok(await values.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
        const bounds = await values.boundingBox();
        assert.ok(bounds && bounds.x >= 0 && bounds.x + bounds.width <= width + 1);
        assert.ok(await button.evaluate(node => node === document.activeElement));
        await page.keyboard.press('Enter');
        await values.waitFor({ state: 'hidden' });
        assert.match(await panel.locator('#hardwareProfileStatus').textContent(), /Nie można odczytać/);
        assert.equal(await page.evaluate(() => window.profileReads), 2);
        const consent = panel.getByLabel('Pokazuj bieżące zasoby na tym urządzeniu');
        if(width===320){
          await page.waitForFunction(()=>document.querySelector('#preferencesStatus').textContent.includes('niedostępne'));
          assert.equal(await consent.isDisabled(),true);
          assert.equal(await page.evaluate(()=>localStorage.getItem('arena-worker-local-resource-monitoring-v1')),'1');
          assert.equal(await page.evaluate(()=>window.resourceReads),0);
          await page.evaluate(()=>{window.preferenceFault=null;sessionStorage.removeItem('fixture-fail-init');});
          await page.locator('#reloadPreferences').click();
        }
        const readings = panel.locator('#resourceSnapshotValues');
        await readings.waitFor();
        assert.equal(await consent.isChecked(), true);
        assert.equal(await page.evaluate(()=>localStorage.getItem('arena-worker-local-resource-monitoring-v1')),null);
        assert.deepEqual(await page.evaluate(()=>window.prefCalls.slice(-3)),
          width===320?[['read','1'],['init','1'],['read','1']]:[['read',null],['init',null],['read',null]]);
        assert.equal(await page.locator('#legacyResourceControls').isVisible(),false);
        const prefs=page.locator('#nativePreferencesPanel');
        await prefs.waitFor();
        const state=prefs.getByLabel('Maksymalna liczba wątków — stan');
        const value=prefs.getByLabel('Maksymalna liczba wątków — wartość');
        await state.selectOption('configured');
        await value.fill('0');
        await prefs.getByRole('button',{name:'Zapisz limity'}).click();
        assert.equal(await value.getAttribute('aria-invalid'),'true');
        assert.ok(await value.evaluate(node=>node===document.activeElement));
        const count=await page.evaluate(()=>window.prefCalls.filter(x=>x[0]==='save').length);
        await value.fill('3');
        await prefs.getByLabel('Rezerwa RAM (GB) — stan',{exact:true}).selectOption('configured');
        await prefs.getByLabel('Rezerwa RAM (GB) — wartość',{exact:true}).fill('0');
        await prefs.getByLabel('Rezerwa dysku (GB) — stan',{exact:true}).selectOption('configured');
        await prefs.getByLabel('Rezerwa dysku (GB) — wartość',{exact:true}).fill('9007199,254740991');
        await prefs.getByLabel('Maksymalna pamięć wykonania (GB) — stan',{exact:true}).selectOption('configured');
        await prefs.getByLabel('Maksymalna pamięć wykonania (GB) — wartość',{exact:true}).fill('0');
        await prefs.getByLabel('Maksymalny kontekst (tokeny) — stan',{exact:true}).selectOption('not_configured');
        await prefs.getByLabel('Minimalna bateria (%) — stan',{exact:true}).selectOption('configured');
        await prefs.getByLabel('Minimalna bateria (%) — wartość',{exact:true}).fill('0');
        await prefs.getByLabel('Maksymalny stan termiczny (0–6) — stan',{exact:true}).selectOption('configured');
        await prefs.getByLabel('Maksymalny stan termiczny (0–6) — wartość',{exact:true}).fill('6');
        await prefs.getByLabel('Wymagane ładowanie — stan',{exact:true}).selectOption('configured');
        await prefs.getByLabel('Wymagane ładowanie — wartość',{exact:true}).selectOption('false');
        await prefs.getByRole('button',{name:'Zapisz limity'}).focus();
        await page.keyboard.press('Enter');
        await page.waitForFunction(()=>document.querySelector('#preferencesStatus').textContent.includes('Zapis potwierdzony'));
        assert.equal(await page.evaluate(()=>window.prefCalls.filter(x=>x[0]==='save').length),count+1);
        assert.deepEqual(await page.evaluate(()=>window.nativeRecord().desired.limits),{
          ram_reserve_bytes:{state:'configured',value:0},disk_reserve_bytes:{state:'configured',value:9007199254740991},
          max_execution_ram_bytes:{state:'configured',value:0},max_context_size:{state:'not_configured'},
          max_threads:{state:'configured',value:3},min_battery_percent:{state:'configured',value:0},
          max_thermal_status:{state:'configured',value:6},require_charging:{state:'configured',value:false}
        });
        assert.match(await prefs.locator('#pref-max_threads-saved').textContent(),/Zapisane: 3.*niezweryfikowane/);
        await readings.waitFor();
        assert.match(await readings.textContent(), /CPU urządzeniaBrak danych/);
        assert.match(await readings.textContent(), /Bateria0%/);
        assert.match(await readings.textContent(), /Temperatura baterii36,5 °C/);
        assert.match(await readings.textContent(), /Nagrzanie \(100% = próg ograniczania\)70%/);
        assert.match(await readings.textContent(), /ŁadowanieNie/);
        await page.reload();
        await readings.waitFor();
        assert.equal(await consent.isChecked(), true);
        assert.equal(await value.inputValue(),'3');
        assert.ok(await page.evaluate(()=>window.prefCalls.every(x=>x[0]!=='init')));
        await page.locator('#nativeDiagnostics').waitFor();
        await page.locator('#nativeDiagnostics > summary').click();
        await page.locator('#checkNativeDiagnostics').click();
        await page.waitForFunction(()=>document.querySelector('#runtimeSnapshotValues').textContent.includes('2112'));
        assert.match(await page.locator('#runtimeLastOutcome').textContent(),/Anulowano.*cancelled/);
        assert.match(await page.locator('#runtimeLastMeasurement').textContent(),/historical/);
        assert.match(await page.locator('#runtimeMeasurementStatus').textContent(),/historyczny|historyczn/);
        assert.match(await page.locator('#runtimeRevisionValues').textContent(),/Sprawdzona.*Nieznana — brak dowodu wykonania/);
        assert.match(await page.locator('#runtimePreparationValues').textContent(),/7 \/ 8 \/ 9/);
        assert.match(await page.locator('#runtimePreparationValues').textContent(),/Nie dotyczy przygotowania/);
        assert.match(await page.locator('#runtimeCacheValues').textContent(),/7 \/ 8 \/ 9/);
        assert.match(await page.locator('#runtimeCacheStatus').textContent(),/potwierdzona w chwili odczytu/);
        assert.equal(await page.evaluate(()=>window.engineReads),1);
        for(const mode of ['expired','mismatch','invalid','missing','valid']){
          const before=await page.evaluate(()=>{return window.engineReads;});
          await page.evaluate(m=>window.nativeEvidenceMode=m,mode);
          await page.locator('#checkNativeDiagnostics').click();
          await page.waitForFunction(count=>window.engineReads===count+1&&
            !document.querySelector('#checkNativeDiagnostics').disabled,before);
          if(mode==='expired'||mode==='mismatch'){
            assert.match(await page.locator('#runtimeRevisionValues').textContent(),/Nieznana \/ nieaktualna/);
            assert.match(await page.locator('#runtimePreparationValues').textContent(),/Rewizja historyczna/);
          }
          if(mode==='expired'||mode==='invalid'||mode==='missing'){
            assert.equal(await page.locator('#runtimeCacheValues').isVisible(),false);
            assert.match(await page.locator('#runtimeCacheStatus').textContent(),/Brak ważnego dowodu/);
          }
          if(mode==='mismatch'){
            assert.match(await page.locator('#runtimeCacheValues').textContent(),/7 \/ 8 \/ 10/);
            assert.match(await page.locator('#runtimePreparationValues').textContent(),/7 \/ 8 \/ 9/);
          }
          if(mode==='invalid'||mode==='missing')assert.equal(await page.locator('#runtimePreparationValues').isVisible(),false);
        }
        assert.equal(await page.evaluate(()=>window.engineReads),6);
        assert.ok(await page.locator('#runtimeCacheValues').evaluate(node=>node.scrollWidth<=node.clientWidth+1));
        assert.ok(await page.locator('#runtimePreparationValues').evaluate(node=>node.scrollWidth<=node.clientWidth+1));

        if(nativeZoom){
          await page.bringToFront();
          const metrics=()=>page.evaluate(()=>({dpr:devicePixelRatio,width:innerWidth,scale:visualViewport.scale,css:getComputedStyle(document.documentElement).zoom}));
          const before=await metrics();
          execFileSync(process.env.PYTHON||'python3',[path.join(__dirname,'native-zoom-keys.py')]);
          await page.waitForFunction(dpr=>Math.abs(devicePixelRatio/dpr-2)<.01,before.dpr,{timeout:5000});
          const after=await metrics();
          assert.equal(after.css,before.css);assert.equal(after.scale,before.scale);
          assert.ok(Math.abs(after.width*2-before.width)<=4);
          console.log('Android native 200% '+JSON.stringify({before,after}));
        }
        // #912: limits suggested in the panel are shown as differences and saved only after "Zastosuj".
        const savesBefore=await page.evaluate(()=>window.prefCalls.filter(x=>x[0]==='save').length);
        await page.evaluate(()=>{
          document.getElementById('server').value='https://arena.test';document.getElementById('workerId').value='phone-worker-01';
          window.limitOffer={state:'proposal',proposal_id:'c'.repeat(32),limits:{max_threads:{state:'configured',value:4},
            disk_reserve_bytes:{state:'not_configured'},max_context_size:{state:'not_configured'}}};
          document.dispatchEvent(new Event('visibilitychange'));
        });
        const proposal=page.locator('#limitProposal');
        await proposal.waitFor();
        assert.ok(await page.locator('#limitProposalNotice').isVisible());
        assert.deepEqual(await proposal.locator('li').allTextContents(),
          ['Rezerwa dysku: teraz 9007199,254740991 GB → po zmianie domyślnie (3 GB)','Maksymalna liczba wątków: teraz 3 → po zmianie 4']);
        assert.equal(await page.evaluate(()=>window.prefCalls.filter(x=>x[0]==='save').length),savesBefore);
        await page.addScriptTag({content:axeSource});
        const axe=await page.evaluate(async()=>{
          const r=await window.axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22a','wcag22aa']}});
          return {violations:r.violations.map(v=>({id:v.id,targets:v.nodes.map(n=>n.target)})),incomplete:r.incomplete.map(v=>({id:v.id,targets:v.nodes.map(n=>n.target)}))};
        });
        console.log('axe '+width+' '+JSON.stringify(axe));
        assert.deepEqual(axe.violations,[]);
        assert.ok(axe.incomplete.every(v=>v.id==='color-contrast'&&v.targets.every(t=>t.includes('#connectionFeedbackIcon'))));
        assert.ok(await prefs.evaluate(node=>node.scrollWidth<=node.clientWidth+1));
        await proposal.getByRole('button',{name:'Zastosuj'}).click();
        await proposal.waitFor({state:'hidden'});
        assert.deepEqual(await page.evaluate(()=>window.limitReports),[['c'.repeat(32),true]]);
        assert.deepEqual(await page.evaluate(()=>{const l=window.nativeRecord().desired.limits;return [l.max_threads,l.disk_reserve_bytes,l.min_battery_percent];}),
          [{state:'configured',value:4},{state:'not_configured'},{state:'configured',value:0}]);
        assert.equal(await value.inputValue(),'4');
        await readings.waitFor();
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
        await page.evaluate(()=>{
          renderResourceSnapshot({schema_version:1,sample_id:'expired-active',active:true,observed_at_ms:Date.now()-16000});
        });
        assert.match(await panel.locator('#localResourceStatus').textContent(),/nieaktualna/);
        await page.evaluate(()=>{
          renderResourceSnapshot({schema_version:1,sample_id:'unknown-activity',active:null,observed_at_ms:Date.now()-20000});
        });
        assert.match(await panel.locator('#localResourceStatus').textContent(),/aktywność: nieznana/);
        await page.evaluate(()=>{
          renderResourceSnapshot({schema_version:1,sample_id:'future',active:false,observed_at_ms:Date.now()+10000});
        });
        assert.match(await panel.locator('#localResourceStatus').textContent(),/nieaktualna/);
        await page.evaluate(() => {
          Object.defineProperty(document, 'hidden', { configurable: true, value: true });
          document.dispatchEvent(new Event('visibilitychange'));
        });
        await readings.waitFor({ state: 'hidden' });
        await page.waitForFunction(() => window.resourceEnabled === false);
        await page.evaluate(() => {
          Object.defineProperty(document, 'hidden', { configurable: true, value: false });
          document.dispatchEvent(new Event('visibilitychange'));
        });
        await readings.waitFor();
        await consent.uncheck();
        await readings.waitFor({ state: 'hidden' });
        await page.waitForFunction(() => window.resourceEnabled === false);
        assert.equal(await page.evaluate(() =>
          localStorage.getItem('arena-worker-local-resource-monitoring-v1')), null);
        // Stale CAS must not silently overwrite a different operator revision.
        await page.evaluate(()=>window.injectConflict());
        await prefs.getByRole('button',{name:'Zapisz limity'}).click();
        await page.waitForFunction(()=>document.querySelector('#preferencesStatus').textContent.includes('konflikt rewizji'));
        assert.equal(await consent.isChecked(),false);
        assert.equal(await consent.isDisabled(),true);
        assert.equal(await page.evaluate(()=>window.resourceEnabled),false);
        await prefs.getByRole('button',{name:'Odczytaj zapisane preferencje'}).click();
        await page.waitForFunction(()=>document.querySelector('#preferencesStatus').textContent.includes('Odczytano zapisane'));
        assert.equal(await consent.isChecked(),false);
        await page.evaluate(()=>window.preferenceFault='lost_ack');
        await consent.click();
        await page.waitForFunction(()=>document.querySelector('#preferencesStatus').textContent.includes('Zapis niepotwierdzony'));
        assert.equal(await page.evaluate(()=>window.resourceEnabled),false);
        await page.evaluate(()=>window.preferenceFault=null);
        await prefs.getByRole('button',{name:'Odczytaj zapisane preferencje'}).click();
        await readings.waitFor();
        await consent.uncheck();
        await readings.waitFor({state:'hidden'});
        await page.waitForFunction(()=>!window.resourceEnabled && !document.querySelector('#localResourceMonitoring').disabled);
        // A panel command uses the same saved switch; an unchanged value is not saved again.
        assert.equal(await page.evaluate(()=>window.arenaSetMonitoring(true)),true);
        assert.equal(await consent.isChecked(),true);
        await readings.waitFor();
        const saves=()=>page.evaluate(()=>window.prefCalls.filter(x=>x[0]==='save').length);
        const saved=await saves();
        assert.equal(await page.evaluate(()=>window.arenaSetMonitoring(true)),true);
        assert.equal(await saves(),saved);
        await page.evaluate(()=>window.preferenceFault='save');
        assert.equal(await page.evaluate(()=>window.arenaSetMonitoring(false)),false);
        await page.evaluate(()=>window.preferenceFault=null);
        assert.equal(await page.evaluate(()=>window.arenaSetMonitoring(false)),true); // reads the record again first
        assert.equal(await consent.isChecked(),false);
        await page.waitForFunction(()=>!window.resourceEnabled && !document.querySelector('#localResourceMonitoring').disabled);
        // #398 R1: distinguish local sampling OFF from revoking sharing.
        const monitoringHelp = panel.locator('#localMonitoringHelp');
        const sharingHelp = panel.locator('#telemetrySharingHelp');
        assert.equal(await monitoringHelp.isVisible(), true);
        assert.equal(await sharingHelp.isVisible(), true);
        assert.match(await monitoringHelp.textContent(), /zatrzymuje nowe próbki zasobów, ale nie odwołuje zgody/);
        assert.match(await monitoringHelp.textContent(), /Przy aktywnej zgodzie profil i wcześniej przygotowany, nieprzeterminowany raport mogą nadal być wysyłane lub ponawiane/);
        assert.match(await sharingHelp.textContent(), /Wyłącz udostępnianie.*zatrzymuje nowe raporty i ich ponowienia lokalnie/);
        assert.match(await sharingHelp.textContent(), /odwołanie zgody na serwerze może oczekiwać na połączenie/i);
        assert.match(await sharingHelp.textContent(), /Żądania już odebranego przez serwer nie można cofnąć/);
        assert.equal(await consent.isChecked(), false);
        const sharingStatus = panel.locator('#telemetrySharingStatus');
        await page.waitForFunction(() => window.telemetryVisible.includes(true));
        assert.deepEqual(await page.evaluate(() => window.telemetryChanges), []);
        assert.match(await sharingStatus.textContent(), /wyłączone lokalnie/);
        const enable = panel.getByRole('button', {name:'Włącz udostępnianie'});
        await enable.focus();
        await page.keyboard.press('Enter');
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus').textContent.includes('włączone na pierwszym planie'));
        await panel.getByRole('button', {name:'Wyłącz udostępnianie'}).click();
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus').textContent.includes('odwołanie oczekuje'));
        await panel.getByRole('button', {name:'Uzgodnij i wyłącz zgodę na bieżącym połączeniu'}).click();
        await page.waitForFunction(() => document.querySelector('#telemetrySharingStatus').textContent.includes('Arena potwierdziła'));
        assert.deepEqual(await page.evaluate(() => window.telemetryChanges), [true,false,'reconcile']);
        await page.locator('#server').fill('https://other.example');
        await page.waitForFunction(() => window.telemetryFences > 0);
        assert.match(await sharingStatus.textContent(), /wstrzymane/);
        await page.evaluate(() => {
          Object.defineProperty(document, 'hidden', {configurable:true,value:true});
          document.dispatchEvent(new Event('visibilitychange'));
        });
        await page.waitForFunction(() => window.telemetryVisible.includes(false));
        assert.deepEqual(await page.evaluate(() => window.telemetryChanges), [true,false,'reconcile']);
        console.log(width + '×' + height + ' · pomiary lokalne, jawna zgoda, odwołanie i lifecycle PASS');
      } finally {
        await page.context().close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
