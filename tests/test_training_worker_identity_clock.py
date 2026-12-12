"""B4D.1A: durable clock qualification; no Worker writer adapters."""
from contextlib import contextmanager
import sqlite3

import pytest

import training_local_resources as lr
import training_worker_identity as wi
from training_backend import ContractError
from test_training_worker_identity import IdentityHarness,A,B,C
from test_training_shared_resources import owners
from test_training_lifecycle_terminal import stop,locks


@pytest.fixture
def h(tmp_path):return IdentityHarness(tmp_path)


def watermark(h,resource="local-a"):
    return h.rows("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(resource,))[0][0]


@contextmanager
def writer(h,scope=A,clock=None):
    c=h.ledger.control()
    ctl=c.worker_identities(clock or (lambda:h.now))
    resource="local-"+c._local_aliases[scope]
    with lr._journal(c,resource) as j,c._connection("rw") as db:
        yield ctl,db,j


@pytest.mark.parametrize("route",["public","writer"])
def test_q1_expired_token_stays_expired_after_restart(h,route):
    token,_,_=h.issue(ttl=60)
    x=h.grant();claimed=h.local().claim(x.ref,authority=h.op)
    before=owners(h)
    history=h.rows("SELECT * FROM execution_worker_identities")
    journal=lr._path(h.path,"local-a").read_bytes()
    def auth():
        if route=="public":return h.auth(A,token)
        with writer(h) as (ctl,db,j):
            return ctl._authenticate_in_snapshot(db,j,A,h.identity_config[A][0],token,authority=h.reader)
    h.now=200
    with pytest.raises(ContractError,match="UNAUTHORIZED"):auth()
    assert watermark(h)==200
    assert h.rows("SELECT * FROM execution_worker_identities")==history
    assert lr._path(h.path,"local-a").read_bytes()==journal
    h.ledger=h.open()
    h.now=110
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):auth()
    assert watermark(h)==200
    assert owners(h)[0][4]=="UNKNOWN"
    lr._path(h.path,"local-a").unlink()
    assert h.local().stop(claimed.ref,"stop-expired",authority=h.stop).state=="STOPPING"


def test_q1_successful_poll_snapshot_commits_only_clock(h):
    token,_,_=h.issue(ttl=60)
    x=h.grant();h.local().claim(x.ref,authority=h.op)
    before=owners(h);rows=h.rows("SELECT * FROM execution_worker_identities")
    h.now=159
    with writer(h) as (ctl,db,j):
        obs=ctl._authenticate_in_snapshot(db,j,A,h.identity_config[A][0],token,authority=h.reader)
        assert not obs.live_allowed
        assert db.in_transaction
        assert db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id='local-a'").fetchone()==(159,)
        assert db.execute("SELECT resource_id,kind,generation,lease_id,state,state_rev FROM execution_resource_claims ORDER BY resource_id").fetchall()==before
    assert watermark(h)==159 and owners(h)==before
    assert h.rows("SELECT * FROM execution_worker_identities")==rows
    h.now=120
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):h.auth(A,token)


@pytest.mark.parametrize("reason",["domain","sql","wrapped-sql"])
def test_q1_later_domain_rejection_only_clock_commit(h,reason):
    token,_,_=h.issue(ttl=600)
    x=h.grant();before=owners(h)
    history=h.rows("SELECT * FROM execution_worker_identities")
    journal=lr._path(h.path,"local-a").read_bytes()
    h.now=200
    with pytest.raises(ContractError,match=("DOMAIN_HOLD" if reason=="domain" else "DATABASE_HOLD")):
        with writer(h) as (ctl,db,j):
            ctl._authenticate_in_snapshot(db,j,A,h.identity_config[A][0],token,authority=h.reader)
            # Test-only uncommitted domain mutation. Never a real grant.
            db.execute("UPDATE execution_resource_claims SET state_rev=7 WHERE resource_id='local-a'")
            if reason=="domain":raise ContractError("DOMAIN_HOLD")
            try:db.execute("SELECT no_such_column FROM execution_resource_claims")
            except sqlite3.Error as exc:
                if reason=="wrapped-sql":raise ContractError("DATABASE_HOLD") from exc
                raise
    assert owners(h)==before
    assert h.rows("SELECT * FROM execution_worker_identities")==history
    assert lr._path(h.path,"local-a").read_bytes()==journal
    assert watermark(h)==(200 if reason=="domain" else 100)
    assert h.local().stop(x.ref,"stop-domain",authority=h.stop).state=="STOPPED"


