"""Issue #887: the Qwen4 test app updates itself from its own index."""
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "remote_worker_gui"
PAGE = WORKER / "public" / "index.html"
LIB = (WORKER / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
MODULE = (WORKER / "src-tauri" / "src" / "android_test_update.rs").read_text(encoding="utf-8")
sys.path.insert(0, str(ROOT / "scripts"))
import qwen4_test_apk as signer  # noqa: E402
import qwen4_test_receiver as receiver  # noqa: E402


def rust_body(signature):
    body = LIB[LIB.index(signature):]
    return body[:body.index("\n}\n")]


def test_app_and_vps_agree_on_the_index(tmp_path):
    # The Rust tests parse this fixture, so it must be exactly what the VPS writes.
    row = {"version": "0.1.10-test.2", "version_code": 2_000_002, "size": 77289357, "sha256": "8f" * 32,
           "notes": "Nowy przycisk"}
    receiver.write_index(tmp_path, row, "https://apk.example.test/qwen4-test/abc/worker-qwen4-test-2000002.apk",
                         dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc))
    fixture = WORKER / "src-tauri" / "tests" / "qwen4_test_index.json"
    assert json.loads(fixture.read_text(encoding="utf-8")) == json.loads((tmp_path / "index.json").read_text())
    for value in (receiver.APP, receiver.PACKAGE, receiver.CERTIFICATE):
        assert f'= "{value}";' in MODULE
    kotlin = (WORKER / "android" / "WorkerTestUpdate.kt").read_text(encoding="utf-8")
    assert f'INDEX_ASSET = "{Path(signer.INDEX_ASSET).name}"' in kotlin


def test_only_the_test_build_can_update_this_way():
    check, install = rust_body("async fn test_app_update_check("), rust_body("async fn test_app_update_install(")
    assert check.index("android_test_update::enabled()") < check.index("android_test_update::check()")
    # Installing ends the process, so nothing else may be running.
    assert install.index("android_test_update::enabled()") < install.index("acquire_local_operation()?") \
        < install.index("busy()") < install.index("android_test_update::install(")
    script = (WORKER / "android" / "build_nord_engine.sh").read_text(encoding="utf-8")
    # Without the flag in its build the published test app could not update itself.
    workflow = (ROOT / ".github" / "workflows" / "worker-qwen4-test-apk.yml").read_text(encoding="utf-8")
    assert "ARENA_TEST_APP_UPDATES: '1'" in workflow
    others = [p for p in (ROOT / ".github").rglob("*.yml") if "ARENA_TEST_APP_UPDATES" in p.read_text(encoding="utf-8")]
    assert [p.name for p in others] == ["worker-qwen4-test-apk.yml"]
    condition = script.index('if [[ "${ARENA_TEST_APP_UPDATES:-}" == 1 ]]; then')
    assert condition < script.index("WorkerTestUpdate.kt") < script.index("\nfi\n", condition)


def test_page_offers_and_installs_only_the_reported_version():
    subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[1],'utf8');
