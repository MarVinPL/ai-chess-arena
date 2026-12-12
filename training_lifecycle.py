"""#451 B3C: isolated fixture lifecycle and checkpoint metadata.

No production entry point, transport, STOP delivery, real terminal evidence or resume. Fixture principals/clock/resource map are trusted test
inputs, not real authentication or provider evidence.
"""
from __future__ import annotations

from contextlib import contextmanager, closing
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time
import threading
import inspect
try:
    import fcntl
except ImportError:  # Linux fixture only; no Windows/live implementation.
    fcntl = None

from training_backend import (
    AdmissionPermit, AttemptRef, Backend, BackendScope, ContractError,
    CostEvidence, ProfileEvidence, QuotaSnapshot, TrainingRequest,
    SCHEMA, MAX_AGE_SECONDS, _id, _int, _schema, digest, lineage_digest, preflight,
)

CHECKPOINT_STORE_CAP_BYTES = 2_000_000_000
# Existing AttemptRef.valid() bounds generation to interoperable JSON integers.
MAX_GENERATION = 2**53 - 1
_DB_NAME = "training-lifecycle-fixture.sqlite3"
_APP_ID = 0x41544C32
_STORE_SCHEMA = 8
_IDENTITY_NAME = "training-lifecycle-fixture.identity"
_GUARD_LIMIT = 1024 * 1024
_GUARD_NAME = "training-lifecycle-fixture.guard"
_ACTIVE = threading.local()
_DDL = """
CREATE TABLE training_schema(version INTEGER PRIMARY KEY CHECK(version=8), store_uuid TEXT NOT NULL);
CREATE TABLE training_observation_receipts(ticket INTEGER PRIMARY KEY, payload BLOB NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE training_store_policy(store_id INTEGER PRIMARY KEY CHECK(store_id=1),
 cap_bytes INTEGER NOT NULL CHECK(cap_bytes=2000000000));
CREATE TABLE training_resources(resource_id TEXT PRIMARY KEY NOT NULL,
 generation_hi INTEGER NOT NULL CHECK(generation_hi BETWEEN 0 AND 9007199254740991));
CREATE TABLE training_resource_map(account_ref TEXT NOT NULL, backend TEXT NOT NULL,
 resource_ref TEXT NOT NULL, resource_id TEXT NOT NULL REFERENCES training_resources,
 PRIMARY KEY(account_ref,backend,resource_ref));
CREATE TABLE training_account_watermarks(account_ref TEXT PRIMARY KEY NOT NULL,
 generation_hi INTEGER NOT NULL DEFAULT 0 CHECK(generation_hi BETWEEN 0 AND 9007199254740991),
 clock_hi INTEGER NOT NULL DEFAULT -1, observation_generation INTEGER NOT NULL DEFAULT 0 CHECK(observation_generation BETWEEN 0 AND 9007199254740991),
 quota_watermark INTEGER NOT NULL DEFAULT -1, cost_watermark INTEGER NOT NULL DEFAULT -1,
 failed_read_boundary INTEGER NOT NULL DEFAULT -1, current_observation_id TEXT,
 quota_digest TEXT, cost_digest TEXT);
CREATE TABLE training_seen_observations(account_ref TEXT NOT NULL REFERENCES training_account_watermarks,
 observation_id TEXT NOT NULL, observation_generation INTEGER NOT NULL,
 quota_digest TEXT NOT NULL, cost_digest TEXT NOT NULL, quota_payload BLOB NOT NULL,
 cost_payload BLOB NOT NULL, PRIMARY KEY(account_ref,observation_id),
 UNIQUE(account_ref,observation_generation));
CREATE TABLE training_fixture_profiles(account_ref TEXT NOT NULL, backend TEXT NOT NULL,
 resource_ref TEXT NOT NULL, profile_id TEXT NOT NULL, profile_digest TEXT NOT NULL,
 profile_payload BLOB NOT NULL, PRIMARY KEY(account_ref,backend,resource_ref,profile_id));
CREATE TABLE training_tasks(task_id TEXT PRIMARY KEY NOT NULL, account_ref TEXT NOT NULL,
 backend TEXT NOT NULL, resource_ref TEXT NOT NULL, lineage_sha256 TEXT NOT NULL,
 current_attempt_id INTEGER REFERENCES training_attempts(id), created_at INTEGER NOT NULL);
CREATE TABLE training_attempts(id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES training_tasks,
 account_ref TEXT NOT NULL, operation_id TEXT NOT NULL, external_attempt_id TEXT NOT NULL,
 resource_id TEXT NOT NULL REFERENCES training_resources, mapping_rev INTEGER NOT NULL CHECK(mapping_rev=1),
 lease_id TEXT NOT NULL UNIQUE, generation INTEGER NOT NULL CHECK(generation BETWEEN 1 AND 9007199254740991),
 request_sha256 TEXT NOT NULL, request_payload BLOB NOT NULL,
 permit_sha256 TEXT NOT NULL, evidence_sha256 TEXT NOT NULL, profile_sha256 TEXT NOT NULL,
 observation_id TEXT NOT NULL, observation_generation INTEGER NOT NULL,
 issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('RESERVED','DISPATCH_PENDING','UNKNOWN','STOPPING','STOPPED','COMPLETED')),
 state_rev INTEGER NOT NULL CHECK(state_rev BETWEEN 0 AND 4),
 dispatch_claim INTEGER NOT NULL CHECK(dispatch_claim IN (0,1)),
 CHECK((state='RESERVED' AND state_rev=0 AND dispatch_claim=0) OR
       (state='DISPATCH_PENDING' AND state_rev=1 AND dispatch_claim=1) OR
       (state='UNKNOWN' AND state_rev=2 AND dispatch_claim=1) OR
       (state='STOPPING' AND state_rev IN (2,3) AND dispatch_claim=1) OR
       (state='STOPPED' AND state_rev=1 AND dispatch_claim=0) OR
       (state='STOPPED' AND state_rev BETWEEN 2 AND 4 AND dispatch_claim=1) OR
       (state='COMPLETED' AND state_rev=3 AND dispatch_claim=1)),
 UNIQUE(account_ref,operation_id), UNIQUE(account_ref,external_attempt_id), UNIQUE(account_ref,generation));
CREATE TABLE training_active_locks(lock_kind TEXT NOT NULL CHECK(lock_kind IN ('backend','account','resource')),
 lock_key TEXT NOT NULL, attempt_id INTEGER NOT NULL REFERENCES training_attempts,
 generation INTEGER NOT NULL, PRIMARY KEY(lock_kind,lock_key), UNIQUE(attempt_id,lock_kind));
CREATE TABLE training_quota_claims(account_ref TEXT NOT NULL, observation_id TEXT NOT NULL,
 attempt_id INTEGER NOT NULL UNIQUE REFERENCES training_attempts, observation_generation INTEGER NOT NULL,
 seconds_reserved INTEGER NOT NULL CHECK(seconds_reserved>0), runs_reserved INTEGER NOT NULL CHECK(runs_reserved=1),
 dispatch_consumed INTEGER NOT NULL CHECK(dispatch_consumed IN (0,1)),
 settlement_state TEXT NOT NULL CHECK(settlement_state IN ('RESERVED','UNCERTAIN','CANCELLED_UNCONSUMED','SETTLED')),
 PRIMARY KEY(account_ref,observation_id));
CREATE TABLE training_stop_intents(attempt_id INTEGER PRIMARY KEY REFERENCES training_attempts,
 stop_id TEXT NOT NULL UNIQUE, payload BLOB NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE training_recovery_receipts(attempt_id INTEGER PRIMARY KEY REFERENCES training_attempts,
 payload BLOB NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE training_execution_claims(attempt_id INTEGER PRIMARY KEY REFERENCES training_attempts,
 incarnation TEXT NOT NULL UNIQUE, claimed_at INTEGER NOT NULL, nonce TEXT NOT NULL UNIQUE);
CREATE TABLE training_terminal_observations(id INTEGER PRIMARY KEY, attempt_id INTEGER NOT NULL UNIQUE REFERENCES training_attempts,
 producer_id TEXT NOT NULL, observation_id TEXT NOT NULL UNIQUE, sequence INTEGER NOT NULL,
 payload BLOB NOT NULL, sha256 TEXT NOT NULL, previous_state TEXT NOT NULL, previous_rev INTEGER NOT NULL,
 accepted_at INTEGER NOT NULL, receipt_payload BLOB NOT NULL, receipt_sha256 TEXT NOT NULL, UNIQUE(producer_id,sequence));
CREATE TABLE training_checkpoint_store(store_id INTEGER PRIMARY KEY CHECK(store_id=1),
 identity BLOB NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE training_checkpoints(checkpoint_id TEXT PRIMARY KEY NOT NULL, task_id TEXT NOT NULL,
 attempt_id INTEGER NOT NULL, step INTEGER NOT NULL CHECK(step>0),
 revision TEXT NOT NULL UNIQUE, manifest BLOB NOT NULL, sha256 TEXT NOT NULL,
 reserved_at INTEGER NOT NULL, reserved_rev INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('STAGING','COMMITTED','DELETING','DELETED')),
 UNIQUE(task_id,step));
CREATE TABLE training_storage_charges(checkpoint_id TEXT PRIMARY KEY NOT NULL,
 reserved_bytes INTEGER NOT NULL CHECK(reserved_bytes>0), metadata_bytes INTEGER NOT NULL CHECK(metadata_bytes>0),
 observed_bytes INTEGER NOT NULL CHECK(observed_bytes>=0), released INTEGER NOT NULL CHECK(released IN (0,1)));
CREATE TABLE training_checkpoint_receipts(checkpoint_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('RESERVED','COMMITTED','DELETE_INTENT','DELETED')),
 payload BLOB NOT NULL, sha256 TEXT NOT NULL, PRIMARY KEY(checkpoint_id,kind));
CREATE TABLE training_checkpoint_heads(task_id TEXT PRIMARY KEY NOT NULL,
 checkpoint_id TEXT NOT NULL UNIQUE, step INTEGER NOT NULL, manifest_sha256 TEXT NOT NULL);
CREATE TABLE training_checkpoint_pins(attempt_id INTEGER PRIMARY KEY,
 checkpoint_id TEXT NOT NULL);
CREATE TABLE training_settlements(id INTEGER PRIMARY KEY, attempt_id INTEGER NOT NULL UNIQUE REFERENCES training_attempts,
 producer_id TEXT NOT NULL, observation_id TEXT NOT NULL UNIQUE, sequence INTEGER NOT NULL,
 payload BLOB NOT NULL, sha256 TEXT NOT NULL, receipt_payload BLOB NOT NULL, receipt_sha256 TEXT NOT NULL,
 UNIQUE(producer_id,sequence));
CREATE TABLE training_resume_bindings(attempt_id INTEGER PRIMARY KEY REFERENCES training_attempts,
 predecessor_id INTEGER NOT NULL UNIQUE REFERENCES training_attempts,
 payload BLOB NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE training_resume_claim_receipts(attempt_id INTEGER PRIMARY KEY REFERENCES training_attempts,
 payload BLOB NOT NULL, sha256 TEXT NOT NULL);
"""

import training_shared_resources as sr
import training_local_resources as lr
import training_worker_identity as wi
import training_inference_fixture as inf
import training_tournament_chain as tc
import training_d_profile as dp
import training_e_profile as ep
_DDL += sr.DDL + wi.DDL + inf.DDL