@pytest.mark.parametrize("mode",["ro","prior-write","premature-commit","premature-journal"])
def test_q1_auth_requires_clean_writer_and_explicit_finalization(h,mode):
    token,_,_=h.issue(ttl=600)
    h.now=200
    c=h.ledger.control();ctl=c.worker_identities(lambda:h.now)
    journal=lr._path(h.path,"local-a").read_bytes()
    with pytest.raises(ContractError,match="WORKER_AUTH_TRANSACTION"):
        with lr._journal(c,"local-a") as j,c._connection("ro" if mode=="ro" else "rw") as db:
            if mode=="prior-write":
                db.execute("UPDATE execution_local_clock SET clock_hi=150 WHERE resource_id='local-a'")
            ctl._authenticate_in_snapshot(db,j,A,h.identity_config[A][0],token,authority=h.reader)
            if mode=="premature-commit":db.commit()
            elif mode=="premature-journal":j._commit_qualified(db,"f"*64)
            else:raise AssertionError("unqualified auth")
    assert watermark(h)==(200 if mode.startswith("premature") else 100)
    assert lr._path(h.path,"local-a").read_bytes()==journal


def test_q1_aliases_share_clock_but_independent_resource_does_not(h):
    a,_,_=h.issue(A,ttl=60);c,_,_=h.issue(C,ttl=600);b,_,_=h.issue(B,ttl=600)
    h.now=200
    with pytest.raises(ContractError,match="UNAUTHORIZED"):h.auth(A,a)
    h.now=110
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):h.auth(C,c)
    assert h.auth(B,b).resource_id=="local-b"
    assert watermark(h)==200 and watermark(h,"local-b")==110


def test_q1_clock_sample_after_writer_acquisition(h,monkeypatch):
    # Auth observes time only inside qualified writer (not preflight).
    token,_,_=h.issue(ttl=60)
    h.now=150
    c=h.ledger.control();ctl=c.worker_identities(lambda:h.now)
    original=c._connection
    @contextmanager
    def delayed(mode,*args,**kw):
        with original(mode,*args,**kw) as db:
            if mode=="rw":h.now=161
            yield db
    with monkeypatch.context() as mm:
        mm.setattr(c,"_connection",delayed)
        with pytest.raises(ContractError,match="UNAUTHORIZED"):
            ctl.authenticate_fixture(A,h.identity_config[A][0],token,authority=h.reader)
    assert watermark(h)==161
    h.now=150
    with pytest.raises(ContractError,match="LOCAL_CLOCK_HOLD"):h.auth(A,token)


def test_q1_stop_cloud_uncertain_independent_after_expired_auth(h):
    h.prepare();x=h.reserve();h.claim(x)
    token,_,_=h.issue();y=h.grant();c=h.local().claim(y.ref,authority=h.op)
    h.now=200
    with pytest.raises(ContractError,match="UNAUTHORIZED"):h.auth(A,token)
    assert watermark(h)==200
    lr._path(h.path,"local-a").unlink();h.ledger.guard_path.unlink()
    assert h.local().stop(c.ref,"local-stop",authority=h.stop).state=="STOPPING"
    assert stop(h,x).state=="STOPPING" and len(locks(h))==3
    assert h.rows("SELECT settlement_state FROM training_quota_claims")==[("UNCERTAIN",)]


@pytest.mark.parametrize("expired",[False,True])
def test_q1_actual_busy_commit_never_returns_qualified_observation(h,expired):
    from contextlib import closing
    token,_,_=h.issue(ttl=60)
    x=h.grant();before=owners(h)
    h.now=200 if expired else 159
    with closing(sqlite3.connect(h.ledger.path,timeout=2)) as blocker:
        blocker.execute("BEGIN")
        assert blocker.execute("SELECT COUNT(*) FROM execution_worker_identities").fetchone()[0]==3
        with pytest.raises(ContractError,match="DATABASE_HOLD") as error:
            h.auth(A,token)
        assert getattr(error.value.__cause__,"sqlite_errorcode",None)==sqlite3.SQLITE_BUSY
        blocker.rollback()
    assert watermark(h)==100 and owners(h)==before
    assert h.local().stop(x.ref,"stop-busy",authority=h.stop).state=="STOPPED"


def test_q1_actual_writer_contention_samples_only_after_acquisition(h,monkeypatch):
    import threading,queue
    from contextlib import closing
    token,_,_=h.issue(ttl=60)
    h.now=150
    c=h.ledger.control()
    entered=threading.Event();sampled=threading.Event();out=queue.Queue()
    def clock():
        sampled.set();return h.now
    ctl=c.worker_identities(clock)
    original=c._connection
    @contextmanager
    def waiting(mode,*a,**kw):
        if mode=="rw":entered.set()
        with original(mode,*a,**kw) as db:yield db
    def poll():
        try:out.put(("OK",ctl.authenticate_fixture(A,h.identity_config[A][0],token,authority=h.reader)))
        except ContractError as e:out.put(("DENIED",str(e)))
        except BaseException as e:out.put(("ERROR",repr(e)))
    with closing(sqlite3.connect(c.path,timeout=2)) as blocker,monkeypatch.context() as mm:
        mm.setattr(c,"_connection",waiting)
        blocker.execute("BEGIN IMMEDIATE")
        th=threading.Thread(target=poll);th.start()
        assert entered.wait(1)
        assert not sampled.is_set()
        h.now=161
        blocker.commit()
        th.join(4);assert not th.is_alive()
        assert out.get_nowait()==("DENIED","UNAUTHORIZED")
    assert sampled.is_set() and watermark(h)==161
