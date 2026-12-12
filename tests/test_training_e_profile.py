"""Schema-10 foundation: no executable E operations."""
from dataclasses import replace
from hashlib import sha256
import json
import sqlite3

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import hashes
import training_e_profile as ep
import training_d_profile as dp
import training_lifecycle as lc
import training_local_resources as lr
import training_inference_fixture as inf
import training_tournament_chain as tc
import training_shared_resources as sr
from training_backend import ContractError, Backend, BackendScope
from test_training_d_profile import DIdentityHarness, catalogue
from test_training_worker_identity import IdentityHarness,A,B,C,der
from test_training_d_operations import api,setup,token,idle,reserve,validate
from test_training_d_cleanup import cleanup,seal,consume
from test_training_inference_fixture import ready,assign,poll,checkpoint
from test_training_shared_resources import owners

class EHarness(DIdentityHarness):
    def open(self,create=False,**kw):
        if create:
            self.e_keys={r:ec.generate_private_key(ec.SECP256R1()) for r in ("local-a","local-b")}
            self.e_profile=ep.EProfile(tuple((r,"e-"+r,der(k)) for r,k in sorted(self.e_keys.items())))
        kw.setdefault("e_profile",self.e_profile)
        return super().open(create=create,**kw)

@pytest.fixture
def h(tmp_path):return EHarness(tmp_path)

def test_profile_pins_schema_and_inactive(h):
    c=h.ledger.control();ident=json.loads(c._identity)
    assert ident["schema_version"]==10 and ident["e_profile_sha256"]==ep.pin(h.e_profile)
    assert ident["d_profile_sha256"]==dp.pin(h.profile) and len(c._identity)<=4096
    assert h.rows("PRAGMA user_version")==[(10,)]
    assert h.rows("SELECT version FROM training_schema")==[(10,)]
    assert len(h.rows("SELECT name FROM sqlite_schema WHERE type='trigger'"))==16
    assert not h.rows("SELECT * FROM e_history") and not h.rows("SELECT * FROM e_baseline")
    with c._connection("rw") as db:
        assert ep.selected(db) and dp.selected(db)
        assert dp.resolve(db,c._d_profile,h.artifact)
        assert ep.static_budget(db)<=ep.STATIC_LOGICAL and ep.domain_budget(db,0)==0
        assert inf.budget(db)>0
    assert not hasattr(c,"e_operations_fixture") and not hasattr(c,"transfer_fixture")
    with pytest.raises(ContractError,match="E_ADAPTER_NOT_QUALIFIED"):h.grant("UPDATE")
    assert not owners(h)
    assert h.open().control()._identity==c._identity

@pytest.mark.parametrize("bad",["missing","changed-key","changed-name","duplicate-key","duplicate-name","machine-key","d-name","local-name","bad-der","order","no-d"])
def test_profile_separation_and_immutability(h,bad):
    p=h.e_profile;a,b=p.producers
    kw={}
    if bad=="missing":p=None
    elif bad=="changed-key":p=ep.EProfile(((a[0],a[1],der(ec.generate_private_key(ec.SECP256R1()))),b))
    elif bad=="changed-name":p=ep.EProfile(((a[0],"new-name",a[2]),b))
    elif bad=="duplicate-key":p=ep.EProfile((a,(b[0],b[1],a[2])))
    elif bad=="duplicate-name":p=ep.EProfile((a,(b[0],a[1],b[2])))
    elif bad=="machine-key":p=ep.EProfile(((a[0],a[1],h.identity_config[A][1]),b))
    elif bad=="d-name":p=ep.EProfile(((a[0],h.profile.producers[0][1],a[2]),b))
    elif bad=="local-name":p=ep.EProfile(((a[0],next(iter(h.local_keys)),a[2]),b))
    elif bad=="bad-der":p=ep.EProfile(((a[0],a[1],b"bad"),b))
    elif bad=="order":p=ep.EProfile((b,a))
    elif bad=="no-d":kw["d_profile"]=None
    with pytest.raises(ContractError):h.open(e_profile=p,**kw)
    assert h.open().control()._identity==h.ledger._identity

