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
