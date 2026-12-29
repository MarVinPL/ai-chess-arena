"""#830 variant A: "Pobierz" in the Android Worker (static contract checks)."""
import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"
HTML = (ROOT / "public" / "index.html").read_text()
LIB = (ROOT / "src-tauri" / "src" / "lib.rs").read_text()
COORD = (ROOT / "src-tauri" / "src" / "android_update_coordinator.rs").read_text()


def test_ui_lists_and_downloads_without_token():
    start = HTML.index("async function listPhoneModels")
    script = HTML[start:HTML.index("document.getElementById('listPhoneModels')")]
    assert "invoke('list_phone_models'" in script and "invoke('download_phone_model'" in script
    assert "token" not in script.lower()
    assert "if(phoneWorkerEnabled)" in script  # no download while taking jobs
    # Models sit next to Start and the engines, not inside the folded diagnostics.
    order = [HTML.index(f'id="{name}"') for name in
             ("worker-tab-limits", "start", "panelControl", "workerEngines", "phoneModelDownload",
              "nativePreferencesPanel", "nativeDiagnostics")]
    assert order == sorted(order)
    assert '<div id="phoneModelDownload" hidden>' in HTML


@pytest.mark.skipif(shutil.which("node") is None, reason="node required")
def test_size_limits_are_typed_in_gb_and_keep_every_byte():
    code = HTML[HTML.index("function preferenceIsSize("):HTML.index("function validPreferenceValue(")]
    subprocess.run(["node", "-e", code + """
const assert=require('node:assert/strict'),key='ram_reserve_bytes';
for(const v of [0,1,999999999,1500000000,10737418240,Number.MAX_SAFE_INTEGER])assert.equal(preferenceNumber(key,preferenceText(key,v)),v);
assert.equal(preferenceText(key,1500000000),'1,5');assert.equal(preferenceNumber(key,'1.5'),1500000000);
for(const bad of ['','01','1,','-1','1,0000000001','1 GB'])assert.ok(Number.isNaN(preferenceNumber(key,bad)));
assert.equal(preferenceNumber('max_threads','4'),4);assert.ok(Number.isNaN(preferenceNumber('max_threads','4,5')));
"""], check=True)


@pytest.mark.skipif(shutil.which("node") is None, reason="node required")
def test_unset_disk_reserve_is_shown_as_the_3_gb_default():
    code = HTML[HTML.index("const preferenceDefinitions=["):HTML.index("function validPreferenceValue(")]
    subprocess.run(["node", "-e", code + """
const assert=require('node:assert/strict');
const shown=key=>preferenceText(key,preferenceDefault(key).value);
assert.equal(shown('disk_reserve_bytes'),'3');
assert.equal(shown('ram_reserve_bytes'),'0');
assert.deepEqual(preferenceDefault('max_threads'),{state:'not_configured'});
"""], check=True)
    assert "const shown=unset?preferenceDefault(c.key):value;" in HTML


def test_storage_diagnostics_show_the_reserve_in_force():
    body = LIB[LIB.index("async fn inspect_phone_model_storage"):]
    body = body[:body.index("\n}\n")]
    assert "android_resource_gate::disk_reserve(&preferences.limits)" in body
    assert "DEFAULT_FREE_RESERVE_BYTES" not in body


def test_commands_registered_and_report_outcome():
    assert "list_phone_models, download_phone_model," in LIB
    body = LIB[LIB.index("async fn download_phone_model"):]
    body = body[:body.index("\n}\n")]
    assert body.index("request_preparation(") < body.index("download_reserved_preparation(")
    assert body.index("record_native_ready(&path)") < body.index("Some((&digest, size))")
    assert "complete_preparation(&server, &worker_id, &reservation, None)" in body


def test_preparation_routes_are_allowlisted():
    for route in ("resource-models", "resource-request", "resource-complete",
                  "resource-challenge", "resource-prove"):
        assert f'"{route}"' in COORD


def test_both_transports_report_progress_to_the_page():
    quic = (ROOT / "src-tauri" / "src" / "android_model_quic.rs").read_text()
    kotlin = (ROOT / "android" / "WorkerQuicTransport.kt").read_text()
    body = LIB[LIB.index("async fn download_phone_model"):]
    body = body[:body.index("\n}\n")]
    assert '"phone-model-download-progress"' in body
    assert "ProgressThrottle" in body and "|_, _| {}" not in body
    # Android 14+ downloads in Kotlin, so progress has to cross JNI.
    assert "private external fun nativeTransferProgress(received: Long, total: Long, waiting: Int)" in kotlin
    transfer = kotlin.split("fun downloadApproved(", 1)[1]
    assert "nativeTransferProgress(soFar.coerceAtLeast(0L), expectedBytes," in kotlin
    assert "if (status == DownloadManager.STATUS_PAUSED) reason else 0" in kotlin
    assert 'jni::jni_str!("nativeTransferProgress"), jni::jni_str!("(JJI)V")' in quic
    assert "waiting: jni::sys::jint" in quic and "android_model_quic::transfer_waiting()" in body
    assert "ProgressScope::enter(progress)" in quic