@pytest.mark.parametrize("domain",sorted(ep.DOMAINS))
def test_pinned_signature_primitive(h,domain):
    body=sr.canonical({"fixture":True})
    prefix=b"arena-e-"+domain.encode()+b"-v1\x00"
    sig=h.e_keys["local-a"].sign(prefix+body,ec.ECDSA(hashes.SHA256()))
    assert ep._verify_signature(h.e_profile,"local-a","e-local-a",domain,body,sig) is None
    other="stop" if domain!="stop" else "resume"
    for r,p,d,b,s in [
        ("local-b","e-local-b",domain,body,sig),("local-a","e-local-a",other,body,sig),
        ("local-a","e-local-a",domain,b'{"fixture":false}',sig),
        ("local-a","e-local-a",domain,b'{ "fixture":true}',sig),
        ("local-a","e-local-a",domain,b"x"*4093,sig),
        ("local-a","e-local-a",domain,body,b"bad")]:
        with pytest.raises(ContractError,match="E_PROOF_HOLD"):ep._verify_signature(h.e_profile,r,p,d,b,s)

@pytest.mark.parametrize("version",[8,9])
def test_old_profile_no_e_migration(tmp_path,version):
    h=(IdentityHarness if version==8 else DIdentityHarness)(tmp_path)
    assert "e_profile_sha256" not in json.loads(h.ledger._identity)
    assert h.rows("SELECT name FROM sqlite_schema WHERE name IN ('e_history','e_baseline')")==[]
    e=ep.EProfile(tuple((r,"e-"+r,der(ec.generate_private_key(ec.SECP256R1()))) for r in ("local-a","local-b")))
    kwargs={} if version==9 else {"d_profile":dp.DProfile(catalogue()[0],(("local-a","d-a",b"1"*32),("local-b","d-b",b"2"*32)))}
    with pytest.raises(ContractError):h.open(e_profile=e,**kwargs)
    x=h.grant("UPDATE","old-update")
    assert h.local().stop(x.ref,"stop-old",authority=h.stop).state=="STOPPED"

@pytest.mark.parametrize("fault",["schema","history","baseline","owner"])
def test_unqualified_e_rows_hold(h,fault):
    if fault=="schema":h.fixture_sql("DROP TRIGGER e_guard_pause_insert")
    elif fault=="history":h.fixture_sql("INSERT INTO e_history VALUES ('local-a',1,NULL,'IDLE_UPDATE',zeroblob(4096),zeroblob(4096),zeroblob(4096),zeroblob(4096),zeroblob(3072),zeroblob(3072))")
    elif fault=="baseline":h.fixture_sql("INSERT INTO e_baseline VALUES ('local-a',zeroblob(1536))")
    else:h.fixture_sql("INSERT INTO execution_resource_claims VALUES ('local-a','UPDATE','owner',1,'lease','RESERVED',0,'digest')")
    with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING|E_ADAPTER_NOT_QUALIFIED"):h.issue()
    with pytest.raises(ContractError):h.open()

def test_D_lifecycle_and_inference_preserved(h):
    t,x=setup(h);assert validate(h,t,x).state=="qualified"
    p=cleanup(h,x);assert seal(h,p).state=="sealed"
    assert h.local().recover(x.ref,authority=h.recovery).state=="UNKNOWN"
    assert h.local().stop(x.ref,"stop-d",authority=h.stop).state=="STOPPING"
    assert consume(h,cleanup(h,x,3,3)).state=="STOPPED"
    b=ready(h,B);y=assign(h,B,cp=checkpoint(2),jid="job-e-foundation",op="e-foundation-inference")
    assert poll(h,b,B).job["lease_token"]==y.ref.lease
    assert h.local().stop(y.ref,"stop-inference",authority=h.stop).state=="STOPPING"
    h.ledger=h.open()
    assert owners(h)[0][4]=="STOPPING"

def test_stop_t6_independent_journal_schema10(h):
    t,x=setup(h);lr._path(h.path,"local-a").unlink()
    h.ledger=h.open()
    assert owners(h)[0][4]=="UNKNOWN"
    assert h.local().stop(x.ref,"stop",authority=h.stop).state=="STOPPING"

