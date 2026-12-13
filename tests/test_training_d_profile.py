"""Static Group-D foundation only; no D execution, idle, seal or release."""
from dataclasses import replace
from hashlib import sha256
import json
import sqlite3

import pytest

import training_d_profile as dp
import training_lifecycle as lc
import training_local_resources as lr
import training_shared_resources as sr
import training_inference_fixture as inf
from training_backend import ContractError
from test_training_worker_identity import IdentityHarness,A
from test_training_shared_resources import owners

def catalogue():
    repo="fixture/model"; rev="a"*40; path="model.gguf";source="https://huggingface.co/"+repo
    digest="b"*64
    pin={"version_id":1,"source_path":path,"sha256":digest,"size_bytes":1024}
    body={"model_id":1,"repo_id":repo,"revision":rev,"status":"eligible","license":"mit",
          "admission_scope":["PURE_AI"],"artifact_pin":pin}
    meta={"repo_id":repo,"revision":rev,"source_path":path,"download_url":source+"/resolve/"+rev+"/"+path}
    snapshot=sr.canonical(body).decode()
    rows=(((1,"Fixture",1,"PURE_AI"),),
          ((1,1,"mit",1,digest,1024,source,sr.canonical(meta).decode(),None,None,None,None,None),),
          ((1,"admitted",repo,rev,snapshot),),
          ((1,1,"admitted",repo,rev,snapshot),))
    return rows,{**pin,"model_id":1,"decision_id":1,"repo_id":repo,"revision":rev,"license":"mit","scope":"PURE_AI"}

class DIdentityHarness(IdentityHarness):
    def open(self,create=False,**kw):
        if create:
            rows,self.artifact=catalogue()
            self.profile=dp.DProfile(rows,(("local-a","d-producer-a",b"1"*32),("local-b","d-producer-b",b"2"*32)))
        kw.setdefault("d_profile",self.profile)
        return super().open(create=create,**kw)

@pytest.fixture
def h(tmp_path):return DIdentityHarness(tmp_path)

def test_profile_is_independently_pinned_and_inactive(h):
    c=h.ledger.control()
    ident=json.loads(c._identity)
    assert ident["schema_version"]==9 and ident["d_profile_sha256"]==dp.pin(h.profile)
    assert len(c._identity)<=4096
    assert h.rows("PRAGMA user_version")==[(9,)]
    assert h.rows("SELECT version FROM training_schema")==[(9,)]
    with c._connection("rw") as db:
        assert dp.resolve(db,c._d_profile,h.artifact)
        assert dp.selected(db)
        assert dp.static_budget(db)<=dp.STATIC_LOGICAL
        assert db.total_changes==0
        assert len(db.execute("PRAGMA database_list").fetchall())==1
    assert owners(h)==[]
    for k in dp.D_KINDS:
        with pytest.raises(ContractError,match="D_ADAPTER_NOT_QUALIFIED"):h.grant(k,op="try-"+k)
    assert owners(h)==[] and h.rows("SELECT * FROM d_history")==[]
    h.ledger=h.open()
    assert h.ledger.control()._identity==c._identity

def test_profile_cannot_be_removed_changed_or_migrated(h):
    for p in (None,replace(h.profile,producers=(("local-a","d-producer-a",b"3"*32),h.profile.producers[1])),
              replace(h.profile,catalogue=( ((1,"Different",1,"PURE_AI"),),*h.profile.catalogue[1:]))):
        with pytest.raises(ContractError):h.open(d_profile=p)
    assert h.ledger.control()._identity==h.open().control()._identity
    with pytest.raises(FileExistsError):h.open(create=True)

def test_old_profile_unchanged_and_not_promotable(tmp_path):
    a=IdentityHarness(tmp_path)
    assert a.rows("PRAGMA user_version")==[(8,)]
    assert "d_profile_sha256" not in json.loads(a.ledger._identity)
    assert a.rows("SELECT name FROM sqlite_master WHERE name='d_history'")==[]
    old=a.grant("PREPARE_GGUF","old-synthetic")
    assert a.local().stop(old.ref,"stop-old",authority=a.stop).state=="STOPPED"
    rows,_=catalogue()
    with pytest.raises(ContractError):a.open(d_profile=dp.DProfile(rows,(("local-a","d-producer-a",b"1"*32),("local-b","d-producer-b",b"2"*32))))

@pytest.mark.parametrize("change",["version","decision","sha","scope","size","license"])
def test_resolver_exact_snapshot_denials(h,change):
    fields={"version":("version_id",2),"decision":("decision_id",2),"sha":("sha256","c"*64),
            "scope":("scope","OTHER"),"size":("size_bytes",1025),"license":("license","other")}
    k,v=fields[change]
    with h.ledger.control()._connection("rw") as db:
        assert dp.resolve(db,h.profile,h.artifact)
        with pytest.raises(ContractError):dp.resolve(db,h.profile,{**h.artifact,k:v})
    assert not owners(h)

