import shutil
import subprocess
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

class ExecutionProgressRenderingTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node.js unavailable')
    def test_both_cards_render_real_progress_and_clear_stale_data(self):
        script = r"""
const assert = require('assert'), fs = require('fs'), vm = require('vm');
const source = fs.readFileSync('web/js/arena.js', 'utf8');
const start = source.indexOf('function renderLocalExecutionResources(');
const end = source.indexOf('async function refreshLive()', start);
assert(start >= 0 && end > start);
const selectors = ['stage','context','time','resources','download','bytes'];
const cards = [0,1].map(() => {
  const nodes = Object.fromEntries(selectors.map(s => ['[data-execution-'+s+']',{textContent:'',hidden:false,max:1,value:0}]));
  return {querySelector: s => nodes[s]};
});
const context = {document:{querySelectorAll: () => cards}};
vm.createContext(context);
vm.runInContext(source.slice(start,end),context);
const render = context.renderExecutionProgress;
const verify = fn => cards.forEach(card => fn(s => card.querySelector('[data-execution-'+s+']')));
render({stage:'model_downloading',tournament_id:7,execution_phase:'model_test',model:'Alpha',asset_kind:'draft',stage_started_at:10,updated_at:20,download_received_bytes:50,download_total_bytes:100},30);
verify(n => {
  assert(n('stage').textContent.includes('Pobieranie'));
  assert(n('context').textContent.includes('Test przed rozgrywką'));
  assert(n('context').textContent.includes('Model draft'));
  assert(n('time').textContent.includes('20 s'));
  assert(!n('download').hidden);
  assert.strictEqual(n('download').value,50);
  assert(n('bytes').textContent.includes('50%'));
});
render({stage:'model_verifying',download_received_bytes:50,download_total_bytes:100},30);
verify(n => {assert(n('download').hidden);assert.strictEqual(n('bytes').textContent,'');});
render({stage:'model_downloading',download_received_bytes:101,download_total_bytes:100},30);
verify(n => assert(n('download').hidden));
render({stage:'passkey_generating',execution_phase:'model_test',question_no:0,stop_requested:true},30);
verify(n => {assert(n('stage').textContent.includes('odpowiedź testową'));assert(n('context').textContent.includes('Kontrola losowa'));assert(n('context').textContent.includes('Żądanie zatrzymania'));});
render({stage:'game_running',execution_phase:'game',pairing_id:12,game_state:'active',executor:'local',remote_worker_status:'unavailable',local_resources:{memory_available_mib:100,memory_total_mib:200,cpu_load_1m:1.2,cpu_logical_count:2}},30);
verify(n => {assert(n('context').textContent.includes('Para #12'));assert(n('context').textContent.includes('Partia aktywna'));assert(n('context').textContent.includes('lokalny VPS'));assert(n('context').textContent.includes('Zdalny Worker: brak danych'));assert(n('resources').textContent.includes('100 / 200 MiB'));assert(n('resources').textContent.includes('1.2'));});
render({local_resources:{observed_at:30,host_cpu_percent:0,panel_process_cpu_percent:125,
 swap_total_bytes:0,swap_used_bytes:0,model_disk_total_bytes:1073741824,model_disk_free_bytes:0}},30);
verify(n => {
  assert(n('resources').textContent.includes('CPU hosta: 0%'));
  assert(n('resources').textContent.includes('125% jednego CPU'));
  assert(n('resources').textContent.includes('SWAP VPS (użyte): 0 GiB / 0 GiB'));
  assert(n('resources').textContent.includes('Dysk modeli (wolne): 0 GiB / 1 GiB'));
});
render({local_resources:{observed_at:30,host_cpu_percent:50}},46);
verify(n => {
  assert(n('resources').textContent.includes('próbka nieaktualna'));
  assert(!n('resources').textContent.includes('50%'));
});
render({stage:'game_resume_prepare',game_state:'preparing'},30);
verify(n => {assert(n('context').textContent.includes('Partia w przygotowaniu'));assert(!n('context').textContent.includes('Partia aktywna'));});
render({stage:'stopped',game_state:'paused'},30);
verify(n => assert(n('context').textContent.includes('Wstrzymano')));
render({stage:'error',message:'Awaria',model:'Old'},30);
verify(n => {assert(n('stage').textContent.includes('Awaria'));assert(!n('context').textContent.includes('Old'));});
render({stage:'unavailable'},30);
verify(n => {assert(n('stage').textContent.includes('niedostępny'));assert(n('download').hidden);assert.strictEqual(n('time').textContent,'Brak danych czasowych');});
"""
        subprocess.run(['node', '-e', script], cwd=ROOT, check=True)

    def test_two_cards_and_accessible_progress(self):
        html = (ROOT / 'index.html').read_text()
        self.assertEqual(html.count('class="execution-progress"'), 2)
        self.assertEqual(html.count('aria-label="Postęp pobierania GGUF"'), 2)

    @unittest.skipUnless(shutil.which('node'), 'Node.js unavailable')
    def test_isolated_remote_execution_contract(self):
        script = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const source = fs.readFileSync('web/js/arena.js', 'utf8');
