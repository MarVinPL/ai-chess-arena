"""#890: engine comparison in the Android Worker (position set, commands, page)."""
import hashlib
import json
from pathlib import Path
import subprocess

import chess

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"
PAGE = ROOT / "public" / "index.html"
HTML = PAGE.read_text(encoding="utf-8")
LIB = (ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
DATA = ROOT / "src-tauri" / "engine_comparison"


def test_every_legal_move_of_every_position_is_scored():
    payload = (DATA / "positions-v1.jsonl").read_bytes()
    manifest = json.loads((DATA / "manifest-v1.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in payload.decode().splitlines()]
    assert hashlib.sha256(payload).hexdigest() == manifest["sha256"]
    assert len(rows) == manifest["rows"] == len({row["fen"] for row in rows}) == 200
    cap = manifest["score_cap_cp"]
    phases = {}
    for row in rows:
        board = chess.Board(row["fen"])
        assert board.is_valid()
        assert set(row["scores_cp"]) == {move.uci() for move in board.legal_moves}
        assert all(-cap <= score <= cap for score in row["scores_cp"].values())
        phases[row["phase"]] = phases.get(row["phase"], 0) + 1
        for move in board.legal_moves:  # an independent check of the best score
            board.push(move)
            if board.is_checkmate():
                assert row["scores_cp"][move.uci()] == cap
            board.pop()
    assert phases == manifest["phase_counts"]


def test_runs_share_the_engine_permit_and_the_page_picks_only_an_engine():
    start = LIB[LIB.index("async fn engine_comparison_start("):]
    start = start[:start.index("\n}\n")]
    assert start.index("acquire_native_generation()?") < start.index("spawn_blocking")
    assert "engine_comparison_start(engine: String, model: Option<String>)" in LIB
    reset = LIB[LIB.index("fn engine_comparison_reset("):]
    assert reset.index("acquire_local_operation()?") < reset.index("reset(&engine_comparison_dir()?")
    script = HTML[HTML.index("// Issue #890: local comparison"):HTML.index("async function setupAndroidHardwarePanel")]
    for forbidden in ("innerHTML", "localStorage", "fetch(", "confirm("):
        assert forbidden not in script


def test_page_shows_the_board_results_and_recovers_from_errors():
    subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[1],'utf8');
const symbols=html.match(/const workerPieceSymbols=\{[^}]*\};/)[0];
const a=html.indexOf('// Issue #890: local comparison'),b=html.indexOf('async function setupAndroidHardwarePanel',a);
assert.ok(a>0&&b>a);
class El{constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.textContent='';this.listeners={};this.className='';this.value='';}
 append(...c){this.children.push(...c);}replaceChildren(...c){this.children=c;}addEventListener(k,f){this.listeners[k]=f;}focus(){}}
const ids=new Map(),get=id=>{if(!ids.has(id))ids.set(id,new El('div'));return ids.get(id);};
const text=el=>[el.textContent,...el.children.map(text)].join(' ');
const nord='nord-r13',llama='llama-'+'ab'.repeat(32),fen='6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1';
let status={ready:[],saved:[],live:null},data={contenders:[],pairs:[]},finish,copied='';
const calls=[];
const invoke=(name,args)=>{calls.push([name,args]);
 if(name==='engine_comparison_status')return Promise.resolve(structuredClone(status));
 if(name==='engine_comparison_results')return Promise.resolve(structuredClone(data));
 if(name==='engine_comparison_start')return new Promise((ok,fail)=>{finish={ok,fail};});
 return Promise.resolve();};
const flags=[];
const context=vm.createContext({setPanelControlFlag:(name,on)=>flags.push([name,on]),window:{__TAURI__:{core:{invoke}}},setInterval(){},setTimeout,structuredClone,
 navigator:{clipboard:{writeText:async t=>{copied=t;}}},
 document:{hidden:false,getElementById:get,createElement:t=>new El(t),addEventListener(){},querySelector:()=>null}});
const tick=()=>new Promise(r=>setImmediate(r));
const contender=(name,extra)=>({contender:name,total:200,done:2,accepted:1,good:1,blunders:0,mean_loss:12,random_loss:300,
 median_seconds:12.34,phase_loss:{endgame:12},moves:[
 {id:'e1',phase:'endgame',fen,uci:'a1a8',refusal:null,seconds:12,best:'a1a8',loss:0},
 {id:'e2',phase:'endgame',fen,uci:null,refusal:'Ruch jest poza listą',seconds:9,best:'a1a8',loss:null}],...extra});