def _canonical(value):
    return json.dumps(asdict(value), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _schema_rows(db):
    return tuple(db.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"))


with closing(sqlite3.connect(":memory:")) as _schema_db:
    _schema_db.executescript(_DDL)
    _EXPECTED_SCHEMA = _schema_rows(_schema_db)

_D_DDL=_DDL.replace("CHECK(version=8)","CHECK(version=9)",1)+dp.DDL
with closing(sqlite3.connect(":memory:")) as _schema_db:
    _schema_db.executescript(_D_DDL)
    _D_EXPECTED_SCHEMA=_schema_rows(_schema_db)
    _D_SCHEMA_PAGES=_schema_db.execute("SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name='sqlite_schema'").fetchone()[0]

_E_DDL=_D_DDL.replace("CHECK(version=9)","CHECK(version=10)",1)+ep.DDL
with closing(sqlite3.connect(":memory:")) as _schema_db:
    _schema_db.executescript(_E_DDL)
    _E_EXPECTED_SCHEMA=_schema_rows(_schema_db)

def _profile_schema(profile,e_profile=None):
    if e_profile is not None:
        if profile is None:raise ContractError("E_PROFILE_CONFIGURATION")
        return ep.SCHEMA,_E_EXPECTED_SCHEMA,_E_DDL
    return (_STORE_SCHEMA,_EXPECTED_SCHEMA,_DDL) if profile is None else (dp.SCHEMA,_D_EXPECTED_SCHEMA,_D_DDL)



def _guard_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


class _AdmissionGuard:
    """V2 journal under a single exclusive arbiter; no external HOLD writer."""
    RECORD_MAX = 4096

    def __init__(self, fd, header, scopes):
        self.fd = fd
        self.scopes = scopes
        self.clock = {s[0]: -1 for s in scopes}
        self.clock_pending = None
        self.clock_records = {}
        self.tx_pending = None
        # CP entries bind exact committed receipt digests. Only CP consumes
        # this projection; STOP never needs checkpoint metadata or this log.
        self.cp_transactions = {}
        self.extension_transactions = {}
        self.shared_transactions = {}
        self.pending = {}
        self.tickets = {}
        self.terminal = {}
        # Reconciliation of a predecessor is not an ACK: the replacement
        # ticket stays pending and must earn fresh evidence in its own right.
        self.superseded = {}
        self.checked_receipts = {}
        self.seq = -1
        self.last = "0"*64
        size = os.fstat(fd).st_size
        if not 0 < size <= _GUARD_LIMIT:
            raise ContractError("ADMISSION_GUARD_HOLD")
        os.lseek(fd,0,os.SEEK_SET)
        raw = bytearray()
        while len(raw)<size:
            part=os.read(fd,size-len(raw))
            if not part: raise ContractError("ADMISSION_GUARD_HOLD")
            raw.extend(part)
        if not raw.endswith(b"\n"): raise ContractError("ADMISSION_GUARD_HOLD")
        try:
            for i,line in enumerate(raw.splitlines()):
                event,chain=json.loads(line)
                if len(line)+1>self.RECORD_MAX or line+b"\n"!=self._line(event):
                    raise ContractError("ADMISSION_GUARD_HOLD")
                if i==0:
                    if type(event) is not dict or set(event)!=set(header)|{"store_uuid"}:
                        raise ContractError("FIXTURE_SCHEMA_OR_MAPPING")
                    self.uuid=event["store_uuid"]
                    if (not _hex(self.uuid,32) or _guard_bytes(event)!=_guard_bytes({**header,"store_uuid":self.uuid})):
                        raise ContractError("FIXTURE_SCHEMA_OR_MAPPING")
                else:
                    self._apply(event,chain)
                self.seq=i
                self.last=chain
        except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
            if isinstance(exc,ContractError): raise
            raise ContractError("ADMISSION_GUARD_HOLD") from exc
        # A visible but unacknowledged record can be adopted only after sync.
        os.fsync(fd)

    def _line(self,event):
        chain=sha256(self.last.encode()+_guard_bytes(event)).hexdigest()
        return _guard_bytes([event,chain])+b"\n"

    def _apply(self,event,chain):
        if type(event) is not list or len(event)<3 or not _int(event[0]) or event[0]!=self.seq+1:
            raise ContractError("ADMISSION_GUARD_HOLD")
        seq,kind,account,*args=event
        if type(account) is not str or account not in self.clock:
            raise ContractError("ADMISSION_GUARD_HOLD")
        if kind=="CLOCK_PENDING" and not args and self.clock_pending is None and self.tx_pending is None:
            self.clock_pending=(seq,account)
        elif kind in ("CLOCK_COMMITTED","CLOCK_REJECTED") and len(args)==2:
            ref,value=args
            if type(ref) is not int or self.clock_pending!=(ref,account):
                raise ContractError("ADMISSION_GUARD_HOLD")
            if kind=="CLOCK_COMMITTED":
                if not _int(value) or value<max(self.clock.values()):
                    raise ContractError("ADMISSION_GUARD_HOLD")
                self.clock[account]=value
                self.clock_records[account]=seq
            elif type(value) is not int or not 0<=value<max(self.clock.values()):
                raise ContractError("ADMISSION_GUARD_HOLD")
            self.clock_pending=None
        elif kind=="OBSERVATION_PENDING" and len(args)==7 and self.clock_pending is None and self.tx_pending is None:
            backend,resource,now,boundary,prev,clock_ref,predecessor=args
            scope=(account,backend,resource)
            old=self.pending.get(account)
            if (scope not in self.scopes or not _int(now) or now!=self.clock[account]
                    or type(boundary) is not int or not -1<=boundary<=now
                    or type(clock_ref) is not int or clock_ref!=self.clock_records.get(account) or clock_ref!=seq-1
                    or type(prev) is not int or prev!=(old if old is not None else -1)
                    or boundary!=(now if old is not None else -1)):
                raise ContractError("ADMISSION_GUARD_HOLD")
            if (predecessor is not None
                    and (old is None or type(predecessor) is not list or len(predecessor)!=2
                         or predecessor[0] not in ("OBSERVATION_COMMITTED","OBSERVATION_REJECTED")
                         or not _hex(predecessor[1],64))):
                raise ContractError("ADMISSION_GUARD_HOLD")
            if old is not None:
                # None is explicit evidence of no committed receipt at the
                # reconciliation snapshot, not an omitted verification.
                self.superseded[old]=tuple(predecessor) if predecessor is not None else None
            self.tickets[seq]=(scope,now,boundary,chain)
            self.pending[account]=seq
        elif kind in ("OBSERVATION_COMMITTED","OBSERVATION_REJECTED") and len(args)==2 and self.clock_pending is None and self.tx_pending is None:
            ref,receipt=args
            if (type(ref) is not int or self.pending.get(account)!=ref
                    or not _hex(receipt,64) or ref in self.terminal):
                raise ContractError("ADMISSION_GUARD_HOLD")
            self.terminal[ref]=(kind,receipt)
            del self.pending[account]
        elif kind=="TX_PENDING" and len(args) in (2,3) and self.tx_pending is None and self.clock_pending is None:
            operation,request_sha=args[:2]
            if operation in sr.GRANT_OPS:
                if len(args)!=3 or not _hex(args[2],64):raise ContractError("ADMISSION_GUARD_HOLD")
                self.shared_transactions[seq]=(account,operation,args[2],None,request_sha)
            elif len(args)!=2:raise ContractError("ADMISSION_GUARD_HOLD")
            if (operation not in ("T1","T2","T3","CP_INIT","CP_RESERVE","CP_PROMOTE","CP_DELETE_INTENT","CP_DELETE_DONE","QS_SETTLE","RESUME_T1","RESUME_T2")
                    or (operation in ("T1","T2","RESUME_T1","RESUME_T2") and account in self.pending) or not _hex(request_sha,64)):
                raise ContractError("ADMISSION_GUARD_HOLD")
            self.tx_pending=(seq,account)
            if operation.startswith("CP_"):
                self.cp_transactions[seq]=(account,operation,request_sha,None)
            elif operation in ("QS_SETTLE","RESUME_T1","RESUME_T2"):
                self.extension_transactions[seq]=(account,operation,request_sha,None)
        elif kind=="TX_RESOLVED" and len(args)==2:
            ref,outcome=args
            if type(ref) is not int or self.tx_pending!=(ref,account) or outcome not in ("COMMITTED","ROLLED_BACK"):
                raise ContractError("ADMISSION_GUARD_HOLD")
            if ref in self.cp_transactions:
                entry=self.cp_transactions[ref]
                self.cp_transactions[ref]=(*entry[:3],outcome)
            if ref in self.extension_transactions:
                entry=self.extension_transactions[ref]
                self.extension_transactions[ref]=(*entry[:3],outcome)
            if ref in self.shared_transactions:
                entry=self.shared_transactions[ref]
                self.shared_transactions[ref]=(*entry[:3],outcome,entry[4])
            self.tx_pending=None
        else:
            raise ContractError("ADMISSION_GUARD_HOLD")

    def ensure(self,records):
        if self.clock_pending is not None:
            raise ContractError("CLOCK_HOLD")
        if self.tx_pending is not None:
            raise ContractError("COMMIT_HOLD")
        # Reserve one terminal record for each outstanding observation. A
        # superseding operation may leave the old ticket charged conservatively.
        if os.fstat(self.fd).st_size+(records+len(self.pending))*self.RECORD_MAX>_GUARD_LIMIT:
            raise ContractError("ADMISSION_GUARD_FULL")

    def _append(self,event):
        event=[self.seq+1,*event]
        raw=self._line(event)
        if len(raw)>self.RECORD_MAX or os.fstat(self.fd).st_size+len(raw)>_GUARD_LIMIT:
            raise ContractError("ADMISSION_GUARD_FULL")
        if os.write(self.fd,raw)!=len(raw):
            raise ContractError("ADMISSION_GUARD_HOLD")
        os.fsync(self.fd)
        chain=json.loads(raw)[1]
        self._apply(event,chain)
        self.seq+=1
        self.last=chain

    def sample(self,account,source,db_hi=-1):
        if self.clock_pending is not None:
            raise ContractError("CLOCK_HOLD")
        self._append(["CLOCK_PENDING",account])
        ref=self.seq
        now=source()
        if not _int(now):
            raise ContractError("CLOCK_HOLD")
        if now<max(self.clock.values()):
            self._append(["CLOCK_REJECTED",account,ref,now])
            raise ContractError("CLOCK_REGRESSION")
        if now<db_hi:
            # Unknown relation to durable DB time: retain unresolved barrier.
            raise ContractError("CLOCK_REGRESSION")
        self._append(["CLOCK_COMMITTED",account,ref,now])
        return now

    def begin_observation(self,scope,now):
        account,backend,resource=scope
        prev=self.pending.get(account,-1)
        # checked_receipts is populated only by the validated SQLite snapshot
        # under this same arbiter. The new fsynced record binds the predecessor's
        # exact outcome/digest (or absence) before invoking any fresh source.
        predecessor=self.checked_receipts.get(prev) if prev!=-1 else None
        self._append(["OBSERVATION_PENDING",account,backend,resource,now,now if prev!=-1 else -1,prev,self.clock_records[account],
                      list(predecessor) if predecessor is not None else None])
        return self.seq

    def finish_observation(self,account,ticket,error,receipt):
        if type(ticket) is not int or self.pending.get(account)!=ticket or not _hex(receipt,64):
            raise ContractError("OBSERVATION_TICKET_FENCED")
        self._append(["OBSERVATION_REJECTED" if error else "OBSERVATION_COMMITTED",account,ticket,receipt])


    def commit_action(self,db,account,operation,request_sha):
        # This is an uncertainty fence, not a second attempt ledger. An
        # interrupted COMMIT cannot give a second right to claim.
        event=["TX_PENDING",account,operation,request_sha]
        if operation in sr.GRANT_OPS:
            row=db.execute("SELECT sha256 FROM execution_training_history WHERE journal_sequence=?",(self.seq+1,)).fetchone()
            if row is None:raise ContractError("SHARED_RESOURCE_HISTORY")
            sr.check_training_commitments(db,self,(self.seq+1,account,operation,row[0],request_sha))
            event.append(row[0])
        self._append(event)
        ref=self.seq
        try:
            db.commit()
        except sqlite3.Error as exc:
            if getattr(exc,"sqlite_errorcode",None)==sqlite3.SQLITE_BUSY and db.in_transaction:
                db.rollback()
                self._append(["TX_RESOLVED",account,ref,"ROLLED_BACK"])
            # Non-BUSY or ambiguous results retain the durable pending fence.
            raise
        self._append(["TX_RESOLVED",account,ref,"COMMITTED"])


def _hex(value,size):
    return type(value) is str and len(value)==size and all(c in "0123456789abcdef" for c in value)


@dataclass(frozen=True)
class FixtureReservation:
    permit: AdmissionPermit
    state: str
    state_rev: int

    @property
    def live_allowed(self):
        return False

    @property
    def synthetic(self):
        return True


def _roles(operator,observer,reader,stop,recovery):
    roles=(operator,observer,reader,stop,recovery)
    if any(x is None for x in roles) or len({id(x) for x in roles})!=len(roles):
        raise ContractError("AUTHORITY_SEPARATION")


def _map_digest(mapping):
    return sha256(_guard_bytes(sorted((s.account_ref,s.backend.value,s.resource_ref,k)
                                      for s,k in mapping.items()))).hexdigest()


def _file_identity(path,profile=None,e_profile=None):
    # Never open/close an extra descriptor for the DB inode. POSIX advisory
    # locks are process-wide; closing any such fd can drop SQLite's locks.
    # Header/app ID/schema/UUID are validated through SQLite, not raw reads.
    try:
        st=os.stat(path,follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o077:
            raise ContractError("FIXTURE_DATABASE")
        version,schema,_=_profile_schema(profile,e_profile)
        return {"device":st.st_dev,"inode":st.st_ino,"application_id":_APP_ID,
                "schema_version":version,"schema_sha256":sha256(_guard_bytes(schema)).hexdigest(),
                **({} if profile is None else {"d_profile_sha256":dp.pin(profile)}),
                **({} if e_profile is None else {"e_profile_sha256":ep.pin(e_profile)})}
    except OSError as exc:raise ContractError("FIXTURE_DATABASE") from exc


def _load_store_identity(path,mapping,terminal_config,settlement_config,aliases=None,local_producers=None,worker_identities=None,tournaments=(),profile=None,e_profile=None):
    # This file is trusted initialization configuration, independent of the
    # admission journal. It is never reconstructed from a database on reopen.
    try:
        fd=os.open(path.with_name(_IDENTITY_NAME),os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o077 or not 0<st.st_size<=4096:
                raise ContractError("FIXTURE_STORE_IDENTITY")
            raw=f.read(4097)
        data=json.loads(raw)
        pins=lr.check_pins(data["local_journals"],aliases or {})
        tc.check_pins(data["tournament_pins_v1"],tournaments,pins,(data["device"],data["inode"]))
        expected={**_file_identity(path,profile,e_profile),"mapping_sha256":_map_digest(mapping),"local_aliases_sha256":sr.config_digest(aliases or {}),
            "local_producers_sha256":lr.config_digest(local_producers or {}),"worker_identities_sha256":wi.config_digest(worker_identities or {}),"local_journals":pins,"tournament_pins_v1":data["tournament_pins_v1"],"tournament_config_sha256":tc.config_digest(tournaments),"terminal_config_sha256":_terminal_config_digest(terminal_config),"settlement_config_sha256":_terminal_config_digest(settlement_config),"store_uuid":data["store_uuid"]}
        if not _hex(data["store_uuid"],32) or _guard_bytes(expected)!=raw:
            raise ContractError("FIXTURE_SCHEMA_OR_MAPPING")
        return raw,data["store_uuid"]
    except (OSError,ValueError,TypeError,KeyError) as exc:
        if isinstance(exc,ContractError):raise
        raise ContractError("FIXTURE_STORE_IDENTITY") from exc


def _init_store_identity(path,mapping,uuid,terminal_config,settlement_config,aliases=None,local_producers=None,worker_identities=None,tournaments=(),profile=None,e_profile=None):
    identity=_file_identity(path,profile,e_profile)
    pins=lr.initialize_anchors(path.parent,aliases or {},uuid,local_producers or {},identity["schema_sha256"])
    tournament_pins=tc.initialize(path.parent,tournaments,uuid,_map_digest(mapping),identity["schema_sha256"])
    raw=_guard_bytes({**identity,"mapping_sha256":_map_digest(mapping),"local_aliases_sha256":sr.config_digest(aliases or {}),
        "local_producers_sha256":lr.config_digest(local_producers or {}),"worker_identities_sha256":wi.config_digest(worker_identities or {}),"local_journals":pins,"tournament_pins_v1":tournament_pins,"tournament_config_sha256":tc.config_digest(tournaments),"terminal_config_sha256":_terminal_config_digest(terminal_config),"settlement_config_sha256":_terminal_config_digest(settlement_config),"store_uuid":uuid})
    if len(raw)>4096:raise ContractError("FIXTURE_STORE_IDENTITY")
    with os.fdopen(os.open(path.with_name(_IDENTITY_NAME),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"wb") as stream:
        stream.write(raw);stream.flush();os.fsync(stream.fileno())
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


@dataclass(frozen=True)
class FixtureStopReceipt:
    ref: AttemptRef
    stop_id: str
    state: str
    state_rev: int
    accepted: bool
    release_allowed: bool
    @property
    def synthetic(self):return True
    @property
    def live_allowed(self):return False


def _stop_payload(uuid,ref,resource,request_sha,stop_id,prior,rev,claimed):
    state="STOPPING" if claimed else "STOPPED"
    return _guard_bytes({"schema":1,"store_uuid":uuid,"ref":asdict(ref),"resource_id":resource,
        "mapping_rev":1,"request_sha256":request_sha,"stop_id":stop_id,
        "principal":"fixture-stop","previous_state":prior,"previous_rev":rev,
        "state":state,"state_rev":rev+1,"dispatch_claim":claimed,
        "delivery_state":"PENDING" if claimed else "NOT_REQUIRED",
        "local_no_dispatch":not claimed,"origin":"SYNTHETIC_FIXTURE"})


def _recovery_payload(uuid,ref,resource,request_sha):
    return _guard_bytes({"schema":1,"store_uuid":uuid,"ref":asdict(ref),"resource_id":resource,
        "mapping_rev":1,"request_sha256":request_sha,"principal":"fixture-recovery",
        "previous_state":"DISPATCH_PENDING","previous_rev":1,"state":"UNKNOWN","state_rev":2,
        "origin":"SYNTHETIC_FIXTURE"})


# Terminal fixture keys are trusted configuration, not caller credentials.
# HMAC is deliberately fixture-only: verifier and trusted harness share keys.
def _terminal_config(producers,mapping):
    if producers is None:producers={}
    if type(producers) is not dict or len(producers)>32:
        raise ContractError("TERMINAL_CONFIGURATION")
    result={}
    for producer,pair in producers.items():
        if (not _id(producer) or type(pair) is not tuple or len(pair)!=2
                or type(pair[0]) is not bytes or len(pair[0])!=32
                or type(pair[1]) is not tuple or not pair[1] or len(pair[1])>256
                or any(type(scope) is not BackendScope or not scope.valid() or scope not in mapping for scope in pair[1])
                or len(set(pair[1]))!=len(pair[1])):
            raise ContractError("TERMINAL_CONFIGURATION")
        result[producer]=(pair[0],pair[1])
    if len({v[0] for v in result.values()})!=len(result):
        raise ContractError("TERMINAL_CONFIGURATION")
    return result


def _terminal_config_digest(config):
    return sha256(_guard_bytes(sorted((producer,sha256(key).hexdigest(),
                    sorted((s.account_ref,s.backend.value,s.resource_ref) for s in scopes))
                    for producer,(key,scopes) in config.items()))).hexdigest()


def _incarnation(uuid,ref,request_sha,claimed_at,nonce):
    # A single synthetic incarnation assigned at T2, not a provider handle.
    return sha256(_guard_bytes(["fixture-execution-v1",uuid,asdict(ref),request_sha,claimed_at,nonce])).hexdigest()


@dataclass(frozen=True)
class TerminalEvidenceV1:
    store_uuid: str
    producer_id: str
    observation_id: str
    ref: AttemptRef
    request_sha256: str
    resource_id: str
    mapping_rev: int
    execution_incarnation: str
    sequence: int
    observed_at: int
    expected_rev: int
    terminal_state: str
    execution_ended: bool
    joined: bool
    restart_fenced: bool
    evidence_sha256: str
    signature: str
    origin: str="SYNTHETIC_FIXTURE"
    schema: int=1

    def body(self):
        data=asdict(self)
        del data["evidence_sha256"],data["signature"]
        return _guard_bytes(data)

    def valid(self):
        return (type(self.schema) is int and self.schema==1
                and _hex(self.store_uuid,32) and _id(self.producer_id) and _id(self.observation_id)
                and type(self.ref) is AttemptRef and self.ref.valid()
                and _hex(self.request_sha256,64) and _id(self.resource_id)
                and type(self.mapping_rev) is int and self.mapping_rev==1
                and _hex(self.execution_incarnation,64) and _int(self.sequence,1)
                and _int(self.observed_at) and _int(self.expected_rev,1,3)
                and type(self.terminal_state) is str and self.terminal_state in ("STOPPED","COMPLETED")
                and self.execution_ended is True and self.joined is True and self.restart_fenced is True
                and type(self.origin) is str and self.origin=="SYNTHETIC_FIXTURE"
                and _hex(self.evidence_sha256,64) and _hex(self.signature,64))


def _verify_terminal(proof,config,uuid):
    if type(proof) is not TerminalEvidenceV1 or not proof.valid():
        raise ContractError("TERMINAL_EVIDENCE")
    if proof.store_uuid!=uuid or proof.producer_id not in config:
        raise ContractError("TERMINAL_UNAUTHORIZED")
    key,scopes=config[proof.producer_id]
    if proof.ref.scope not in scopes:
        raise ContractError("TERMINAL_UNAUTHORIZED")
    body=proof.body()
    if len(body)>4096 or sha256(body).hexdigest()!=proof.evidence_sha256:
        raise ContractError("TERMINAL_DIGEST")
    mac=hmac.new(key,b"arena-training-terminal-v1\x00"+body,sha256).hexdigest()
    if not hmac.compare_digest(mac,proof.signature):
        raise ContractError("TERMINAL_SIGNATURE")


def _terminal_parse(payload):
    if type(payload) is not bytes or not 0<len(payload)<=8192:
        raise ContractError("TERMINAL_EVIDENCE")
    data=json.loads(payload)
    ref=dict(data["ref"])
    scope=dict(ref["scope"])
    scope["backend"]=Backend(scope["backend"])
    ref["scope"]=BackendScope(**scope)
    data["ref"]=AttemptRef(**ref)
    proof=TerminalEvidenceV1(**data)
    if _guard_bytes(asdict(proof))!=payload:
        raise ContractError("TERMINAL_EVIDENCE")
    return proof


@dataclass(frozen=True)
class FixtureTerminalReceipt:
    ref: AttemptRef
    observation_id: str
    state: str
    state_rev: int
    evidence_sha256: str
    release_allowed: bool=True
    @property
    def synthetic(self):return True
    @property
    def live_allowed(self):return False


def _terminal_receipt_payload(aid,proof,payload,prior,rev,now):
    return _guard_bytes({"schema":1,"kind":"TERMINAL","attempt_id":aid,
        "store_uuid":proof.store_uuid,"ref":asdict(proof.ref),"producer_id":proof.producer_id,
        "observation_id":proof.observation_id,"evidence_sha256":proof.evidence_sha256,
        "signed_payload_sha256":sha256(payload).hexdigest(),
        "previous_state":prior,"previous_rev":rev,"accepted_at":now,
        "state":proof.terminal_state,"state_rev":rev+1,"release_allowed":True,
        "origin":"SYNTHETIC_FIXTURE","live_allowed":False})


def _terminal_transition(prior,rev,state):
    return ((prior,rev) in (("DISPATCH_PENDING",1),("UNKNOWN",2),("STOPPING",2),("STOPPING",3))
            and (state=="STOPPED" or state=="COMPLETED" and prior=="UNKNOWN"))


def _settlement_config(producers,mapping,terminal,roles):
    try:
        config=_terminal_config(producers,mapping)
    except ContractError as exc:
        raise ContractError("SETTLEMENT_CONFIGURATION") from exc
    keys={v[0] for v in config.values()}
    if (keys & {v[0] for v in terminal.values()} or set(config)&set(terminal)
            or any(type(role) is bytes and role in keys for role in roles)):
        raise ContractError("SETTLEMENT_CONFIGURATION")
    return config


@dataclass(frozen=True)
class SettlementEvidenceV1:
    store_uuid: str
    producer_id: str
    observation_id: str
    sequence: int
    observed_at: int
    ref: AttemptRef
    execution_incarnation: str
    request_sha256: str
    resource_id: str
    mapping_rev: int
    claim_id: int
    quota_observation_id: str
    observation_generation: int
    original_claim_sha256: str
    terminal_receipt_sha256: str
    hardware: str
    plan: str
    seconds_reserved: int
    runs_reserved: int
    seconds_charged: int
    runs_charged: int
    time_resets_at: int | None
    runs_resets_at: int | None
    final_time: bool
    final_runs: bool
    no_outstanding_execution: bool
    no_outstanding_liability: bool
    overquota_seconds: int
    cost_microusd: int
    evidence_sha256: str
    signature: str
    origin: str="SYNTHETIC_FIXTURE"
    schema: int=1

    def body(self):
        data=asdict(self)
        del data["evidence_sha256"],data["signature"]
        return _guard_bytes(data)

    def valid(self):
        return (type(self.schema) is int and self.schema==1 and type(self.origin) is str and self.origin=="SYNTHETIC_FIXTURE"
            and _hex(self.store_uuid,32) and _id(self.producer_id) and _id(self.observation_id)
            and _int(self.sequence,1) and _int(self.observed_at)
            and type(self.ref) is AttemptRef and self.ref.valid()
            and all(_hex(v,64) for v in (self.execution_incarnation,self.request_sha256,
                self.original_claim_sha256,self.terminal_receipt_sha256,self.evidence_sha256,self.signature))
            and _id(self.resource_id) and type(self.mapping_rev) is int and self.mapping_rev==1
            and _int(self.claim_id,1) and _id(self.quota_observation_id) and _int(self.observation_generation,1)
            and type(self.hardware) is str and self.hardware in ("large","xlarge") and type(self.plan) is str and self.plan=="FREE"
            and _int(self.seconds_reserved,1) and _int(self.runs_reserved,1,1)
            and _int(self.seconds_charged,0,self.seconds_reserved) and _int(self.runs_charged,0,self.runs_reserved)
            and all(v is None or _int(v) for v in (self.time_resets_at,self.runs_resets_at))
            and self.final_time is True and self.final_runs is True and self.no_outstanding_execution is True
            and self.no_outstanding_liability is True and _int(self.overquota_seconds,0,0)
            and _int(self.cost_microusd,0,0))


@dataclass(frozen=True)
class FixtureSettlementReceipt:
    ref: AttemptRef
    observation_id: str
    receipt_sha256: str

    @property
    def state(self):return "SETTLED"
    @property
    def synthetic(self):return True
    @property
    def live_allowed(self):return False


def _parse_ref(raw):
    value=dict(raw)
    scope=dict(value["scope"])
    scope["backend"]=Backend(scope["backend"])
    value["scope"]=BackendScope(**scope)
    ref=AttemptRef(**value)
    if not ref.valid() or _guard_bytes(asdict(ref))!=_guard_bytes(raw):
        raise ContractError("RESERVATION_INCONSISTENT")
    return ref


def _verify_settlement(proof,config,uuid):
    if type(proof) is not SettlementEvidenceV1 or not proof.valid():
        raise ContractError("SETTLEMENT_EVIDENCE")
    if proof.store_uuid!=uuid or proof.producer_id not in config:
        raise ContractError("SETTLEMENT_UNAUTHORIZED")
    key,scopes=config[proof.producer_id]
    if proof.ref.scope not in scopes:
        raise ContractError("SETTLEMENT_UNAUTHORIZED")
    raw=proof.body()
    if len(raw)>8192 or sha256(raw).hexdigest()!=proof.evidence_sha256:
        raise ContractError("SETTLEMENT_DIGEST")
    if not hmac.compare_digest(hmac.new(key,b"arena-training-settlement-v1\x00"+raw,sha256).hexdigest(),proof.signature):
        raise ContractError("SETTLEMENT_SIGNATURE")


def _settlement_parse(raw):
    if type(raw) is not bytes or not 0<len(raw)<=16384:
        raise ContractError("SETTLEMENT_EVIDENCE")
    data=json.loads(raw)
    data["ref"]=_parse_ref(data["ref"])
    proof=SettlementEvidenceV1(**data)
    if _guard_bytes(asdict(proof))!=raw:
        raise ContractError("SETTLEMENT_EVIDENCE")
    return proof


def _settlement_binding(db,proof):
    """Check original reservation, immutable execution and exact terminal.
    No balance calculation or storage I/O."""
    row=db.execute("""SELECT a.id,a.state,a.dispatch_claim,a.resource_id,a.request_sha256,
        a.task_id,a.external_attempt_id,a.lease_id,a.generation,t.backend,t.resource_ref,
        e.incarnation,tobs.receipt_sha256,tobs.accepted_at,a.request_payload
        FROM training_attempts a JOIN training_tasks t ON t.task_id=a.task_id
        JOIN training_execution_claims e ON e.attempt_id=a.id
        JOIN training_terminal_observations tobs ON tobs.attempt_id=a.id
        WHERE a.account_ref=? AND a.operation_id=?""",(proof.ref.scope.account_ref,proof.ref.operation_id)).fetchone()
    if (row is None or (row[0],*row[2:5])!=(proof.claim_id,1,proof.resource_id,proof.request_sha256)
            or row[1] not in ("STOPPED","COMPLETED")
            or row[5:13]!=(proof.ref.task_id,proof.ref.attempt_id,proof.ref.lease_id,proof.ref.generation,
                proof.ref.scope.backend.value,proof.ref.scope.resource_ref,proof.execution_incarnation,proof.terminal_receipt_sha256)
            or proof.observed_at<row[13]):
        raise ContractError("SETTLEMENT_BINDING")
    claim=db.execute("SELECT * FROM training_quota_claims WHERE attempt_id=?",(proof.claim_id,)).fetchone()
    if (claim is None or claim[:7]!=(proof.ref.scope.account_ref,proof.quota_observation_id,proof.claim_id,
            proof.observation_generation,proof.seconds_reserved,proof.runs_reserved,1)
            or claim[7] not in ("UNCERTAIN","SETTLED")
            or sha256(_guard_bytes([*claim[:7],"UNCERTAIN"])).hexdigest()!=proof.original_claim_sha256):
        raise ContractError("SETTLEMENT_BINDING")
    quota=db.execute("""SELECT quota_payload,cost_payload FROM training_seen_observations
        WHERE account_ref=? AND observation_id=? AND observation_generation=?""",
        (claim[0],claim[1],claim[3])).fetchone()
    if quota is None:
        raise ContractError("SETTLEMENT_BINDING")
    q,c=map(json.loads,quota)
    if (json.loads(row[14])["plan"]["hardware"]!=proof.hardware
            or q["hardware"]!=proof.hardware or c["plan"]!=proof.plan
            or (q["time_resets_at"],q["runs_resets_at"])!=(proof.time_resets_at,proof.runs_resets_at)):
        raise ContractError("SETTLEMENT_BINDING")
    return claim


def _settlement_receipt(proof,raw,now,og,sequence):
    return _guard_bytes({"schema":1,"kind":"SETTLED","origin":"SYNTHETIC_FIXTURE",
        "claim_id":proof.claim_id,"evidence_sha256":sha256(raw).hexdigest(),
        "account_ref":proof.ref.scope.account_ref,"observation_generation":og,
        "accepted_at":now,"journal_sequence":sequence,"live_allowed":False})


def _check_settlements(db,config,uuid):
    settled=set()
    sequences={};boundaries={}
    try:
        for aid,producer,obs,seq,raw,rd,receipt,receipt_sha in db.execute("""SELECT attempt_id,producer_id,observation_id,sequence,
            payload,sha256,receipt_payload,receipt_sha256 FROM training_settlements ORDER BY id"""):
            proof=_settlement_parse(raw)
            _verify_settlement(proof,config,uuid)
            claim=_settlement_binding(db,proof)
            body=json.loads(receipt)
            now,og,js=body["accepted_at"],body["observation_generation"],body["journal_sequence"]
            account=proof.ref.scope.account_ref
            hi=db.execute("SELECT observation_generation,clock_hi FROM training_account_watermarks WHERE account_ref=?",(account,)).fetchone()
            prev=boundaries.get(account,(-1,-1,-1))
            if ((aid,producer,obs,seq)!=(proof.claim_id,proof.producer_id,proof.observation_id,proof.sequence)
                    or rd!=sha256(raw).hexdigest() or receipt_sha!=sha256(receipt).hexdigest()
                    or claim[7]!="SETTLED" or aid in settled
                    or seq<=sequences.get(producer,0) or not _int(now,proof.observed_at)
                    or now-proof.observed_at>MAX_AGE_SECONDS or hi is None
                    or not _int(og,claim[3],hi[0]) or now>hi[1] or not _int(js,1)
                    or now<prev[0] or og<prev[1] or js<=prev[2]
                    or receipt!=_settlement_receipt(proof,raw,now,og,js)):
                raise ContractError("SETTLEMENT_LEDGER")
            settled.add(aid);sequences[producer]=seq;boundaries[account]=(now,og,js)
        if settled!={r[0] for r in db.execute("SELECT attempt_id FROM training_quota_claims WHERE settlement_state='SETTLED'")}:
            raise ContractError("SETTLEMENT_LEDGER")
        return settled,boundaries
    except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
        if isinstance(exc,ContractError):raise
        raise ContractError("SETTLEMENT_LEDGER") from exc


def _check_extension_history(db,guard,proposed=None):
    """Exact receipt commitments in the existing journal, including absence
    under an unresolved COMMIT. No synthesized ACK or rollback inference."""
    expected={}
    pending=None
    for seq,(account,op,rd,outcome) in guard.extension_transactions.items():
        key=(account,op,rd)
        if outcome=="COMMITTED":
            if key in expected:raise ContractError("RESUME_SETTLEMENT_HISTORY")
            expected[key]=seq
        elif outcome is None:
            if pending is not None or guard.tx_pending!=(seq,account):
                raise ContractError("RESUME_SETTLEMENT_HISTORY")
            pending=(key,seq)
    if proposed is not None:
        key,seq=proposed
        if key in expected or pending is not None:raise ContractError("RESUME_SETTLEMENT_HISTORY")
        expected[key]=seq
    actual={}
    for table,column,op in (("training_settlements","receipt_payload","QS_SETTLE"),
            ("training_resume_bindings","payload","RESUME_T1"),
            ("training_resume_claim_receipts","payload","RESUME_T2")):
        sha_col="receipt_sha256" if op=="QS_SETTLE" else "sha256"
        for account,raw,rd in db.execute(f"""SELECT a.account_ref,x.{column},x.{sha_col}
            FROM {table} x LEFT JOIN training_attempts a ON a.id=x.attempt_id"""):
            try:
                body=json.loads(raw)
                seq=body["journal_sequence"]
                key=(account,op,rd)
                if (not _id(account) or type(raw) is not bytes or rd!=sha256(raw).hexdigest()
                        or _guard_bytes(body)!=raw or not _int(seq,1) or key in actual):
                    raise ContractError("RESUME_SETTLEMENT_HISTORY")
                actual[key]=seq
            except (TypeError,ValueError,KeyError) as exc:
                if isinstance(exc,ContractError):raise
                raise ContractError("RESUME_SETTLEMENT_HISTORY") from exc
    if any(actual.get(k)!=v for k,v in expected.items()):
        raise ContractError("RESUME_SETTLEMENT_HISTORY")
    extra={k:v for k,v in actual.items() if k not in expected}
    if extra and (pending is None or extra!={pending[0]:pending[1]}):
        raise ContractError("RESUME_SETTLEMENT_HISTORY")
    return actual


def _resume_info(db,aid):
    row=db.execute("SELECT predecessor_id,payload,sha256 FROM training_resume_bindings WHERE attempt_id=?",(aid,)).fetchone()
    if row is None:return None
    predecessor,raw,rd=row
    body=json.loads(raw)
    if (type(raw) is not bytes or rd!=sha256(raw).hexdigest() or _guard_bytes(body)!=raw
            or set(body)!={"schema","kind","origin","attempt_id","predecessor_id","predecessor",
                "checkpoint_id","revision","manifest_sha256","step","next_optimizer_step","source_attempt_id",
                "permit_sha256","journal_sequence","live_allowed"}
            or type(body["schema"]) is not int or body["schema"]!=1 or body["kind"]!="RESUME_T1"
            or body["origin"]!="SYNTHETIC_FIXTURE" or body["live_allowed"] is not False
            or not _int(body["attempt_id"],1) or body["attempt_id"]!=aid
            or not _int(body["predecessor_id"],1) or body["predecessor_id"]!=predecessor
            or not _id(body["checkpoint_id"]) or not _hex(body["revision"],32)
            or not _hex(body["manifest_sha256"],64) or not _hex(body["permit_sha256"],64)
            or not _int(body["step"],1,MAX_GENERATION-1)
            or not _int(body["next_optimizer_step"],2) or body["next_optimizer_step"]!=body["step"]+1
            or not _int(body["source_attempt_id"],1)
            or not _int(body["journal_sequence"],1)):
        raise ContractError("RESERVATION_INCONSISTENT")
    return body,_parse_ref(body["predecessor"]),rd


def _resume_claim_payload(aid,binding_sha,incarnation,now,seq):
    return _guard_bytes({"schema":1,"kind":"RESUME_T2","origin":"SYNTHETIC_FIXTURE",
        "attempt_id":aid,"binding_sha256":binding_sha,"incarnation":incarnation,
        "accepted_at":now,"journal_sequence":seq,"live_allowed":False})


class IsolatedTrainingLedger:
    """Trusted local fixture harness. Not suitable for untrusted filesystem/clients."""

    def __init__(self, directory, *, operator, observer, reader, resource_map, clock, source, stop=None, recovery=None, terminal_producers=None, settlement_producers=None, local_aliases=None, local_terminal_producers=None, worker_identities=None, tournaments=None, d_profile=None, e_profile=None, create=False):
        _roles(operator,observer,reader,stop,recovery)
        if (type(resource_map) is not dict or not resource_map or len(resource_map)>256
                or any(type(s) is not BackendScope or not s.valid() or not _id(k)
                       for s,k in resource_map.items()) or not callable(clock) or not callable(source) or inspect.iscoroutinefunction(source) or inspect.isgeneratorfunction(source) or inspect.isasyncgenfunction(source)):
            raise ContractError("FIXTURE_CONFIGURATION")
        directory = Path(directory)
        if not directory.is_dir() or directory.is_symlink() or type(create) is not bool:
            raise ContractError("FIXTURE_DIRECTORY")
        if fcntl is None:
            raise ContractError("FIXTURE_PLATFORM_HOLD")
        self.path = directory.resolve() / _DB_NAME
        self.guard_path = self.path.with_name(_GUARD_NAME)
        self._operator, self._observer, self._reader = operator, observer, reader
        self._stop,self._recovery=stop,recovery
        self._map, self._clock, self._source = dict(resource_map), clock, source
        self._local_aliases=sr.normalize_aliases(local_aliases,self._map)
        self._worker_identities=wi.normalize(worker_identities,self._local_aliases)
        self._tournaments=tc.normalize(tournaments,self._worker_identities)
        self._terminal_config=_terminal_config(terminal_producers,self._map)
        self._settlement_config=_settlement_config(settlement_producers,self._map,self._terminal_config,(operator,observer,reader,stop,recovery))
        self._local_producers=lr.producers(local_terminal_producers,self._local_aliases,
            tuple(v[0] for v in (*self._terminal_config.values(),*self._settlement_config.values()))+
            tuple(x for x in (operator,observer,reader,stop,recovery) if type(x) is bytes))
        self._d_profile=dp.normalize(d_profile,self._local_aliases,
            tuple(v[0] for v in (*self._terminal_config.values(),*self._settlement_config.values(),*self._local_producers.values()))+
            tuple(x for x in (operator,observer,reader,stop,recovery) if type(x) is bytes))
        self._e_profile=ep.normalize(e_profile,self._local_aliases,self._worker_identities,self._d_profile,
            tuple(v[0] for v in (*self._terminal_config.values(),*self._settlement_config.values(),*self._local_producers.values()))+
            tuple(x for x in (operator,observer,reader,stop,recovery) if type(x) is bytes),
            tuple(self._terminal_config)+tuple(self._settlement_config)+tuple(self._local_producers))
        if create:
            tc.reserve_bootstrap(self.path.parent,self._local_aliases,self._tournaments,self._worker_identities)
            if self._worker_identities:
                fs=os.statvfs(self.path.parent)
                if fs.f_bavail*fs.f_frsize<wi.IDENTITY_CAP+lr.JOURNAL_AGGREGATE+lr.HISTORY_CAP:
                    raise ContractError("WORKER_IDENTITY_STORAGE_HOLD")
            if (self.guard_path.exists() or self.guard_path.is_symlink() or
                    os.path.lexists(self.path.with_name(_IDENTITY_NAME))):
                raise FileExistsError(self.guard_path)
            # Explicit new file only, never migrate/open an existing DB for initialization.
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            store_uuid=secrets.token_hex(16)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                version,_,ddl=_profile_schema(self._d_profile,self._e_profile)
                db.executescript(ddl)
                db.execute(f"PRAGMA application_id={_APP_ID}")
                db.execute(f"PRAGMA user_version={version}")
                db.execute("INSERT INTO training_schema VALUES (?,?)",(version,store_uuid))
                db.execute("INSERT INTO training_store_policy VALUES (1,?)",(CHECKPOINT_STORE_CAP_BYTES,))
                db.executemany("INSERT INTO training_resources VALUES (?,0)",[(k,) for k in sr.resource_ids(self._map,self._local_aliases)])
                db.executemany("INSERT INTO execution_resource_aliases VALUES (?,?,?)",sr.alias_rows(self._local_aliases))
                db.executemany("INSERT INTO execution_local_clock VALUES (?,0)",
                               [(r,) for r in sorted({a[2] for a in sr.alias_rows(self._local_aliases)})])
                db.executemany("INSERT INTO training_resource_map VALUES (?,?,?,?)",self._map_rows())
                wi.initialize(db,self._worker_identities)
                inf.initialize(db,self._worker_identities)
                if self._d_profile is not None:dp.initialize(db,self._d_profile)
                inf.budget(db)
                sr.check_metadata_budget(db,0)
            _init_store_identity(self.path,self._map,store_uuid,self._terminal_config,self._settlement_config,self._local_aliases,self._local_producers,self._worker_identities,self._tournaments,self._d_profile,self._e_profile)
            # A missing guard on reopen is HOLD, never regenerated from SQLite.
            with closing(os.fdopen(os.open(self.guard_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb")) as stream:
                header = {**self._guard_header(os.fstat(stream.fileno())),"store_uuid":store_uuid}
                raw = _guard_bytes([header, sha256(b"0"*64 + _guard_bytes(header)).hexdigest()]) + b"\n"
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            dirfd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        if create and self._tournaments:tc.check_root(self.path.parent)
        self._identity,self._store_uuid=_load_store_identity(self.path,self._map,self._terminal_config,self._settlement_config,self._local_aliases,self._local_producers,self._worker_identities,self._tournaments,self._d_profile,self._e_profile)
        with self._guard():
            with self._read() as db:
                self._check_reservations(db)
                needs_recovery=db.execute("SELECT 1 FROM execution_resource_claims WHERE state='DISPATCH_PENDING'").fetchone()
            if needs_recovery:
                # Trusted initialization, before this ledger can accept admission.
                # Same writer serialization as T4, never sample admission clock.
                self.control().recover_fixture(authority=self._recovery)

    def control(self):
        return FixtureStopRecovery(self.path.parent,operator=self._operator,observer=self._observer,
            reader=self._reader,stop=self._stop,recovery=self._recovery,resource_map=self._map,terminal_producers=self._terminal_config,settlement_producers=self._settlement_config,local_aliases=self._local_aliases,local_terminal_producers=self._local_producers,worker_identities=self._worker_identities,tournaments=self._tournaments,d_profile=self._d_profile,e_profile=self._e_profile)

    def _check_store_file(self):
        if _load_store_identity(self.path,self._map,self._terminal_config,self._settlement_config,self._local_aliases,self._local_producers,self._worker_identities,self._tournaments,self._d_profile,self._e_profile)!=(self._identity,self._store_uuid):
            raise ContractError("FIXTURE_STORE_IDENTITY")

    def _guard_header(self,guard_stat):
        # The independently initialized identity pins the inode. Never open
        # a raw descriptor of the DB (even before BEGIN: another thread may
        # hold a SQLite transaction in this process).
        ident=_file_identity(self.path,self._d_profile,self._e_profile)
        return {"schema":2,"device":ident["device"],"inode":ident["inode"],
                "guard_device":guard_stat.st_dev,"guard_inode":guard_stat.st_ino,
                "source":"trusted-synchronous-fixture-v2",
                "receipt_history":1,"checkpoint_history":1,"settlement_resume_history":1,"shared_resource_history":1,"store_schema":ident["schema_version"],
                "mapping":_map_digest(self._map),"terminal_config":_terminal_config_digest(self._terminal_config),
                "settlement_config":_terminal_config_digest(self._settlement_config),"local_aliases":sr.config_digest(self._local_aliases),"local_producers":lr.config_digest(self._local_producers),"worker_identities":wi.config_digest(self._worker_identities),"tournament_chain_v1":tc.config_digest(self._tournaments),
                **({} if self._d_profile is None else {"d_profile_sha256":dp.pin(self._d_profile)}),
                **({} if self._e_profile is None else {"e_profile_sha256":ep.pin(self._e_profile)})}

    @contextmanager
    def _guard(self):
        fd=None
        if getattr(_ACTIVE,"held",False):
            raise ContractError("ARBITER_REENTRY")
        try:
            fd=os.open(self.guard_path,os.O_RDWR|os.O_APPEND|os.O_NOFOLLOW)
            st=os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode & 0o077:
                raise ContractError("ADMISSION_GUARD_HOLD")
            deadline=time.monotonic()+2
            while True:
                try:
                    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic()>=deadline:
                        raise ContractError("ADMISSION_GUARD_BUSY")
                    time.sleep(.01)
            if not os.path.samestat(st,os.stat(self.guard_path,follow_symlinks=False)):
                raise ContractError("ADMISSION_GUARD_HOLD")
            _ACTIVE.held=True
            guard=_AdmissionGuard(fd,self._guard_header(st),{self._scope_key(s) for s in self._map})
            identity=(st.st_dev,st.st_ino,guard.uuid)
            if getattr(self,"_guard_identity",identity)!=identity:
                raise ContractError("FIXTURE_SCHEMA_OR_MAPPING")
            self._guard_identity=identity
            if self._store_uuid!=guard.uuid:
                raise ContractError("FIXTURE_SCHEMA_OR_MAPPING")
            self._prepare_db()
            with self._read() as db:
                self._check_receipts(db,guard)
                _check_extension_history(db,guard)
                sr.check_training_commitments(db,guard)
            yield guard
        except OSError as exc:
            raise ContractError("ADMISSION_GUARD_HOLD") from exc
        finally:
            _ACTIVE.held=False
            if fd is not None: os.close(fd)

    def _sample_clock(self):
        try:
            return self._clock()
        except Exception:
            return None

    @staticmethod
    def _check_integrity(db):
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
            raise ContractError("DATABASE_HOLD")

    def _prepare_db(self):
        # A normal read-only preflight cannot roll back a hot journal.
        # Recovery is allowed ONLY under the verified, inode-bound fixture guard.
        try:
            with self._read():
                pass
        except ContractError as exc:
            if getattr(exc.__cause__, "sqlite_errorcode", None) != sqlite3.SQLITE_READONLY_ROLLBACK:
                raise
            with self._connection("rw") as db:
                self._check_integrity(db)
                self._check_reservations(db)

    def _map_rows(self):
        return sorted((s.account_ref,s.backend.value,s.resource_ref,k) for s,k in self._map.items())

    def _validate_db(self,db):
        version,schema,_=_profile_schema(self._d_profile,self._e_profile)
        if (db.execute("PRAGMA application_id").fetchone()!=(_APP_ID,)
                or db.execute("PRAGMA user_version").fetchone()!=(version,)
                or _schema_rows(db)!=schema
                or db.execute("SELECT version,store_uuid FROM training_schema").fetchall()!=[(version,self._store_uuid)]
                or db.execute("SELECT * FROM training_store_policy").fetchall()!=[(1,CHECKPOINT_STORE_CAP_BYTES)]
                or db.execute("SELECT * FROM training_resource_map ORDER BY account_ref,backend,resource_ref").fetchall()!=self._map_rows()
                or db.execute("SELECT resource_id FROM training_resources ORDER BY resource_id").fetchall()!=[(k,) for k in sr.resource_ids(self._map,self._local_aliases)]
                or db.execute("SELECT * FROM execution_resource_aliases ORDER BY namespace,worker_id").fetchall()!=sr.alias_rows(self._local_aliases)):
            raise ContractError("FIXTURE_SCHEMA_OR_MAPPING")
        wi.check_config(db,self._worker_identities)
        if self._e_profile is not None:
            from training_e_admission import precheck
            precheck(db)

    def _check_receipts(self,db,guard):
        """Cross-bind immutable observation outcomes and current account pointers."""
        receipts={}
        latest={}
        seen=set()
        try:
            for ticket,payload,rd in db.execute("SELECT ticket,payload,sha256 FROM training_observation_receipts ORDER BY ticket"):
                body=json.loads(payload)
                accepted=guard.tickets.get(ticket)
                if (accepted is None or sha256(payload).hexdigest()!=rd or _guard_bytes(body)!=payload
                        or set(body)!={"ticket","acceptance","scope","state","error"}
                        or type(body["ticket"]) is not int or body["ticket"]!=ticket
                        or body["acceptance"]!=accepted[3] or body["scope"]!=list(accepted[0])
                        or body["error"] not in (None,"REJECTED")):
                    raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
                state=body["state"]
                if (type(state) is not list or len(state)!=7 or not _int(state[0],1)
                        or any(type(v) is not int or not -1<=v<=MAX_GENERATION for v in state[4:])):
                    raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
                account=accepted[0][0]
                previous=latest.get(account,(0,None,None,None,-1,-1,-1))
                if (state[0]!=min(previous[0]+1,MAX_GENERATION)
                        or state[6]<previous[6]
                        or (state[0]==MAX_GENERATION and body["error"] is None)):
                    raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
                if body["error"] is None:
                    if state[4]<=previous[4] or state[5]<=previous[5]:
                        raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
                    if not _id(state[1]) or not _hex(state[2],64) or not _hex(state[3],64):
                        raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
                    pair=db.execute("""SELECT observation_generation,quota_digest,cost_digest,quota_payload,cost_payload FROM training_seen_observations
                              WHERE account_ref=? AND observation_id=?""",(account,state[1])).fetchone()
                    if (pair is None or pair[:3]!=tuple([state[0],state[2],state[3]])
                            or sha256(pair[3]).hexdigest()!=state[2] or sha256(pair[4]).hexdigest()!=state[3]):
                        raise ContractError("OBSERVATION_LEDGER_MISMATCH")
                    seen.add((account,state[1]))
                elif state[1:4]!=[None,None,None] or tuple(state[4:6])!=previous[4:6]:
                    raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
                receipts[ticket]=("OBSERVATION_REJECTED" if body["error"] else "OBSERVATION_COMMITTED",rd)
                latest[account]=tuple(state)
            if any(receipts.get(ticket)!=value for ticket,value in guard.terminal.items()):
                raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
            # A superseded ticket must retain precisely the outcome observed
            # during reconciliation, including an explicit absence. A missing
            # historical rejection cannot disappear behind a newer good pair.
            if any(receipts.get(ticket)!=value for ticket,value in guard.superseded.items()):
                raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
            if set(receipts)-set(guard.terminal)-set(guard.superseded)-set(guard.pending.values()):
                raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
            if seen!=set(db.execute("SELECT account_ref,observation_id FROM training_seen_observations")):
                raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
            for row in db.execute("""SELECT account_ref,observation_generation,current_observation_id,quota_digest,cost_digest,
                quota_watermark,cost_watermark,failed_read_boundary FROM training_account_watermarks"""):
                state=latest.pop(row[0],(0,None,None,None,-1,-1,-1))
                # Saturation can only deny new eligibility; retain rejection path.
                if tuple(row[1:])!=state and not (row[1]==MAX_GENERATION and tuple(row[2:])==state[1:]):
                    raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
            if latest:
                raise ContractError("OBSERVATION_RECEIPT_MISMATCH")
            guard.checked_receipts=dict(receipts)
        except (ValueError,TypeError,KeyError,IndexError) as exc:
            if isinstance(exc,ContractError):raise
            raise ContractError("OBSERVATION_RECEIPT_MISMATCH") from exc

    def _check_reservations(self, db):
        """Verify active fences and immutable local terminal/recovery history."""
        self._check_integrity(db)
        attempts = db.execute("""SELECT a.id,a.task_id,a.account_ref,a.operation_id,a.external_attempt_id,
            a.resource_id,a.generation,a.request_sha256,a.request_payload,a.observation_id,
            a.observation_generation,a.dispatch_claim,a.lease_id,a.permit_sha256,a.evidence_sha256,
            a.profile_sha256,a.issued_at,a.expires_at,a.state,a.state_rev,t.account_ref,t.backend,t.resource_ref,
            t.lineage_sha256,t.current_attempt_id
            FROM training_attempts a LEFT JOIN training_tasks t ON t.task_id=a.task_id""").fetchall()
        # Multiple attempts are allowed only as one linear, terminal-fenced
        # chain with a single root and exactly one current head.
        if {a[1] for a in attempts}!={t[0] for t in db.execute("SELECT task_id FROM training_tasks")}:
            raise ContractError("RESERVATION_INCONSISTENT")
        settled,_=_check_settlements(db,self._settlement_config,self._store_uuid)
        expected_bindings=set()
        expected_resume_claims=set()
        chains={}
        for attempt_row in attempts:
            chains.setdefault(attempt_row[1],[]).append(attempt_row)
        for chain in chains.values():
            chain.sort(key=lambda a:a[6])
        predecessor_by_id={}
        ancestors_by_id={}
        for chain in chains.values():
            if chain[-1][24]!=chain[-1][0]:
                raise ContractError("RESERVATION_INCONSISTENT")
            ancestors=set()
            for i,a in enumerate(chain):
                if i and (chain[i-1][6]>=a[6] or chain[i-1][18]!="STOPPED"):
                    raise ContractError("RESERVATION_INCONSISTENT")
                predecessor_by_id[a[0]]=chain[i-1] if i else None
                ancestors_by_id[a[0]]=frozenset(ancestors)
                ancestors.add(a[0])
        expected_locks, expected_claims = set(), set()
        expected_stops,expected_recoveries=set(),set()
        expected_executions,expected_terminals=set(),set()
        try:
            for (aid,task,account,op,attempt,resource,gen,request_sha,payload,oid,og,claimed,
                 lease,permit_sha,evidence_sha,profile_sha,issued,expires,state,rev,ta,backend,ref,lineage,head) in attempts:
                scope = BackendScope(account, Backend(backend), ref)
                request = json.loads(payload)
                plan = request["plan"]
                rref = AttemptRef(scope,task,op,attempt,lease,gen)
                previous=predecessor_by_id[aid]
                binding=_resume_info(db,aid)
                if previous is None:
                    if binding is not None:raise ContractError("RESERVATION_INCONSISTENT")
                    permit=AdmissionPermit(SCHEMA,"submit",request_sha,evidence_sha,rref,issued,expires,oid,og,profile_sha)
                else:
                    if binding is None:raise ContractError("RESERVATION_INCONSISTENT")
                    info,pref,bd=binding
                    previous_ref=AttemptRef(scope,task,previous[3],previous[4],previous[12],previous[6])
                    if (info["predecessor_id"]!=previous[0] or pref!=previous_ref
                            or info["source_attempt_id"] not in ancestors_by_id[aid]
                            or info["permit_sha256"]!=permit_sha
                            or previous[15]!=profile_sha or previous[23]!=lineage
                            or previous[2]!=account or previous[5]!=resource
                            or previous[16]>issued):
                        raise ContractError("RESERVATION_INCONSISTENT")
                    previous_binding=_resume_info(db,previous[0])
                    if previous_binding is not None and info["step"]<previous_binding[0]["step"]:
                        raise ContractError("RESERVATION_INCONSISTENT")
                    expected_bindings.add(aid)
                    permit=AdmissionPermit(SCHEMA,"resume",request_sha,evidence_sha,rref,issued,expires,oid,og,profile_sha,
                        info["manifest_sha256"],pref)
                if (not scope.valid() or not rref.valid() or scope.backend is not Backend.ZEROGPU
                        or ta != account or (head != aid and state not in ("STOPPED","COMPLETED")) or self._map.get(scope) != resource
                        or _guard_bytes(request) != payload or sha256(payload).hexdigest() != request_sha
                        or (request["task_id"],request["account_ref"],request["backend"],request["resource_ref"],
                            request["operation_id"],request["attempt_id"]) != (task,account,backend,ref,op,attempt)
                        or digest(permit) != permit_sha or type(plan["allocations"]) is not int or plan["allocations"] != 1
                        or plan["hardware"] not in ("large","xlarge")
                        or not _int(plan["work_seconds"],1,86400) or not _int(plan["reserve_seconds"],1,86400)):
                    raise ContractError("RESERVATION_INCONSISTENT")
                del request["operation_id"], request["attempt_id"]
                if sha256(_guard_bytes(request)).hexdigest() != lineage:
                    raise ContractError("RESERVATION_INCONSISTENT")
                rh=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(resource,)).fetchone()
                ah=db.execute("SELECT generation_hi FROM training_account_watermarks WHERE account_ref=?",(account,)).fetchone()
                terminal=state in ("STOPPED","COMPLETED")
                if (rh is None or ah is None or (min(rh[0],ah[0])<gen if terminal else (rh!=(gen,) or ah!=(gen,)))
                        or db.execute("SELECT observation_generation FROM training_seen_observations WHERE account_ref=? AND observation_id=?",(account,oid)).fetchone()!=(og,)):
                    raise ContractError("RESERVATION_INCONSISTENT")
                prior_state,prior_rev=state,rev
                execution=db.execute("SELECT incarnation,claimed_at,nonce FROM training_execution_claims WHERE attempt_id=?",(aid,)).fetchone()
                if claimed:
                    if (execution is None or not _int(execution[1],issued,expires)
                            or not _hex(execution[2],64)
                            or execution[0]!=_incarnation(self._store_uuid,rref,request_sha,execution[1],execution[2])):
                        raise ContractError("RESERVATION_INCONSISTENT")
                    expected_executions.add(aid)
                    if binding is not None:
                        cr=db.execute("SELECT payload,sha256 FROM training_resume_claim_receipts WHERE attempt_id=?",(aid,)).fetchone()
                        if cr is None:raise ContractError("RESERVATION_INCONSISTENT")
                        cb=json.loads(cr[0])
                        if (not _int(cb["journal_sequence"],info["journal_sequence"]+2)
                                or cr[0]!=_resume_claim_payload(aid,bd,execution[0],execution[1],cb["journal_sequence"])
                                or cr[1]!=sha256(cr[0]).hexdigest()):
                            raise ContractError("RESERVATION_INCONSISTENT")
                        expected_resume_claims.add(aid)
                if terminal and claimed:
                    row=db.execute("""SELECT producer_id,observation_id,sequence,payload,sha256,previous_state,previous_rev,accepted_at,
                        receipt_payload,receipt_sha256 FROM training_terminal_observations WHERE attempt_id=?""",(aid,)).fetchone()
                    if row is None:raise ContractError("RESERVATION_INCONSISTENT")
                    proof=_terminal_parse(row[3])
                    _verify_terminal(proof,self._terminal_config,self._store_uuid)
                    prior_state,prior_rev=row[5:7]
                    if (row[:3]!=(proof.producer_id,proof.observation_id,proof.sequence)
                            or sha256(row[3]).hexdigest()!=row[4] or proof.ref!=rref
                            or proof.request_sha256!=request_sha or proof.resource_id!=resource
                            or proof.execution_incarnation!=execution[0] or proof.observed_at<execution[1]
                            or proof.expected_rev!=prior_rev or rev!=prior_rev+1 or proof.terminal_state!=state
                            or not _int(row[7]) or not 0<=row[7]-proof.observed_at<=MAX_AGE_SECONDS
                            or not _terminal_transition(prior_state,prior_rev,state)):
                        raise ContractError("RESERVATION_INCONSISTENT")
                    receipt=_terminal_receipt_payload(aid,proof,row[3],prior_state,prior_rev,row[7])
                    if row[8:]!=(receipt,sha256(receipt).hexdigest()):
                        raise ContractError("RESERVATION_INCONSISTENT")
                    expected_terminals.add(aid)
                if (prior_state,prior_rev,claimed) not in (("RESERVED",0,0),("DISPATCH_PENDING",1,1),
                        ("UNKNOWN",2,1),("STOPPING",2,1),("STOPPING",3,1),("STOPPED",1,0)):
                    raise ContractError("RESERVATION_INCONSISTENT")
                if prior_state in ("STOPPING","STOPPED"):
                    stop=db.execute("SELECT stop_id,payload,sha256 FROM training_stop_intents WHERE attempt_id=?",(aid,)).fetchone()
                    if stop is None or not _id(stop[0]):
                        raise ContractError("RESERVATION_INCONSISTENT")
                    prior="RESERVED" if not claimed else ("UNKNOWN" if prior_rev==3 else "DISPATCH_PENDING")
                    payload=_stop_payload(self._store_uuid,rref,resource,request_sha,stop[0],prior,prior_rev-1,claimed)
                    if stop[1:]!=(payload,sha256(payload).hexdigest()):
                        raise ContractError("RESERVATION_INCONSISTENT")
                    expected_stops.add(aid)
                if prior_state=="UNKNOWN" or prior_state=="STOPPING" and prior_rev==3:
                    payload=_recovery_payload(self._store_uuid,rref,resource,request_sha)
                    if db.execute("SELECT payload,sha256 FROM training_recovery_receipts WHERE attempt_id=?",(aid,)).fetchone()!=(payload,sha256(payload).hexdigest()):
                        raise ContractError("RESERVATION_INCONSISTENT")
                    expected_recoveries.add(aid)
                if not terminal:
                    expected_locks.update((kind,key,aid,gen) for kind,key in (("backend",backend),("account",account),("resource",resource)))
                seconds = (plan["work_seconds"]+plan["reserve_seconds"])*(2 if plan["hardware"]=="xlarge" else 1)
                expected_claims.add((account,oid,aid,og,seconds,1,claimed,
                    "SETTLED" if aid in settled else "UNCERTAIN" if claimed else "CANCELLED_UNCONSUMED" if terminal else "RESERVED"))
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            if isinstance(exc, ContractError):
                raise
            raise ContractError("RESERVATION_INCONSISTENT") from exc
        if (set(db.execute("SELECT * FROM training_active_locks")) != expected_locks
                or set(db.execute("SELECT * FROM training_quota_claims")) != expected_claims
                or {r[0] for r in db.execute("SELECT attempt_id FROM training_stop_intents")}!=expected_stops
                or {r[0] for r in db.execute("SELECT attempt_id FROM training_recovery_receipts")}!=expected_recoveries
                or {r[0] for r in db.execute("SELECT attempt_id FROM training_execution_claims")}!=expected_executions
                or {r[0] for r in db.execute("SELECT attempt_id FROM training_terminal_observations")}!=expected_terminals
                or {r[0] for r in db.execute("SELECT attempt_id FROM training_resume_bindings")}!=expected_bindings
                or {r[0] for r in db.execute("SELECT attempt_id FROM training_resume_claim_receipts")}!=expected_resume_claims):
            raise ContractError("RESERVATION_INCONSISTENT")
        seqs={}
        for producer,seq in db.execute("SELECT producer_id,sequence FROM training_terminal_observations ORDER BY id"):
            if not _int(seq,1) or seq<=seqs.get(producer,0):
                raise ContractError("RESERVATION_INCONSISTENT")
            seqs[producer]=seq
        sr.check_training(db,self._store_uuid)
        lr.check_graph(db,self._store_uuid,self._local_aliases,self._local_producers,self)

    @contextmanager
    def _connection(self,mode,action=None):
        self._check_store_file()
        if not self.path.is_file() or self.path.is_symlink():
            raise ContractError("FIXTURE_DATABASE")
        try:
            # Only the isolated identity control writer can own the auth
            # clock savepoint. Ordinary cloud/local/STOP connections retain
            # the previous transaction behavior.
            identity_writer=(mode=="rw" and action is None and type(self) is FixtureStopRecovery
                             and bool(self._worker_identities))
            options={"factory":wi._AuthorizationWriter} if identity_writer else {}
            with closing(sqlite3.connect(self.path.as_uri()+"?mode="+mode, uri=True, timeout=2, **options)) as db:
                if identity_writer:db._auth_control=self
                db.execute("PRAGMA foreign_keys=ON")
                if mode=="rw":
                    db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if mode=="rw" else "BEGIN")
                self._check_store_file()
                self._validate_db(db)
                with db:
                    try:
                        yield db
                    except ContractError as exc:
                        # SQL/COMMIT failures wrapped as ContractError are
                        # not deterministic domain denials.
                        if identity_writer and not isinstance(exc.__cause__,sqlite3.Error):
                            db._reject_auth()
                        raise
                    if identity_writer:db._finish_auth()
                    if action is not None and db.in_transaction and db.total_changes:
                        guard,account,kind,request_sha=action
                        guard.commit_action(db,account,kind,request_sha)
        except sqlite3.Error as exc:
            raise ContractError("DATABASE_HOLD") from exc

    def _read(self):
        return self._connection("ro")

    @contextmanager
    def _write(self,action=None):
        # Reject foreign DB/schema with read-only open before acquiring writer.
        self._prepare_db()
        with self._connection("rw",action) as db:
            yield db

    def _auth(self,authority,expected,scope):
        if authority is not expected or type(scope) is not BackendScope or not scope.valid() or scope not in self._map:
            raise ContractError("UNAUTHORIZED")

    @staticmethod
    def _account(db,account):
        db.execute("INSERT OR IGNORE INTO training_account_watermarks(account_ref) VALUES (?)",(account,))

    def _time(self,db,account,guard,now):
        self._account(db,account)
        hi=db.execute("SELECT clock_hi FROM training_account_watermarks WHERE account_ref=?",(account,)).fetchone()[0]
        if not _int(now) or now<hi or guard.clock[account]!=now:
            raise ContractError("CLOCK_REGRESSION")
        db.execute("UPDATE training_account_watermarks SET clock_hi=? WHERE account_ref=?",(now,account))
        return now

    @contextmanager
    def _timed(self,db,account,guard):
        # A rejected request must not roll back an already observed clock high-water mark.
        guard.ensure(4)
        hi=db.execute("SELECT max(clock_hi) FROM training_account_watermarks").fetchone()[0]
        now=guard.sample(account,self._sample_clock,hi if hi is not None else -1)
        self._time(db,account,guard,now)
        db.execute("SAVEPOINT action")
        try:
            yield now
        except ContractError:
            db.execute("ROLLBACK TO action")
            db.execute("RELEASE action")
            db.commit()
            raise
        else:
            db.execute("RELEASE action")

    def observe_fixture(self,scope,*,authority):
        """Invoke only the configured synchronous fixture source after durable acceptance."""
        self._auth(authority,self._observer,scope)
        with self._guard() as guard:
            self._auth(authority,self._observer,scope)
            guard.ensure(6)
            account=scope.account_ref
            with self._read() as db:
                hi=db.execute("SELECT max(clock_hi) FROM training_account_watermarks").fetchone()[0]
            now=guard.sample(account,self._sample_clock,hi if hi is not None else -1)
            ticket=guard.begin_observation(self._scope_key(scope),now)
            # No SQLite transaction held while the trusted fixture source runs.
            try:
                pair=self._source(scope)
            except Exception as exc:
                raise ContractError("OBSERVATION_SOURCE") from exc
            if type(pair) is not tuple or len(pair)!=2:
                if inspect.iscoroutine(pair): pair.close()
                raise ContractError("OBSERVATION_SOURCE")
            quota,cost=pair
            now=guard.sample(account,self._sample_clock)
            error,receipt=self._observe_transaction(scope,quota,cost,guard,now,ticket)
            guard.finish_observation(account,ticket,error,receipt)
        if error is not None: raise error

    def _observe_transaction(self,scope,quota,cost,guard,now,ticket):
        error=None
        accepted=guard.tickets.get(ticket)
        if accepted is None or accepted[0]!=self._scope_key(scope) or guard.pending.get(scope.account_ref)!=ticket:
            raise ContractError("OBSERVATION_TICKET_FENCED")
        prior=accepted[2]
        with self._write() as db:
            account=scope.account_ref
            self._account(db,account)
            db.execute("UPDATE training_account_watermarks SET failed_read_boundary=max(failed_read_boundary,?) WHERE account_ref=?",(prior,account))
            db.execute("""UPDATE training_account_watermarks SET observation_generation=min(observation_generation+1,9007199254740991),
                current_observation_id=NULL,quota_digest=NULL,cost_digest=NULL WHERE account_ref=?""",(account,))
            og,qhi,chi,failed=db.execute("""SELECT observation_generation,quota_watermark,cost_watermark,failed_read_boundary
                FROM training_account_watermarks WHERE account_ref=?""",(account,)).fetchone()
            try:
                now=self._time(db,account,guard,now)
                failed=max(failed,prior)
                if (og>=MAX_GENERATION or scope.backend is not Backend.ZEROGPU or type(quota) is not QuotaSnapshot or not quota.valid()
                    or quota.account_ref!=account or quota.resource_ref!=scope.resource_ref
                    or not 0<=now-quota.observed_at<=MAX_AGE_SECONDS or quota.observed_at<accepted[1] or quota.observed_at<=max(qhi,failed)
                    or type(cost) is not CostEvidence or not _schema(cost.schema)
                    or cost.account_ref!=account or cost.resource_ref!=scope.resource_ref or cost.backend is not scope.backend
                    or cost.hardware!=quota.hardware or cost.evidence_origin!="SYNTHETIC_FIXTURE"
                    or not _int(cost.observed_at) or not 0<=now-cost.observed_at<=MAX_AGE_SECONDS
                    or cost.observed_at<accepted[1] or cost.observed_at<=max(chi,failed)
                    or db.execute("SELECT 1 FROM training_seen_observations WHERE account_ref=? AND observation_id=?",(account,quota.observation_id)).fetchone()):
                    raise ContractError("OBSERVATION_INVALID_OR_REPLAY")
                _,boundaries=_check_settlements(db,self._settlement_config,self._store_uuid)
                if account in boundaries:
                    settled_at,settled_generation,settled_seq=boundaries[account]
                    if (ticket<=settled_seq+1 or og<=settled_generation
                            or min(quota.observed_at,cost.observed_at)<=settled_at):
                        raise ContractError("OBSERVATION_INVALID_OR_REPLAY")
                qd,cd=digest(quota),digest(cost)
                qb,cb=_canonical(quota),_canonical(cost)
                if len(qb)>65536 or len(cb)>65536:
                    raise ContractError("OBSERVATION_TOO_LARGE")
                db.execute("INSERT INTO training_seen_observations VALUES (?,?,?,?,?,?,?)",(account,quota.observation_id,og,qd,cd,qb,cb))
                db.execute("""UPDATE training_account_watermarks SET quota_watermark=?,cost_watermark=?,
                    current_observation_id=?,quota_digest=?,cost_digest=? WHERE account_ref=?""",
                    (quota.observed_at,cost.observed_at,quota.observation_id,qd,cd,account))
            except (ContractError,TypeError,ValueError) as exc:
                db.execute("UPDATE training_account_watermarks SET failed_read_boundary=max(failed_read_boundary,clock_hi,?) WHERE account_ref=?",(max(prior,guard.clock[account]),account))
                error=exc if isinstance(exc,ContractError) else ContractError("OBSERVATION_INVALID_OR_REPLAY")
            state=db.execute("""SELECT observation_generation,current_observation_id,quota_digest,cost_digest,
                quota_watermark,cost_watermark,failed_read_boundary FROM training_account_watermarks WHERE account_ref=?""",(account,)).fetchone()
            payload=_guard_bytes({"ticket":ticket,"acceptance":accepted[3],"scope":accepted[0],
                "state":state,"error":"REJECTED" if error else None})
            receipt=sha256(payload).hexdigest()
            db.execute("INSERT INTO training_observation_receipts VALUES (?,?,?)",(ticket,payload,receipt))
        return error,receipt

    def register_fixture_profile(self,request,profile,*,authority):
        self._request(request)
        with self._guard(), self._write() as db:
            self._auth(authority,self._observer,request.scope)
            if type(profile) is not ProfileEvidence or not profile.matches(request):
                raise ContractError("PROFILE_UNQUALIFIED")
            key=(*self._scope_key(request.scope),request.profile_id)
            value=(digest(profile),_canonical(profile))
            if len(value[1])>65536:
                raise ContractError("PROFILE_TOO_LARGE")
            row=db.execute("SELECT profile_digest,profile_payload FROM training_fixture_profiles WHERE account_ref=? AND backend=? AND resource_ref=? AND profile_id=?",key).fetchone()
            if row and row!=value:
                raise ContractError("PROFILE_IMMUTABLE")
            db.execute("INSERT OR IGNORE INTO training_fixture_profiles VALUES (?,?,?,?,?,?)",(*key,*value))

    @staticmethod
    def _scope_key(scope):
        return scope.account_ref,scope.backend.value,scope.resource_ref

    @staticmethod
    def _request(request):
        if type(request) is not TrainingRequest or not request.valid():
            raise ContractError("INVALID_REQUEST")
        if len(_canonical(request))>65536:
            raise ContractError("REQUEST_TOO_LARGE")

    def _eligible(self,db,r,q,c,p,now,guard):
        decision=preflight(r,q,c,now,p)
        if decision.verdict!="MOCK_ELIGIBLE" or decision.live_allowed or r.plan.allocations!=1:
            raise ContractError("PREFLIGHT_HOLD")
        key=(*self._scope_key(r.scope),r.profile_id)
        if db.execute("SELECT profile_digest,profile_payload FROM training_fixture_profiles WHERE account_ref=? AND backend=? AND resource_ref=? AND profile_id=?",key).fetchone()!=(digest(p),_canonical(p)):
            raise ContractError("PROFILE_UNQUALIFIED")
        obs=db.execute("""SELECT observation_generation,current_observation_id,quota_digest,cost_digest
            FROM training_account_watermarks WHERE account_ref=?""",(r.account_ref,)).fetchone()
        if not obs or obs[0]>=MAX_GENERATION or obs[1:]!=(q.observation_id,digest(q),digest(c)):
            raise ContractError("OBSERVATION_SUPERSEDED")
        if db.execute("""SELECT observation_generation,quota_digest,cost_digest,quota_payload,cost_payload
                FROM training_seen_observations WHERE account_ref=? AND observation_id=?""",
                (r.account_ref,q.observation_id)).fetchone()!=(obs[0],digest(q),digest(c),_canonical(q),_canonical(c)):
            raise ContractError("OBSERVATION_LEDGER_MISMATCH")
        _,boundaries=_check_settlements(db,self._settlement_config,self._store_uuid)
        if r.account_ref in boundaries:
            settled_at,generation,seq=boundaries[r.account_ref]
            matching=[]
            for ticket,raw in db.execute("SELECT ticket,payload FROM training_observation_receipts"):
                state=json.loads(raw)
                if state["scope"]==list(self._scope_key(r.scope)) and state["error"] is None and state["state"][:2]==[obs[0],q.observation_id]:
                    matching.append(ticket)
            if (obs[0]<=generation or q.observed_at<=settled_at or c.observed_at<=settled_at
                    or len(matching)!=1 or matching[0]<=seq+1
                    or guard.terminal.get(matching[0],(None,))[0]!="OBSERVATION_COMMITTED"):
                raise ContractError("QUOTA_POST_SETTLEMENT_HOLD")
        return decision,obs[0]

    @staticmethod
    def _row(db,r):
        return db.execute("""SELECT id,task_id,external_attempt_id,lease_id,generation,request_sha256,
            evidence_sha256,profile_sha256,observation_id,observation_generation,issued_at,expires_at,
            permit_sha256,state,state_rev,resource_id,request_payload FROM training_attempts
            WHERE account_ref=? AND operation_id=?""",(r.account_ref,r.operation_id)).fetchone()

    @staticmethod
    def _receipt(r,row,db):
        if (row[1]!=r.task_id or row[2]!=r.attempt_id or row[5]!=digest(r) or row[16]!=_canonical(r)):
            raise ContractError("ID_CONFLICT")
        ref=AttemptRef(r.scope,r.task_id,r.operation_id,r.attempt_id,row[3],row[4])
        binding=_resume_info(db,row[0])
        permit=AdmissionPermit(SCHEMA,"resume" if binding else "submit",row[5],row[6],ref,row[10],row[11],row[8],row[9],row[7],
            binding[0]["manifest_sha256"] if binding else None,binding[1] if binding else None)
        if not ref.valid() or digest(permit)!=row[12]:
            raise ContractError("LEDGER_BINDING")
        return FixtureReservation(permit,row[13],row[14])

    @staticmethod
    def _locks(r,resource):
        return (("backend",r.backend.value),("account",r.account_ref),("resource",resource))

    def reserve(self,r,q,c,p,*,authority):
        """T1: record one synthetic reservation. No execution side effect."""
        self._request(r)
        with self._guard() as guard, self._write((guard,r.account_ref,"T1",digest(r))) as db:
            self._auth(authority,self._operator,r.scope)
            self._check_reservations(db)
            row=self._row(db,r)
            if row:
                if _resume_info(db,row[0]) is not None:raise ContractError("ID_CONFLICT")
                return self._receipt(r,row,db)
            with self._timed(db,r.account_ref,guard) as now:
                if db.execute("SELECT 1 FROM training_attempts WHERE account_ref=? AND external_attempt_id=?",(r.account_ref,r.attempt_id)).fetchone():
                    raise ContractError("ID_CONFLICT")
                if db.execute("SELECT 1 FROM training_tasks WHERE task_id=?",(r.task_id,)).fetchone():
                    raise ContractError("TASK_REQUIRES_RESUME")
                if r.account_ref in guard.pending:
                    raise ContractError("OBSERVATION_UNCERTAIN")
                decision,og=self._eligible(db,r,q,c,p,now,guard)
                resource=self._map[r.scope]
                locks=self._locks(r,resource)
                if any(db.execute("SELECT 1 FROM training_active_locks WHERE lock_kind=? AND lock_key=?",k).fetchone() for k in locks):
                    raise ContractError("RESOURCE_BUSY")
                if db.execute("SELECT 1 FROM training_quota_claims WHERE account_ref=? AND observation_id=?",(r.account_ref,q.observation_id)).fetchone():
                    raise ContractError("QUOTA_OBSERVATION_REPLAY")
                # A terminal compute release is not proof of provider settlement.
                if db.execute("SELECT 1 FROM training_quota_claims WHERE account_ref=? AND settlement_state='UNCERTAIN'",(r.account_ref,)).fetchone():
                    raise ContractError("QUOTA_SETTLEMENT_HOLD")
                return self._allocate(db,r,q,p,decision,og,now,resource,locks,guard=guard)

    def _allocate(self,db,r,q,p,decision,og,now,resource,locks,*,resume=None,guard=None,action=None):
        """One atomic T1 allocation. Resume can only arrive through the
        checkpoint store's qualified metadata CAS under its storage lock."""
        ah=db.execute("SELECT generation_hi FROM training_account_watermarks WHERE account_ref=?",(r.account_ref,)).fetchone()[0]
        rh=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(resource,)).fetchone()[0]
        generation=max(ah,rh)+1
        if generation>MAX_GENERATION:
            raise ContractError("GENERATION_EXHAUSTED")
        ref=AttemptRef(r.scope,r.task_id,r.operation_id,r.attempt_id,secrets.token_hex(32),generation)
        permit=AdmissionPermit(SCHEMA,"resume" if resume else "submit",digest(r),decision.evidence_sha256,ref,now,
            decision.valid_until,q.observation_id,og,digest(p),resume["manifest_sha256"] if resume else None,
            resume["predecessor"] if resume else None)
        if resume is None:
            db.execute("INSERT INTO training_tasks VALUES (?,?,?,?,?,NULL,?)",(r.task_id,*self._scope_key(r.scope),lineage_digest(r),now))
        cur=db.execute("""INSERT INTO training_attempts(task_id,account_ref,operation_id,external_attempt_id,resource_id,mapping_rev,
            lease_id,generation,request_sha256,request_payload,permit_sha256,evidence_sha256,profile_sha256,observation_id,
            observation_generation,issued_at,expires_at,state,state_rev,dispatch_claim)
            VALUES (?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,'RESERVED',0,0)""",
            (r.task_id,r.account_ref,r.operation_id,r.attempt_id,resource,ref.lease_id,generation,digest(r),_canonical(r),
             digest(permit),permit.evidence_sha256,permit.profile_sha256,q.observation_id,og,now,permit.expires_at))
        aid=cur.lastrowid
        if resume is None:
            db.execute("UPDATE training_tasks SET current_attempt_id=? WHERE task_id=?",(aid,r.task_id))
        else:
            binding={**resume,"predecessor":asdict(resume["predecessor"]),"schema":1,"kind":"RESUME_T1",
                "origin":"SYNTHETIC_FIXTURE","attempt_id":aid,"permit_sha256":digest(permit),
                "journal_sequence":guard.seq+1,"live_allowed":False}
            raw=_guard_bytes(binding);rd=sha256(raw).hexdigest()
            if db.execute("UPDATE training_tasks SET current_attempt_id=? WHERE task_id=? AND current_attempt_id=?",
                    (aid,r.task_id,resume["predecessor_id"])).rowcount!=1:
                raise ContractError("RESUME_FENCED")
            db.execute("INSERT INTO training_resume_bindings VALUES (?,?,?,?)",(aid,resume["predecessor_id"],raw,rd))
            db.execute("INSERT INTO training_checkpoint_pins VALUES (?,?)",(aid,resume["checkpoint_id"]))
            action[3]=rd
            _check_extension_history(db,guard,((r.account_ref,"RESUME_T1",rd),guard.seq+1))
        db.executemany("INSERT INTO training_active_locks VALUES (?,?,?,?)",[(k,v,aid,generation) for k,v in locks])
        # Same #615 charge formula; authoritative quota checks are preflight().
        seconds=(r.plan.work_seconds+r.plan.reserve_seconds)*(2 if r.plan.hardware=="xlarge" else 1)*r.plan.allocations
        db.execute("INSERT INTO training_quota_claims VALUES (?,?,?,?,?,?,0,'RESERVED')",(r.account_ref,q.observation_id,aid,og,seconds,r.plan.allocations))
        db.execute("UPDATE training_resources SET generation_hi=? WHERE resource_id=?",(generation,resource))
        db.execute("UPDATE training_account_watermarks SET generation_hi=? WHERE account_ref=?",(generation,r.account_ref))
        sr.apply_training(db,self._store_uuid,aid,"GRANT",guard.seq+1)
        # Metadata-only accounting before issuing a new owner; never in STOP.
        sr.check_metadata_budget(db,db.execute("SELECT count(*) FROM training_checkpoints").fetchone()[0])
        receipt=self._receipt(r,self._row(db,r),db)
        if resume is not None:self._check_reservations(db)
        return receipt

    def read(self,r,*,authority):
        self._request(r)
        with self._guard(), self._read() as db:
            self._auth(authority,self._reader,r.scope)
            self._check_reservations(db)
            row=self._row(db,r)
            return self._receipt(r,row,db) if row else None

    def claim_fixture(self,r,permit,q,c,p,*,expected_rev,authority):
        """T2 for a root submit. Resume must use the checkpoint store."""
        return self._claim_fixture(r,permit,q,c,p,expected_rev=expected_rev,authority=authority)

    def _claim_fixture(self,r,permit,q,c,p,*,expected_rev,authority,resume_check=None):
        self._request(r)
        with self._guard() as guard:
            action=[guard,r.account_ref,"RESUME_T2" if resume_check else "T2",digest(r)]
            with self._write(action) as db:
                return self._claim_transaction(db,guard,action,r,permit,q,c,p,expected_rev,authority,resume_check)

    def _claim_transaction(self,db,guard,action,r,permit,q,c,p,expected_rev,authority,resume_check):
        self._auth(authority,self._operator,r.scope)
        with self._timed(db,r.account_ref,guard) as now:
            row=self._row(db,r)
            if row is None:
                raise ContractError("ATTEMPT_UNKNOWN")
            receipt=self._receipt(r,row,db)
            if (type(permit) is not AdmissionPermit or permit.synthetic is not True
                    or type(permit.ref) is not AttemptRef or not permit.ref.valid()
                    or permit!=receipt.permit or digest(permit)!=digest(receipt.permit)
                    or type(expected_rev) is not int or expected_rev!=0):
                raise ContractError("CLAIM_FENCED")
            aid=row[0]
            binding=_resume_info(db,aid)
            if binding is not None and resume_check is None:
                raise ContractError("RESUME_STORAGE_REQUIRED")
            if binding is None and resume_check is not None:
                raise ContractError("CLAIM_FENCED")
            if db.execute("SELECT 1 FROM training_stop_intents WHERE attempt_id=?",(aid,)).fetchone():
                raise ContractError("STOP_LATCHED")
            if receipt.state_rev!=expected_rev:
                raise ContractError("CLAIM_FENCED")
            if not permit.issued_at<=now<=permit.expires_at:
                raise ContractError("PERMIT_EXPIRED")
            if r.account_ref in guard.pending:
                raise ContractError("OBSERVATION_UNCERTAIN")
            decision,og=self._eligible(db,r,q,c,p,now,guard)
            if og!=permit.observation_generation or decision.evidence_sha256!=permit.evidence_sha256 or digest(p)!=permit.profile_sha256:
                raise ContractError("OBSERVATION_SUPERSEDED")
            if db.execute("SELECT account_ref,backend,resource_ref,lineage_sha256,current_attempt_id FROM training_tasks WHERE task_id=?",(r.task_id,)).fetchone()!=(*self._scope_key(r.scope),lineage_digest(r),aid):
                raise ContractError("CLAIM_FENCED")
            locks=set(db.execute("SELECT lock_kind,lock_key,generation FROM training_active_locks WHERE attempt_id=?",(aid,)))
            if locks!={(k,v,permit.ref.generation) for k,v in self._locks(r,row[15])} or row[15]!=self._map[r.scope]:
                raise ContractError("CLAIM_FENCED")
            if (db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(row[15],)).fetchone()!=(permit.ref.generation,)
                or db.execute("SELECT generation_hi FROM training_account_watermarks WHERE account_ref=?",(r.account_ref,)).fetchone()!=(permit.ref.generation,)):
                raise ContractError("CLAIM_FENCED")
            seconds=(r.plan.work_seconds+r.plan.reserve_seconds)*(2 if r.plan.hardware=="xlarge" else 1)*r.plan.allocations
            if db.execute("SELECT account_ref,observation_id,observation_generation,seconds_reserved,runs_reserved,dispatch_consumed,settlement_state FROM training_quota_claims WHERE attempt_id=?",(aid,)).fetchone()!=(r.account_ref,permit.quota_observation_id,og,seconds,r.plan.allocations,0,"RESERVED"):
                raise ContractError("QUOTA_CLAIM_FENCED")
            self._check_reservations(db)
            if db.execute("SELECT 1 FROM training_quota_claims WHERE account_ref=? AND settlement_state='UNCERTAIN'",(r.account_ref,)).fetchone():
                raise ContractError("QUOTA_SETTLEMENT_HOLD")
            if binding is not None:
                resume_check(db,guard,row,receipt,binding)
            if db.execute("UPDATE training_quota_claims SET dispatch_consumed=1,settlement_state='UNCERTAIN' WHERE attempt_id=? AND account_ref=? AND observation_id=? AND observation_generation=? AND dispatch_consumed=0",
                          (aid,r.account_ref,permit.quota_observation_id,og)).rowcount!=1:
                raise ContractError("QUOTA_CLAIM_FENCED")
            if db.execute("UPDATE training_attempts SET state='DISPATCH_PENDING',state_rev=1,dispatch_claim=1 WHERE id=? AND generation=? AND state_rev=0 AND dispatch_claim=0",
                          (aid,permit.ref.generation)).rowcount!=1:
                raise ContractError("CLAIM_FENCED")
            nonce=secrets.token_hex(32)
            incarnation=_incarnation(self._store_uuid,permit.ref,permit.request_sha256,now,nonce)
            db.execute("INSERT INTO training_execution_claims VALUES (?,?,?,?)",(aid,incarnation,now,nonce))
            sr.apply_training(db,self._store_uuid,aid,"CLAIM",guard.seq+1)
            if binding is not None:
                raw=_resume_claim_payload(aid,binding[2],incarnation,now,guard.seq+1)
                rd=sha256(raw).hexdigest()
                db.execute("INSERT INTO training_resume_claim_receipts VALUES (?,?,?)",(aid,raw,rd))
                action[3]=rd
                _check_extension_history(db,guard,((r.account_ref,"RESUME_T2",rd),guard.seq+1))
                self._check_reservations(db)
                # Revalidate metadata envelope and pin after the new receipt;
                # no checkpoint file operations inside the writer.
                resume_check(db,guard,row,receipt,binding)
            receipt=self._receipt(r,self._row(db,r),db)
            return receipt

    def accept_terminal_fixture(self,proof):
        """Accept only independently authenticated, synthetic terminal facts."""
        _verify_terminal(proof,self._terminal_config,self._store_uuid)
        payload=_guard_bytes(asdict(proof))
        account=proof.ref.scope.account_ref
        with self._guard() as guard, self._write((guard,account,"T3",proof.request_sha256)) as db:
            _verify_terminal(proof,self._terminal_config,self._store_uuid)
            self._check_reservations(db)
            existing=db.execute("SELECT payload FROM training_terminal_observations WHERE observation_id=?",(proof.observation_id,)).fetchone()
            if existing is not None:
                if existing!=(payload,):raise ContractError("TERMINAL_CONFLICT")
                return FixtureTerminalReceipt(proof.ref,proof.observation_id,proof.terminal_state,proof.expected_rev+1,proof.evidence_sha256)
            with self._timed(db,account,guard) as now:
                row=db.execute("""SELECT a.id,a.state,a.state_rev,a.dispatch_claim,a.resource_id,a.request_sha256,
                    a.task_id,a.external_attempt_id,a.lease_id,a.generation,t.backend,t.resource_ref,e.incarnation,e.claimed_at
                    FROM training_attempts a JOIN training_tasks t ON t.task_id=a.task_id
                    JOIN training_execution_claims e ON e.attempt_id=a.id
                    WHERE a.account_ref=? AND a.operation_id=?""",(account,proof.ref.operation_id)).fetchone()
                if row is None or row[6:12]!=(proof.ref.task_id,proof.ref.attempt_id,proof.ref.lease_id,proof.ref.generation,proof.ref.scope.backend.value,proof.ref.scope.resource_ref):
                    raise ContractError("TERMINAL_BINDING")
                aid,state,rev,claimed,resource,request_sha=row[:6]
                if (claimed!=1 or resource!=proof.resource_id or request_sha!=proof.request_sha256
                        or row[12]!=proof.execution_incarnation or proof.expected_rev!=rev):
                    raise ContractError("TERMINAL_BINDING")
                if not _terminal_transition(state,rev,proof.terminal_state):
                    raise ContractError("TERMINAL_FENCED")
                if proof.observed_at<row[13] or not 0<=now-proof.observed_at<=MAX_AGE_SECONDS:
                    raise ContractError("TERMINAL_STALE")
                if db.execute("SELECT 1 FROM training_terminal_observations WHERE producer_id=? AND sequence>=?",(proof.producer_id,proof.sequence)).fetchone():
                    raise ContractError("TERMINAL_REPLAY")
                receipt=_terminal_receipt_payload(aid,proof,payload,state,rev,now)
                db.execute("""INSERT INTO training_terminal_observations(attempt_id,producer_id,observation_id,sequence,payload,sha256,previous_state,previous_rev,accepted_at,receipt_payload,receipt_sha256)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",(aid,proof.producer_id,proof.observation_id,proof.sequence,payload,sha256(payload).hexdigest(),state,rev,now,receipt,sha256(receipt).hexdigest()))
                if db.execute("""UPDATE training_attempts SET state=?,state_rev=state_rev+1
                    WHERE id=? AND generation=? AND state=? AND state_rev=? AND dispatch_claim=1""",
                    (proof.terminal_state,aid,proof.ref.generation,state,rev)).rowcount!=1:
                    raise ContractError("TERMINAL_FENCED")
                if db.execute("DELETE FROM training_active_locks WHERE attempt_id=? AND generation=?",(aid,proof.ref.generation)).rowcount!=3:
                    raise ContractError("RESERVATION_INCONSISTENT")
                db.execute("DELETE FROM training_checkpoint_pins WHERE attempt_id=? AND EXISTS (SELECT 1 FROM training_resume_bindings WHERE attempt_id=?)",(aid,aid))
                sr.apply_training(db,self._store_uuid,aid,"TERMINAL")
                self._check_reservations(db)
                return FixtureTerminalReceipt(proof.ref,proof.observation_id,proof.terminal_state,rev+1,proof.evidence_sha256)

    def accept_settlement_fixture(self,proof):
        """QS: independent final synthetic accounting; no refund or balance grant."""
        _verify_settlement(proof,self._settlement_config,self._store_uuid)
        raw=_guard_bytes(asdict(proof));account=proof.ref.scope.account_ref
        with self._guard() as guard:
            action=[guard,account,"QS_SETTLE",None]
            with self._write(action) as db:
                _verify_settlement(proof,self._settlement_config,self._store_uuid)
                self._check_reservations(db)
                prior=db.execute("SELECT payload,receipt_sha256 FROM training_settlements WHERE observation_id=?",(proof.observation_id,)).fetchone()
                if prior is not None:
                    if prior[0]!=raw:raise ContractError("SETTLEMENT_CONFLICT")
                    return FixtureSettlementReceipt(proof.ref,proof.observation_id,prior[1])
                with self._timed(db,account,guard) as now:
                    claim=_settlement_binding(db,proof)
                    if claim[7]!="UNCERTAIN":
                        raise ContractError("SETTLEMENT_FENCED")
                    if not 0<=now-proof.observed_at<=MAX_AGE_SECONDS:
                        raise ContractError("SETTLEMENT_STALE")
                    if db.execute("SELECT 1 FROM training_settlements WHERE producer_id=? AND sequence>=?",(proof.producer_id,proof.sequence)).fetchone():
                        raise ContractError("SETTLEMENT_REPLAY")
                    og=db.execute("SELECT observation_generation FROM training_account_watermarks WHERE account_ref=?",(account,)).fetchone()[0]
                    receipt=_settlement_receipt(proof,raw,now,og,guard.seq+1)
                    rd=sha256(receipt).hexdigest()
                    db.execute("""INSERT INTO training_settlements(attempt_id,producer_id,observation_id,sequence,payload,sha256,receipt_payload,receipt_sha256)
                        VALUES (?,?,?,?,?,?,?,?)""",(proof.claim_id,proof.producer_id,proof.observation_id,proof.sequence,raw,sha256(raw).hexdigest(),receipt,rd))
                    if db.execute("UPDATE training_quota_claims SET settlement_state='SETTLED' WHERE attempt_id=? AND settlement_state='UNCERTAIN' AND dispatch_consumed=1",(proof.claim_id,)).rowcount!=1:
                        raise ContractError("SETTLEMENT_FENCED")
                    self._check_reservations(db)
                    action[3]=rd
                    _check_extension_history(db,guard,((account,"QS_SETTLE",rd),guard.seq+1))
                    return FixtureSettlementReceipt(proof.ref,proof.observation_id,rd)


class FixtureStopRecovery:
    """Independent, clock-free control of an explicitly initialized fixture.

    Not a dispatcher or external terminal observer. Trust the same protected
    local fixture configuration as admission, never accept caller paths in STOP.
    """
    _map_rows=IsolatedTrainingLedger._map_rows
    _scope_key=staticmethod(IsolatedTrainingLedger._scope_key)
    _check_integrity=staticmethod(IsolatedTrainingLedger._check_integrity)
    _validate_db=IsolatedTrainingLedger._validate_db
    _check_reservations=IsolatedTrainingLedger._check_reservations
    _connection=IsolatedTrainingLedger._connection
    _check_store_file=IsolatedTrainingLedger._check_store_file
    _auth=IsolatedTrainingLedger._auth

    def __init__(self,directory,*,operator,observer,reader,stop,recovery,resource_map,terminal_producers=None,settlement_producers=None,local_aliases=None,local_terminal_producers=None,worker_identities=None,tournaments=None,d_profile=None,e_profile=None):
        _roles(operator,observer,reader,stop,recovery)
        directory=Path(directory)
        if directory.is_symlink() or not directory.is_dir():
            raise ContractError("FIXTURE_DIRECTORY")
        if type(resource_map) is not dict or not resource_map or len(resource_map)>256 or any(type(s) is not BackendScope or not s.valid() or not _id(k) for s,k in resource_map.items()):
            raise ContractError("FIXTURE_CONFIGURATION")
        self.path=directory.resolve()/_DB_NAME
        self._map=dict(resource_map)
        self._local_aliases=sr.normalize_aliases(local_aliases,self._map)
        self._worker_identities=wi.normalize(worker_identities,self._local_aliases)
        self._tournaments=tc.normalize(tournaments,self._worker_identities)
        self._terminal_config=_terminal_config(terminal_producers,self._map)
        self._settlement_config=_settlement_config(settlement_producers,self._map,self._terminal_config,(operator,observer,reader,stop,recovery))
        self._local_producers=lr.producers(local_terminal_producers,self._local_aliases,
            tuple(v[0] for v in (*self._terminal_config.values(),*self._settlement_config.values()))+
            tuple(x for x in (operator,observer,reader,stop,recovery) if type(x) is bytes))
        self._d_profile=dp.normalize(d_profile,self._local_aliases,
            tuple(v[0] for v in (*self._terminal_config.values(),*self._settlement_config.values(),*self._local_producers.values()))+
            tuple(x for x in (operator,observer,reader,stop,recovery) if type(x) is bytes))
        self._e_profile=ep.normalize(e_profile,self._local_aliases,self._worker_identities,self._d_profile,
            tuple(v[0] for v in (*self._terminal_config.values(),*self._settlement_config.values(),*self._local_producers.values()))+
            tuple(x for x in (operator,observer,reader,stop,recovery) if type(x) is bytes),
            tuple(self._terminal_config)+tuple(self._settlement_config)+tuple(self._local_producers))
        self._operator,self._reader,self._observer=operator,reader,observer
        self._stop,self._recovery=stop,recovery
        self._identity,self._store_uuid=_load_store_identity(self.path,self._map,self._terminal_config,self._settlement_config,self._local_aliases,self._local_producers,self._worker_identities,self._tournaments,self._d_profile,self._e_profile)

    def local_resources(self,clock):
        return lr.LocalResourceFixture(self,clock)

    def worker_identities(self,clock):
        return wi.WorkerIdentityFixture(self,clock)

    def inference_fixture(self,clock):
        return inf.InferenceFixture(self,clock)

    def f_observation_fixture(self):
        from training_f_observation import FObservationFixture
        return FObservationFixture(self)

    def e_completion_fixture(self,clock):
        from training_e_completion import ECompletionFixture
        return ECompletionFixture(self,clock)

    def e_resume_fixture(self,clock):
        from training_e_resume import EResumeFixture
        return EResumeFixture(self,clock)

    def e_interrupted_fixture(self,clock):
        from training_e_transfer import EInterruptedFixture
        return EInterruptedFixture(self,clock)

    def e_admission_fixture(self,clock):
        from training_e_admission import EAdmissionFixture
        return EAdmissionFixture(self,clock)

    def d_operations_fixture(self,clock):
        from training_d_operations import DOperationsFixture
        return DOperationsFixture(self,clock)

    def _prepare_control_db(self,*,local=False):
        try:
            with self._connection("ro"):
                pass
        except ContractError as exc:
            if getattr(exc.__cause__,"sqlite_errorcode",None)!=sqlite3.SQLITE_READONLY_ROLLBACK:
                raise
            # SQLite alone may roll back its hot journal on this pinned
            # inode. Validate the same schema and integrity in both paths,
            # then the appropriate domain graph, not cloud quota in local.
            with self._connection("rw") as db:
                if local is True:
                    self._check_integrity(db)
                    lr.check_graph(db,self._store_uuid,self._local_aliases,self._local_producers,self)
                else:
                    self._check_reservations(db)

    def stop_fixture(self,ref,request_sha256,stop_id,*,authority):
        if type(ref) is not AttemptRef or not ref.valid() or not _hex(request_sha256,64) or not _id(stop_id):
            raise ContractError("INVALID_STOP_REQUEST")
        self._auth(authority,self._stop,ref.scope)
        self._prepare_control_db()
        with self._connection("rw") as db:
            self._auth(authority,self._stop,ref.scope)
            self._check_reservations(db)
            row=db.execute("""SELECT a.id,a.state,a.state_rev,a.dispatch_claim,a.resource_id,a.request_sha256,
                a.task_id,a.external_attempt_id,a.lease_id,a.generation,t.backend,t.resource_ref
                FROM training_attempts a JOIN training_tasks t ON t.task_id=a.task_id
                WHERE a.account_ref=? AND a.operation_id=?""",(ref.scope.account_ref,ref.operation_id)).fetchone()
            if row is None or row[6:]!=(ref.task_id,ref.attempt_id,ref.lease_id,ref.generation,ref.scope.backend.value,ref.scope.resource_ref):
                return FixtureStopReceipt(ref,stop_id,"UNKNOWN",0,False,False)
            aid,state,rev,claimed,resource,request_sha=row[:6]
            if request_sha!=request_sha256 or resource!=self._map[ref.scope]:
                raise ContractError("STOP_BINDING")
            existing=db.execute("SELECT stop_id,payload,sha256 FROM training_stop_intents WHERE attempt_id=?",(aid,)).fetchone()
            if existing is not None:
                if existing[0]!=stop_id:raise ContractError("STOP_ID_CONFLICT")
                body=json.loads(existing[1])
                return FixtureStopReceipt(ref,stop_id,body["state"],body["state_rev"],True,body["local_no_dispatch"])
            if db.execute("SELECT 1 FROM training_stop_intents WHERE stop_id=?",(stop_id,)).fetchone():
                raise ContractError("STOP_ID_CONFLICT")
            if (state,rev,claimed) not in (("RESERVED",0,0),("DISPATCH_PENDING",1,1),("UNKNOWN",2,1)):
                raise ContractError("STOP_FENCED")
            payload=_stop_payload(self._store_uuid,ref,resource,request_sha,stop_id,state,rev,claimed)
            new="STOPPING" if claimed else "STOPPED"
            db.execute("INSERT INTO training_stop_intents VALUES (?,?,?,?)",(aid,stop_id,payload,sha256(payload).hexdigest()))
            if db.execute("""UPDATE training_attempts SET state=?,state_rev=state_rev+1
                    WHERE id=? AND generation=? AND state=? AND state_rev=? AND dispatch_claim=?""",
                    (new,aid,ref.generation,state,rev,claimed)).rowcount!=1:
                raise ContractError("STOP_FENCED")
            if not claimed:
                if db.execute("UPDATE training_quota_claims SET settlement_state='CANCELLED_UNCONSUMED' WHERE attempt_id=? AND dispatch_consumed=0 AND settlement_state='RESERVED'",(aid,)).rowcount!=1:
                    raise ContractError("QUOTA_CLAIM_FENCED")
                if db.execute("DELETE FROM training_active_locks WHERE attempt_id=? AND generation=?",(aid,ref.generation)).rowcount!=3:
                    raise ContractError("RESERVATION_INCONSISTENT")
                db.execute("DELETE FROM training_checkpoint_pins WHERE attempt_id=? AND EXISTS (SELECT 1 FROM training_resume_bindings WHERE attempt_id=?)",(aid,aid))
            sr.apply_training(db,self._store_uuid,aid,"STOP")
            self._check_reservations(db)
            return FixtureStopReceipt(ref,stop_id,new,rev+1,True,not claimed)

    def recover_fixture(self,*,authority):
        if authority is not self._recovery:raise ContractError("UNAUTHORIZED")
        self._prepare_control_db()
        with self._connection("rw") as db:
            if authority is not self._recovery:raise ContractError("UNAUTHORIZED")
            return self._recover_transaction(db)

    def _recover_transaction(self,db):
        self._check_reservations(db)
        changed=0
        for aid,account,op,task,attempt,lease,gen,resource,request_sha,backend,resource_ref in db.execute(
            """SELECT a.id,a.account_ref,a.operation_id,a.task_id,a.external_attempt_id,a.lease_id,
            a.generation,a.resource_id,a.request_sha256,t.backend,t.resource_ref
            FROM training_attempts a JOIN training_tasks t ON t.task_id=a.task_id
            WHERE a.state='DISPATCH_PENDING' AND a.dispatch_claim=1""").fetchall():
            ref=AttemptRef(BackendScope(account,Backend(backend),resource_ref),task,op,attempt,lease,gen)
            payload=_recovery_payload(self._store_uuid,ref,resource,request_sha)
            db.execute("INSERT INTO training_recovery_receipts VALUES (?,?,?)",(aid,payload,sha256(payload).hexdigest()))
            if db.execute("UPDATE training_attempts SET state='UNKNOWN',state_rev=2 WHERE id=? AND generation=? AND state='DISPATCH_PENDING' AND state_rev=1 AND dispatch_claim=1",(aid,gen)).rowcount!=1:
                raise ContractError("RECOVERY_FENCED")
            sr.apply_training(db,self._store_uuid,aid,"RECOVERY")
            changed+=1
        changed+=lr.recover_all(db,self._store_uuid,self._local_aliases,self._local_producers,self)
        self._check_reservations(db)
        return changed