def test_weighted_actual_profile_boundary(h):
    c=h.ledger.control()
    with c._connection("rw") as db:
        db.execute("SAVEPOINT sizing")
        try:
            for i in range(56):
                r="scratch-"+str(i)
                db.execute("INSERT INTO training_resources VALUES(?,0)",(r,))
                db.execute("INSERT INTO execution_local_history VALUES(?,1,0,?,?,NULL)",(r,b"x"*3072,"a"*64))
            inf.budget(db)
            db.execute("INSERT INTO execution_local_history VALUES('scratch-0',2,0,?,?,NULL)",(b"x"*3072,"a"*64))
            with pytest.raises(ContractError,match="INFERENCE_STORAGE_HOLD"):inf.budget(db)
        finally:db.execute("ROLLBACK TO sizing");db.execute("RELEASE sizing")
    assert not owners(h) and not h.rows("SELECT * FROM e_history")

def plan(**kw):
    args=dict(n=0,i=0,d=0,e=0,reserved=0,generation_hi=0,local_used=0,tournament_used=0,committed_events=0)
    args.update(kw);return ep.plan_interrupted(**args)

def test_successor_weighted_and_byte_boundaries():
    p=plan(n=25,i=25,generation_hi=5,local_used=lr.JOURNAL_LIMIT-57344,
           tournament_used=tc.CAP-14336,committed_events=90)
    assert (p.weighted_slots,p.generation_hi_after_cycle,p.local_bytes,p.tournament_bytes,p.committed_events,p.live_allowed)==(64,8,57344,14336,6,False)
    assert ep.weighted(1,1,0,0,4)==ep.weighted(2,1,0,1,2)==ep.weighted(3,2,0,1,0)==14
    assert ep.remaining_pairs(5,local_used=lr.JOURNAL_LIMIT-49152,tournament_used=tc.CAP-12288)==(49152,12288)
    assert ep.remaining_pairs(4,local_used=lr.JOURNAL_LIMIT-40960,tournament_used=tc.CAP-10240)==(40960,10240)
    with pytest.raises(ContractError):ep.remaining_pairs(5,local_used=lr.JOURNAL_LIMIT-40960,tournament_used=tc.CAP-10240)

@pytest.mark.parametrize("kw",[
    {"n":26,"i":26},{"generation_hi":6},{"local_used":lr.JOURNAL_LIMIT-57343},
    {"tournament_used":tc.CAP-14335},{"committed_events":91},{"reserved":True},
    {"reserved":1},{"n":0,"i":1},{"local_reserved":lr.JOURNAL_LIMIT-57343},
    {"events_reserved":91},{"tournament_reserved":tc.CAP-14335}])
def test_plan_denials(kw):
    with pytest.raises(ContractError):plan(**kw)

def test_static_ddl_exact_prefix_and_bounds():
    assert len(ep.STATIC_TRIGGERS)==16
    with sqlite3.connect(":memory:") as db:
        db.executescript(lc._E_DDL);db.execute("PRAGMA user_version=10")
        assert lc._schema_rows(db)==lc._E_EXPECTED_SCHEMA
        assert ep.static_budget(db)<=ep.STATIC_LOGICAL
        assert dp.selected(db)
        # A foreign schema with a forged user_version is not a D profile.
        db.execute("CREATE TABLE foreign_table(x)")
        with pytest.raises(ContractError):dp.selected(db)

def test_maximum_config_pin(tmp_path):
    scopes=[("n"*94+str(i).zfill(2),"w"*94+str(i).zfill(2)) for i in range(64)]
    aliases={s:"r"*89+str(i%8) for i,s in enumerate(scopes)}
    origin="https://"+("a"*63+".")*3+"b"*60
    cfg={s:(origin,der(ec.generate_private_key(ec.SECP256R1()))) for s in scopes}
    roles=[object() for _ in range(5)]
    m={BackendScope("a"*92+str(i).zfill(4),Backend.ZEROGPU,"r"*92+str(i).zfill(4)):"c"*92+str(i).zfill(4) for i in range(256)}
    ids=tuple(range(2**53-32,2**53));rows,_=catalogue()
    d=dp.DProfile(rows,tuple(("local-"+"r"*89+str(i),"d-producer-"+str(i),bytes([i])*32) for i in range(8)))
    e=ep.EProfile(tuple((r,"e-producer-"+str(i),der(ec.generate_private_key(ec.SECP256R1()))) for i,(r,_,_) in enumerate(d.producers)))
    ledger=lc.IsolatedTrainingLedger(tmp_path,operator=roles[0],observer=roles[1],reader=roles[2],stop=roles[3],
        recovery=roles[4],resource_map=m,local_aliases=aliases,worker_identities=cfg,tournaments=ids,d_profile=d,e_profile=e,
        clock=lambda:100,source=lambda s:None,create=True)
    identity=json.loads(ledger._identity)
    assert len(ledger._identity)<=4096 and len(identity["local_journals"])==8
    assert len(tc.check_pins(identity["tournament_pins_v1"],ids,identity["local_journals"],(identity["device"],identity["inode"])))==32
    with ledger.control()._connection("rw") as db:inf.budget(db)


