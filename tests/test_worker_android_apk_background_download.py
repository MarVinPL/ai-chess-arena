"""Issue #855: APK updates downloaded by the Android system in the background."""
import re
import subprocess
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1] / "remote_worker_gui"
SRC = WORKER / "src-tauri" / "src"
PAGE = WORKER / "public" / "index.html"


def test_native_names_match_the_kotlin_class_and_it_is_packaged():
    kotlin = (WORKER / "android/WorkerApkDownloads.kt").read_text(encoding="utf-8")
    rust = (SRC / "android_apk_system_download.rs").read_text(encoding="utf-8")
    assert "pl.marvin.aichessarena.worker.WorkerApkDownloads" in rust
    called = set(re.findall(r'call_static_method\(class, jni::jni_str!\("(\w+)"\)', rust))
    assert called == {"start", "query", "remove", "file"}
    for name in called:
        assert re.search(rf"@JvmStatic\s+fun {name}\(", kotlin)
    injector = (WORKER / "android/inject_package_installer.py").read_text(encoding="utf-8")
    assert "shutil.copyfile(APK_SOURCE, " in injector
    # The GitHub asset address returns JSON unless a file is asked for.
    assert '"Accept", "application/octet-stream"' in kotlin


def test_both_updaters_use_the_system_download_before_their_own():
    official = (SRC / "android_update_download.rs").read_text(encoding="utf-8")
    stage = official.split("pub(crate) async fn stage_candidate(", 1)[1].split("\n}\n", 1)[0]
    assert stage.index("checked_sources(&candidate, mirror)?") < stage.index("fetch(&AndroidApkDownloads") \
        < stage.index("receive_with_fallback(")
    test_app = (SRC / "android_test_update.rs").read_text(encoding="utf-8")
    assert test_app.index("fetch(&AndroidApkDownloads") < test_app.index("android_update_download::receive_apk(")


def test_page_shows_speed_time_left_and_waiting():
    subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[1],'utf8');
const cut=(from,to)=>{const a=html.indexOf(from),b=html.indexOf(to,a);assert.ok(a>0&&b>a,from);return html.slice(a,b);};
let now=0;const context=vm.createContext({Date:{now:()=>now}});
vm.runInContext(cut('const nordFileSamples={}','function nordFileEta')+cut('function apkDownloadDetail','function updateHistoryTarget'),context);
const detail=(payload,done)=>context.apkDownloadDetail(payload,done,80e6);
assert.match(detail({},0),/liczę czas/);
now=10000;assert.match(detail({waiting:false},20e6),/^, 2\.0 MB\/s, ok\. 1 min\. Możesz przejść/);
assert.equal(detail({waiting:true},20e6),', czekam na sieć.');
assert.equal(context.apkDownloadOpen('Pobieranie anulowane'),true);
assert.equal(context.apkDownloadOpen('Pobieranie trwa dalej w tle. Uruchom je ponownie'),true);
assert.equal(context.apkDownloadOpen('Android nie pobrał APK, kod 403'),false);
""", str(PAGE)], check=True)


def test_page_recognises_the_native_messages():
    rust = (SRC / "android_apk_system_download.rs").read_text(encoding="utf-8")
    messages = re.findall(r'Halt::Stop\("([^"]+)"', rust.split("#[cfg(test)]", 1)[0])
    assert len(messages) == 2
    pattern = re.search(r"apkDownloadOpen\(error\)\{return /(.+?)/\.test", PAGE.read_text(encoding="utf-8")).group(1)
    assert all(re.match(pattern, message) for message in messages)
