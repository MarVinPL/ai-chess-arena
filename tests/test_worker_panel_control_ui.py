"""Panel commands in the Android Worker: consent, local Stop wins, closed list."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"
HTML = ROOT / "public" / "index.html"
LIB = (ROOT / "src-tauri" / "src" / "lib.rs").read_text()

SCRIPT = r'''
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[1],'utf8');
const a=html.indexOf('const allowPanelControl='),b=html.indexOf('// Read-only assignment polling.',a);
assert.ok(a>0&&b>a);
function app(){
 const nodes={},store={},calls=[],inbox=[];
 const node=id=>nodes[id]??={id,value:'',checked:false,hidden:id==='panelControl'||id==='backgroundWork',on:{},
  addEventListener(name,fn){this.on[name]=fn;},click(){this.on.click?.();}};
 node('server').value='https://arena.test';node('workerId').value='phone-worker-01';
 const c={calls,inbox,node,store,setTimeout:fn=>{fn();},setInterval(){},
  document:{hidden:false,getElementById:node,addEventListener(){}},
  localStorage:{getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=v;},removeItem:k=>{delete store[k];}},
  background:null,models:[],metered:false,downloadError:null,pushes:[],pushReady:true,pushError:null,Date,phoneWorkerEnabled:false,phonePaired:true,phoneModelBusy:false,phoneModelError:'',showPhoneModelProgress(){},hidePhoneModelProgress(){},phoneModelReason:String,
  comparisonStarted:false,speedStarted:false,checkingConnection:false,phoneWorkerRunning:false,testUpdateBusy:false,testUpdateDownloaded:null,
  testUpdateEl:()=>({textContent:'Brak połączenia z indeksem'}),
  connectionSnapshot:()=>({server:node('server').value,workerId:node('workerId').value}),
  connectionIsCurrent:s=>s.workerId===node('workerId').value,
  activatePhoneJobPolling:()=>(c.phoneWorkerEnabled=true),stopNewPhoneJobs:()=>{c.phoneWorkerEnabled=false;}};
 c.window={__TAURI__:{core:{invoke:async(name,args)=>{
  if(name==='phone_inference_supported')return true;
  if(name==='network_is_metered')return c.metered;
  if(name==='background_mode'){if(c.background===null)throw 'Android required';if(args.enable!==null)c.background=args.enable;return c.background;}
  if(name==='remove_phone_model'){c.models.push(['remove',args]);return true;}
  if(name==='download_phone_model'){c.models.push(['download',args]);if(c.downloadError)throw c.downloadError;return {};}
  if(name==='register_panel_push'){c.pushes.push(args);if(c.pushError)throw c.pushError;return c.pushReady;}
  calls.push([name,args]);
  if(name==='poll_panel_command'&&c.started){if(c.duringPoll)c.duringPoll();return {state:'none',started:true};}
  if(name==='poll_panel_command'){const next=args.allowed&&inbox.length?inbox.shift():null;return next?{state:'command',command_id:'a'.repeat(32),...(typeof next==='string'?{kind:next}:next)}:{state:'none'};}
 }}}};
 vm.createContext(c);vm.runInContext(html.slice(a,b),c);
 c.reasons=()=>calls.filter(x=>x[0]==='report_panel_command').map(x=>x[1].reason);
 c.settle=async()=>{for(let i=0;i<20;i++)await new Promise(r=>setImmediate(r));};
 c.toggle=async on=>{node('allowPanelControl').checked=on;node('allowPanelControl').on.change();await c.settle();};
 c.command=async kind=>{inbox.push(kind);await vm.runInContext('pollPanelCommand()',c);};
 return c;
}
(async()=>{
 let c=app();await c.settle();
 assert.equal(c.node('panelControl').hidden,false);
 await c.command('start');
 assert.deepEqual(c.calls,[]);                       // off by default: total silence
 assert.deepEqual(c.pushes,[]);
 c.inbox.length=0;await c.toggle(true);
 assert.deepEqual(c.pushes.map(x=>x.ask),[true]);      // asked once, with the switch
 assert.match(c.node('panelControlStatus').textContent,/powiadomienie/);
 await c.command('start');assert.equal(c.phoneWorkerEnabled,true);
 await c.command('stop');assert.equal(c.phoneWorkerEnabled,false);
 vm.runInContext('setStoppedOnPhone(true)',c);
 await c.command('start');assert.equal(c.phoneWorkerEnabled,false);
 vm.runInContext('setStoppedOnPhone(false)',c);
 c.phoneModelBusy=true;await c.command('start');c.phoneModelBusy=false; // never ends: still "busy"
 {const d=app();await d.settle();await d.toggle(true);vm.runInContext('setStoppedOnPhone(true)',d);
  await vm.runInContext('pollPanelCommand()',d);await d.command('start');
  assert.equal(d.phoneWorkerEnabled,true);assert.deepEqual(d.reasons(),[null]);} // nothing waiting: a newer Start applies
 {const d=app();await d.settle();await d.toggle(true);d.started=true; // #1039: Start came while the page slept
  d.duringPoll=()=>vm.runInContext('setStoppedOnPhone(true)',d);await vm.runInContext('pollPanelCommand()',d);
  assert.equal(d.phoneWorkerEnabled,false);                          // Stop pressed meanwhile wins
  d.duringPoll=null;await vm.runInContext('pollPanelCommand()',d);   // that Stop is older than this Start
  assert.equal(d.phoneWorkerEnabled,true);assert.equal(vm.runInContext("panelControlFlag('stopped')",d),false);}
 await c.command('erase');
 c.phonePaired=false;await c.command('start');
 assert.deepEqual(c.reasons(),[null,null,'stopped_on_phone','busy','unsupported','not_connected']);
 assert.equal(c.pushes.length,1);
 c.calls.length=0;await c.toggle(false);
 assert.deepEqual(c.calls.map(x=>x[1].allowed),[false]); // the Arena is told once
 await c.command('start');assert.equal(c.calls.length,1);
 await c.toggle(true);assert.equal(c.pushes.length,2);  // the Arena forgot the token
 c=app();c.pushReady=false;await c.settle();await c.toggle(true);await c.command('stop');
 assert.equal(c.pushes.length,1);                       // no hammering when it is off
 assert.doesNotMatch(c.node('panelControlStatus').textContent,/powiadomienie/);
 c.document.hidden=true;c.calls.length=0;await c.command('start');assert.deepEqual(c.calls,[]);
 c.document.hidden=false;c.node('workerId').value='phone-worker-02'; // consent belongs to one identity
 await c.command('start');assert.deepEqual(c.calls,[]);assert.equal(c.phoneWorkerEnabled,false);
 // Switched on before the app started: the permission is asked again, and a failure is shown.
 c=app();c.pushError='Nie udało się włączyć powiadomień: SERVICE_NOT_AVAILABLE';
 c.store['arena-panel-allowed:https://arena.test|phone-worker-01']='1';
 await c.command('stop');await c.settle();
 assert.deepEqual(c.pushes.map(x=>x.ask),[true]);
 assert.match(c.node('panelControlStatus').textContent,/SERVICE_NOT_AVAILABLE/);
// Model commands: Wi-Fi only for downloads, never during jobs, the error comes back.
 c=app();await c.settle();await c.toggle(true);c.calls.length=0;
 const download={kind:'download',model_id:11,version_id:3},remove={kind:'remove',sha256:'b'.repeat(64)};
 c.metered=true;await c.command(download);c.metered=false;
 assert.deepEqual(c.models,[]);
 await c.command(download);await c.command(remove);
 c.phoneWorkerEnabled=true;await c.command(remove);
 assert.equal(c.phoneWorkerEnabled,true);c.phoneWorkerEnabled=false; // paused, removed, brought back
 c.downloadError='Arena odmówiła';await c.command(download);
 assert.deepEqual(c.reasons(),['no_wifi',null,null,null,'failed']);
 assert.equal(c.models[0][1].modelId,11);
 assert.deepEqual(Object.keys(c.models[1][1]),['commandId']); // the page never names a file
 assert.equal(c.calls.filter(x=>x[0]==='report_panel_command').at(-1)[1].detail,'Arena odmówiła');
 assert.equal(c.phoneModelBusy,false);
// Engine comparison: the first unfinished ready engine; a pause on the phone wins.
 c=app();await c.settle();await c.toggle(true);
 const runs=[];let ready=[{engine:'nord',contender:'n'},{engine:'llama.cpp',contender:'l'}],saved=[{contender:'n',done:200,total:200}],startError=null;
 const base=c.window.__TAURI__.core.invoke;
 c.setTimeout=setImmediate;                           // the start's error arrives before the wait ends
 c.window.__TAURI__.core.invoke=async(name,args)=>{
  if(name==='engine_comparison_status')return {ready,live:null};
  if(name==='engine_comparison_results')return {contenders:saved};
  if(name==='engine_comparison_pause'){runs.push('pause');return;}
  return base(name,args);
 };
 c.startComparison=engine=>{runs.push(engine);return Promise.resolve(startError);};
 await c.command('compare');await c.command('compare_pause');
 assert.deepEqual(runs,['llama.cpp']);                  // nothing runs, so nothing to pause
 c.comparisonStarted=true;await c.command('compare_pause');await c.command('compare');c.comparisonStarted=false;
 assert.deepEqual(runs,['llama.cpp','pause']);
 vm.runInContext("setPanelControlFlag('compare-paused',true)",c);await c.command('compare');
 vm.runInContext("setPanelControlFlag('compare-paused',false)",c);
 saved=[];runs.length=0;c.phoneWorkerEnabled=true;await c.command('compare');await c.settle();
 assert.deepEqual(runs,['nord']);assert.equal(c.phoneWorkerEnabled,true);c.phoneWorkerEnabled=false;
 saved=[{contender:'n',done:200,total:200},{contender:'l',done:200,total:200}];await c.command('compare');
 ready=[];await c.command('compare');
 ready=[{engine:'nord',contender:'n'}];saved=[];startError='Telefon zajęty';await c.command('compare');
 assert.deepEqual(c.reasons(),[null,null,null,null,'stopped_on_phone',null,'failed','failed','failed']);
 assert.equal(c.calls.filter(x=>x[0]==='report_panel_command').at(-1)[1].detail,'Telefon zajęty');
// A named model is played even when it is not the one ready on the phone.
 const named=[];c.startComparison=(engine,model)=>{named.push([engine,model]);return Promise.resolve(null);};
 const digest='d'.repeat(64),pick={kind:'compare_model',sha256:digest};
 startError=null;await c.command(pick);
 assert.deepEqual(named,[['llama.cpp',digest]]);assert.equal(c.reasons().at(-1),null);
 c.comparisonStarted=true;await c.command(pick);c.comparisonStarted=false;   // something else runs
 assert.equal(c.reasons().at(-1),'busy');
 saved=[{contender:'llama-'+digest,done:200,total:200}];await c.command(pick);
 assert.equal(c.reasons().at(-1),'failed');assert.equal(named.length,1);
// Open: done only when the app really is on screen (a background page may get the command).
 c=app();await c.settle();await c.toggle(true);
 await c.command('open');assert.equal(c.reasons().at(-1),null);
 const hidden={};c.document.hidden=true;assert.equal(await c.runOpenCommand(hidden),'failed');
 assert.match(hidden.detail,/nie otworzył/);
 // Shown for a moment and left again still counts.
 let seen;c.document.addEventListener=(name,fn)=>{seen=fn;};
 const later=c.runOpenCommand({});c.document.hidden=false;seen();c.document.hidden=true;assert.equal(await later,null);
// The Qwen4 pack: same checks as the phone's buttons; a long download counts as started.
 c=app();await c.settle();await c.toggle(true);
 let pack={enabled:false},ran=[],packArgs=[],fail='';
 c.nordLastError='';
 c.nordRun=async(name,done,args)=>{ran.push(name);packArgs.push(args);c.nordLastError=fail;};
 const invoke=c.window.__TAURI__.core.invoke;
 c.window.__TAURI__.core.invoke=async(name,args)=>name==='nord_experiment_status'?pack:invoke(name,args);
 await c.command('nord_download');await c.command('nord_remove');
 pack={enabled:true,busy:true};await c.command('nord_download');await c.command('nord_remove');
 pack={enabled:true,complete:true};await c.command('nord_download');
 pack={enabled:true};c.metered=true;await c.command('nord_download');c.metered=false;
 c.phoneModelBusy=true;await c.command('nord_remove');c.phoneModelBusy=false;
 assert.deepEqual(ran,[]);
 await c.command('nord_download');await c.command('nord_remove');
 fail='Za mało miejsca';await c.command('nord_download');
 assert.deepEqual(ran,['nord_experiment_download','nord_experiment_remove','nord_experiment_download']);
 // #487: the download names the Worker whose notification history gets it.
 assert.deepEqual(packArgs.map(a=>a&&a.workerId+' '+a.server),['phone-worker-01 https://arena.test',undefined,'phone-worker-01 https://arena.test']);
 assert.deepEqual(c.reasons(),['failed','failed','busy','busy',null,'no_wifi','busy',null,null,'failed']);
 assert.equal(c.calls.filter(x=>x[0]==='report_panel_command').at(-1)[1].detail,'Za mało miejsca');
// Local measurements: saved like the phone's own switch, never in the middle of a move.
 c=app();await c.settle();await c.toggle(true);
 await c.command('monitoring_on');                    // no resource panel in this app
 const saves=[];let saved_=true;
 c.window.arenaSetMonitoring=async on=>{saves.push(on);return saved_;};
 await c.command('monitoring_on');await c.command('monitoring_off');
 saved_=false;await c.command('monitoring_on');
 c.phoneWorkerRunning=true;await c.command('monitoring_on');
 assert.deepEqual(saves,[true,false,true]);
 let waits=0;c.setTimeout=fn=>{if(++waits===3)c.phoneWorkerRunning=false;fn();};saved_=true;
 await c.command('monitoring_on');                    // waits for the move to end
 assert.deepEqual(saves,[true,false,true,true]);
 assert.deepEqual(c.reasons(),['unsupported',null,null,'failed','busy',null]);
// Speed measurement: only visible and idle; "done" once it has started.
 c=app();await c.settle();await c.toggle(true);
 let outcome_=null,started=0;const native=[];
 Object.assign(c,{speedStarted:false,runSpeed:()=>{started++;return outcome_?Promise.resolve(outcome_):new Promise(()=>{});}});
 const call_=c.window.__TAURI__.core.invoke;
 c.window.__TAURI__.core.invoke=async(name,args)=>{if(name==='speed_benchmark_stop')native.push(name);return call_(name,args);};
 c.setTimeout=fn=>fn();
 await c.command('speed_stop');                       // nothing to stop
 await c.command('speed');
 // Jobs on and a move being computed: paused, waited for, measured; a Stop keeps them off.
 c.phoneWorkerEnabled=c.phoneWorkerRunning=true;let waited=0;c.setTimeout=fn=>{if(++waited===3)c.phoneWorkerRunning=false;fn();};
 await c.command('speed');assert.equal(started,2);assert.equal(c.phoneWorkerEnabled,false);
 await c.command('stop');assert.equal(c.store['arena-resume-after-update'],undefined);c.setTimeout=fn=>fn();
 c.speedStarted=true;await c.command('speed');await c.command('speed_stop');c.speedStarted=false;
 outcome_='Brak pobranego modelu GGUF';c.setTimeout=()=>{};await c.command('speed');
 assert.equal(started,3);assert.deepEqual(native,['speed_benchmark_stop']);
 assert.deepEqual(c.reasons(),[null,null,null,null,null,null,'failed']);
 assert.equal(c.calls.filter(x=>x[0]==='report_panel_command').at(-1)[1].detail,'Brak pobranego modelu GGUF');
// App update (test app): done once the APK is here, although installing never returns.
 c=app();await c.settle();await c.toggle(true);
 let found,installs=0,outcome=()=>new Promise(()=>{});
 c.testUpdateCheck=async()=>found;
 c.testUpdateInstall=()=>{installs++;return outcome();};
 found=undefined;await c.command('update');
 found={supported:true,newer:null};await c.command('update');
 found={supported:true,newer:{version_code:2}};
 c.phoneWorkerEnabled=true;await c.command('update');c.phoneWorkerEnabled=false;
 assert.equal(installs,0);
 outcome=async()=>'Zezwól tej aplikacji na instalowanie';await c.command('update');
 outcome=()=>new Promise(()=>{setImmediate(()=>c.testUpdateDownloaded());});await c.command('update');
 assert.deepEqual(c.reasons(),['failed','up_to_date','busy','failed',null]);
 assert.equal(c.calls.filter(x=>x[0]==='report_panel_command')[3][1].detail,'Zezwól tej aplikacji na instalowanie');
// App update (official app): its own check and download, then install only after the Arena's yes.
 c=app();await c.settle();await c.toggle(true);
 const steps=[];let info={},selected='s1',ready_=true;
 Object.assign(c,{checkingUpdate:false,downloadingWorkerApk:false,installingWorkerApk:false,currentUpdateSelection:null,
  updateChannelRevision:3,installApkButton:{hidden:true},apkStatus:{textContent:'APK odrzucony'},
  testUpdateCheck:async()=>({supported:false}),
  checkForWorkerUpdate:async()=>{steps.push('check');c.currentUpdateSelection=info?selected:null;return info;},
  downloadSelectedWorkerApk:async(id,revision)=>{steps.push(['download',id,revision]);c.installApkButton.hidden=!ready_;},
  installSelectedWorkerApk:async id=>{steps.push(['install',id,c.reasons().length]);}});
 await c.command('update');
 assert.deepEqual(steps,['check',['download','s1',3],['install','s1',1]]); // the report goes first
 assert.equal(c.calls.at(-1)[1].install,true);
 steps.length=0;
 const send=c.window.__TAURI__.core.invoke;
 c.window.__TAURI__.core.invoke=async(name,args)=>{const r=await send(name,args);if(name==='report_panel_command')throw 'Arena ma nierozliczone zadanie';return r;};
 await c.command('update');
 assert.equal(steps.some(x=>x[0]==='install'),false);
 assert.match(c.node('panelControlStatus').textContent,/wstrzymana: Arena ma/);
 c.window.__TAURI__.core.invoke=send;
 ready_=false;await c.command('update');ready_=true;
 selected=null;await c.command('update');selected='s1';
 info=null;c.node('updateStatus').textContent='Nie udało się sprawdzić';await c.command('update');info={};
 c.downloadingWorkerApk=true;await c.command('update');c.downloadingWorkerApk=false;
 const load=c.downloadSelectedWorkerApk;
 c.downloadSelectedWorkerApk=async(...a)=>{await load(...a);c.phoneWorkerRunning=true;};await c.command('update');c.phoneWorkerRunning=false;
 c.downloadSelectedWorkerApk=async(...a)=>{await load(...a);c.node('allowPanelControl').checked=false;};await c.command('update');
 assert.deepEqual(c.reasons().slice(2),['failed','up_to_date','failed','busy','busy','stopped_on_phone']);
 assert.equal(steps.some(x=>x[0]==='install'),false);
// Background work: a hidden page collects commands only with both switches on.
 c=app();c.background=false;await c.settle();
 assert.equal(c.node('backgroundWork').hidden,false);
 const work=async on=>{c.node('allowBackground').checked=on;c.node('allowBackground').on.change();await c.settle();};
 await work(true);assert.equal(c.background,false);assert.equal(c.node('allowBackground').checked,false); // panel control is off
 await c.toggle(true);assert.match(c.node('panelControlStatus').textContent,/gdy aplikacja jest na ekranie/);
 await work(true);assert.equal(c.background,true);
 assert.match(c.node('panelControlStatus').textContent,/także gdy aplikacja jest schowana/); // the text follows the switch
 await work(false);assert.match(c.node('panelControlStatus').textContent,/na ekranie/);await work(true);
 c.document.hidden=true;c.calls.length=0;await c.command('start');assert.equal(c.phoneWorkerEnabled,true);
 assert.deepEqual(c.reasons(),[null]);
 c.background=false;c.calls.length=0;await c.command('stop');   // switched off in the notification
 assert.deepEqual(c.calls,[]);assert.equal(c.node('allowBackground').checked,false);
 c.document.hidden=false;await work(true);await c.toggle(false);assert.equal(c.background,false);
 c=app();await c.settle();assert.equal(c.node('backgroundWork').hidden,true); // no background support (desktop): no switch
})().catch(e=>{console.error(e);process.exit(1);});
'''


def test_consent_and_local_stop_behaviour():
    if not shutil.which("node"):
        pytest.skip("Node.js required")
    done = subprocess.run(["node", "-e", SCRIPT, str(HTML)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_local_stop_and_start_are_remembered():
    html = HTML.read_text()
    assert html.count("setStoppedOnPhone(true);stopNewPhoneJobs();tellNativeJobsStopped(true);") == 1
    assert "setStoppedOnPhone(false);activatePhoneJobPolling();" in html


def test_commands_are_registered():
    assert "poll_panel_command, report_panel_command, register_panel_push," in LIB
