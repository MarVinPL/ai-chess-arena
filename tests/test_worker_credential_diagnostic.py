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