(async()=>{
 vm.runInContext(symbols+html.slice(a,b),context);await tick();
 assert.equal(get('engineComparison').hidden,true);
 // Only the test app gets the tab, and there it stays visible without an engine.
 const tab=get('worker-tab-compare'),link=get('compareTabLink');tab.hidden=link.hidden=true;
 await context.refreshComparison(true);assert.equal(tab.hidden,true);
 status.test_app=true;await context.refreshComparison(true);await context.refreshComparison(true);
 assert.equal(tab.hidden,false);assert.equal(link.hidden,false);assert.equal(get('engineComparison').hidden,false);
 assert.deepEqual(tab.children,[get('engineComparison')]);
 assert.match(get('comparisonStatus').textContent,/Żaden silnik nie jest gotowy/);
 status={ready:[{engine:'nord',contender:nord},{engine:'llama.cpp',contender:llama}],saved:[],live:null};
 await context.refreshComparison(true);
 assert.equal(get('engineComparison').hidden,false);assert.equal(get('comparisonResults').hidden,true);
 const start=get('comparisonStart').children;
 assert.deepEqual(start.map(x=>x.textContent),['Porównaj: nord · Qwen4-35B','Porównaj: llama.cpp · model abababab']);

 const running=get('comparisonStart').listeners.click({target:start[0]});await tick();
 assert.deepEqual({...calls.at(-1)[1]},{engine:'nord'});
 assert.deepEqual(flags,[['compare-paused',false]]);
 get('comparisonPause').listeners.click();await tick();assert.deepEqual(flags.at(-1),['compare-paused',true]);
 status.live={contender:nord,stage:'thinking',done:2,total:200,position:{id:'e3',phase:'endgame',fen},seconds:7,pausing:false};
 data={contenders:[contender(nord)],pairs:[]};
 await context.refreshComparison(false);
 assert.equal(get('comparisonLive').hidden,false);assert.equal(get('comparisonPause').hidden,false);
 assert.equal(get('comparisonStart').children[0],start[0]);assert.equal(start[1].disabled,true);
 const board=get('comparisonLiveBoard').children;
 assert.equal(board.length,64);assert.equal(board[56].textContent,'♖');assert.equal(board[6].textContent,'♚');
 assert.match(get('comparisonLiveText').textContent,/Pozycja 3\/200 · końcówka, ruch białych\. Model myśli 7 s/);
 // The latest answer is shown first; going back shows the move and the best move.
 assert.match(get('comparisonMoveText').textContent,/^2\/2 .*odrzucona: Ruch jest poza listą.*Najlepszy ruch: a1a8/);
 get('comparisonPrev').listeners.click();
 assert.match(get('comparisonMoveText').textContent,/^1\/2 .*Model: a1a8 .*strata 0,00/);
 const played=get('comparisonMoveBoard').children;
 assert.match(played[0].className,/last best/);assert.match(played[56].className,/last best/);
 assert.match(text(get('comparisonContenders')),/Przyjęte ruchy: 1\/2.*0,12 pionka \(losowy ruch: 3,00\).*12,3 s/);

 status.live=null;finish.fail('Porównanie wstrzymane');await running;
 assert.match(get('comparisonStatus').textContent,/^Porównanie wstrzymane\..*wznawia/);
 assert.equal(get('comparisonLive').hidden,true);assert.equal(start[0].disabled,false);

 const pair=(low,high,positions=150)=>({a:llama,b:nord,positions,same_move:20,a_better:40,b_better:90,mean_difference:50,low,high});
 assert.match(context.comparisonPair(pair(10,90)),/Lepiej gra nord · Qwen4-35B \(/);
 assert.match(context.comparisonPair(pair(-90,-10)),/Lepiej gra llama\.cpp/);
 assert.match(context.comparisonPair(pair(-10,90)),/w granicach przypadku/);
 assert.match(context.comparisonPair(pair(null,null,5)),/Za mało pozycji/);
 assert.match(context.comparisonPair(pair(null,null,0)),/brak wspólnych/);

 // Deleting needs a second tap; a damaged file can still be deleted.
 data={contenders:[contender(nord),{contender:llama,error:'Zapis uszkodzony'}],pairs:[pair(10,90)]};
 await context.refreshComparison(true);
 const remove=()=>get('comparisonContenders').children[1].children.at(-1);
 await get('comparisonContenders').listeners.click({target:remove()});
 assert.equal(remove().textContent,'Na pewno usunąć?');assert.ok(!calls.some(c=>c[0]==='engine_comparison_reset'));
 await get('comparisonContenders').listeners.click({target:remove()});
 assert.deepEqual({...calls.find(c=>c[0]==='engine_comparison_reset')[1]},{contender:llama});
 await get('comparisonCopy').listeners.click();
 assert.match(copied,/nord · Qwen4-35B[\s\S]*Zapis uszkodzony[\s\S]*Lepiej gra nord/);
})().catch(e=>{console.error(e);process.exit(1);});
""", str(PAGE)], check=True, timeout=30)
