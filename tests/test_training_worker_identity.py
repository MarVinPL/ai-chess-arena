"""B4D.1 isolated enrollment identity, no execution or production routes."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import os
import sqlite3

import pytest
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import ec

import training_lifecycle as lc
import training_local_resources as lr
import training_shared_resources as sr
import training_worker_identity as wi
from training_backend import ContractError,Backend,BackendScope
from remote_worker_stop_observer import observation_bytes,StopObserverAuthenticationError
from test_training_shared_resources import SharedHarness,owners
from test_training_checkpoint import child_exit
from test_training_lifecycle_terminal import stop,locks

A=("enroll-a","same-worker")
B=("enroll-b","same-worker")
C=("enroll-c","alias-worker")
D=("enroll-a","unconfigured-worker")
def der(k):return k.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)

class IdentityHarness(SharedHarness):
    def open(self,create=False,**kw):
        if create:
            self.identity_keys={s:ec.generate_private_key(ec.SECP256R1()) for s in (A,B,C)}
            self.identity_config={s:("https://"+s[0]+".example",der(k)) for s,k in self.identity_keys.items()}
            self.identity_aliases={A:"a",B:"b",C:"a",D:"a"}
        kw.setdefault("worker_identities",self.identity_config)
        kw.setdefault("local_aliases",self.identity_aliases)
        return super().open(create=create,**kw)
    def identity(self,clock=None):
        return self.ledger.control().worker_identities(clock or (lambda:self.now))
    def issue(self,scope=A,g=0,ttl=60,**kw):
        return self.identity().issue_fixture(scope,kw.pop("origin",self.identity_config[scope][0]),g,ttl,
                                            authority=kw.pop("authority",self.op),**kw)
    def auth(self,scope,token,**kw):
        return self.identity().authenticate_fixture(scope,kw.pop("origin",self.identity_config[scope][0]),token,
                                                   authority=kw.pop("authority",self.reader),**kw)
    def revoke(self,scope=A,g=1):
        return self.identity().revoke_fixture(scope,self.identity_config[scope][0],g,authority=self.op)
    def grant(self,kind="INFERENCE",op="local-op",alias=A):
        return super().grant(kind,op,alias)

@pytest.fixture
def h(tmp_path):return IdentityHarness(tmp_path)

def test_ni01_03_same_raw_id_and_aliases(h):
    a,ga,ra=h.issue(A);b,gb,rb=h.issue(B);c,gc,rc=h.issue(C)
    assert ga==gb==gc==1 and len({ra,rb,rc})==3
    assert h.auth(A,a).resource_id==h.auth(C,c).resource_id=="local-a"
    assert h.auth(B,b).resource_id=="local-b"
    assert not h.auth(A,a).live_allowed
    for scope,token in ((B,a),(A,b),(C,a)):
        with pytest.raises(ContractError,match="UNAUTHORIZED"):h.auth(scope,token)
    x=h.grant(alias=A)
    with pytest.raises(ContractError,match="RESOURCE_BUSY"):h.grant(alias=C,op="alias-conflict")
    y=h.grant(alias=B,op="second")
    assert len(owners(h))==2
    assert h.local().stop(x.ref,"stop-a",authority=h.stop).state=="STOPPED"
    assert h.local().stop(y.ref,"stop-b",authority=h.stop).state=="STOPPED"

@pytest.mark.parametrize("kind",["wrong-origin","wrong-role","unknown","unconfigured","bad-token"])
def test_ni01_03_reject_before_authority(h,kind):
    token,_,_=h.issue()
    kwargs={"authority":h.reader}
    scope=A;origin=h.identity_config[A][0]
    if kind=="wrong-origin":origin=h.identity_config[B][0]
    elif kind=="wrong-role":kwargs["authority"]=h.op
    elif kind=="unknown":scope=("foreign","same-worker")
    elif kind=="unconfigured":scope=D
    else:token="x"
    with pytest.raises(ContractError,match="UNAUTHORIZED"):
        h.identity().authenticate_fixture(scope,origin,token,**kwargs)
    assert owners(h)==[]

@pytest.mark.parametrize("kind",["origin","key","missing","schema"])
def test_ni01_02_static_identity_pin(h,kind):
    cfg=dict(h.identity_config)
    if kind=="origin":cfg[A]=("https://other.example",cfg[A][1])
    elif kind=="key":cfg[A]=(cfg[A][0],der(ec.generate_private_key(ec.SECP256R1())))
    elif kind=="missing":cfg.pop(A)
    if kind=="schema":
        h.fixture_sql("CREATE TABLE foreign_table(x)")
        with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):h.issue()
    else:
        with pytest.raises(ContractError,match="FIXTURE_SCHEMA_OR_MAPPING"):h.open(worker_identities=cfg)

@pytest.mark.parametrize("kind",["duplicate-key","noncanonical-origin","foreign-alias","bad-der"])
def test_ni01_04_config_denied(h,kind):
    cfg=dict(h.identity_config)
    if kind=="duplicate-key":cfg[B]=(cfg[B][0],cfg[A][1])
    elif kind=="noncanonical-origin":cfg[A]=("https://A.example/",cfg[A][1])
    elif kind=="foreign-alias":cfg[("foreign","same-worker")]=("https://foreign.example",der(ec.generate_private_key(ec.SECP256R1())))
    else:cfg[A]=(cfg[A][0],b"bad")
    with pytest.raises(ContractError,match="WORKER_IDENTITY_CONFIGURATION"):
        h.open(worker_identities=cfg)

def test_ni03_rotation_revoke_replay_and_capacity(h):
    a,g,_=h.issue();x=h.grant();before=owners(h)
    h.now=101
    b,g,_=h.issue(g=1);assert g==2
    assert owners(h)==before
    with pytest.raises(ContractError,match="UNAUTHORIZED"):h.auth(A,a)
    assert h.auth(A,b).credential_generation==2
    with pytest.raises(ContractError,match="WORKER_CREDENTIAL_FENCED"):h.issue(g=1)
    rd=h.revoke(g=2);assert h.revoke(g=2)==rd
    with pytest.raises(ContractError,match="UNAUTHORIZED"):h.auth(A,b)
    for g in range(2,8):
        token,n,_=h.issue(g=g);assert n==g+1
        h.revoke(g=n)
    with pytest.raises(ContractError,match="WORKER_CREDENTIAL_FULL"):h.issue(g=8)
    h.ledger=h.open()
    assert h.rows("SELECT generation_hi FROM training_resources WHERE resource_id='local-a'")==[(1,)]
    with pytest.raises(ContractError,match="UNAUTHORIZED"):h.auth(A,token)
    assert h.local().stop(x.ref,"stop-a",authority=h.stop).state=="STOPPED"

def test_ni03_expiry_and_clock_fence(h):
    token,_,_=h.issue(ttl=60)
    h.now=159;assert h.auth(A,token).credential_generation==1
    h.now=160
    with pytest.raises(ContractError,match="UNAUTHORIZED"):h.auth(A,token)
    h.now=99
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):h.auth(A,token)
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):h.issue(g=1)

@pytest.mark.parametrize("event",["assignment","terminated","completed"])
def test_ni04_original_signature_and_wrong_scope(h,event):
    proof={"worker_id":A[1],"instance_id":"1"*32}
    if event!="assignment":proof.update(job_id="job-test-a",lease_sha256="a"*64)
    if event=="terminated":proof["request_id"]="2"*32
    if event=="completed":proof["uci"]="e2e4"
    raw=observation_bytes(event,proof)
    sig=h.identity_keys[A].sign(raw,ec.ECDSA(hashes.SHA256()))
    token,_,_=h.issue();h.revoke()
    assert h.identity().verify_observer_fixture(A,h.identity_config[A][0],event,proof,sig,authority=h.obs)
    with pytest.raises(StopObserverAuthenticationError):
        h.identity().verify_observer_fixture(B,h.identity_config[B][0],event,proof,sig,authority=h.obs)
    with pytest.raises(ContractError,match="UNAUTHORIZED"):
        h.identity().verify_observer_fixture(A,h.identity_config[A][0],event,proof,sig,authority=h.reader)
    changed={**proof,"instance_id":"f"*32}
    with pytest.raises(StopObserverAuthenticationError):
        h.identity().verify_observer_fixture(A,h.identity_config[A][0],event,changed,sig,authority=h.obs)
    assert owners(h)==[]

@pytest.mark.parametrize("kind",["lost-all","rollback","changed-key","changed-sequence"])
def test_ni03_07_history_tamper_no_new_rights(h,kind):
    token,_,_=h.issue()
    original=h.rows("SELECT current_generation,history FROM execution_worker_identities WHERE namespace=? AND worker_id=?",A)[0]
    h.issue(g=1)
    x=h.grant();c=h.local().claim(x.ref,authority=h.op)
    if kind=="lost-all":h.fixture_sql("UPDATE execution_worker_identities SET current_generation=?,history=? WHERE namespace=? AND worker_id=?",(b"\0",wi.EMPTY,*A))
    elif kind=="rollback":h.fixture_sql("UPDATE execution_worker_identities SET current_generation=?,history=? WHERE namespace=? AND worker_id=?",(*original,*A))
    elif kind=="changed-key":h.fixture_sql("UPDATE execution_worker_identities SET public_key_der=? WHERE namespace=? AND worker_id=?",(der(ec.generate_private_key(ec.SECP256R1())),*A))
    else:
        raw=h.rows("SELECT history FROM execution_worker_identities WHERE namespace=? AND worker_id=?",A)[0][0]
        changed=bytearray(raw);changed[43]^=1
        h.fixture_sql("UPDATE execution_worker_identities SET history=? WHERE namespace=? AND worker_id=?",(bytes(changed),*A))
    with pytest.raises(ContractError):h.auth(A,token)
    with pytest.raises(ContractError):h.issue(g=2)
    if kind!="changed-key":
        # Credential history loss is not a reason to block qualified STOP.
        assert h.local().stop(c.ref,"stop-a",authority=h.stop).state=="STOPPING"

def test_ni07_pending_credential_commit_and_independent_stop(h,monkeypatch):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op)
    def die(j,kind,value):
        original(j,kind,value)
        if kind=="PENDING":os._exit(73)
    original=lr._Journal.append
    def crash():
        with monkeypatch.context() as mm:
            mm.setattr(lr._Journal,"append",die)
            h.issue()
    child_exit(crash,73)
    assert h.rows("SELECT current_generation FROM execution_worker_identities WHERE namespace=? AND worker_id=?",A)==[(b"\0",)]
    with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):h.issue()
    assert h.local().stop(c.ref,"stop-a",authority=h.stop).state=="STOPPING"
    assert h.issue(B)[1]==1

def test_ni07_cloud_uncertain_and_stop_without_identity_journal(h):
    h.prepare();x=h.reserve();h.claim(x)
    token,_,_=h.issue();local=h.grant();c=h.local().claim(local.ref,authority=h.op)
    lr._path(h.path,"local-a").unlink()
    h.ledger.guard_path.unlink()
    with pytest.raises(ContractError):h.auth(A,token)
    assert h.local().stop(c.ref,"local-stop",authority=h.stop).state=="STOPPING"
    assert stop(h,x).state=="STOPPING" and len(locks(h))==3
    assert h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]

def test_ni07_commit_before_ack_retains_new_generation_but_holds_auth(h,monkeypatch):
    x=h.grant();c=h.local().claim(x.ref,authority=h.op)
    original=lr._Journal.append
    def die(j,kind,value):
        if kind=="COMMITTED":os._exit(74)
        original(j,kind,value)
    def crash():
        with monkeypatch.context() as mm:
            mm.setattr(lr._Journal,"append",die)
            h.issue()
    child_exit(crash,74)
    assert h.rows("SELECT current_generation FROM execution_worker_identities WHERE namespace=? AND worker_id=?",A)==[(b"\1",)]
    with pytest.raises(ContractError,match="LOCAL_COMMIT_HOLD"):h.issue(g=1)
    assert h.local().stop(c.ref,"stop-after-commit",authority=h.stop).state=="STOPPING"
    assert h.issue(B)[1]==1

def test_ni05_internal_snapshot_cannot_use_foreign_database_or_journal(h):
    token,_,_=h.issue()
    c=h.ledger.control();ctl=c.worker_identities(lambda:h.now)
    with lr._journal(c,"local-a") as j, c._connection("rw") as db:
        assert ctl._authenticate_in_snapshot(db,j,A,h.identity_config[A][0],token,authority=h.reader).credential_generation==1
        with pytest.raises(ContractError,match="UNAUTHORIZED"):
            ctl._authenticate_in_snapshot(db,j,B,h.identity_config[B][0],token,authority=h.reader)
    # Copied database with same contents and UUID is not the pinned connection.
    with lr._journal(c,"local-a") as j, closing(sqlite3.connect(":memory:")) as foreign:
        with closing(sqlite3.connect(c.path)) as source:source.backup(foreign)
        foreign.execute("BEGIN")
        with pytest.raises(ContractError,match="UNAUTHORIZED"):
            ctl._authenticate_in_snapshot(foreign,j,A,h.identity_config[A][0],token,authority=h.reader)

def test_ni03_stale_clock_from_identity_history(h):
    h.now=200;token,_,_=h.issue()
    h.fixture_sql("UPDATE execution_local_clock SET clock_hi=100 WHERE resource_id='local-a'")
    h.now=110
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):h.auth(A,token)
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):h.grant()

def test_ni08_full_width_fixed_history_and_journal_bound(tmp_path):
    """Actual maximum-width bootstrap and fixed-size update geometry.
    All 512 slots materialized in a scratch SQL sizing copy; no domain
    authorization or journal replay of these artificial records."""
    scopes=[("n"*94+str(i).zfill(2),"w"*94+str(i).zfill(2)) for i in range(64)]
    aliases={s:"r"*89+str(i%8) for i,s in enumerate(scopes)}
    origin="https://"+("a"*63+".")*3+"b"*60
    cfg={s:(origin,der(ec.generate_private_key(ec.SECP256R1()))) for s in scopes}
    roles=[object() for _ in range(5)]
    m={BackendScope("a"*92+str(i).zfill(4),Backend.ZEROGPU,"r"*92+str(i).zfill(4)):"c"*92+str(i).zfill(4) for i in range(256)}
    ledger=lc.IsolatedTrainingLedger(tmp_path,operator=roles[0],observer=roles[1],reader=roles[2],
        stop=roles[3],recovery=roles[4],resource_map=m,local_aliases=aliases,worker_identities=cfg,
        clock=lambda:100,source=lambda s:None,create=True)
    with ledger._read() as db:
        live=wi.budget(db)
        assert db.execute("SELECT COUNT(*) FROM execution_worker_identities").fetchone()==(64,)
        assert db.execute("PRAGMA page_size").fetchone()==(4096,)
        assert db.execute("PRAGMA freelist_count").fetchone()==(0,)
        sr.check_metadata_budget(db,0)
    # Sizing-only database, not the authority DB. Same static schema and
    # page geometry; all non-index field widths held constant from init.
    with closing(sqlite3.connect(":memory:")) as db:
        with closing(sqlite3.connect(ledger.path)) as source:source.backup(db)
        before=db.execute("PRAGMA page_count").fetchone()[0]
        for g in range(1,9):
            for i,s in enumerate(scopes):
                old=db.execute("SELECT history FROM execution_worker_identities WHERE namespace=? AND worker_id=?",s).fetchone()[0]
                for revoke in (False,True):
                    seq=2*g-1
                    slot=wi._SLOT.pack(sha256(str(i*8+g).encode()).digest(),2**53-1,seq,seq+1 if revoke else 0,2**53-1-60,2**53-1-60 if revoke else 0)
                    new=old[:(g-1)*wi._SLOT.size]+slot+old[g*wi._SLOT.size:]
                    db.execute("UPDATE execution_worker_identities SET current_generation=?,history=? WHERE namespace=? AND worker_id=?",
                               (bytes([g]),new,*s))
                    assert db.execute("PRAGMA page_count").fetchone()[0]==before
                    assert db.execute("PRAGMA freelist_count").fetchone()==(0,)
            assert wi.budget(db)==live
        assert db.execute("SELECT COUNT(*) FROM execution_worker_identities WHERE current_generation=x'08'").fetchone()==(64,)
        assert 8*live<=wi.IDENTITY_CAP
        sr.check_metadata_budget(db,0)
    # Journal format is fixed-size digest/seq pairs. Max aliases could all
    # share one resource: 64*8*(issue+revoke) plus 8 grant+claim pairs.
    # Both ACK/rollback kinds bounded; leave room for j.ensure and header.
    max_ops=64*8*2+lr.MAX_GRANTS*2
    from hashlib import sha256 as sha
    largest=max(len(lr._line([2**32-1,k,v],"f"*64))
                for k,v in (("PENDING","f"*64),("COMMITTED",2**32-1),("ROLLED_BACK",2**32-1)))
    assert 2*max_ops*largest+lr.RECORD_MAX*3<lr.JOURNAL_LIMIT
    print("identity live pages",live//4096,"live bytes",live,"eightfold bound",8*live,
          "fixed-size updates",64*8*2,"freelist growth 0; journal committed-operation bound",2*max_ops*largest+lr.RECORD_MAX*3)

def test_ni03_05_concurrent_rotation_single_cas(h):
    import threading,queue
    old,_,_=h.issue()
    x=h.grant();before=owners(h)
    gate=threading.Barrier(3);out=queue.Queue()
    def rotate():
        try:
            gate.wait(3)
            out.put(("OK",h.issue(g=1)))
        except ContractError as e:out.put(("HOLD",str(e)))
        except BaseException as e:out.put(("ERROR",type(e).__name__))
    threads=[threading.Thread(target=rotate) for _ in range(2)]
    for t in threads:t.start()
    gate.wait(3)
    for t in threads:t.join(5);assert not t.is_alive()
    results=[out.get_nowait() for _ in threads]
    assert sorted(k for k,_ in results)==["HOLD","OK"]
    assert next(v for k,v in results if k=="HOLD")=="WORKER_CREDENTIAL_FENCED"
    token,g,_=next(v for k,v in results if k=="OK")
    assert g==2 and h.auth(A,token).credential_generation==2
    with pytest.raises(ContractError,match="UNAUTHORIZED"):h.auth(A,old)
    assert owners(h)==before
    assert h.local().stop(x.ref,"stop-race",authority=h.stop).state=="STOPPED"

def test_ni04_signed_bytes_frozen_before_snapshot(h,monkeypatch):
    from contextlib import contextmanager
    p={"worker_id":A[1],"instance_id":"1"*32}
    sig=h.identity_keys[A].sign(observation_bytes("assignment",p),ec.ECDSA(hashes.SHA256()))
    c=h.ledger.control();ctl=c.worker_identities(lambda:h.now)
    original=c._connection
    @contextmanager
    def changed(*a,**kw):
        p["worker_id"]="foreign-worker"
        with original(*a,**kw) as db:yield db
    with monkeypatch.context() as mm:
        mm.setattr(c,"_connection",changed)
        assert ctl.verify_observer_fixture(A,h.identity_config[A][0],"assignment",p,sig,authority=h.obs)
    assert p["worker_id"]=="foreign-worker"
    with pytest.raises(ContractError,match="UNAUTHORIZED"):
        ctl.verify_observer_fixture(A,h.identity_config[A][0],"assignment",p,sig,authority=h.obs)
