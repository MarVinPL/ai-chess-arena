"""#864: engine choice in the Android Worker (static contract and page behavior)."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"
PAGE = ROOT / "public" / "index.html"
HTML = PAGE.read_text()
LIB = (ROOT / "src-tauri" / "src" / "lib.rs").read_text()


def rust_body(signature):
    body = LIB[LIB.index(signature):]
    return body[:body.index("\n}\n")]


def test_choice_refuses_while_another_local_operation_runs():
    body = rust_body("fn set_worker_engine_enabled(")
    assert body.index("acquire_local_operation()?") < body.index("set_enabled(&idle")
    assert "list_worker_engines, set_worker_engine_enabled," in LIB
    assert "nord_engine_set_enabled" not in LIB + HTML


def test_nord_test_and_arena_jobs_share_one_permit():
    body = rust_body("async fn nord_experiment_test(")
    assert body.index("acquire_local_operation()?") < body.index("spawn_blocking")
    assert body.index("let _operation = operation;") < body.index("run_local_test(")


def test_disabled_llama_only_stops_new_readiness():
    body = rust_body("async fn execute_phone_inference_step(")
    gate = body.index("llama_enabled_in(")
    # STOP recovery and an already assigned job come first and are not gated.
    # #869: the first check picks nord readiness (llama.cpp off), the second
    # refuses any readiness with every engine off.
    assert body.count("llama_enabled_in(") == 2
    assert body.index("drain_pending(") < body.index("android_native_executor::run(") < gate
    assert body.index("android_nord_executor::run(") < gate
    assert gate < body.index("announce_phone_ready(")
    nord = body.index('Some("nord")')
    assert gate < nord < body.index('"engine_disabled"', nord)


def test_engines_have_their_own_section():
    assert HTML.index('id="workerEngines"') < HTML.index('id="nordExperiment"') < HTML.index('id="nativeDiagnostics"')
    script = HTML[HTML.index("// Issue #864: packaged engines"):HTML.index("void refreshEngines();\n</script>")]
    for forbidden in ("innerHTML", "localStorage", "fetch("):
        assert forbidden not in script


def test_page_shows_state_and_restores_a_refused_choice():
    subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[1],'utf8');
const a=html.indexOf("const engineNames="),b=html.indexOf('</script>',a);assert.ok(a>0&&b>a);
class El{constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.attrs={};this.textContent='';this.listeners={};}
 append(...c){this.children.push(...c);}replaceChildren(...c){this.children=c;}
 setAttribute(k,v){this.attrs[k]=v;}addEventListener(k,f){this.listeners[k]=f;}focus(){this.focused=true;}}
const ids=new Map(),get=id=>{if(!ids.has(id))ids.set(id,new El('div'));return ids.get(id);};
get('workerEngines').hidden=true;
const engine=(id,enabled,state,plays)=>({id,enabled,state,plays_arena:plays,models:'M',source_commit:'0123456789'});
let native=[engine('llama.cpp',true,'ready',true),engine('nord',false,'disabled',false),engine('evil',true,'ready',true)],refuse=false;
const calls=[];
const invoke=async(name,args)=>{calls.push(name);if(name==='list_worker_engines')return native;
 assert.equal(name,'set_worker_engine_enabled');if(refuse)throw 'Inna lokalna operacja Workera jest w toku';
 native=native.map(e=>e.id===args.id?{...e,enabled:args.enabled,state:args.enabled?'no_model':'disabled'}:e);};
const toggles=()=>get('workerEngineList').children.map(li=>li.children[0].children[0]);
const context=vm.createContext({window:{__TAURI__:{core:{invoke}}},nordRefresh(){},document:{getElementById:get,
 createElement:t=>new El(t),querySelector:s=>toggles().find(t=>s.includes('"'+t.dataset.engine+'"'))}});
const tick=()=>new Promise(r=>setImmediate(r));
(async()=>{
 vm.runInContext(html.slice(a,b),context);await tick();
 assert.equal(get('workerEngines').hidden,false);
 assert.deepEqual(toggles().map(t=>[t.dataset.engine,t.checked]),[['llama.cpp',true],['nord',false]]);
 const change=get('workerEngineList').listeners.change;
 let t=toggles()[1];t.checked=true;await change({target:t});
 assert.equal(toggles()[1].checked,true);assert.match(get('workerEngineFeedback').textContent,/włączony/);
 refuse=true;t=toggles()[0];t.checked=false;await change({target:t});
 assert.equal(toggles()[0].checked,true);assert.match(get('workerEngineFeedback').textContent,/Nie zmieniono.*w toku/);
 refuse=false;t=toggles()[0];t.checked=false;await change({target:t});
 assert.equal(toggles()[0].checked,false);assert.match(get('workerEngineFeedback').textContent,/nowych zadań/);
 native=[engine('nord',false,'unsupported',false)];await context.refreshEngines();assert.equal(toggles()[0].disabled,true);
 native=[];await context.refreshEngines();assert.equal(get('workerEngines').hidden,true);
})().catch(e=>{console.error(e);process.exit(1);});
""", str(PAGE)], check=True, timeout=30)