# Scratch SQL only: test the actual source-defined predicates, not valid E receipts.
rs=["local-"+"r"*89+str(i) for i in range(8)]
scopes=[("n"*94+str(i).zfill(2),"w"*94+str(i).zfill(2)) for i in range(64)]
DDL=ep.TABLE_DDL
EMPTY=tuple([bytes(4096)]*4+[bytes(3072)]*2)
static_rules=lambda:ep.STATIC_TRIGGERS
JSQL="INSERT INTO execution_inference_jobs(resource_id,generation,namespace,worker_id,job_id,lease_id,assigned_at,credential_generation,tournament_id,pairing_id,job_json,predecessor,assignment_sha256) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
HS="INSERT INTO e_history VALUES(?,?,?,?,?,?,?,?,?,?)"
OS="INSERT INTO execution_resource_claims VALUES(?,?,?,?,?,?,?,?)"

def log(case,**kw):pass
def side(r,g,t=None,kind="JOURNAL_INIT"):return (r,g,t,kind,*EMPTY)

def owner(r,k,g,state,rev,tag):
    return (r,k,"owner-"+tag,g,"lease-"+tag,state,rev,"hash-"+tag)

def create(path,chosen=None):
    db=sqlite3.connect(path,timeout=2)
    db.execute("PRAGMA page_size=4096");db.execute("PRAGMA foreign_keys=ON");db.execute("PRAGMA synchronous=FULL")
    db.executescript("CREATE TABLE training_resources(resource_id TEXT PRIMARY KEY,generation_hi INTEGER NOT NULL); CREATE TABLE training_attempts(attempt_id INTEGER PRIMARY KEY);"+sr.DDL+"CREATE TABLE execution_worker_identities(namespace TEXT,worker_id TEXT,PRIMARY KEY(namespace,worker_id));"+inf.DDL+dp.DDL+DDL)
    for name,sql in static_rules():
        if chosen is None or chosen==name:db.execute(sql)
    for r in rs:db.execute("INSERT INTO training_resources VALUES(?,0)",(r,))
    for i,(n,w) in enumerate(scopes):
        db.execute("INSERT INTO execution_worker_identities VALUES(?,?)",(n,w))
        db.execute("INSERT INTO execution_resource_aliases VALUES(?,?,?)",(n,w,rs[i%8]))
    db.commit();return db

def reject(db,sql,args=(),name=None):
    try:db.execute(sql,args)
    except sqlite3.IntegrityError as e:
        assert "E_JOURNAL_INIT_FENCED" in str(e),str(e)
        if name:assert name in str(e)
        return
    raise AssertionError("guard not applied")

def jobrow(r,g,i):
    return (r,g,*scopes[i],f"job-{g}-{i}",f"lease-{g}-{i}",100,1,1,1,b"{}",b"{}","a"*64)

def seeds(db,with_fence=True):
    r=rs[0];db.execute(HS,side(r,2,1,"INTERRUPTED"));db.execute("INSERT INTO d_idle VALUES(?,?,?)",(r,1,bytes(1536)))
    db.execute("INSERT INTO d_history VALUES(?,?,?,?,?)",(r,2,bytes(2048),bytes(3072),bytes(3072)))
    db.execute(JSQL,jobrow(r,2,0));db.execute("INSERT INTO execution_inference_readiness VALUES(?,?,?,?)",(*scopes[0],b"\x00",bytes(360)))
    if with_fence:
        db.execute(OS,owner(r,"MAINTENANCE",1,"DISPATCH_PENDING",1,"init"))
        db.execute(HS,side(r,1))
    db.commit()