const start = source.indexOf('function interpretRemoteExecutionProgress(');
const end = source.indexOf('function renderExecutionProgress(', start);
assert(start >= 0 && end > start);
const sandbox = vm.createContext({});
vm.runInContext(source.slice(start,end),sandbox);
const interpret = sandbox.interpretRemoteExecutionProgress;
const identity = Object.freeze({tournament_id:12,pairing_id:4,job_id:'fixture-job',worker_id:'fixture-worker',generation:7});
const empty = Object.freeze({...identity,job_id:null,worker_id:null,generation:null});
const policy = Object.freeze({source:'fixture-source',now:105,max_age_seconds:10});
const event = (changes={})=>({...identity,source:policy.source,evidence_kind:'SYNTHETIC',
    event_id:'e1',source_sequence:1,occurred_at:99,observed_at:100,received_at:101,
    execution_state:'ASSIGNED',...changes});
const interpretEvent = (sample,previous=null,options=policy,context=identity)=>interpret(context,sample,previous,options);
const state = (sample,expected,previous=null,options=policy,context=identity)=>{
    const actual=interpretEvent(sample,previous,options,context);
    assert.equal(actual.freshness,'FRESH');
    assert.equal(actual.current.execution_state,expected);
    return actual;
};
const unknown = (actual,freshness='UNKNOWN')=>{
    assert.equal(actual.freshness,freshness);
    for(const key of ['execution_state','stop_state','receipt_state','resume_state'])assert.equal(actual.current[key],'UNKNOWN');
    assert.equal(actual.observed_at,null);
};
const base = ()=>state(event(),'ASSIGNED');
const next = (changes={})=>event({event_id:'e2',source_sequence:2,occurred_at:101,observed_at:102,received_at:103,...changes});
const cases = [];
const check = (id,fn)=>cases.push([id,fn]);
check('R01',()=>state(event(),'ASSIGNED'));
for(const [id,key,value] of [
    ['R02','tournament_id',13],['R03','pairing_id',5],['R04','job_id','other'],
    ['R05','worker_id','other'],['R06','generation',6],['R07','job_id',undefined]
]){
    check(id,()=>{
        unknown(interpretEvent(event({[key]:value})));
        const retained=interpretEvent(event({[key]:value}),base());
        assert.equal(retained.current.execution_state,'ASSIGNED');
        assert.equal(retained.observation.event_id,'e1');
    });
}
check('R08',()=>{
    const changed={...identity,generation:8};
    const actual=interpretEvent(event(),base(),policy,changed);
    unknown(actual);
    assert.equal(actual.last_confirmed,null);
    state(event({...changed,event_id:'new',source_sequence:1}),'ASSIGNED',base(),policy,changed);
});
check('R09',()=>state(event({...empty,execution_state:'UNASSIGNED'}),'UNASSIGNED',null,policy,empty));
for(const [id,value] of [['R10','ASSIGNED'],['R11','PREPARING'],['R12','READY'],['R13','GENERATING'],
    ['R14','RESULT_RECEIVED'],['R15','CHECKPOINT_COMMITTED'],['R16','COMPLETED'],['R17','FAILED'],['R18','UNKNOWN']]){
    check(id,()=>{
        const actual=state(event({execution_state:value}),value);
        assert.equal(actual.current.stop_state,'UNKNOWN');
        assert.equal(actual.current.receipt_state,'UNKNOWN');
        assert.equal(actual.current.resume_state,'UNKNOWN');
        assert.equal(actual.last_confirmed===null,value==='UNKNOWN');
    });
}
check('R19',()=>{
    const actual=state(event({execution_state:'GENERATING',stop_state:'STOP_REQUESTED'}),'GENERATING');
    assert.equal(actual.current.stop_state,'STOP_REQUESTED');
    assert.equal(actual.current.receipt_state,'UNKNOWN');
});
check('R20',()=>assert.equal(state(event({stop_state:'QUIESCENCE_CONFIRMED',execution_state:'UNKNOWN'}),'UNKNOWN').current.stop_state,'QUIESCENCE_CONFIRMED'));
check('R21',()=>assert.equal(state(event({stop_state:'STOP_ACK_VERIFIED',execution_state:'UNKNOWN'}),'UNKNOWN').current.stop_state,'STOP_ACK_VERIFIED'));
check('R22',()=>assert.equal(state(event({stop_state:'STOP_REQUESTED'}),'ASSIGNED').current.stop_state,'STOP_REQUESTED'));
check('R23',()=>assert.equal(state(event({receipt_state:'PENDING'}),'ASSIGNED').current.receipt_state,'PENDING'));
check('R24',()=>{
    const actual=state(event({receipt_state:'VERIFIED',execution_state:'UNKNOWN'}),'UNKNOWN');
    assert.equal(actual.current.receipt_state,'VERIFIED');
    assert.equal(actual.current.stop_state,'UNKNOWN');
});
check('R25',()=>assert.equal(state(event({stop_state:'PAUSED',execution_state:'UNKNOWN'}),'UNKNOWN').current.stop_state,'PAUSED'));
check('R26',()=>assert.equal(state(event({resume_state:'RESUME_PENDING',execution_state:'UNKNOWN'}),'UNKNOWN').current.resume_state,'RESUME_PENDING'));
check('R27',()=>assert.equal(state(event({resume_state:'RESUME_ACK_VERIFIED',execution_state:'UNKNOWN'}),'UNKNOWN').current.resume_state,'RESUME_ACK_VERIFIED'));
check('R28',()=>assert.equal(state(event({resume_state:'FRESH_GENERATION_CONFIRMED',execution_state:'UNKNOWN'}),'UNKNOWN').current.resume_state,'FRESH_GENERATION_CONFIRMED'));
check('R29',()=>state(event(),'ASSIGNED',null,{...policy,now:110}));
check('R30',()=>{
    const actual=interpretEvent(event(),null,{...policy,now:111});
    unknown(actual,'STALE');
    assert.equal(actual.last_confirmed.execution_state,'ASSIGNED');
});
check('R31',()=>{
    const actual=interpretEvent(event({execution_state:'GENERATING'}),null,{...policy,offline:true});
    unknown(actual,'OFFLINE');
    assert.equal(actual.last_confirmed.execution_state,'GENERATING');
});
check('R32',()=>unknown(interpretEvent(null,base())));
check('R33',()=>{
    const actual=interpretEvent(event({execution_state:'GENERATING',stop_state:'STOP_ACK_VERIFIED'}));
    unknown(actual,'CONFLICT');
    assert.equal(actual.last_confirmed,null);
});
check('R34',()=>{
    const actual=interpretEvent(event({received_at:104}),base());
    assert.equal(actual.current.execution_state,'ASSIGNED');
    assert.equal(actual.reason_code,'REPLAY');
    assert.equal(actual.observation.received_at,101);
});
check('R35',()=>{
    const current=state(next({execution_state:'GENERATING'}),'GENERATING',base());
    const actual=interpretEvent(event(),current);
    assert.equal(actual.current.execution_state,'GENERATING');
    assert.equal(actual.observation.source_sequence,2);
});
check('R36',()=>{
    const actual=interpretEvent(event({received_at:111}),base(),{...policy,now:111});
    unknown(actual,'STALE');
    assert.equal(actual.observation.observed_at,100);
});
check('C2-01',()=>unknown(interpretEvent(event(),null,{...policy,max_age_seconds:undefined})));
check('C2-02',()=>unknown(interpretEvent(event({observed_at:106,received_at:106}))));
check('C2-03',()=>unknown(interpretEvent(event({evidence_kind:'PRODUCTION'}))));
check('C2-04',()=>unknown(interpretEvent(event({source:'other'}))));
check('C2-05',()=>unknown(interpretEvent(event({execution_state:'constructor'}))));
check('C2-06',()=>unknown(interpretEvent(event({execution_state:'UNASSIGNED'})), 'CONFLICT'));
check('C2-07',()=>unknown(interpretEvent(event({...empty,execution_state:'GENERATING'}),null,policy,empty),'CONFLICT'));
check('C2-08',()=>{
    const conflict=interpretEvent(event({execution_state:'GENERATING'}),base());
    unknown(conflict,'CONFLICT');
    unknown(interpretEvent(event(),conflict),'CONFLICT');
    state(next({execution_state:'GENERATING'}),'GENERATING',conflict);
});
check('C2-09',()=>{
    const lost=interpretEvent(null,base());
    unknown(interpretEvent(event(),lost));
    state(next({execution_state:'GENERATING'}),'GENERATING',lost);
});
check('C2-10',()=>{
    const sample=Object.freeze(event({lease:'not-for-ui',token:'not-for-ui',message:'not-for-ui',unknown_field:'not-for-ui'}));
    const actual=state(sample,'ASSIGNED');
    assert(!JSON.stringify(actual).includes('not-for-ui'));
    assert.equal(sample.lease,'not-for-ui');
    assert.equal(identity.generation,7);
});
check('C2-11',()=>{
    const current=state(event({execution_state:'GENERATING'}),'GENERATING');
    const actual=state(next({execution_state:'UNKNOWN'}),'UNKNOWN',current);
    assert.equal(actual.last_confirmed.execution_state,'GENERATING');
});
check('C2-12',()=>{
    const actual=interpretEvent(next({occurred_at:98}),base());
    unknown(actual,'CONFLICT');
});
check('C2-13',()=>{
    const actual=interpretEvent(next({event_id:'e1'}),base());
    unknown(actual,'CONFLICT');
});
check('C2-14',()=>{
    const actual=interpretEvent(event({stop_state:'invalid'}));
    unknown(actual);
});
check('C2-15',()=>{
    const offline=interpretEvent(null,base(),{...policy,offline:true});
    unknown(offline,'OFFLINE');
    unknown(interpretEvent(event(),offline));
});
check('C2-16',()=>{
    const missingPolicy=interpretEvent(event(),null,{...policy,max_age_seconds:undefined});
    unknown(missingPolicy);
    unknown(interpretEvent(event(),missingPolicy));
});
check('C2-17',()=>{
    const stale=interpretEvent(event(),null,{...policy,now:111});
    unknown(stale,'STALE');
    unknown(interpretEvent(next({observed_at:100,occurred_at:99}),stale,{...policy,now:111,max_age_seconds:20}),'STALE');
});
check('C2-18',()=>{
    // C3 may interpret only an explicit fixture argument. Production callers
    // must continue to call the renderer without the extra argument.
    assert.equal((source.match(/interpretRemoteExecutionProgress\s*\(/g)||[]).length,2);
    const renderStart=source.indexOf('function renderExecutionProgress(');
    const refreshStart=source.indexOf('async function refreshLive()',renderStart);
    const isolated=source.slice(renderStart,refreshStart);
    assert(isolated.includes('if(isolatedFixture!==undefined){'));
    assert(isolated.includes('interpretRemoteExecutionProgress(fixture.expected,fixture.sample,fixture.previous,'));
    assert(!source.slice(refreshStart).includes('interpretRemoteExecutionProgress('));
    assert(source.slice(refreshStart).includes('renderExecutionProgress(s);'));
});
for(const [id,fn] of cases){
    try{fn();console.log(id+' PASS');}
    catch(error){console.error(id+' FAIL');throw error;}
}
assert.equal(cases.length,54);
console.log('C2_CASES=54/54 PASS');
"""
        subprocess.run(['node', '-e', script], cwd=ROOT, check=True)

    @unittest.skipUnless(shutil.which('node'), 'Node.js unavailable')
    def test_isolated_remote_execution_rendering(self):
        script = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const source = fs.readFileSync('web/js/arena.js','utf8');
const start=source.indexOf('function renderLocalExecutionResources(');
const end=source.indexOf('async function refreshLive()',start);
assert(start>=0&&end>start);
const selectors=['stage','context','time','resources','download','bytes'];
const cards=[0,1].map(()=>{
    const nodes=Object.fromEntries(selectors.map(key=>{
        let text='',writes=0;
        return [key,{get textContent(){return text;},set textContent(value){text=value;writes++;},
            get writes(){return writes;},hidden:false,max:1,value:0}];
    }));
    return {nodes,querySelector(selector){return nodes[selector.slice(16,-1)];}};
});
const sandbox=vm.createContext({document:{querySelectorAll:selector=>{
    assert.equal(selector,'.execution-progress');return cards;
}}});
vm.runInContext(source.slice(start,end),sandbox);
const render=sandbox.renderExecutionProgress;
const identity={tournament_id:12,pairing_id:4,job_id:'fixture-job',worker_id:'fixture-worker',generation:7};
const empty={...identity,job_id:null,worker_id:null,generation:null};
const options={source:'fixture-source',max_age_seconds:10};
const event=(changes={})=>({...identity,source:options.source,evidence_kind:'SYNTHETIC',
    event_id:'e1',source_sequence:1,occurred_at:99,observed_at:100,received_at:101,
    execution_state:'ASSIGNED',...changes});
const local={stage:'generating',executor:'local',game_state:'active',execution_phase:'game',
    tournament_id:9,pairing_id:2,model:'Alpha',stage_started_at:90,updated_at:101};
const fixture=(sample,previous=null,overrides={},expected=identity)=>({expected,sample,previous,options:{...options,...overrides}});
const show=(sample,previous=null,overrides={},expected=identity,now=105)=>render(local,now,fixture(sample,previous,overrides,expected));
const every=fn=>cards.forEach(card=>fn(card.nodes));
const has=(key,phrase)=>every(n=>assert(n[key].textContent.includes(phrase),n[key].textContent));
const lacks=(key,phrase)=>every(n=>assert(!n[key].textContent.includes(phrase),n[key].textContent));
const snapshot=()=>cards.map(card=>Object.fromEntries(selectors.map(k=>[k,{
    text:card.nodes[k].textContent,hidden:card.nodes[k].hidden,max:card.nodes[k].max,value:card.nodes[k].value}])));
const cases=[];
const check=(id,fn)=>cases.push([id,fn]);
for(const [id,value,label] of [
    ['C3-01','ASSIGNED','Zadanie przydzielone'],['C3-02','PREPARING','Przygotowanie modelu'],
    ['C3-03','READY','Gotowość potwierdzona'],['C3-04','GENERATING','Inferencja potwierdzona'],
    ['C3-05','RESULT_RECEIVED','Wynik odebrany — zapis niepotwierdzony'],
    ['C3-06','CHECKPOINT_COMMITTED','Checkpoint zapisany'],['C3-07','COMPLETED','Zadanie zakończone'],
    ['C3-08','FAILED','Błąd wykonania'],['C3-09','UNKNOWN','Etap wykonania nieznany']]){
    check(id,()=>{
        show(event({execution_state:value}));
        has('stage','Dane syntetyczne — '+label);
        has('context','Turniej #12');has('context','Para #4');has('context','Generacja 7');
        lacks('context','lokalny VPS');lacks('context','Partia aktywna');lacks('stage','Alpha');
        if(value!=='GENERATING')lacks('stage','Inferencja potwierdzona');
        if(value!=='CHECKPOINT_COMMITTED')lacks('stage','Checkpoint zapisany');
        has('time','Czas obserwacji:');lacks('time','Czas etapu:');
    });
}
check('C3-10',()=>{
    show(event({...empty,execution_state:'UNASSIGNED'}),null,{},empty);
    has('stage','Dane syntetyczne — Brak przydziału');lacks('context','Generacja ');
});
check('C3-11',()=>{
    show(event({execution_state:'GENERATING',stop_state:'STOP_REQUESTED'}));
    has('stage','Inferencja potwierdzona');has('stage','STOP zażądany — zatrzymanie niepotwierdzone');
    lacks('stage','STOP/ACK potwierdzony');
});
check('C3-12',()=>{
    show(event({execution_state:'UNKNOWN',stop_state:'QUIESCENCE_CONFIRMED'}));
    has('stage','Zakończenie aktywności potwierdzone — ACK nierozliczony');lacks('stage','STOP/ACK potwierdzony');
});
check('C3-13',()=>{
    show(event({execution_state:'UNKNOWN',stop_state:'STOP_ACK_VERIFIED'}));
    has('stage','STOP/ACK potwierdzony');has('stage','Receipt: brak dowodu');
});
check('C3-14',()=>{
    show(event({receipt_state:'VERIFIED',execution_state:'UNKNOWN'}));
    has('stage','Receipt zweryfikowany');has('stage','STOP/ACK: brak potwierdzenia');
});
check('C3-15',()=>{
    show(event({receipt_state:'PENDING'}));
    has('stage','Receipt: oczekiwanie');lacks('stage','Receipt zweryfikowany');
});
check('C3-16',()=>{
    show(event({execution_state:'UNKNOWN',stop_state:'PAUSED'}));
    has('stage','Pauza potwierdzona');lacks('stage','Inferencja potwierdzona');
});
for(const [id,value,label] of [
    ['C3-17','RESUME_PENDING','Wznowienie oczekuje'],
    ['C3-18','RESUME_ACK_VERIFIED','Resume ACK potwierdzony'],
    ['C3-19','FRESH_GENERATION_CONFIRMED','Nowa generacja potwierdzona']]){
    check(id,()=>{
        show(event({execution_state:'UNKNOWN',resume_state:value}));
        has('stage',label);lacks('stage','Inferencja potwierdzona');
    });
}
check('C3-20',()=>{
    const first=show(event({execution_state:'GENERATING'}));
    show(event({execution_state:'GENERATING'}),first,{},identity,111);
    has('stage','Dane nieaktualne — bieżący etap nieznany');
    lacks('stage','Inferencja potwierdzona');has('context','Ostatni potwierdzony etap (historyczny): Inferencja potwierdzona');
    has('time','Czas ostatniego potwierdzenia (historyczny):');
    lacks('time','Czas etapu:');
});
check('C3-21',()=>{
    const first=show(event({execution_state:'GENERATING',stop_state:'STOP_REQUESTED'}));
    show(null,first,{offline:true});
    has('stage','Worker niedostępny — bieżący etap nieznany');lacks('stage','STOP zażądany');
    has('context','historyczny');
});
check('C3-22',()=>{
    show(null);has('stage','Brak wiarygodnych danych');has('time','Brak danych czasowych');lacks('context','historyczny');
});
check('C3-23',()=>{
    show(event({execution_state:'GENERATING',stop_state:'STOP_ACK_VERIFIED'}));
    has('stage','Sprzeczne dane');lacks('stage','STOP/ACK potwierdzony');lacks('stage','Inferencja potwierdzona');
});
check('C3-24',()=>{
    const first=show(event({execution_state:'GENERATING'}));
    show(event(),first,{}, {...identity,generation:8});
    has('stage','Brak wiarygodnych danych');has('context','Generacja 8');lacks('context','historyczny');
});
check('C3-25',()=>{
    render({stage:'model_downloading',download_received_bytes:50,download_total_bytes:100},105);
    every(n=>assert(!n.download.hidden&&n.download.value===50));
    show(event({download_received_bytes:50,download_total_bytes:100}));
    every(n=>{assert(n.download.hidden&&n.bytes.hidden);assert.equal(n.download.max,1);assert.equal(n.download.value,0);assert.equal(n.bytes.textContent,'');});
});
check('C3-26',()=>{
    render(local,105);const original=snapshot();
    show(event({execution_state:'GENERATING'}));
    render(local,105);assert.deepEqual(snapshot(),original);
    lacks('stage','Dane syntetyczne');lacks('context','symulacja');has('context','lokalny VPS');
});
check('C3-27',()=>{
    const first=show(event({execution_state:'GENERATING'}));
    const lost=show(null,first);
    show(event({execution_state:'GENERATING'}),lost);
    has('stage','Brak wiarygodnych danych');lacks('stage','Inferencja potwierdzona');
});
check('C3-28',()=>{
    render(local,105);const original=snapshot();
    render({...local,isolatedFixture:fixture(event()),remote_execution:fixture(event())},105);
    assert.deepEqual(snapshot(),original);
});
check('C3-29',()=>{
    show(event({worker_id:identity.worker_id,job_id:identity.job_id,message:'<script>private-secret</script>',
        token:'private-secret',lease:'private-secret',reason_code:'private-secret'}));
    assert(!JSON.stringify(snapshot()).includes('private-secret'));
    assert(!JSON.stringify(snapshot()).includes('fixture-job'));
    assert(!JSON.stringify(snapshot()).includes('fixture-worker'));
});
check('C3-30',()=>{
    const input=fixture(event());Object.freeze(input.sample);Object.freeze(input.options);Object.freeze(input);
    render(local,105,input);const previousWrites=cards.map(c=>c.nodes.stage.writes);
    render(local,105,input);assert.deepEqual(cards.map(c=>c.nodes.stage.writes),previousWrites);
    assert.deepEqual(snapshot()[0],snapshot()[1]);
});
check('C3-31',()=>{
    render(local,105,null);has('stage','Brak wiarygodnych danych');lacks('context','lokalny VPS');
});
check('C3-32',()=>{
    show(event(),null,{max_age_seconds:undefined});has('stage','Brak wiarygodnych danych');lacks('stage','Zadanie przydzielone');
});
check('C3-33',()=>{
    show(event({execution_state:'GENERATING'}),null,{},identity,111);
    has('stage','Dane nieaktualne');lacks('stage','Inferencja potwierdzona');
});
for(const [id,fn] of cases){
    try{fn();console.log(id+' PASS');}
    catch(error){console.error(id+' FAIL');throw error;}
}
assert.equal(cases.length,33);
console.log('C3_CASES=33/33 PASS');
"""
        subprocess.run(['node', '-e', script], cwd=ROOT, check=True)
