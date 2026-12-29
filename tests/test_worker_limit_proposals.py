"""Limits proposed from the panel (#912): a suggestion that only the phone can apply."""
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess

import pytest

import server
import worker_limit_admin as wla
import worker_limit_proposals as wlp
from remote_worker_tokens import WorkerTokenStore
from tests.test_worker_labels import registry
from tests.test_arena_auth_v2_http import (  # noqa: F401  (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)

ROOT = Path(__file__).resolve().parents[1]
W, OTHER = "phone-worker-01", "phone-worker-02"
DISK = {"disk_reserve_bytes": {"state": "configured", "value": 5_000_000_000}}
THREADS = {"max_threads": {"state": "not_configured"}}


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "w.sqlite3"
    tokens = WorkerTokenStore(db)
    return wlp.WorkerLimitProposals(db), tokens.issue(W), tokens.issue(OTHER), db


def shown(db):
    return {item["worker_id"]: item for item in wlp.read_proposals(db)["proposals"]}


def test_proposal_waits_until_the_phone_answers(env):
    proposals, token, other, db = env
    assert proposals.poll(W, machine_token=token) == {"state": "none"}
    sent = proposals.propose(W, DISK, actor="arena")
    assert shown(db)[W]["state"] == "pending" and shown(db)[W]["delivered_at"] is None
    assert proposals.poll(OTHER, machine_token=other) == {"state": "none"}
    for _ in range(2):  # collecting it is not applying it
        assert proposals.poll(W, machine_token=token) == {
            "state": "proposal", "proposal_id": sent["proposal_id"], "limits": DISK}
    assert shown(db)[W]["state"] == "pending" and shown(db)[W]["delivered_at"] is not None
    with pytest.raises(ValueError):
        proposals.report(OTHER, sent["proposal_id"], "applied", machine_token=other)
    for _ in range(2):  # a lost reply may be repeated
        assert proposals.report(W, sent["proposal_id"], "applied", machine_token=token) == {"state": "recorded"}
    with pytest.raises(ValueError):
        proposals.report(W, sent["proposal_id"], "rejected", machine_token=token)
    assert proposals.poll(W, machine_token=token) == {"state": "none"}
    assert shown(db)[W]["state"] == "applied"


def test_old_answer_does_not_settle_a_newer_proposal(env):
    proposals, token, _, db = env
    first = proposals.propose(W, DISK, actor="arena")["proposal_id"]
    second = proposals.propose(W, THREADS, actor="arena")["proposal_id"]
    with pytest.raises(ValueError):
        proposals.report(W, first, "applied", machine_token=token)
    assert proposals.poll(W, machine_token=token)["proposal_id"] == second
    assert proposals.withdraw(W) == {"state": "withdrawn"}
    assert proposals.poll(W, machine_token=token) == {"state": "none"}
    with pytest.raises(ValueError):
        proposals.report(W, second, "applied", machine_token=token)
    with pytest.raises(wlp.ProposalRefused, match="nothing_pending"):
        proposals.withdraw(W)
    assert shown(db)[W]["state"] == "withdrawn"


def test_wrong_token_reads_and_changes_nothing(env):
    proposals, _, other, db = env
    sent = proposals.propose(W, DISK, actor="arena")["proposal_id"]
    with pytest.raises(PermissionError):
        proposals.poll(W, machine_token=other)
    with pytest.raises(PermissionError):
        proposals.report(W, sent, "applied", machine_token=other)
    assert shown(db)[W]["state"] == "pending" and shown(db)[W]["delivered_at"] is None


@pytest.mark.parametrize("limits", [
    None, [], {}, {"cpu": {"state": "not_configured"}}, {"max_threads": 4}, {"max_threads": {"state": "unknown"}},
    {"max_threads": {"state": "not_configured", "value": 1}}, {"max_threads": {"state": "configured"}},
    {"max_threads": {"state": "configured", "value": 0}}, {"max_threads": {"state": "configured", "value": True}},
    {"max_threads": {"state": "configured", "value": 2.0}}, {"max_threads": {"state": "configured", "value": "2"}},
    {"min_battery_percent": {"state": "configured", "value": 101}},
    {"max_thermal_status": {"state": "configured", "value": 7}},
    {"disk_reserve_bytes": {"state": "configured", "value": 2**53}},
    {"require_charging": {"state": "configured", "value": 1}},
    {**DISK, "local_monitoring": True},
])
def test_only_known_limits_in_range(env, limits):
    proposals, _, _, db = env
    with pytest.raises(ValueError):
        proposals.propose(W, limits, actor="arena")
    assert shown(db) == {}


def test_all_eight_limits_match_the_phone_and_fit_one_request():
    rust = (ROOT / "remote_worker_gui/src-tauri/src/android_resource_preferences.rs").read_text()
    keys = re.findall(r'"(\w+)"', rust.split("const LIMIT_KEYS", 1)[1].split("];", 1)[0])
    assert keys == list(wlp.RANGES)
    page = (ROOT / "remote_worker_gui/public/index.html").read_text()
    panel = (ROOT / "web/js/worker-limits.js").read_text()
    phone = page.split("const preferenceDefinitions=[", 1)[1].split("];", 1)[0]
    assert re.findall(r"\['(\w+)'", phone) == keys
    assert re.findall(r"\['(\w+)'", panel.split("var LIMITS = [", 1)[1].split("];", 1)[0]) == keys
    full = {key: {"state": "configured", "value": True if bounds is None else bounds[1]}
            for key, bounds in wlp.RANGES.items()}
    assert wlp.checked_limits(full) == full
    assert len(json.dumps({"worker_id": "w" * 96, "limits": full})) < 2048


@pytest.fixture
def store_db(monkeypatch, env):
    monkeypatch.setattr(server, "DB", env[3])
    return env[3]


def test_admin_proposes_reads_and_withdraws(http, store_db):  # noqa: F811
    cookie, csrf, _ = login(http, "arena")
    status, raw, _ = call(http, wla.PROPOSE_PATH, "POST", {"worker_id": W, "limits": DISK}, cookie=cookie, csrf=csrf)
    assert status == 200 and json.loads(raw)["state"] == "pending"
    item = registry(store_db, wla.LIST_PATH)["proposals"][0]
    assert (item["worker_id"], item["limits"], item["actor"]) == (W, DISK, "arena")
    for expected in (200, 409):
        assert call(http, wla.WITHDRAW_PATH, "POST", {"worker_id": W}, cookie=cookie, csrf=csrf)[0] == expected


@pytest.mark.parametrize("path,payload", [
    (wla.PROPOSE_PATH, {"worker_id": W, "limits": DISK}), (wla.WITHDRAW_PATH, {"worker_id": W})])
def test_only_admin_with_csrf(http, store_db, path, payload):  # noqa: F811
    wlp.WorkerLimitProposals(store_db).propose(W, THREADS, actor="arena")
    before = shown(store_db)
    assert call(http, path, "POST", payload)[0] == 401
    for user in ("op", "view"):
        cookie, csrf, _ = login(http, user)
        assert call(http, path, "POST", payload, cookie=cookie, csrf=csrf)[0] == 403
    cookie, csrf, _ = login(http, "arena")
    assert call(http, path, "POST", payload, cookie=cookie)[0] == 403
    assert shown(store_db) == before


@pytest.mark.parametrize("payload,code", [
    ({"worker_id": W}, 400), ({"worker_id": W, "limits": {}}, 400), ({"worker_id": "bad id!", "limits": DISK}, 400),
    ({"worker_id": W, "limits": DISK, "apply": True}, 400), ({"worker_id": "unknown-worker-99", "limits": DISK}, 404)])
def test_invalid_payloads(http, store_db, payload, code):  # noqa: F811
    cookie, csrf, _ = login(http, "arena")
    assert call(http, wla.PROPOSE_PATH, "POST", payload, cookie=cookie, csrf=csrf)[0] == code
    assert shown(store_db) == {}


def test_reading_before_the_first_proposal_creates_no_table(env):
    db = env[3]
    assert shown(db) == {}
    with sqlite3.connect(db) as connection:
        assert not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='worker_limit_proposals'").fetchone()


SCRIPT = r'''
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[2],'utf8');
const a=html.indexOf('const preferenceDefinitions='),b=html.indexOf('function checkedPreferenceRecord(',a);
const d=html.indexOf('function checkedLimitProposal('),e=html.indexOf('async function setupLocalResourceMonitoring(',d);
assert.ok(a>0&&b>a&&d>b&&e>d);
const unknown={state:'unknown'},set=value=>({state:'configured',value});
function app(inbox){
 const nodes={},calls=[];
 const node=id=>nodes[id]??={id,value:'',hidden:false,textContent:'',items:[],on:{},
  addEventListener(name,fn){this.on[name]=fn;},replaceChildren(...items){this.items=items.map(x=>x.textContent);}};
 node('server').value='https://arena.test';node('workerId').value='phone-worker-01';
 const c={calls,inbox,node,fail:{},saveWorks:true,setInterval(){},
  document:{hidden:false,getElementById:node,addEventListener(){},createElement:()=>({})},
  connectionSnapshot:()=>({server:node('server').value,workerId:node('workerId').value}),
  connectionIsCurrent:s=>s.workerId===node('workerId').value};
 vm.createContext(c);vm.runInContext(html.slice(a,b)+html.slice(d,e),c);
 const limits={};
 for(const key of vm.runInContext('preferenceDefinitions.map(x=>x[0])',c))limits[key]=unknown;
 c.record={desired:{local_monitoring:true,limits}};
 c.ui=c.setupLimitProposal(async(name,args)=>{
  calls.push([name,args]);
  if(c.fail[name])throw 'offline';
  return name==='poll_limit_proposal'?c.inbox:undefined;
 },{record:()=>c.record,busy:()=>false,save:async next=>{calls.push(['save',next]);if(c.saveWorks)c.record={desired:{local_monitoring:true,limits:next}};else c.record=null;}});
 c.click=async id=>{node(id).on.click();for(let i=0;i<20;i++)await new Promise(r=>setImmediate(r));};
 c.names=()=>calls.map(x=>x[0]);
 return c;
}
const id='a'.repeat(32),offer={state:'proposal',proposal_id:id,limits:{disk_reserve_bytes:set(5500000000),require_charging:set(true),max_threads:{state:'not_configured'}}};
(async()=>{
 let c=app(offer);await c.ui.poll();
 // Shown, not saved; a limit that already works that way is no difference.
 assert.deepEqual(c.names(),['poll_limit_proposal']);
 assert.equal(c.node('limitProposal').hidden,false);assert.equal(c.node('limitProposalNotice').hidden,false);
 assert.deepEqual([...c.node('limitProposalChanges').items],['Rezerwa dysku: teraz domyślnie (3 GB) → po zmianie 5,5 GB','Wymagane ładowanie: teraz bez limitu → po zmianie tak']);
 await c.click('applyLimitProposal');
 assert.deepEqual(c.names(),['poll_limit_proposal','save','report_limit_proposal']);
 assert.equal(c.record.desired.limits.disk_reserve_bytes.value,5500000000);
 assert.equal(c.record.desired.limits.ram_reserve_bytes.state,'unknown'); // not named: untouched
 assert.deepEqual({...c.calls[2][1]},{server:'https://arena.test',workerId:'phone-worker-01',proposalId:id,applied:true});
 assert.equal(c.node('limitProposal').hidden,true);assert.match(c.node('limitProposalStatus').textContent,/Zapisano limity/);

 // Rejected: reported, never saved. An undelivered answer keeps the proposal on screen.
 c=app(offer);await c.ui.poll();c.fail.report_limit_proposal=true;await c.click('rejectLimitProposal');
 assert.equal(c.node('limitProposal').hidden,false);c.fail={};await c.click('rejectLimitProposal');
 assert.equal(c.calls.at(-1)[1].applied,false);assert.ok(!c.names().includes('save'));assert.equal(c.node('limitProposal').hidden,true);

 // Saved but the report was lost: the next poll reports it without another save.
 c=app(offer);await c.ui.poll();c.fail.report_limit_proposal=true;await c.click('applyLimitProposal');
 assert.equal(c.node('limitProposal').hidden,false);assert.equal(c.node('applyLimitProposal').hidden,true);
 c.fail={};await c.ui.poll();
 assert.equal(c.calls.at(-1)[1].applied,true);assert.equal(c.names().filter(x=>x==='save').length,1);assert.equal(c.node('limitProposal').hidden,true);

 // A failed save is not reported as applied.
 c=app(offer);await c.ui.poll();c.saveWorks=false;await c.click('applyLimitProposal');
 assert.ok(!c.names().includes('report_limit_proposal'));assert.match(c.node('limitProposalStatus').textContent,/Nie zapisano/);
 assert.equal(c.node('applyLimitProposal').disabled,true);

 // Withdrawn, malformed, another Worker, an older Arena: nothing to apply.
 c=app(offer);await c.ui.poll();c.inbox={state:'none'};await c.ui.poll();assert.equal(c.node('limitProposal').hidden,true);
 for(const limits of [{},{cpu:set(1)},{max_threads:set(0)},{require_charging:set('tak')},{max_threads:unknown}]){
  c=app({...offer,limits});await c.ui.poll();assert.equal(c.node('limitProposal').hidden,true);}
 c=app(offer);await c.ui.poll();c.node('workerId').value='phone-worker-02';c.node('workerId').on.input();assert.equal(c.node('limitProposal').hidden,true);
 c=app(offer);c.fail.poll_limit_proposal=true;await c.ui.poll();assert.equal(c.node('limitProposal').hidden,true);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_phone_saves_only_after_apply(tmp_path):
    script = tmp_path / "proposal.cjs"
    script.write_text(SCRIPT, encoding="utf-8")
    result = subprocess.run(["node", str(script), str(ROOT / "remote_worker_gui/public/index.html")],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