def guards():
    r=rs[0]
    cases={
      "safety":(OS,owner(r,"UPDATE",3,"RESERVED",0,"other"),"UPDATE execution_resource_claims SET generation=3,state='UNKNOWN',state_rev=2 WHERE resource_id=?",(r,)),
      "update_hold":(HS,side(r,3,None,"IDLE_UPDATE"),"UPDATE e_history SET recovery=? WHERE resource_id=? AND source_generation=2",(b"x"*4096,r)),
      "pause":(HS,side(r,3,1,"INTERRUPTED"),"UPDATE e_history SET stop_proof=? WHERE resource_id=? AND source_generation=2",(b"x"*4096,r)),
      "resume":(HS,side(r,3,1,"INTERRUPTED"),"UPDATE e_history SET resume=? WHERE resource_id=? AND source_generation=2",(b"x"*4096,r)),
      "idle_recovery":("INSERT INTO d_idle VALUES(?,?,?)",(r,2,bytes(1536)),"UPDATE d_idle SET payload=? WHERE resource_id=?",(b"x"*1536,r)),
      "inference_assignment":(JSQL,jobrow(r,3,0),"UPDATE execution_inference_jobs SET job_json=? WHERE resource_id=?",(b"x",r)),
      "maintenance":("INSERT INTO d_history VALUES(?,?,?,?,?)",(r,3,bytes(2048),bytes(3072),bytes(3072)),"UPDATE d_history SET seal=? WHERE resource_id=?",(b"x"*3072,r)),
      "capability":("INSERT INTO execution_inference_readiness VALUES(?,?,?,?)",(*scopes[8],b"\x00",bytes(360)),"UPDATE execution_inference_readiness SET cursor=? WHERE namespace=? AND worker_id=?",(b"\x01",*scopes[0])),
    }
    # Isolate each predicate in a fresh scratch schema to avoid one trigger
    # masking another. Full combined static set separately checked below.
    for name,sql in static_rules():
        guard,op=name[len("e_guard_"):].rsplit("_",1);db=create(":memory:",name);seeds(db)
        args=cases[guard]
        reject(db,*(args[:2] if op=="insert" else args[2:]),name=guard);db.close()
    db=create(":memory:");seeds(db)
    assert db.execute("SELECT count(*) FROM sqlite_schema WHERE type='trigger'").fetchone()==(16,)
    db.execute("UPDATE execution_resource_claims SET state='UNKNOWN',state_rev=2,receipt_sha256='stop-r' WHERE resource_id=?",(r,))
    db.execute("UPDATE execution_resource_claims SET state='STOPPING',state_rev=3,receipt_sha256='stop-s' WHERE resource_id=?",(r,))
    reject(db,"UPDATE execution_resource_claims SET lease_id='changed',state='STOPPING',state_rev=4 WHERE resource_id=?",(r,))
    reject(db,"UPDATE execution_inference_readiness SET namespace=?,worker_id=? WHERE namespace=? AND worker_id=?",(*scopes[1],*scopes[0]))
    db.execute("UPDATE e_history SET recovery=? WHERE resource_id=? AND source_generation=1",(b"x"*4096,r))
    db.execute("INSERT INTO execution_inference_readiness VALUES(?,?,?,?)",(*scopes[1],b"\x00",bytes(360)))
    db.execute("DELETE FROM execution_resource_claims WHERE resource_id=?",(r,))
    reject(db,OS,owner(r,"UPDATE",4,"RESERVED",0,"orphan-new"))
    reject(db,"INSERT INTO execution_inference_readiness VALUES(?,?,?,?)",(*scopes[8],b"\x00",bytes(360)))
    reject(db,"UPDATE e_history SET intent=? WHERE resource_id=? AND source_generation=1",(b"y"*4096,r))
    log("orphan_barrier",owner_absent=True,owner_regrant_denied=True,alias_readiness_denied=True,immutable_intent_guard=True)
    log("static_guards",isolated_predicates=16,combined_count=16,stop_t6_allowed=True,old_new_alias_move_denied=True,identity_change_denied=True,own_completion_allowed=True,disjoint_resource_allowed=True,scope="scratch, not target")
    db.close()

def test_actual_static_trigger_predicates():guards()
