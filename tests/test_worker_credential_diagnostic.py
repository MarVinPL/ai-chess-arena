"""Source and actual GUI fixture for #465 passive diagnostic V1.
No Android hardware, real credentials, network or Keystore access.
"""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUI = ROOT / "remote_worker_gui"
RUST = GUI / "src-tauri/src"
JS = GUI / "public/credential_diagnostic.js"


def test_diagnostic_call_graph_is_atomic_and_operational_status_is_only_producer():
    lib = (RUST / "lib.rs").read_text()
    command = lib.split("fn inspect_worker_credential_diagnostic()", 1)[1].split("}", 1)[0]
    assert command.strip() == "-> &'static str {\n    credential_diagnostic::snapshot()"
    status = lib.split("fn worker_token_state()", 1)[1].split("#[cfg(target_os = \"android\")]\n#[tauri::command]", 1)[0]
    assert "observed_credential_state(|backend| backend.read_optional_observed())" in status
    assert "credential_diagnostic::publish(observation)" in status
    assert lib.count("credential_diagnostic::publish(") == 1
    assert lib.count("read_optional_observed(") == 1
    assert lib.count("observed_credential_state(") == 1
    assert 'worker_token_state, forget_worker_token,' in lib
    assert 'reconcile_idle_phone_after_update, #[cfg(target_os = "android")] inspect_worker_credential_diagnostic])' in lib
    for p in RUST.glob("*.rs"):
        if p.name not in {"lib.rs", "credential_diagnostic.rs", "credential_vault.rs", "android_worker_token_store.rs"}:
            assert "credential_diagnostic" not in p.read_text(), p
    native = (RUST / "credential_diagnostic.rs").read_text().split("#[cfg(test)]", 1)[0]
    assert "AtomicU8::new(Observation::None as u8)" in native
    assert "self.0.load(Ordering::Relaxed)" in native
    assert "self.0.store(observation as u8, Ordering::Relaxed)" in native
    for forbidden in ("std::fs", "std::net", "Mutex", "RwLock", ".await", "jni::", "tauri::", "reqwest", "journal_", "spawn", "println!", "log::"):
        assert forbidden not in native, forbidden
    assert "MISSING" not in native  # reserved codes are never emitted
    assert "KEY_MISSING" not in native
    assert "text.len() <= 512 && text.is_ascii()" in native


def test_native_observation_does_not_repeat_read_or_probe():
    native = (RUST / "android_worker_token_store.rs").read_text()
    ordinary = native.split("pub(crate) fn read_optional(&self)", 1)[1].split("pub(crate) fn read_optional_observed", 1)[0]
    observed = native.split("pub(crate) fn read_optional_observed", 1)[1].split("pub(crate) fn set_password", 1)[0]
    token_read = native.split("fn read_token(", 1)[1].split("fn classify_failed_token_read", 1)[0]
    assert ordinary.count("read_token(") == observed.count("read_token(") == 1
    assert "classify_failed_token_read" not in ordinary.split("// Only", 1)[0]
    assert token_read.count(".call_static_method(") == 1
    assert '"load"' in token_read
    assert 'if result.is_err()' in observed
    classifier = native.split("fn classify_failed_token_read", 1)[1].split("impl AndroidTokenEntry", 1)[0]
    assert "exception_occurred()" in classifier and "exception_clear()" in classifier
    assert '"diagnosticReadFailure"' in classifier
    assert 'Observation::Unknown' in classifier
    for forbidden in ("exception_describe", "getMessage", "journal", '"load"', '"save"', '"clear"', "get_string"):
        assert forbidden not in classifier, forbidden
    vault = (RUST / "credential_vault.rs").read_text()
    observed = vault.split("pub(crate) fn observed_credential_state", 1)[1].split("pub(crate) fn get_password", 1)[0]
    assert observed.count("read(&self.backend)") == 1
    assert "Ok(None) => (Ok(false), Observation::Unknown)" in observed
    assert observed.count("parse_record(&raw)") == 1
    assert "self.backend.write" not in observed and "self.backend.delete" not in observed
    assert vault.count("serde_json::from_str(raw)") == 1
    kotlin = (GUI / "android/WorkerCredentialVault.kt").read_text()
    load = kotlin.split("fun load(context: Context)", 1)[1].split("@JvmStatic", 1)[0]
    assert load.count("getSharedPreferences(") == load.count("cipher.doFinal(") == 1
    assert "if (uncertain) throw CommitUncertain()" in load
    assert "key(false)" in load
    assert "if (!prefs.contains(PREF_TOKEN)) return null" in load
    assert ".commit()" not in load and ".edit()" not in load and "generateKey(" not in load
    mapping = kotlin.split("fun diagnosticReadFailure", 1)[1].split("private fun requireCertain", 1)[0]
    assert ".message" not in mapping and ".cause" not in mapping
    assert "else -> 0" in mapping


