"""Issue #949: fallback page with Worker downloads, built only from local copies."""
import base64
import hashlib
import json
import re
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

import server
import worker_release_page as page

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import windows_updater_manifest as updater  # noqa: E402
import worker_release_mirror as mirror  # noqa: E402

GUI = ROOT / "remote_worker_gui"
SETUP = "AI.Chess.Arena.Worker_0.1.8_x64-setup.exe"


def android_row(code, channel, tag):
    return {"version_code": code, "version_name": tag.removeprefix("worker-v"), "channel": channel,
            "release_tag": tag, "asset_name": f"{tag}.apk", "asset_size": 3, "signed_apk_sha256": "ab" * 32}


@pytest.fixture
def copies(tmp_path, monkeypatch):
    rows = [android_row(1014, "Pre-release", "worker-v0.1.13-test.1"), android_row(1015, "Latest", "worker-v0.1.14"),
            android_row(1016, "Latest", "worker-v0.1.15")]
    for row in rows:
        (tmp_path / row["release_tag"]).mkdir()
        (tmp_path / row["release_tag"] / row["asset_name"]).write_bytes(b"apk")
    (tmp_path / mirror.CANDIDATES).write_text("{}")
    # The strict file format has its own tests in test_android_release_feed.py.
    monkeypatch.setattr(page.android_release_feed, "parse_candidates", lambda _raw: rows)
    (tmp_path / "worker-windows-v0.1.8").mkdir()
    (tmp_path / "worker-windows-v0.1.8" / SETUP).write_bytes(b"setup")
    manifest = {"version": "0.1.8", "notes": "Opis", "pub_date": "2026-12-20T00:00:00Z", "platforms": {
        "windows-x86_64": {"signature": "c2ln", "url": updater.download_url("0.1.8")}}}
    (tmp_path / mirror.WINDOWS_MANIFEST).write_text(json.dumps(manifest))
    monkeypatch.setattr(page, "ROOT", tmp_path)
    monkeypatch.delenv(page.TEST_INDEX_ENV, raising=False)
    return SimpleNamespace(root=tmp_path, rows=rows, manifest=manifest)


