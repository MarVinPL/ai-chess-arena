"""Background work ships in both apps, behind the person's own switch."""
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest

from remote_worker_gui.android import inject_background as inject

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "remote_worker_gui" / "android"
NS = "{http://schemas.android.com/apk/res/android}"


def test_manifest_gets_service_receiver_and_permissions_once(tmp_path):
    manifest = tmp_path / "AndroidManifest.xml"
    manifest.write_text('<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
                        '<application/></manifest>')
    inject.add_background(manifest)
    inject.add_background(manifest)
    root = ET.parse(manifest).getroot()
    assert sorted(p.get(NS + "name").rsplit(".", 1)[1] for p in root.findall("uses-permission")) == sorted(
        inject.PERMISSIONS)
    [service] = root.findall("application/service")
    assert (service.get(NS + "exported"), service.get(NS + "foregroundServiceType")) == ("false", "specialUse")
    [receiver] = root.findall("application/receiver")
    assert receiver.get(NS + "exported") == "false"


def test_every_android_build_adds_it_and_update_always_asks():
    script = (ANDROID / "build_nord_engine.sh").read_text()
    # After the test-only block, so the official app gets it too.
    condition = script.index('if [[ "${ARENA_TEST_APP_UPDATES:-}" == 1 ]]; then')
    assert script.index("\nfi\n", condition) < script.index("inject_background.py")
    assert "WorkerBackground" not in (ANDROID / "inject_package_installer.py").read_text()
    update = (ANDROID / "WorkerTestUpdate.kt").read_text()
    # HyperOS showed no install window when the app asked to skip it.
    assert "setRequireUserAction" not in update
    assert "UPDATE_PACKAGES_WITHOUT_USER_ACTION" not in inject.PERMISSIONS


def test_update_switches_it_off_and_back_on():
    kotlin = (ANDROID / "WorkerBackground.kt").read_text()
    html = (ROOT / "remote_worker_gui" / "public" / "index.html").read_text()
    assert "fun suspendForUpdate(" in kotlin and "WorkerBackground.reopenAfterUpdate(context)" in kotlin
    assert "suspend_background_for_update" in (ROOT / "remote_worker_gui" / "src-tauri" / "src" / "lib.rs").read_text()
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = html[html.index("const RESUME_KEY"):html.index("document.getElementById('allowBackground').addEventListener")]
    harness = """
const assert=require('node:assert/strict');
const store={},calls=[];
global.localStorage={setItem:(k,v)=>{store[k]=v;},getItem:k=>store[k]??null,removeItem:k=>{delete store[k];}};
global.document={getElementById:()=>({checked:true})};
global.window={arenaBackground:true,__TAURI__:{core:{invoke:async n=>{calls.push(n);}}}};
let phoneWorkerEnabled=true,phonePaired=false,stopped=false,allowed=true;
const stopNewPhoneJobs=()=>{phoneWorkerEnabled=false;};
const panelControlFlag=n=>n==='allowed'?allowed:stopped;
const setBackgroundMode=async on=>{window.arenaBackground=on;};
const checkConnectionFromPanel=async()=>{phonePaired=true;return true;};
const activatePhoneJobPolling=()=>{phoneWorkerEnabled=true;};
""" + script + """
(async()=>{
 await pauseForUpdate();
 assert.equal(phoneWorkerEnabled,false);assert.equal(window.arenaBackground,false);
 assert.deepEqual(calls,['suspend_background_for_update']);
 await resumeAfterUpdate();
 assert.equal(phoneWorkerEnabled,true);assert.equal(window.arenaBackground,true);
 await pauseForUpdate();stopped=true;await resumeAfterUpdate();
 assert.equal(phoneWorkerEnabled,false); // a Stop pressed meanwhile stays
 stopped=false;await resumeAfterUpdate();assert.equal(phoneWorkerEnabled,false); // used once
})().catch(e=>{console.error(e);process.exit(1);});
"""
    subprocess.run(["node", "-e", harness], check=True)


def test_lost_connection_keeps_taking_jobs_and_real_errors_stop():
    """#1039: a phone that slept or lost its network needs no tap to go on."""
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    html = (ROOT / "remote_worker_gui" / "public" / "index.html").read_text()
    script = html[html.index("async function processOnePhoneMove(){"):html.index("function activatePhoneJobPolling(){")]
    harness = """
const assert=require('node:assert/strict');
let phonePaired=true,phoneWorkerEnabled=true,phoneWorkerRunning=false,phoneJobState='',phoneJobError='',answer;
const phoneInferenceStatus={},showComputeStatus=()=>{},refreshPhoneButtons=()=>{};
const connectionSnapshot=()=>({server:'s',workerId:'w'}),connectionIsCurrent=()=>true;
global.document={hidden:true};
let asked=0;
global.window={arenaBackground:true,__TAURI__:{core:{invoke:async()=>{asked++;if(answer instanceof Error)throw answer.message;return {state:answer};}}}};
""" + script + """
(async()=>{
 for(answer of ['arena_unreachable','assignment_lost','expired','arena_unreachable']){
  await processOnePhoneMove();
  assert.equal(phoneWorkerEnabled,true,answer);assert.equal(phoneJobState,answer);
 }
 assert.equal(asked,4);
 answer=new Error('insufficient_memory');await processOnePhoneMove();
 assert.equal(phoneWorkerEnabled,false);assert.match(phoneJobError,/insufficient_memory/);
 await processOnePhoneMove();assert.equal(asked,5);
})().catch(e=>{console.error(e);process.exit(1);});
"""
    subprocess.run(["node", "-e", harness], check=True)


def test_battery_limits_are_shown_only_with_background_work_on():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    html = (ROOT / "remote_worker_gui" / "public" / "index.html").read_text()
    script = html[html.index("async function showBattery("):html.index("document.getElementById('askBattery').addEventListener")]
    harness = """
const assert=require('node:assert/strict');
const nodes={batteryStatus:{},askBattery:{}},calls=[];let free=false;
global.document={getElementById:id=>nodes[id]};
global.window={arenaBackground:false,__TAURI__:{core:{invoke:async(n,a)=>{calls.push([n,a.ask]);return free;}}}};
""" + script + """
(async()=>{
 await showBattery();assert.equal(calls.length,0);assert.ok(nodes.batteryStatus.hidden&&nodes.askBattery.hidden);
 window.arenaBackground=true;await showBattery();
 assert.deepEqual(calls,[['background_battery',false]]);assert.equal(nodes.askBattery.hidden,false);
 free=true;await showBattery(true);assert.deepEqual(calls[1],['background_battery',true]);
 assert.equal(nodes.askBattery.hidden,true);assert.match(nodes.batteryStatus.textContent,/wyłączona/);
})().catch(e=>{console.error(e);process.exit(1);});
"""
    subprocess.run(["node", "-e", harness], check=True)