def test_gui_passive_diagnostic_exact_wire_matrix_and_stale_responses():
    if not shutil.which("node"):
        pytest.skip("Node.js required")
    script = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const reasons = ['SAVED','LEGACY_UNBOUND','RECORD_INVALID','RECORD_VERSION_UNSUPPORTED','ENVELOPE_INVALID',
  'KEY_UNAVAILABLE','DECRYPT_FAILED','STORAGE_UNAVAILABLE','JNI_ERROR','COMMIT_UNCERTAIN','UNKNOWN'];
const wire = (reason, observation='last_native_read') => JSON.stringify({
  schema_version:1,state:reason==='SAVED'?'saved':'unavailable',reason_code:reason,target_match:'not_applicable',observation
});
const unknown = 'Brak obserwacji — przyczyna nieustalona.';
const historical = 'Ostatni wynik odczytu w tej sesji (nie jest bieżącym stanem): ';
function setup(native=true, android=true) {
  const elements = new Map(), pending=[], calls=[], docEvents={}, winEvents={};
  const get=id=>{
    if(!elements.has(id))elements.set(id,{textContent:'',disabled:false,hidden:true,value:'',events:{},
      addEventListener(name,fn){this.events[name]=fn;}});
    return elements.get(id);
  };
  get('server').value='https://old.example';get('workerId').value='worker_old_01';
  const document={hidden:false,getElementById:get,addEventListener(n,f){docEvents[n]=f;}};
  const window={addEventListener(n,f){winEvents[n]=f;}};
  if(native)window.__TAURI__={core:{invoke(...args){calls.push(args);return new Promise((resolve,reject)=>pending.push({resolve,reject}));}}};
  const ctx=vm.createContext({document,window,navigator:{userAgent:android?'Android fixture':'Desktop fixture'}});
  vm.runInContext(
    "let connectionRevision=0,tokenStateRevision=0;"+
    "function connectionSnapshot(){return {revision:connectionRevision,server:document.getElementById('server').value,workerId:document.getElementById('workerId').value}}"+
    "function connectionIsCurrent(x){return x.revision===connectionRevision&&x.server===document.getElementById('server').value&&x.workerId===document.getElementById('workerId').value}"+
    source,ctx);
  const click=()=>get('inspectCredentialDiagnostic').events.click();
  const result=()=>get('credentialDiagnosticResult').textContent;
  return {get,docEvents,winEvents,document,pending,calls,click,result,run:s=>vm.runInContext(s,ctx)};
}
async function render(raw, reject=false) {
  const t=setup(); assert.equal(t.calls.length,0);
  const work=t.click();
  assert.deepEqual(t.calls,[['inspect_worker_credential_diagnostic']]);
  assert.equal(t.get('inspectCredentialDiagnostic').disabled,true);
  await t.click();assert.equal(t.calls.length,1);
  if(reject)t.pending[0].reject(raw);else t.pending[0].resolve(raw);
  await work;
  assert.equal(t.get('inspectCredentialDiagnostic').disabled,false);
  assert.equal(t.calls.length,1);
  return t.result();
}
(async()=>{
  for(const reason of reasons)assert.ok((await render(wire(reason))).startsWith(historical),reason);
  assert.equal(await render(wire('UNKNOWN','none')),unknown);
  const good=wire('SAVED');
  for(const bad of [
    null,undefined,{},[],true,42,'',good+' ', ' '+good,good+'\n','é'.repeat(513),'A'.repeat(513),
    good.replace('"schema_version":1','"schema_version":1.0'),good.replace('"schema_version":1','"schema_version":2'),
    good.replace('"schema_version":1','"schema_version":true'),
    good.replace('"state":"saved"','"state":"unavailable"'),good.replace('"state":"saved"','"state":"missing"'),
    good.replace('"SAVED"','"MISSING"'),good.replace('"SAVED"','"KEY_MISSING"'),
    good.replace('"SAVED"','"__proto__"'),good.replace('"SAVED"','"constructor"'),
    good.replace('"SAVED"','"<img src=x onerror=alert(1)>PRIVATE_CANARY"'),
    good.replace('"SAVED"','"\\u0053AVED"'),good.replace('"not_applicable"','"match"'),
    good.replace('"last_native_read"','"none"'),good.replace('"last_native_read"','"unknown"'),
    wire('LEGACY_UNBOUND','none'), good.replace('"reason_code":"SAVED"','"reason_code":"UNKNOWN"'),
    good.replace('"state":"saved"','"state":"unavailable","state":"saved"'),
    good.replace('}',',"private":"PRIVATE_CANARY"}'),
    JSON.stringify({state:'saved',schema_version:1,reason_code:'SAVED',target_match:'not_applicable',observation:'last_native_read'}),
  ])assert.equal(await render(bad),unknown,JSON.stringify(bad));
  assert.equal(await render('PRIVATE_CANARY',true),unknown);
  const fallback=setup(false); await fallback.click();assert.equal(fallback.result(),unknown);assert.equal(fallback.calls.length,0);
  const desktop=setup(true,false);assert.equal(desktop.get('credentialDiagnosticPanel').hidden,true);assert.equal(desktop.calls.length,0);assert.equal(desktop.get('inspectCredentialDiagnostic').events.click,undefined);
  for(const mode of ['input','worker','code','save','forget','disconnect','pair','clear','visibility','pagehide',
                      'credential-revision','target-revision','programmatic-target']){
    for(const reject of [false,true]){
      const t=setup();const work=t.click();
      switch(mode){
        case 'input':t.get('server').events.input();break;
        case 'worker':t.get('workerId').events.change();break;
        case 'code':t.get('code').events.input();break;
        case 'save':t.get('saveToken').events.click();break;
        case 'forget':t.get('forgetToken').events.click();break;
        case 'disconnect':t.get('disconnect').events.click();break;
        case 'pair':t.get('pair').events.click();break;
        case 'clear':t.get('clearCredentialDiagnostic').events.click();break;
        case 'visibility':t.document.hidden=true;t.docEvents.visibilitychange();t.document.hidden=false;break;
        case 'pagehide':t.winEvents.pagehide();break;
        case 'credential-revision':t.run('tokenStateRevision++');break;
        case 'target-revision':t.run('connectionRevision++');break;
        case 'programmatic-target':t.get('server').value='https://other.example';break;
      }
      if(reject)t.pending[0].reject('PRIVATE_CANARY');else t.pending[0].resolve(good);
      await work;assert.equal(t.result(),'',mode);assert.equal(t.calls.length,1);
    }
  }
  const t=setup();let work=t.click();t.pending[0].resolve(good);await work;
  assert.ok(t.result().startsWith(historical));t.get('saveToken').events.click();assert.equal(t.result(),'');
  console.log('12 legal payloads, malformed/secret/unsupported cases and 26 stale response cases passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    subprocess.run(["node", "-e", script, str(JS)], check=True, timeout=15)
    html = (GUI / "public/index.html").read_text()
    assert '<script src="credential_diagnostic.js"></script>' in html
    assert 'id="credentialDiagnosticPanel" hidden' in html
    assert 'id="inspectCredentialDiagnostic"' in html
    assert 'id="credentialDiagnosticResult"' in html
    assert JS.read_text().count("await invoke(") == 1
    assert "invoke('worker_token_state')" not in JS.read_text()
    assert "innerHTML" not in JS.read_text()


def test_integrated_operational_lifecycle_invalidates_rendered_and_pending_diagnostics():
    """Execute the actual operational handlers alongside the diagnostic script.

    In contrast to the isolated wire fixture, this covers both sides of the
    asynchronous credential mutation, including a result rendered before commit.
    """
    if not shutil.which("node"):
        pytest.skip("Node.js required")
    script = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const diagnostic = fs.readFileSync(process.argv[2], 'utf8');
function section(a,b) {
  const start=html.indexOf(a), end=html.indexOf(b,start);
  assert.ok(start>=0&&end>start,a);
  return html.slice(start,end);
}
const ordinary = section('let connectionRevision=0;', 'let phoneWorkerEnabled=false;')
  + 'let resumeReadinessState=null,phonePaired=false,phoneWorkerEnabled=false;\n'
  + section("const tokenMessage=document.getElementById('backendStatus');",
            "refreshTokenState();\ndocument.getElementById('pair')");
const tick = () => new Promise(resolve=>setImmediate(resolve));
const wire = reason => JSON.stringify({
  schema_version:1,state:reason==='SAVED'?'saved':'unavailable',reason_code:reason,
  target_match:'not_applicable',observation:'last_native_read'
});
const prefix = 'Ostatni wynik odczytu w tej sesji (nie jest bieżącym stanem): ';
function setup(android=true) {
  const elements=new Map(),pending=[],calls=[],docEvents={},winEvents={};
  function get(id) {
    if(!elements.has(id))elements.set(id,{textContent:'',disabled:false,hidden:true,checked:true,value:'',dataset:{},events:{},
      addEventListener(name,fn,capture){(this.events[name]??=[]).push({fn,capture:!!capture});}});
    return elements.get(id);
  }
  get('server').value='https://fixture.invalid'; get('workerId').value='worker_fixture';
  get('code').value='SYNTHETIC';
  const document={hidden:false,getElementById:get,addEventListener(n,f){docEvents[n]=f;}};
  const window={addEventListener(n,f){winEvents[n]=f;},__TAURI__:{core:{invoke(name){
    calls.push(name);return new Promise((resolve,reject)=>pending.push({name,resolve,reject}));
  }}}};
  const ctx=vm.createContext({document,window,navigator:{userAgent:android?'Android fixture':'Desktop fixture'},
    renderWorkerArenaBoard(){},refreshPhoneButtons(){},phoneInferenceStatus:get('localInferenceStatus')});
  vm.runInContext(ordinary+'\n'+diagnostic,ctx);
  const click=id=>Promise.all([...(get(id).events.click||[])].sort((a,b)=>Number(b.capture)-Number(a.capture)).map(({fn})=>fn()));
  const reply=(name,value,reject=false)=>{
    const i=pending.findIndex(p=>p.name===name);assert.ok(i>=0,name);
    const p=pending.splice(i,1)[0];(reject?p.reject:p.resolve)(value);
  };
  return {get,click,reply,calls,pending,document,docEvents,winEvents,
    result:()=>get('credentialDiagnosticResult').textContent,
    run:s=>vm.runInContext(s,ctx),
    refresh:()=>vm.runInContext('refreshTokenState()',ctx)};
}
async function inspect(t,reason,failed=false) {
  const work=t.click('inspectCredentialDiagnostic');
  t.reply('inspect_worker_credential_diagnostic',failed?'SYNTHETIC_CANARY':wire(reason),failed);
  await work;
}
let cases=0;
(async()=>{
  for(const [button,cmd,before,old,after,fresh] of [
    ['saveToken','store_worker_token','missing','UNKNOWN','saved','SAVED'],
    ['forgetToken','forget_worker_token','saved','SAVED','missing','UNKNOWN']
  ]){
    for(const outcome of ['success','mutation-error','refresh-error']){
      for(const order of ['render-before-mutation','pending-through-mutation','render-during-refresh','pending-through-refresh']){
        if(outcome==='mutation-error'&&order.includes('refresh'))continue;
        for(const diagnosticError of [false,true]){
          const t=setup(),initial=t.refresh();t.reply('worker_token_state',before);await initial;
          // Prior rendered state is cleared on mutation start.
          await inspect(t,old);assert.ok(t.result().startsWith(prefix));
          const mutation=t.click(button);assert.equal(t.result(),'');
          assert.equal(t.pending[0].name,cmd);
          let observation;
          if(order==='render-before-mutation'){
            await inspect(t,old,diagnosticError);assert.notEqual(t.result(),'');
          }else if(order==='pending-through-mutation'){
            observation=t.click('inspectCredentialDiagnostic');assert.notEqual(t.result(),'');
          }
          t.reply(cmd,'SYNTHETIC_CANARY',outcome==='mutation-error');await tick();
          assert.equal(t.result(),'','mutation completion must clear even already rendered diagnostics');
          if(outcome!=='mutation-error'){
            assert.equal(t.pending.find(p=>p.name==='worker_token_state')?.name,'worker_token_state');
            if(order==='render-during-refresh'){
              await inspect(t,old,diagnosticError);assert.notEqual(t.result(),'');
            }else if(order==='pending-through-refresh'){
              observation=t.click('inspectCredentialDiagnostic');assert.notEqual(t.result(),'');
            }
            t.reply('worker_token_state',outcome==='refresh-error'?'SYNTHETIC_CANARY':after,outcome==='refresh-error');
          }
          await mutation;
          assert.equal(t.result(),'','terminal success/failure must invalidate presentation');
          if(observation){
            t.reply('inspect_worker_credential_diagnostic',diagnosticError?'SYNTHETIC_CANARY':wire(old),diagnosticError);
            await observation;assert.equal(t.result(),'','late success/error cannot restore result');
          }
          // No diagnostic-triggered operational IPC and no permanent disable.
          const expected=['worker_token_state','inspect_worker_credential_diagnostic',cmd];
          if(order.includes('mutation'))expected.push('inspect_worker_credential_diagnostic');
          if(outcome!=='mutation-error')expected.push('worker_token_state');
          if(order.includes('refresh'))expected.push('inspect_worker_credential_diagnostic');
          assert.deepEqual(t.calls,expected);
          assert.equal(t.get('inspectCredentialDiagnostic').disabled,false);
          assert.equal(t.pending.length,0);
          await inspect(t,outcome==='success'?fresh:old);
          assert.ok(t.result().startsWith(prefix),'manual inspection works after settlement');
          assert.ok(!t.result().includes('SYNTHETIC_CANARY'));
          cases++;
        }
      }
    }
  }
  // Existing real revision functions invalidate already-rendered observations,
  // not just requests still awaiting an IPC reply.
  for(const mode of ['connection-revision','refresh-success','refresh-error','clear','visibility','pagehide']){
    const t=setup();await inspect(t,'SAVED');
    if(mode==='connection-revision')t.run('invalidateJobPreview()');
    else if(mode.startsWith('refresh-')){
      const refresh=t.refresh();assert.equal(t.result(),'');
      await inspect(t,'SAVED');assert.ok(t.result().startsWith(prefix));
      t.reply('worker_token_state','saved',mode==='refresh-error');await refresh;
    }else if(mode==='clear')await t.click('clearCredentialDiagnostic');
    else if(mode==='visibility'){t.document.hidden=true;t.docEvents.visibilitychange();}
    else t.winEvents.pagehide();
    assert.equal(t.result(),'');cases++;
  }
  const desktop=setup(false);const mutation=desktop.click('saveToken');desktop.reply('store_worker_token',null);await tick();
  desktop.reply('worker_token_state','saved');await mutation;
  assert.equal(desktop.get('credentialDiagnosticPanel').hidden,true);
  assert.deepEqual(desktop.calls,['store_worker_token','worker_token_state']);
  assert.equal(desktop.result(),'');cases++;
  console.log('Integrated R4 lifecycle: '+cases+' scenarios PASS');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    subprocess.run(
        ["node", "-e", script, str(GUI / "public/index.html"), str(JS)],
        check=True, timeout=20,
    )