@pytest.mark.parametrize("stmt",["UPDATE model_versions SET sha256=printf('%064d',0)",
                                 "UPDATE model_admission_decisions SET status='revoked'",
                                 "DELETE FROM model_admission_history"])
def test_catalogue_fault_does_not_authorize_or_block_independent_stop(h,stmt):
    x=h.grant("LOCAL_TRAINING_PROBE","unrelated")
    y=h.local().claim(x.ref,authority=h.op)
    h.fixture_sql(stmt)
    with h.ledger.control()._connection("rw") as db:
        with pytest.raises(ContractError):dp.resolve(db,h.profile,h.artifact)
    assert h.local().stop(y.ref,"stop-unrelated",authority=h.stop).state=="STOPPING"
    assert owners(h)[0][4]=="STOPPING"

def test_unqualified_side_row_never_authorizes(h):
    h.fixture_sql("INSERT INTO d_idle VALUES (?,?,?)",("local-a",1,b"0"*1536))
    with pytest.raises(ContractError,match="D_ADAPTER_NOT_QUALIFIED"):h.ledger.control().worker_identities(lambda:h.now).issue_fixture(A,h.identity_config[A][0],0,60,authority=h.op)
    assert owners(h)==[]

def test_catalogue_producer_and_field_bounds(h):
    bad=replace(h.profile,producers=(("local-a","d-producer-a",h.local_keys["local-a-producer"][0]),h.profile.producers[1]))
    with pytest.raises(ContractError):h.open(d_profile=bad)
    rows=h.profile.catalogue
    with pytest.raises(ContractError):h.open(d_profile=replace(h.profile,catalogue=(((1,"x"*97,1,"PURE_AI"),),*rows[1:])))

def test_profile_weighted_capacity_accounted_at_existing_boundary(h,monkeypatch):
    # Exercise exact real budget check at the new 60-slot boundary, using
    # disposable SQL sizing rows, never pretending they are valid receipts.
    c=h.ledger.control()
    with c._connection("rw") as db:
        db.execute("PRAGMA defer_foreign_keys=ON")
        # No usable history is persisted, transaction rollback guaranteed.
        db.execute("SAVEPOINT sizing")
        try:
            # 60 unbound sizing rows: use scratch SQL resource ids to test
            # arithmetic only; cannot pass the domain graph.
            for i in range(60):
                r="scratch-"+str(i)
                db.execute("INSERT INTO training_resources VALUES(?,0)",(r,))
                db.execute("INSERT INTO execution_local_history VALUES(?,1,0,?,?,NULL)",(r,b"x"*3072,"a"*64))
            inf.budget(db)
            db.execute("INSERT INTO execution_local_history VALUES('scratch-0',2,0,?,?,NULL)",(b"x"*3072,"a"*64))
            with pytest.raises(ContractError,match="INFERENCE_STORAGE_HOLD"):inf.budget(db)
        finally:
            db.execute("ROLLBACK TO sizing");db.execute("RELEASE sizing")
    assert owners(h)==[] and h.rows("SELECT * FROM execution_local_history")==[]

def test_maximum_profile_pin_and_old_envelope_compatibility(tmp_path):
    from cryptography.hazmat.primitives.asymmetric import ec
    from test_training_worker_identity import der
    from training_backend import Backend,BackendScope
    import training_tournament_chain as tc
    scopes=[("n"*94+str(i).zfill(2),"w"*94+str(i).zfill(2)) for i in range(64)]
    aliases={s:"r"*89+str(i%8) for i,s in enumerate(scopes)}
    origin="https://"+("a"*63+".")*3+"b"*60
    cfg={s:(origin,der(ec.generate_private_key(ec.SECP256R1()))) for s in scopes}
    roles=[object() for _ in range(5)]
    m={BackendScope("a"*92+str(i).zfill(4),Backend.ZEROGPU,"r"*92+str(i).zfill(4)):"c"*92+str(i).zfill(4) for i in range(256)}
    ids=tuple(range(2**53-32,2**53))
    rows,_=catalogue()
    profile=dp.DProfile(rows,tuple(("local-"+"r"*89+str(i),"d-producer-"+str(i),bytes([i])*32) for i in range(8)))
    ledger=lc.IsolatedTrainingLedger(tmp_path,operator=roles[0],observer=roles[1],reader=roles[2],stop=roles[3],
        recovery=roles[4],resource_map=m,local_aliases=aliases,worker_identities=cfg,tournaments=ids,d_profile=profile,
        clock=lambda:100,source=lambda s:None,create=True)
    identity=json.loads(ledger._identity)
    assert len(ledger._identity)<=4096 and len(identity["local_journals"])==8
    assert len(tc.check_pins(identity["tournament_pins_v1"],ids,identity["local_journals"],(identity["device"],identity["inode"])))==32
    with ledger.control()._connection("rw") as db:
        assert dp.selected(db);inf.budget(db)
    print("D maximum profile identity bytes",len(ledger._identity))