@pytest.fixture
def get(monkeypatch):
    listener = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=listener.serve_forever)
    thread.start()

    def request(path, **headers):
        try:
            response = urlopen(Request(f"http://127.0.0.1:{listener.server_port}{path}", headers=headers), timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, response.headers, response.read().decode("utf-8")

    yield request
    listener.shutdown()
    thread.join(timeout=5)
    listener.server_close()


def test_page_is_public_and_links_only_to_copies_on_this_server(copies, get):
    status, headers, text = get(page.PAGE)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert re.findall(r'class="get" href="([^"]+)"', text) == [
        f"{page.FILES}releases/worker-v0.1.15/worker-v0.1.15.apk", f"{page.FILES}releases/worker-windows-v0.1.8/{SETUP}"]
    assert "ab" * 32 in text and hashlib.sha256(b"setup").hexdigest() in text
    # An older pre-release would be a downgrade. The private test app is not mentioned at all.
    assert "test.1" not in text and "Nord" not in text and "<script" not in text
    style = base64.b64encode(hashlib.sha256(text.split("<style>")[1].split("</style>")[0].encode()).digest()).decode()
    assert f"style-src 'sha256-{style}'" in headers["Content-Security-Policy"]


def test_newer_prerelease_is_listed_and_incomplete_copy_is_not(copies):
    copies.rows.append(android_row(1017, "Pre-release", "worker-v0.1.16-test.1"))
    assert "worker-v0.1.16-test.1.apk" not in page.render(copies.root)
    (copies.root / "worker-v0.1.16-test.1").mkdir()
    (copies.root / "worker-v0.1.16-test.1" / "worker-v0.1.16-test.1.apk").write_bytes(b"apk")
    assert "worker-v0.1.16-test.1.apk" in page.render(copies.root)


def test_page_still_answers_when_there_are_no_copies(tmp_path, monkeypatch, get):
    monkeypatch.setattr(page, "ROOT", tmp_path)
    status, _, text = get(page.PAGE)
    assert status == 200 and text.count("Brak kopii na serwerze.") == 2
    assert get(page.WINDOWS)[0] == 503


def test_windows_manifest_changes_only_the_file_address(copies, get):
    status, _, text = get(page.WINDOWS)
    expected = json.loads(json.dumps(copies.manifest))
    expected["platforms"]["windows-x86_64"]["url"] = f"{page.FILES}releases/worker-windows-v0.1.8/{SETUP}"
    assert status == 200 and json.loads(text) == expected
    assert updater.FALLBACK_ENDPOINT.endswith(".sslip.io" + page.WINDOWS)


@pytest.mark.parametrize("change", [{"version": "../0.1.8"}, {"version": "0.1.9"}, {"platforms": {}}, {"platforms": {
    "windows-x86_64": {"signature": "c2ln", "url": "https://evil.test/setup.exe"}}}])
def test_unexpected_windows_manifest_is_not_served(copies, get, change):
    (copies.root / mirror.WINDOWS_MANIFEST).write_text(json.dumps(copies.manifest | change))
    assert get(page.WINDOWS)[0] == 503
    assert SETUP not in get(page.PAGE)[2]


def test_test_app_address_is_shown_only_to_an_administrator(copies, get, monkeypatch):
    index = json.loads((GUI / "src-tauri/tests/qwen4_test_index.json").read_text(encoding="utf-8"))
    url = f"{page.FILES}qwen4-test/abc/worker-qwen4-test-2000002.apk"
    file = index["apps"][page.TEST_APP]["prerelease"]["files"][0]
    file["url"] = url
    path = copies.root / "index.json"
    path.write_text(json.dumps(index))
    monkeypatch.setenv(page.TEST_INDEX_ENV, str(path))

    anonymous = get(page.PAGE)[2]
    assert "qwen4-test" not in anonymous and 'href="/login"' in anonymous
    monkeypatch.setattr(server.arena_auth, "session_user", lambda cookie: "arena" if cookie == "ok=1" else None)
    assert url in get(page.PAGE, Cookie="ok=1")[2]

    roles = {"a=1": "ADMIN", "o=1": "OPERATOR", "v=1": "VIEWER"}
    monkeypatch.setattr(server, "ARENA_AUTH_V2", SimpleNamespace(principal=lambda cookie: (
        SimpleNamespace(role=SimpleNamespace(value=roles[cookie])) if cookie in roles else None)))
    assert [url in get(page.PAGE, Cookie=cookie)[2] for cookie in ("a=1", "o=1", "v=1", "ok=1")] == [True, False, False, False]

    file["url"] = "https://evil.test/qwen4-test/abc/worker-qwen4-test-2000002.apk"
    path.write_text(json.dumps(index))
    assert "evil.test" not in page.render(copies.root, admin=True)


def test_no_other_address_is_opened(copies, get):
    assert get(page.PAGE + "/x")[0] == 401
    assert get(page.PAGE + "/android-candidates.json")[0] == 401


def test_app_opens_one_fixed_page_and_only_after_a_failure():
    lib = (GUI / "src-tauri/src/lib.rs").read_text(encoding="utf-8")
    assert f'UPDATE_PAGE: &str = "https://arena.148-113-182-137.sslip.io{page.PAGE}"' in lib
    assert "fn open_update_page() -> Result<(), String>" in lib
    test_app = (GUI / "src-tauri/src/android_test_update.rs").read_text(encoding="utf-8")
    assert "NOT_FOUND" not in test_app  # a missing index is an error, not "up to date"
    subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[1],'utf8');
assert.match(html,/<div id="updateBackup"[^>]* hidden>/);
const a=html.indexOf('const failedUpdateSources'),b=html.indexOf('let checkingUpdate=false',a);assert.ok(a>0&&b>a);
const ids={},get=id=>ids[id]??={hidden:true,textContent:'',addEventListener(_k,f){this.click=f;}};
const calls=[];let fail=false;
const context=vm.createContext({document:{getElementById:get},window:{__TAURI__:{core:{invoke:async(...args)=>{calls.push(args);if(fail)throw 'x';}}}}});
vm.runInContext(html.slice(a,b),context);
(async()=>{
 const box=get('updateBackup');
 context.updateSourceFailed('test',true);context.updateSourceFailed('official',true);assert.equal(box.hidden,false);
 context.updateSourceFailed('official',false);assert.equal(box.hidden,false);
 context.updateSourceFailed('test',false);assert.equal(box.hidden,true);
 await get('openUpdateBackup').click();
 assert.deepEqual(calls,[['open_update_page']]);assert.equal(get('updateBackupState').textContent,'');
 fail=true;await get('openUpdateBackup').click();assert.match(get('updateBackupState').textContent,/\/aktualizacje$/);
})().catch(error=>{console.error(error);process.exit(1);});
""", str(GUI / "public/index.html")], check=True, timeout=30)
