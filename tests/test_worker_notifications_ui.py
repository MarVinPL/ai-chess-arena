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
    step = rust_body("async fn run_phone_step(")
    assert step.index("execute_phone_inference_step(") < step.index("worker_notifications::job_step(")
    poll = rust_body("async fn poll_my_inference_job(")
    assert poll.index("get_password(") < poll.index("worker_notifications::connection(")
    model = rust_body("async fn download_phone_model(")
    assert model.index("drop(verify_scope)") < model.index("Kind::ModelVerified")


def test_the_qwen4_pack_download_is_recorded_for_a_known_worker_only():
    body = rust_body("async fn nord_experiment_download(")
    # Refused before it began, or nothing left to download: no entry.
    assert body.index("android_nord_pack::acquire()?") < body.index("android_nord_pack::is_complete(") \
        < body.index("Kind::PackTransferStarted") < body.index("download_with_system(") \
        < body.index("Kind::pack_outcome(&result)")
    # The history belongs to an identity whose token is on this phone.
    assert body.index("get_password(") < body.index("worker_notifications::note(")


def test_android_alerts_are_fixed_texts_with_separate_switches():
    kotlin = (ROOT / "android" / "WorkerAlerts.kt").read_text()
    bridge = (SRC / "android_alerts.rs").read_text()
    keys = set(re.findall(r'^        [A-Z]+\("(\w+)", \d+,', kotlin, re.M))
    assert keys == {"connection", "jobs", "updates"}
    assert keys == set(re.findall(r'data-alert="(\w+)"', HTML)) == set(re.findall(r'Ok\("(\w+)"\)', bridge))
    # Only a key crosses the bridge, so no error text, address or token can be shown.
    assert "fun show(context: Context, key: String): Boolean" in kotlin
    show = kotlin[kotlin.index("fun show("):]
    assert show.index("if (onScreen") < show.index("manager.notify(")
    ids = re.findall(r'", (93\d\d), "', kotlin)
    assert len(set(ids)) == 3
    for other in ("WorkerPush.kt", "WorkerBackground.kt"):
        assert not set(ids) & set(re.findall(r"\b93\d\d\b", (ROOT / "android" / other).read_text()))
    assert "ALERTS_SOURCE.name" in (ROOT / "android" / "inject_package_installer.py").read_text()


def test_an_unfinished_update_keeps_reminding_until_installed_or_switched_off():
    """#1060: closing Android's window or swiping the notification away must not lose the update."""
    android = ROOT / "android"
    kotlin = (android / "WorkerUpdateReminder.kt").read_text()
    receiver = (android / "WorkerInstallStatusReceiver.kt").read_text()
    alerts = (android / "WorkerAlerts.kt").read_text()
    show = kotlin[kotlin.index("fun show("):kotlin.index("fun hide(")]
    # Installed, on screen, switched off or refused by Android: nothing is shown.
    assert show.index("return finish(context)") < show.index("WorkerAlerts.onScreen") \
        < show.index("!WorkerAlerts.updatesEnabled(context)") < show.index("manager.notify(")
    assert ".setDeleteIntent(" in show and "setAutoCancel" not in show
    assert receiver.index("ACTION_DISMISSED) return WorkerUpdateReminder.show(context, false)") \
        < receiver.index("WorkerUpdateReminder.onStatus(context, session, status, confirmation)")
    stopped = alerts[alerts.index("onActivityStopped"):alerts.index("onActivityCreated")]
    assert stopped.index("onScreen = false") < stopped.index("WorkerUpdateReminder.show(")
    replaced = (android / "WorkerBackground.kt").read_text().split("class WorkerUpdatedReceiver", 1)[1]
    assert replaced.index("WorkerUpdateReminder.finish(context)") < replaced.index("WorkerBackground.reopen(")
    # It only opens windows; installing and the journals stay with the updater.
    for forbidden in ("createSession", ".commit(pending", "abandonSession", "worker_update_journals"):
        assert forbidden not in kotlin
    number = re.search(r"NOTIFICATION_ID = (93\d\d)", kotlin)[1]
    for other in ("WorkerPush.kt", "WorkerBackground.kt", "WorkerAlerts.kt"):
        assert number not in (android / other).read_text()
    injector = (android / "inject_package_installer.py").read_text()
    assert "REMINDER_SOURCE.name" in injector
    assert 'A + "name": opener, A + "exported": "false"' in injector


