"""Namespace-aware identity for the isolated shared-store fixture only.

No Worker endpoint, execution grant, transfer, or production schema migration.
One fixed-width retained history per configured enrollment; the existing
per-resource uncertainty journal binds every issue/revoke receipt.
"""
from dataclasses import dataclass
import hmac
import re
import secrets
import sqlite3
import struct
from hashlib import sha256
from training_backend import ContractError, _id, _int
import training_shared_resources as sr

MAX_GENERATIONS=8
# Digest, expiry, issue journal sequence, revoke journal sequence,
# issue timestamp, revoke timestamp. All slots allocated at bootstrap.
_SLOT=struct.Struct(">32sQIIQQ")
EMPTY=bytes(_SLOT.size*MAX_GENERATIONS)
IDENTITY_CAP=4*1024*1024
# A full second representation reserved, beyond the existing fourfold
# database/rollback allowance. No CP or SR live-page borrowing.
IDENTITY_LIVE_CAP=IDENTITY_CAP//8
DDL="""
CREATE TABLE execution_worker_identities(
 namespace TEXT NOT NULL, worker_id TEXT NOT NULL,
 origin TEXT NOT NULL, public_key_der BLOB NOT NULL UNIQUE,
 current_generation BLOB NOT NULL CHECK(length(current_generation)=1),
 history BLOB NOT NULL CHECK(length(history)=512),
 PRIMARY KEY(namespace,worker_id),
 FOREIGN KEY(namespace,worker_id) REFERENCES execution_resource_aliases(namespace,worker_id));
"""
_WORKER=re.compile(r"[A-Za-z0-9_-]{8,96}\Z")
_LABEL=re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
def deny(code="WORKER_IDENTITY_HOLD"):
    raise ContractError(code)

def _origin(value):
    return (type(value) is str and value.startswith("https://")
            and 1<=len(value[8:])<=253
            and all(_LABEL.fullmatch(s) for s in value[8:].split(".")))

def normalize(config,aliases):
    if config is None:config={}
    if type(config) is not dict or len(config)>sr.MAX_LOCAL_ALIASES:
        deny("WORKER_IDENTITY_CONFIGURATION")
    # Explicit provisioned subset: unconfigured aliases remain synthetic
    # only, never authenticated Worker identities.
    result={};keys=set()
    for scope,value in config.items():
        if (type(scope) is not tuple or len(scope)!=2 or scope not in aliases
                or not _id(scope[0]) or type(scope[1]) is not str or not _WORKER.fullmatch(scope[1])
                or type(value) is not tuple or len(value)!=2 or not _origin(value[0])
                or type(value[1]) is not bytes or value[1] in keys):
            deny("WORKER_IDENTITY_CONFIGURATION")
        from remote_worker_stop_observer import load_observer_key
        try:load_observer_key(value[1])
        except ValueError as exc:raise ContractError("WORKER_IDENTITY_CONFIGURATION") from exc
        keys.add(value[1]);result[scope]=value
    return result

def config_digest(config):
    return sr.hashed(sr.canonical(sorted((ns,w,origin,key.hex()) for (ns,w),(origin,key) in config.items())))