const a=html.indexOf('let testUpdate=null'),b=html.indexOf('</script>',a);assert.ok(a>0&&b>a);
const script=html.slice(a,b);assert.ok(!/innerHTML|fetch\(|https?:/.test(script));
const ids=new Map(),get=id=>{if(!ids.has(id))ids.set(id,{listeners:{},hidden:true,addEventListener(k,f){this.listeners[k]=f;}});return ids.get(id);};
const el=n=>get('testAppUpdate'+n),tick=()=>new Promise(r=>setImmediate(r));
let answer,calls=[],progress,finish;
const invoke=(name,args)=>{calls.push([name,args&&{...args}]);
 if(name==='test_app_update_check')return answer instanceof Error?Promise.reject(answer.message):Promise.resolve(answer);
 return new Promise((ok,no)=>{finish={ok,no};});};
const listen=async(name,f)=>{assert.equal(name,'test-app-update-progress');progress=f;};
let arena=false,backup={},official=0;
const run=async()=>{ids.clear();calls=[];official=0;vm.runInContext('{const phoneWorkerEnabled=false,phoneWorkerRunning='+arena+';'+script+'}',vm.createContext({apkDownloadDetail:payload=>payload.waiting?', czekam na sieć.':', 5.0 MB/s',startupUpdateCheck:()=>{official++;},updateSourceFailed:(source,failed)=>{backup[source]=failed;},window:{__TAURI__:{core:{invoke},event:{listen}}},document:{getElementById:get}}));await tick();};
(async()=>{
 answer={supported:false};await run();assert.equal(el('').hidden,true);
 assert.equal(get('officialUpdate').hidden,false);assert.equal(official,1);
 answer={supported:true,installed:2000002,newer:null};await run();
 assert.equal(el('').hidden,false);assert.equal(el('Install').hidden,true);assert.match(el('State').textContent,/najnowszą/);assert.equal(backup.test,false);
 assert.equal(get('officialUpdate').hidden,true);assert.equal(official,0);
 answer=new Error('Brak połączenia');await run();
 assert.equal(get('officialUpdate').hidden,true);assert.equal(official,0);
 assert.equal(el('').hidden,false);assert.match(el('State').textContent,/Brak połączenia/);assert.equal(backup.test,true);assert.equal(el('Check').disabled,false);
 answer={supported:true,installed:2000002,newer:{version:'0.1.10-test.3',version_code:2000003,size:77000000,notes:'<b>x</b>'}};await run();
 assert.equal(el('Install').hidden,false);assert.equal(el('Notes').textContent,'<b>x</b>');
 assert.equal(el('State').textContent,'Jest nowa wersja 0.1.10-test.3, kompilacja 2000003 (77 MB). Masz kompilację 2000002.');
 arena=true;await run();el('Install').listeners.click();assert.equal(calls.length,1);assert.match(el('State').textContent,/zatrzymaj/);
 arena=false;await run();
 el('Install').listeners.click();el('Install').listeners.click();el('Check').listeners.click();
 assert.deepEqual(calls.slice(1),[['test_app_update_install',{versionCode:2000003}]]);
 progress({payload:{received:50,total:200}});assert.equal(el('Progress').value,25);
 progress({payload:{received:50,total:200,waiting:true}});assert.match(el('State').textContent,/: 25%, czekam na sieć\.$/);
 progress({payload:{received:300,total:200}});assert.equal(el('Progress').value,25);
 finish.no('Instalacja anulowana');await tick();
 assert.equal(el('State').textContent,'Instalacja anulowana');assert.equal(el('Install').disabled,false);assert.equal(el('Progress').hidden,true);
 assert.equal(backup.test,false);
 for(const busy of ['Teraz trwa: porównanie silników. Poczekaj','Inna lokalna operacja Workera jest w toku','Najpierw przerwij pobieranie lub test']){
  el('Install').listeners.click();finish.no(busy);await tick();
  assert.equal(el('State').textContent,busy);assert.equal(backup.test,false);
 }
 el('Install').listeners.click();finish.no('Nie udało się pobrać APK');await tick();assert.equal(backup.test,true);
})().catch(e=>{console.error(e);process.exit(1);});
""", str(PAGE)], check=True)


def test_updates_tab_shows_one_updater_and_folds_service_buttons():
    html = PAGE.read_text(encoding="utf-8")
    tab = html[html.index('id="worker-tab-updates"'):]
    tab = tab[:tab.index("</section>")]
    official = tab[tab.index('<div id="officialUpdate" hidden>'):tab.index('id="resumeWorkerGame"')]
    for name in ("updateChannel", "autoUpdateCheck", "checkUpdate", "downloadWorkerApk", "installWorkerApk", "apkDownloadStatus"):
        assert f'id="{name}"' in official
    # The backup page and "Wznów" serve both apps.
    assert 'id="updateBackup"' not in official
    advanced = tab[tab.index('<details id="updateAdvanced">'):]
    for name in ("checkUpdateSafety", "checkCoordinatorStop", "updateRecoveryStatus", "initializeUpdateJournals",
                 "inspectUpdateHold", "inspectAndroidSessions"):
        assert f'id="{name}"' in advanced
    # A blocked token change must not hide its reason.
    recovery = html[html.index("async function refreshUpdateRecoveryStatus("):html.index("let coordinatorStopCheckInFlight")]
    assert recovery.count("getElementById('updateAdvanced').open=true") == 2