def _run_page_script(body):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for the download progress test")
    prelude = r"""
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(process.argv[1],'utf8');
function cut(from,to){const a=html.indexOf(from),b=html.indexOf(to,a);assert.ok(a>=0&&b>a,from);return html.slice(a,b);}
class El{constructor(tag){this.tag=tag;this.children=[];this.style={};this.textContent='';this.parent=null;}
 append(...xs){for(const x of xs){x.parent=this;this.children.push(x);}}
 remove(){if(this.parent)this.parent.children=this.parent.children.filter(x=>x!==this);this.parent=null;}
 focus(){} addEventListener(){} setAttribute(k,v){this[k]=v;}
 find(tag){for(const c of this.children){const d=c.find(tag);if(d)return d;if(c.tag===tag)return c;}return null;}}
const status=new El('p'),item=new El('li'),button=new El('button');item.append(button);button.textContent='Pobierz';
button.closest=()=>item;
const document={getElementById:()=>status,querySelectorAll:()=>[button],createElement:t=>new El(t)};
let onProgress=null,finish=null;
const window={__TAURI__:{core:{invoke:()=>new Promise((res,rej)=>{finish={res,rej};})},
 event:{listen:async(name,fn)=>{assert.equal(name,'phone-model-download-progress');onProgress=fn;}}}};
let now=1000;const Date={now:()=>now};
let phoneWorkerEnabled=false,comparisonStarted=false;
const allowPanelControl={checked:true},freePhone=async()=>async()=>{};
const panelControlStatus=new El('p'),panelBox=new El('section');panelBox.append(panelControlStatus);
Object.defineProperty(panelControlStatus,'parentElement',{value:panelBox});
const connectionSnapshot=()=>({server:'s',workerId:'w'}),connectionIsCurrent=()=>true;
const model={file:'SmolLM2.gguf',size_bytes:200000000,model_id:1,version_id:2};
const send=(received,total,waiting=0)=>onProgress({payload:{received,total,waiting}});
const flush=()=>new Promise(r=>setImmediate(r));
eval(cut('function nordGb','// android.app.DownloadManager')+cut('const NORD_REASONS','const NORD_STATES').replace('const ','var ')+cut('function nordSize','function nordFileEta')
 +cut('let phoneModelBusy','async function listPhoneModels')+cut('async function downloadPhoneModel',"document.getElementById('listPhoneModels')")
 +cut('async function listPhoneModels','// The downloaded models by name')+cut('async function runModelCommand','// The Qwen4 pack')
 +cut('async function showDownloadedModels','function phoneModelName').replace('async function showDownloadedModels','async function realShowDownloaded')+cut('function phoneModelName','async function downloadPhoneModel')
 +'\n;globalThis.showReal=realShowDownloaded;globalThis.run=downloadPhoneModel;globalThis.list=listPhoneModels;globalThis.command=runModelCommand;');
const {run,list,command}=globalThis;
"""
    done = subprocess.run([node, "-e", prelude + "(async()=>{" + body + "})().catch(e=>{console.error(e);process.exit(1);});",
                           str(ROOT / "public" / "index.html")], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_download_shows_percent_speed_and_time_left():
    _run_page_script(r"""
void run(model,button);
const bar=item.find('progress');
assert.ok(bar);assert.equal(bar.max,200000000);assert.equal(bar.value,0);
send(50000000,200000000);
assert.equal(bar.value,50000000);
assert.match(item.find('div').textContent,/50 MB \/ 200 MB \(25\.0%\)/);
now+=10000;send(100000000,200000000);
assert.match(item.find('div').textContent,/50\.0%.*5\.0 MB\/s, ok\. 1 min/);
""")


def test_finished_transfer_shows_checksum_check():
    _run_page_script(r"""
void run(model,button);send(200000000,200000000);
assert.match(item.find('div').textContent,/100\.0%.*SHA-256/);
""")


def test_progress_is_removed_after_success_and_after_error():
    _run_page_script(r"""
for(const end of ['res','rej']){
 const p=run(model,button);assert.ok(item.find('progress'));
 finish[end]('x');await p;
 assert.equal(item.find('progress'),null);
 send(1,200000000);assert.equal(item.find('progress'),null);
}
assert.match(status.textContent,/Pobieranie nieudane: x/);
""")


def test_progress_ignores_events_that_do_not_match_the_model():
    _run_page_script(r"""
send(1,200000000);
void run(model,button);const bar=item.find('progress');
for(const [a,b] of [[5,100],[-1,200000000],[200000001,200000000],[NaN,200000000]])send(a,b);
assert.equal(bar.value,0);
""")


def test_paused_download_says_why_and_speed_restarts_after_it():
    _run_page_script(r"""
void run(model,button);
send(50000000,200000000);now+=10000;send(100000000,200000000,3);
const text=()=>item.find('div').textContent;
assert.match(text(),/50\.0%.*wstrzymane przez Androida: czeka na Wi-Fi/);
assert.doesNotMatch(text(),/MB\/s/);
now+=600000;send(100000000,200000000);assert.match(text(),/liczę czas/);
now+=10000;send(150000000,200000000);assert.match(text(),/5\.0 MB\/s/);
""")


def test_last_error_survives_a_list_refresh_until_the_next_attempt():
    _run_page_script(r"""
let p=run(model,button);finish.rej('insufficient_storage');await p;
assert.match(status.textContent,/Pobieranie nieudane: za mało miejsca na telefonie/);
p=list();finish.res({models:[]});await p;
assert.match(status.textContent,/Ostatni błąd pobierania: SmolLM2\.gguf: za mało miejsca/);
p=run(model,button);finish.res({});await p;
p=list();finish.res({models:[]});await p;
assert.doesNotMatch(status.textContent,/Ostatni błąd/);
""")


def test_downloaded_model_has_no_download_button():
    _run_page_script(r"""
globalThis.formatModelSize=String;globalThis.localStorage={getItem:()=>null,setItem(){}};
const m=(sha,file)=>({sha256:sha,file,size_bytes:200000000,license:'mit',model_id:1,version_id:2});
const models=[m('a','used.gguf'),m('b','other.gguf'),m('c','missing.gguf')];
let here={gguf:['a','b'],active:'a'};
const rows=()=>status.children.map(li=>[li.find('strong').textContent,li.find('button').hidden?null:li.find('button').textContent]);
let p=list();finish.res({models});await p;assert.doesNotMatch(status.textContent,/Nie udało/);
assert.deepEqual(rows().map(r=>r[1]),['Pobierz','Pobierz','Pobierz']);  // nothing known about the phone
const refresh=async()=>{const q=showReal();finish.res(here);await q;};
await refresh();
assert.deepEqual(rows(),[['used.gguf · na telefonie, używany',null],['other.gguf · na telefonie','Użyj tego modelu'],['missing.gguf','Pobierz']]);
here={gguf:['b','c'],active:'c'};await refresh();  // removed, and a new one downloaded
assert.deepEqual(rows().map(r=>r[1]),['Pobierz','Użyj tego modelu',null]);
button.textContent='Użyj tego modelu';p=run(model,button);
assert.match(status.textContent,/^Sprawdzam SmolLM2\.gguf/);
finish.res({});await p;assert.match(status.textContent,/wybrany/);
""")
    body = LIB[LIB.index("async fn downloaded_phone_models"):]
    assert '"active": active' in body[:body.index("\n}\n")]


def test_panel_command_shows_the_same_progress():
    _run_page_script(r"""
const p=command('download',{model_id:1,version_id:2});
finish.res(false);await flush();
const bar=panelBox.find('progress');assert.ok(bar);
send(50000000,200000000);
assert.equal(bar.max,200000000);assert.equal(bar.value,50000000);
send(5,100);assert.equal(bar.value,50000000);
finish.res({});assert.equal(await p,null);
assert.equal(panelBox.find('progress'),null);
""")


def test_kotlin_errors_name_the_cause_and_the_kept_file():
    kotlin = (ROOT / "android" / "WorkerQuicTransport.kt").read_text()
    assert 'error("${failureText(reason)}, kod $reason")' in kotlin
    # Both paths (shared folder, private cache) keep the bytes when the approval ran out.
    assert kotlin.count("        requirePreparationAfterTransfer()\n") == 2


def test_downloaded_models_are_listed_in_app_and_panel():
    assert 'id="phoneModelsOnPhone"' in HTML and "invoke('downloaded_phone_models')" in HTML
    assert "downloaded_phone_models, list_phone_models," in LIB
    nord = (ROOT / "src-tauri" / "src" / "android_nord_pack.rs").read_text()
    panel = (ROOT.parent / "web" / "js" / "worker-commands.js").read_text()
    revision = re.search(r'PACK_HF_REVISION: &str = "([0-9a-f]{40})"', (ROOT / "src-tauri" / "src" / "android_nord_engine.rs").read_text())[1]
    digest = hashlib.sha256(f"arena-nord-pack:{revision}".encode()).hexdigest()
    assert digest in nord and f"NORD_PACK = '{digest}'" in panel


def test_sha256_check_reports_percent_and_notifies():
    """#967: the check after the download is visible on the page and outside the app."""
    quic = (ROOT / "src-tauri" / "src" / "android_model_quic.rs").read_text()
    kotlin = (ROOT / "android" / "WorkerQuicTransport.kt").read_text()
    body = LIB[LIB.index("async fn download_phone_model"):]
    body = body[:body.index("\n}\n")]
    assert "VerifyProgressScope::enter" in body and '"verify": true' in body
    assert body.index("drop(verify_scope)") < body.index("Model gotowy")
    assert "Pobieranie nieudane: {error}" in body
    # Both Kotlin hashing passes (shared folder and private cache) report.
    assert kotlin.count("nativeVerifyProgress(received, expectedBytes)") == 2
    assert 'jni::jni_str!("nativeVerifyProgress"), jni::jni_str!("(JJ)V")' in quic
    assert "fun notifyModel(context: Context, text: String, permille: Int, ongoing: Boolean)" in kotlin