def budget(db):
    pages=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
        (SELECT name FROM sqlite_master WHERE tbl_name='execution_worker_identities')""").fetchone()[0]
    if not _int(pages) or pages>IDENTITY_LIVE_CAP:deny("WORKER_IDENTITY_STORAGE_HOLD")
    return pages

def initialize(db,config):
    db.executemany("INSERT INTO execution_worker_identities VALUES (?,?,?,?,?,?)",
        [(ns,w,origin,key,b"\0",EMPTY) for (ns,w),(origin,key) in sorted(config.items())])
    budget(db)

def check_config(db,config):
    actual=db.execute("SELECT namespace,worker_id,origin,public_key_der FROM execution_worker_identities ORDER BY namespace,worker_id").fetchall()
    if actual!=[(ns,w,origin,key) for (ns,w),(origin,key) in sorted(config.items())]:
        deny("FIXTURE_SCHEMA_OR_MAPPING")

def _receipt(uuid,resource,scope,origin,key,generation,slot,event):
    digest,expires,issued_seq,revoked_seq,issued_at,revoked_at=slot
    body={"schema":1,"store_uuid":uuid,"resource":resource,"scope":list(scope),
          "origin":origin,"key_sha256":sha256(key).hexdigest(),
          "generation":generation,"token_sha256":digest.hex(),
          "expires_at":expires,"issued_at":issued_at,"issued_sequence":issued_seq,
          "event":event,"live_allowed":False}
    if event=="REVOKE":
        body.update(revoked_at=revoked_at,journal_sequence=revoked_seq)
    else:body["journal_sequence"]=issued_seq
    return sr.hashed(sr.canonical(body))

def records(db,uuid,config,aliases,resource=None):
    """Validate compact histories; reconstruct the exact journal projection."""
    check_config(db,config)
    rows={};commits={};digests=set()
    for ns,w,origin,key,cursor,history in db.execute(
            "SELECT namespace,worker_id,origin,public_key_der,current_generation,history FROM execution_worker_identities"):
        scope=(ns,w);r="local-"+aliases[scope]
        if (type(cursor) is not bytes or len(cursor)!=1 or not 0<=cursor[0]<=MAX_GENERATIONS
                or type(history) is not bytes or len(history)!=len(EMPTY)):
            deny()
        slots=list(_SLOT.iter_unpack(history));previous=0;previous_time=0
        for g,slot in enumerate(slots,1):
            dg,expires,issue,revoked,issued_at,revoked_at=slot
            if g>cursor[0]:
                if slot!=(bytes(32),0,0,0,0,0):deny()
                continue
            if (dg==bytes(32) or dg in digests or not _int(issued_at,previous_time)
                    or not _int(expires,issued_at+60,min(issued_at+90*86400,2**53-1))
                    or not _int(issue,previous+1,2**32-1)
                    or (revoked and (not _int(revoked,issue+1,2**32-1) or not _int(revoked_at,issued_at)))
                    or (not revoked and revoked_at!=0)):
                deny()
            digests.add(dg);previous=revoked or issue;previous_time=revoked_at if revoked else issued_at
            for event,seq in (("ISSUE",issue),("REVOKE",revoked)):
                if seq and (resource is None or resource==r):
                    k=(r,seq)
                    if k in commits:deny()
                    commits[k]=_receipt(uuid,r,scope,origin,key,g,slot,event)
        rows[scope]=(cursor,history,slots)
    return rows,commits,digests

def journal_records(db,control,resource):
    _,commits,_=records(db,control._store_uuid,control._worker_identities,control._local_aliases,resource)
    return {seq:rd for (r,seq),rd in commits.items()}

def minimum_time(db,resource):
    # Same-resource accepted issue/revoke times are an additional SQL
    # lower bound for the pre-existing local clock. No credential lookup
    # on independent STOP/T6.
    minimum=0
    for history, in db.execute("""SELECT i.history FROM execution_worker_identities i
        JOIN execution_resource_aliases a USING(namespace,worker_id) WHERE a.resource_id=?""",(resource,)):
        if type(history) is not bytes or len(history)!=len(EMPTY):deny()
        for _,_,issue,revoke,issued_at,revoked_at in _SLOT.iter_unpack(history):
            if issue:minimum=max(minimum,issued_at)
            if revoke:minimum=max(minimum,revoked_at)
    return minimum

class _AuthorizationWriter(sqlite3.Connection):
    """Owned by the pinned fixture connection factory, not a public API.

    Authorization must precede all domain changes. The outer connection
    scope owns COMMIT, including the clock-only deterministic rejection.
    No adapter may start its journal PENDING while this savepoint is open.
    """
    _auth_journal=None
    _auth_control=None

    def _begin_auth(self,control,j,ctl,resource,history):
        if (self._auth_control is not control or self._auth_journal is not None
                or not self.in_transaction or self.total_changes):
            deny("WORKER_AUTH_TRANSACTION")
        now=ctl._time(self,resource,history)
        self.execute("SAVEPOINT worker_auth_action")
        self._auth_journal=j
        return now

    def commit(self):
        if self._auth_journal is not None:
            deny("WORKER_AUTH_TRANSACTION")
        return super().commit()

    def _finish_auth(self):
        if self._auth_journal is not None:
            # Finalization must remain outside the authorization savepoint;
            # never disguise a journal/COMMIT fault as domain rejection.
            if not self.in_transaction or self._auth_journal.pending is not None:
                deny("WORKER_AUTH_TRANSACTION")
            self.execute("RELEASE worker_auth_action")
            self._auth_journal=None

    def _reject_auth(self):
        if self._auth_journal is not None and self.in_transaction and self._auth_journal.pending is None:
            self.execute("ROLLBACK TO worker_auth_action")
            self.execute("RELEASE worker_auth_action")
            self._auth_journal=None
            self.commit()


@dataclass(frozen=True)
class IdentityObservation:
    store_uuid:str
    namespace:str
    worker_id:str
    resource_id:str
    credential_generation:int
    observer_sha256:str
    live_allowed:bool=False

class WorkerIdentityFixture:
    """Trusted in-process facade; returns observations, never grants."""
    def __init__(self,control,clock):
        from training_lifecycle import FixtureStopRecovery
        if type(control) is not FixtureStopRecovery or not callable(clock):
            deny("WORKER_IDENTITY_CONFIGURATION")
        self.control=control;self.clock=clock

    def _scope(self,scope,origin,authority,expected):
        c=self.control
        if (authority is not expected or type(scope) is not tuple or len(scope)!=2
                or not all(type(v) is str for v in scope) or scope not in c._worker_identities
                or type(origin) is not str or c._worker_identities[scope][0]!=origin):
            deny("UNAUTHORIZED")
        return "local-"+c._local_aliases[scope]

    def _mutation(self,scope,origin,expected_generation,ttl,authority,event):
        import training_local_resources as lr
        c=self.control;r=self._scope(scope,origin,authority,c._operator)
        if not _int(expected_generation,0,MAX_GENERATIONS):deny("WORKER_CREDENTIAL_GENERATION")
        if event=="ISSUE" and not _int(ttl,60,90*86400):deny("WORKER_CREDENTIAL_TTL")
        ctl=lr.LocalResourceFixture(c,self.clock)
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                self._scope(scope,origin,authority,c._operator)
                history,_,_=ctl._graph(db)
                j.check(db,r);j.ensure()
                rows,_,digests=records(db,c._store_uuid,c._worker_identities,c._local_aliases)
                cursor,old,slots=rows[scope];g=cursor[0]
                if g!=expected_generation:deny("WORKER_CREDENTIAL_FENCED")
                if event=="ISSUE" and g==MAX_GENERATIONS:deny("WORKER_CREDENTIAL_FULL")
                if event=="REVOKE" and g==0:deny("WORKER_CREDENTIAL_FENCED")
                key=c._worker_identities[scope][1]
                if event=="REVOKE" and slots[g-1][3]:
                    return _receipt(c._store_uuid,r,scope,origin,key,g,slots[g-1],event)
                with ctl._timed(db,r,history) as now:
                    seq=j.seq+1
                    if not _int(seq,1,2**32-1):deny("WORKER_CREDENTIAL_FULL")
                    if event=="ISSUE":
                        g+=1;token=secrets.token_urlsafe(32);dg=sha256(token.encode("ascii")).digest()
                        if dg in digests or dg==bytes(32) or not _int(now+ttl):deny("WORKER_CREDENTIAL_FENCED")
                        slots[g-1]=(dg,now+ttl,seq,0,now,0)
                    else:
                        dg,expires,issue,_,issued_at,_=slots[g-1]
                        slots[g-1]=(dg,expires,issue,seq,issued_at,now)
                    new=b"".join(_SLOT.pack(*s) for s in slots)
                    if db.execute("""UPDATE execution_worker_identities SET current_generation=?,history=?
                       WHERE namespace=? AND worker_id=? AND current_generation=? AND history=?""",
                       (bytes([g]),new,*scope,cursor,old)).rowcount!=1:
                        deny("WORKER_CREDENTIAL_FENCED")
                    rd=_receipt(c._store_uuid,r,scope,origin,key,g,slots[g-1],event)
                    records(db,c._store_uuid,c._worker_identities,c._local_aliases)
                    budget(db);sr.check_metadata_budget(db,db.execute("SELECT count(*) FROM training_checkpoints").fetchone()[0])
                    j._qualify_commit(db,r,rd)
                j._commit_qualified(db,rd)
                return (token,g,rd) if event=="ISSUE" else rd

    def issue_fixture(self,scope,origin,expected_generation,ttl,*,authority):
        return self._mutation(scope,origin,expected_generation,ttl,authority,"ISSUE")

    def revoke_fixture(self,scope,origin,expected_generation,*,authority):
        return self._mutation(scope,origin,expected_generation,0,authority,"REVOKE")

    def authenticate_fixture(self,scope,origin,token,*,authority):
        import training_local_resources as lr
        c=self.control;r=self._scope(scope,origin,authority,c._reader)
        if type(token) is not str or not 24<=len(token)<=512 or not token.isascii():
            deny("UNAUTHORIZED")
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                return self._authenticate_in_snapshot(db,j,scope,origin,token,authority=authority)

    def _authenticate_in_snapshot(self,db,j,scope,origin,token,*,authority):
        """Internal observation in a caller-owned BEGIN IMMEDIATE snapshot.

        Even poll requires a writer for the durable clock only. The caller
        must perform any domain read/write in this same transaction, before
        leaving the factory scope. No transferable authorization, nested
        transaction, external work or journal PENDING inside the savepoint.
        """
        import training_local_resources as lr
        c=self.control;r=self._scope(scope,origin,authority,c._reader)
        if (not db.in_transaction or type(j) is not lr._Journal
                or j.control is not c or j.resource!=r
                or type(token) is not str or not 24<=len(token)<=512 or not token.isascii()):
            deny("UNAUTHORIZED")
        if db.execute("PRAGMA database_list").fetchall()!=[(0,"main",str(c.path))]:
            deny("UNAUTHORIZED")
        c._check_store_file();c._validate_db(db)
        ctl=lr.LocalResourceFixture(c,self.clock)
        history,_,_=ctl._graph(db);j.check(db,r);j.ensure()
        rows,_,_=records(db,c._store_uuid,c._worker_identities,c._local_aliases)
        cursor,_,slots=rows[scope];g=cursor[0]
        if type(db) is not _AuthorizationWriter:deny("WORKER_AUTH_TRANSACTION")
        now=db._begin_auth(c,j,ctl,r,history)
        if not g:deny("UNAUTHORIZED")
        dg,expires,_,revoked,issued_at,_=slots[g-1]
        if revoked or not issued_at<=now<expires or not hmac.compare_digest(dg,sha256(token.encode("ascii")).digest()):
            deny("UNAUTHORIZED")
        budget(db)
        return IdentityObservation(c._store_uuid,*scope,r,g,sha256(c._worker_identities[scope][1]).hexdigest())

    def verify_observer_fixture(self,scope,origin,event,evidence,signature,*,authority):
        # Pure signature compatibility observation. Not terminal proof,
        # not a grant, and not a substitute for SR12 or #526 binding.
        from remote_worker_stop_observer import observation_bytes,verify_observation
        c=self.control;self._scope(scope,origin,authority,c._observer)
        if type(evidence) is not dict:deny("UNAUTHORIZED")
        snapshot=evidence.copy()
        if snapshot.get("worker_id")!=scope[1] or any(type(v) is not str for v in snapshot.values()):
            deny("UNAUTHORIZED")
        # Freeze the original signed bytes before entering the snapshot.
        message=observation_bytes(event,snapshot)
        with c._connection("ro") as db:
            self._scope(scope,origin,authority,c._observer)
            c._check_integrity(db)
            key=db.execute("SELECT public_key_der FROM execution_worker_identities WHERE namespace=? AND worker_id=?",scope).fetchone()
            if key!=(c._worker_identities[scope][1],):deny()
            verify_observation(key[0],message,signature)
        return True
