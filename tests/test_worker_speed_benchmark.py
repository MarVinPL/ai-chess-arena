"""#395: manual speed measurement of the downloaded model (commands and page)."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"
PAGE = ROOT / "public" / "index.html"
SRC = ROOT / "src-tauri" / "src"
LIB = (SRC / "lib.rs").read_text(encoding="utf-8")
MODULE = (SRC / "android_speed_benchmark.rs").read_text(encoding="utf-8")


def test_run_is_local_holds_the_engine_permit_and_is_joined():
    start = LIB[LIB.index("async fn speed_benchmark_start("):]
    start = start[:start.index("\n}\n")]
    assert start.index("acquire_native_generation()?") < start.index("spawn_blocking")
    clear = LIB[LIB.index("fn speed_benchmark_clear("):]
    assert clear.index("acquire_local_operation()?") < clear.index("clear(&speed_benchmark_file()?")
    run = MODULE.split("pub(crate) fn run(", 1)[1].split("#[cfg(all(test, unix))]", 1)[0]
    # Limits before loading and before every workload; quiescence before the result.
    assert run.index("gate.verify(Operation::Benchmark, true)?") < run.index("load_verified_embedded_model(")
    assert run.index("measure(started") < run.index("gate.verify(Operation::Benchmark, false)?")
    assert run.index("join_resource_owner(") < run.index("control.confirm_quiescence()?") < run.index("append(store")
    for forbidden in ("reqwest", "fetch_resource_reservation", "credential", "record_native_ready"):
        assert forbidden not in MODULE


def test_page_starts_stops_and_shows_only_measured_values():
    subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[1],'utf8');
const a=html.indexOf('// Issue #395: manual speed'),b=html.indexOf('// Issue #890: local comparison',a);
assert.ok(a>0&&b>a);
const script=html.slice(a,b);
for(const word of ['innerHTML','localStorage','fetch(','confirm('])assert.ok(!script.includes(word),word);
class El{constructor(){this.children=[];this.textContent='';this.listeners={};}
 append(...c){this.children.push(...c);}replaceChildren(...c){this.children=c;}addEventListener(k,f){this.listeners[k]=f;}}
const ids=new Map(),get=id=>{assert.ok(html.includes('id="'+id+'"'),id);if(!ids.has(id))ids.set(id,new El());return ids.get(id);};
const text=el=>[el.textContent,...el.children.map(text)].join(' ');
let status={model:null,live:null,runs:[],error:null},finish,copied='';const calls=[];
const invoke=name=>{calls.push(name);
 if(name==='speed_benchmark_status')return Promise.resolve(structuredClone(status));
 if(name==='speed_benchmark_start')return new Promise((ok,fail)=>{finish={ok,fail};});
 return Promise.resolve();};
const c=vm.createContext({window:{__TAURI__:{core:{invoke}}},setInterval(){},setTimeout,
 phoneWorkerEnabled:false,phoneWorkerRunning:false,phoneModelBusy:false,comparisonStarted:false,
 navigator:{clipboard:{writeText:async t=>{copied=t;}}},
 document:{hidden:false,getElementById:get,createElement:()=>new El(),addEventListener(){}}});
const tick=()=>new Promise(r=>setImmediate(r)),click=id=>get(id).listeners.click();
const run=extra=>({outcome:'completed',model_sha256:'ab'.repeat(32),observed_at_ms:1798000000000,load_duration_ms:2500,
 peak_rss_bytes:1610612736,thermal_after:0,runtime:{effective_context:{threads:2,context_tokens:2048}},samples:[],
 summary:{repeats:3,prompt_tokens_per_second:41.26,decode_tokens_per_second:9.5,move_duration_ms:6789},...extra});
(async()=>{
 vm.runInContext(script,c);await tick();
 assert.equal(get('speedBenchmark').hidden,true);
 status.model='ab'.repeat(32);await c.refreshSpeed();
 assert.equal(get('speedBenchmark').hidden,false);assert.equal(get('speedStart').disabled,false);
 assert.equal(get('speedResults').hidden,true);

 // Refused while the phone plays or another local operation runs.
 for(const flag of ['phoneWorkerEnabled','phoneWorkerRunning','phoneModelBusy','comparisonStarted']){
  c[flag]=true;await click('speedStart');c[flag]=false;
  assert.match(get('speedStatus').textContent,/^(Najpierw zatrzymaj|Poczekaj)/);
 }
 assert.ok(!calls.includes('speed_benchmark_start'));

 const running=click('speedStart');await tick();
 assert.equal(c.phoneModelBusy,true);assert.equal(get('speedStart').disabled,true);
 status.live={stage:'measuring',done:1,total:4,seconds:9,stopping:false};await c.refreshSpeed();
 assert.equal(get('speedStatus').textContent,'Pomiar 2 z 4.');assert.equal(get('speedStop').hidden,false);
 await click('speedStop');assert.ok(calls.includes('speed_benchmark_stop'));
 status.live=null;
 status.runs=[run({outcome:'stopped',load_duration_ms:null,peak_rss_bytes:null,runtime:null,
  summary:{repeats:0,prompt_tokens_per_second:null,decode_tokens_per_second:null,move_duration_ms:null}})];
 finish.fail('Pomiar zatrzymany');await running;
 assert.equal(c.phoneModelBusy,false);assert.equal(get('speedStatus').textContent,'Pomiar zatrzymany.');
 const partial=text(get('speedRuns'));
 assert.match(partial,/pomiar zatrzymany.*Za mało powtórzeń.*brak danych.*brak danych/);
 assert.doesNotMatch(partial,/NaN|0,0|null/);

 status.runs=[run(),run({thermal_after:3})];await c.refreshSpeed();
 const [good,hot]=get('speedRuns').children.map(text);
 assert.match(good,/Model abababab.*6,8 s \(mediana z 3 powtórzeń\).*41,3 tok\.\/s.*9,5 tok\.\/s.*2,5 s.*co najmniej 1,50 GiB.*Wątki: 2, kontekst: 2048/);
 assert.doesNotMatch(good,/nagrzany/);assert.match(hot,/nagrzany/);
 await click('speedCopy');assert.equal(JSON.parse(copied).length,2);

 await click('speedClear');assert.ok(!calls.includes('speed_benchmark_clear'));
 assert.equal(get('speedClear').textContent,'Na pewno usunąć?');
 await click('speedClear');assert.ok(calls.includes('speed_benchmark_clear'));
 // A damaged file can still be deleted.
 status={model:null,live:null,runs:[],error:'Zapis pomiarów jest uszkodzony'};await c.refreshSpeed();
 assert.equal(get('speedResults').hidden,false);assert.equal(get('speedBenchmark').hidden,false);
})().catch(e=>{console.error(e);process.exit(1);});
""", str(PAGE)], check=True, timeout=30)


def test_screen_stays_on_for_the_run():
    lib = (Path(__file__).resolve().parents[1] / "remote_worker_gui/src-tauri/src/lib.rs").read_text(encoding="utf-8")
    start = lib[lib.index("async fn speed_benchmark_start"):lib.index("fn speed_benchmark_stop")]
    on, run, off = (start.index(part) for part in
                    ("keep_screen_on(&window, true)", "android::run", "keep_screen_on(&window, false)"))
    assert on < run < off < start.index("result?")
