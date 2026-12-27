"""#487: notification center of the Android Worker (static contract and page behavior)."""
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"
PAGE = ROOT / "public" / "index.html"
HTML = PAGE.read_text()
SRC = ROOT / "src-tauri" / "src"
LIB = (SRC / "lib.rs").read_text()
CORE = (SRC / "worker_notifications.rs").read_text()
START = "// Issue #487: local notification center."


def rust_body(signature):
    body = LIB[LIB.index(signature):]
    return body[:body.index("\n}\n")]


def page_script():
    start = HTML.index(START)
    return HTML[start:HTML.index("</script>", start)]


def test_every_native_kind_has_a_polish_text():
    kinds = re.search(r"enum Kind \{(.*?)\n\}", CORE, re.S)[1]
    names = re.findall(r"^    ([A-Z]\w+),$", kinds, re.M)
    snake = {re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower() for name in names}
    table = HTML[HTML.index("const notificationTexts={"):HTML.index("const notificationPlaces=")]
    assert snake == set(re.findall(r"^ (\w+):\[", table, re.M))


def test_the_center_neither_uses_the_network_nor_controls_the_worker():
    script = page_script()
    for forbidden in ("innerHTML", "localStorage", "fetch(", "setInterval"):
        assert forbidden not in script
    assert set(re.findall(r"'(\w*worker_notifications\w*)'", script)) == {
        "worker_notifications", "mark_worker_notifications_read",
        "mute_worker_notifications", "clear_worker_notifications"}
    core = CORE[:CORE.index("#[cfg(test)]\nmod tests")]
    for forbidden in ("reqwest::Client", "client_builder", "get_password", "android_update_install_journal",
                      "android_native_stop_outbox", "android_supervisor"):
        assert forbidden not in core


def test_entries_are_made_after_the_outcome_is_known():
    step = rust_body("async fn execute_phone_inference_once(")
    assert step.index("execute_phone_inference_step(") < step.index("worker_notifications::job_step(")
    poll = rust_body("async fn poll_my_inference_job(")
    assert poll.index("get_password(") < poll.index("worker_notifications::connection(")
    model = rust_body("async fn download_phone_model(")
    assert model.index("drop(verify_scope)") < model.index("Kind::ModelVerified")


def test_page_counts_filters_mutes_and_clears():
    subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[1],'utf8');
const a=html.indexOf(process.argv[2]),b=html.indexOf('</script>',a);assert.ok(a>0&&b>a);
class El{constructor(){this.children=[];this.dataset={};this.attrs={};this.textContent='';this.value='';this.listeners={};}
 append(...c){this.children.push(...c);}replaceChildren(...c){this.children=c;}focus(){this.focused=true;}
 setAttribute(k,v){this.attrs[k]=v;}addEventListener(k,f){this.listeners[k]=f;}}
const ids=new Map(),get=id=>{if(!ids.has(id))ids.set(id,new El());return ids.get(id);};
for(const id of ['openNotifications','notificationCenter'])get(id).hidden=true;
const boxes=['connection','jobs','models','updates'].map(c=>{const e=new El();e.dataset.category=c;e.checked=true;return e;});
const entry=(id,kind,category,severity,extra={})=>({id,kind,category,severity,at_ms:1798000000000,count:1,read:false,bytes:null,version_code:null,...extra});
let state={state:'ok',revision:3,truncated:false,muted:{connection:false,jobs:false,models:false,updates:false},entries:[
 entry('1','connection_lost','connection','warning',{count:3}),entry('2','model_verified','models','info',{bytes:105e6}),
 entry('3','update_installed','updates','info',{read:true,version_code:1020}),entry('4','evil','jobs','error')]};
let worker='worker_01',broken='',hold=null,changed;
const calls=[];
const invoke=async(name,args)=>{calls.push([name,args]);
 if(name==='worker_notifications'){if(hold)await hold;if(broken)throw broken;return structuredClone(state);}
 if(name==='clear_worker_notifications'){broken='';state.entries=[];state.revision=0;return;}
 if(args.revision!==state.revision)throw 'Lista powiadomień zmieniła się, odczytaj ją ponownie';
 state.revision++;
 if(name==='mute_worker_notifications')state.muted[args.category]=args.muted;
 else for(const e of state.entries)if(args.ids.includes(e.id))e.read=true;};
const context=vm.createContext({phoneSupported:false,console,
 connectionSnapshot:()=>({server:'https://arena.test',workerId:worker}),connectionIsCurrent:s=>s.workerId===worker,
 window:{__TAURI__:{core:{invoke},event:{listen:(n,f)=>{assert.equal(n,'worker-notifications-changed');changed=f;}}}},
 document:{hidden:false,getElementById:get,createElement:()=>new El(),querySelectorAll:()=>boxes,addEventListener(){}}});
const tick=()=>new Promise(r=>setImmediate(r));
const texts=()=>get('notificationList').children.map(li=>li.children[0].textContent);
(async()=>{
 vm.runInContext(html.slice(a,b),context);await tick();
 assert.equal(get('openNotifications').hidden,false);assert.equal(get('notificationCount').textContent,'2');
 assert.deepEqual(texts(),['Ostrzeżenie. Brak połączenia z Areną (3 razy)','Model pobrany i sprawdzony','Aktualizacja zainstalowana']);
 assert.match(get('notificationList').children[1].children[1].textContent,/105 MB/);
 get('openNotifications').listeners.click();await tick();
 assert.equal(get('notificationCenter').hidden,false);assert.equal(get('openNotifications').attrs['aria-expanded'],'true');
 // Only what the filter shows becomes read.
 get('notificationFilter').value='models';get('notificationFilter').listeners.change();
 assert.equal(texts().length,1);await get('notificationsRead').listeners.click();
 assert.deepEqual(calls.at(-2)[1].ids,['2']);assert.equal(get('notificationCount').textContent,'1');
 get('notificationFilter').value='';
 // A newer entry behind the screen: refused, reread, still new.
 state.revision++;await get('notificationsRead').listeners.click();
 assert.match(get('notificationState').textContent,/zmieniła się/);assert.equal(get('notificationCount').textContent,'1');
 boxes[0].checked=false;await get('notificationCategories').listeners.change({target:boxes[0]});
 assert.equal(get('notificationCount').hidden,true);assert.equal(texts().length,2);assert.equal(boxes[0].checked,false);
 // An answer for the previous Worker never lands on the screen.
 let release;hold=new Promise(r=>release=r);state.entries=[entry('9','model_failed','models','error')];
 changed();worker='worker_02';release();await tick();await tick();assert.equal(texts().length,2);hold=null;
 broken='Historia powiadomień jest niedostępna';await context.refreshNotifications();
 assert.equal(get('notificationState').textContent,broken);assert.equal(texts().length,0);
 const before=calls.length;get('notificationsClear').listeners.click();assert.equal(calls.length,before,'first tap only asks');
 get('notificationsClear').listeners.blur();get('notificationsClear').listeners.click();assert.equal(calls.length,before);
 await get('notificationsClear').listeners.click();assert.equal(calls[before][0],'clear_worker_notifications');
 assert.equal(get('notificationState').textContent,'Brak powiadomień.');
 state={state:'unsupported'};await context.refreshNotifications();assert.equal(get('openNotifications').hidden,true);
})().catch(e=>{console.error(e);process.exit(1);});
""", str(PAGE), START], check=True, timeout=30)