def test_the_test_app_tells_about_a_checked_update_before_installing():
    source = (SRC / "android_test_update.rs").read_text()
    assert source.index("APK ma inną wersję niż indeks") < source.index("android_alerts::show(") \
        < source.index('jni_str!("install")')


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
const alertBoxes=['jobs','connection','updates'].map(c=>{const e=new El();e.dataset.alert=c;e.checked=true;return e;});
const opened=[];
let alerts={state:'ok',allowed:true,on:{jobs:true,connection:true,updates:true}},alertCalls=[],alertError='';
get('androidAlerts').hidden=true;
const invoke=async(name,args)=>{
 if(name==='worker_alerts'){alertCalls.push({...args});if(alertError&&Object.keys(args).length)throw alertError;if(args.category)alerts.on[args.category]=args.on;return structuredClone(alerts);}
 if(name==='open_worker_alert_settings'){alertCalls.push(name);return;}
 calls.push([name,args]);
 if(name==='worker_notifications'){if(hold)await hold;if(broken)throw broken;return structuredClone(state);}
 if(name==='clear_worker_notifications'){broken='';state.entries=[];state.revision=0;return;}
 if(args.revision!==state.revision)throw 'Lista powiadomień zmieniła się, odczytaj ją ponownie';
 state.revision++;
 if(name==='mute_worker_notifications')state.muted[args.category]=args.muted;
 else for(const e of state.entries)if(args.ids.includes(e.id))e.read=true;};
const context=vm.createContext({phoneSupported:false,reconcileInstalledApkAtStartup:async()=>{opened.push('reconcile');},console,
 connectionSnapshot:()=>({server:'https://arena.test',workerId:worker}),connectionIsCurrent:s=>s.workerId===worker,
 window:{__TAURI__:{core:{invoke},event:{listen:(n,f)=>{assert.equal(n,'worker-notifications-changed');changed=f;}}}},
 document:{hidden:false,getElementById:get,createElement:()=>new El(),querySelector:s=>({click(){opened.push(s);}}),querySelectorAll:s=>s.startsWith('#androidAlerts')?alertBoxes:boxes,addEventListener(){}}});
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
 // Android notifications: separate switches, a refusal is explained, an error keeps the real state.
 assert.equal(get('androidAlerts').hidden,false);assert.equal(get('androidAlertsAllow').hidden,true);
 alertBoxes[1].checked=false;await get('androidAlerts').listeners.change({target:alertBoxes[1]});
 assert.deepEqual(alertCalls.at(-1),{category:'connection',on:false,ask:false});
 assert.deepEqual(alertBoxes.map(b=>b.checked),[true,false,true]);assert.equal(boxes[1].checked,true);
 alerts.allowed=false;await context.refreshAlerts();assert.equal(get('androidAlertsAllow').hidden,false);
 assert.match(get('androidAlertsState').textContent,/Android blokuje/);
 await get('androidAlertsAllow').listeners.click();assert.deepEqual(alertCalls.at(-1),{ask:true});
 await get('androidAlertsSettings').listeners.click();assert.equal(alertCalls.at(-1),'open_worker_alert_settings');
 // #1060: a tap on the unfinished update leads to its section once, also when another question overtakes this one.
 alerts.open_updates=true;const first=context.refreshAlerts();alerts.open_updates=false;await context.refreshAlerts();await first;
 assert.deepEqual(opened,['[data-tab-link="updates"]','reconcile']);
 alertError='Android nie zmienił ustawień powiadomień';alertBoxes[1].checked=true;
 await get('androidAlerts').listeners.change({target:alertBoxes[1]});
 assert.equal(alertBoxes[1].checked,false);assert.equal(get('androidAlertsState').textContent,alertError);
 state={state:'unsupported'};await context.refreshNotifications();assert.equal(get('openNotifications').hidden,true);
})().catch(e=>{console.error(e);process.exit(1);});
""", str(PAGE), START], check=True, timeout=30)
