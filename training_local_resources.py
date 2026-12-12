"""Synthetic local resource occupancy and independently fenced control.

No worker protocol, real execution, network, provider or local training grant.
All domain events and ownership changes are committed by the one shared DB.
"""
from contextlib import contextmanager,nullcontext
from dataclasses import dataclass,asdict
try:
    import fcntl
except ImportError:  # no local admission on non-Linux fixture platforms
    fcntl=None
import hmac
import json
import os
import secrets
import sqlite3
import stat
import time
from hashlib import sha256
from training_backend import ContractError, _id, _int, _hex
import training_shared_resources as sr

KINDS=frozenset(("LOCAL_TRAINING_PROBE","INFERENCE","BENCHMARK","PREPARE_GGUF","UPDATE","MAINTENANCE"))
JOURNAL_LIMIT=1024*1024
RECORD_MAX=4096
JOURNAL_AGGREGATE=16*1024*1024
# 8 complete local lifecycles per resource; future STOP/terminal receipts
# have a reserved envelope even when the new-admission quota is exhausted.
MAX_GRANTS=8
HISTORY_BYTES=512*1024
HISTORY_CAP=(sr.MAX_LOCAL_RESOURCES*MAX_GRANTS+1)*HISTORY_BYTES
MAX_AGE=30
MAX_LOCAL_PAYLOAD=3072
raw=sr.canonical
digest=sr.hashed
deny=sr.deny


def producers(config,aliases,other_keys=()):
    if config is None:config={}
    resources={r[2] for r in sr.alias_rows(aliases)}
    if type(config) is not dict or len(config)>16:
        deny("LOCAL_CONFIGURATION")
    result={};keys=set()
    for name,value in config.items():
        if not _id(name) or type(value) is not tuple or len(value)!=2:
            deny("LOCAL_CONFIGURATION")
        key,scopes=value
        if (type(key) is not bytes or len(key)!=32 or key in keys or key in other_keys
                or type(scopes) is not tuple or len(scopes)!=1
                or any(type(s) is not str or s not in resources for s in scopes)
                or len(set(scopes))!=len(scopes)):
            deny("LOCAL_CONFIGURATION")
        keys.add(key);result[name]=(key,tuple(sorted(scopes)))
    return result


def config_digest(config):
    return digest(raw(sorted((name,digest(key),list(scopes)) for name,(key,scopes) in config.items())))


def _path(directory,resource):
    return directory/("training-local-"+digest(resource.encode())+".guard")


def _header(resource,uuid,map_sha,producer_sha,schema_sha,pin):
    return {"schema":1,"store_uuid":uuid,"resource":resource,"map_sha256":map_sha,
            "producer_sha256":producer_sha,"schema_sha256":schema_sha,"device":pin[0],"inode":pin[1]}


def _line(event,previous):
    return raw([event,digest(previous.encode()+raw(event))])+b"\n"


def initialize_anchors(directory,aliases,uuid,config,schema_sha):
    resources=sorted({r[2] for r in sr.alias_rows(aliases)})
    reserve=len(resources)*(JOURNAL_LIMIT+65536)+65536
    fs=os.statvfs(directory)
    if reserve>JOURNAL_AGGREGATE or fs.f_bavail*fs.f_frsize<reserve+(len(resources)*MAX_GRANTS+1)*HISTORY_BYTES or fs.f_favail<len(resources)+32:
        deny("LOCAL_STORAGE_HOLD")
    pins=[]
    for resource in resources:
        fd=os.open(_path(directory,resource),os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        try:
            st=os.fstat(fd);pin=[st.st_dev,st.st_ino]
            line=_line(_header(resource,uuid,sr.config_digest(aliases),config_digest(config),schema_sha,pin),"0"*64)
            if os.write(fd,line)!=len(line):deny("LOCAL_JOURNAL_HOLD")
            os.fsync(fd);pins.append([resource,*pin])
        finally:os.close(fd)
    return pins


def check_pins(pins,aliases):
    if (type(pins) is not list or any(type(x) is not list or len(x)!=3 or not _id(x[0])
            or type(x[1]) is not int or type(x[2]) is not int or x[1]<0 or x[2]<=0 for x in pins)
            or [x[0] for x in pins]!=sorted({r[2] for r in sr.alias_rows(aliases)})
            or len({tuple(x[1:]) for x in pins})!=len(pins)):
        deny("FIXTURE_SCHEMA_OR_MAPPING")
    return pins


def _snapshot(fd,cap):
    # Bounded read of the already locked descriptor, never reopen by path.
    st=os.fstat(fd)
    if not 0<st.st_size<=cap:deny("LOCAL_JOURNAL_HOLD")
    os.lseek(fd,0,os.SEEK_SET);data=bytearray()
    while len(data)<st.st_size:
        part=os.read(fd,st.st_size-len(data))
        if not part:deny("LOCAL_JOURNAL_HOLD")
        data.extend(part)
    if os.fstat(fd).st_size!=st.st_size:deny("LOCAL_JOURNAL_HOLD")
    return data


def _recheck_snapshot(fd,path,pin,cap,overhead,expected,code):
    # Fresh durability of already-existing bytes; not an ACK or a repair.
    try:
        for sync in (True,False):
            st=os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o077
                    or (st.st_dev,st.st_ino)!=tuple(pin) or st.st_blocks*512>cap+overhead
                    or not os.path.samestat(st,os.stat(path,follow_symlinks=False))
                    or digest(_snapshot(fd,cap))!=expected):
                deny(code)
            if sync:os.fsync(fd)
    except OSError as exc:raise ContractError(code) from exc


class _Journal:
    def __init__(self,fd,header,control=None):
        self.control=control
        self.resource=header.get("resource")
        self.fd=fd;self.last="0"*64;self.seq=-1;self.pending=None;self.committed={};self.outcomes={}
        st=os.fstat(fd)
        if not 0<st.st_size<=JOURNAL_LIMIT:deny("LOCAL_JOURNAL_HOLD")
        os.lseek(fd,0,os.SEEK_SET);data=bytearray()
        while len(data)<st.st_size:
            part=os.read(fd,st.st_size-len(data))
            if not part:deny("LOCAL_JOURNAL_HOLD")
            data.extend(part)
        if not data.endswith(b"\n"):deny("LOCAL_JOURNAL_HOLD")
        self.snapshot_sha256=digest(data)
        self._e_before=None
        self.pin=(header["device"],header["inode"])
        try:
            for i,line in enumerate(data.splitlines(keepends=True)):
                event,chain=json.loads(line)
                if len(line)>RECORD_MAX or line!=_line(event,self.last):deny("LOCAL_JOURNAL_HOLD")
                if i==0:
                    if raw(event)!=raw(header):deny("LOCAL_JOURNAL_HOLD")
                else:self._apply(event)
                self.last=chain;self.seq=i
        except (ValueError,TypeError,KeyError,IndexError) as exc:
            if isinstance(exc,ContractError):raise
            raise ContractError("LOCAL_JOURNAL_HOLD") from exc
        os.fsync(fd)

    def _apply(self,event):
        if type(event) is not list or len(event)!=3 or not _int(event[0],1) or event[0]!=self.seq+1:
            deny("LOCAL_JOURNAL_HOLD")
        seq,kind,value=event
        if kind=="PENDING" and self.pending is None and _hex(value,64):
            self.pending=(seq,value)
        elif kind in ("COMMITTED","ROLLED_BACK") and self.pending is not None and type(value) is int and value==self.pending[0]:
            self.outcomes[value]=(kind,self.pending[1])
            if kind=="COMMITTED":self.committed[value]=self.pending[1]
            self.pending=None
        else:deny("LOCAL_JOURNAL_HOLD")

    def recheck(self):
        _recheck_snapshot(self.fd,_path(self.control.path.parent,self.resource),
                          self.pin,JOURNAL_LIMIT,65536,self.snapshot_sha256,"LOCAL_JOURNAL_HOLD")

    def append(self,kind,value):
        event=[self.seq+1,kind,value];line=_line(event,self.last)
        if len(line)>RECORD_MAX or os.fstat(self.fd).st_size+len(line)>JOURNAL_LIMIT:
            deny("LOCAL_JOURNAL_FULL")
        if os.write(self.fd,line)!=len(line):deny("LOCAL_JOURNAL_HOLD")
        os.fsync(self.fd)
        if os.fstat(self.fd).st_blocks*512>JOURNAL_LIMIT+65536:deny("LOCAL_JOURNAL_HOLD")
        self._apply(event);self.seq+=1;self.last=json.loads(line)[1]

    def check(self,db,resource,proposed=None):
        expected=dict(self.committed)
        if proposed is not None:
            if self.pending is not None or proposed[0] in expected:deny("LOCAL_COMMIT_HOLD")
            expected[proposed[0]]=proposed[1]
        actual={}
        import training_inference_fixture as inf
        for seq,payload,rd,gen in db.execute("""SELECT journal_sequence,payload,sha256,generation FROM execution_local_history
                    WHERE resource_id=? AND journal_sequence IS NOT NULL ORDER BY generation,revision""",(resource,)):
            if not _int(seq,1) or type(payload) is not bytes or digest(payload)!=rd or seq in actual:deny()
            body=json.loads(payload)
            if set(body["details"]) in ({"inference_sha256"},{"d_request_sha256"},{"e_request_sha256"},{"inference_sha256","e_intent_sha256"},{"e_transfer_sha256"},{"inference_sha256","e_resume_sha256"}):
                pair=db.execute("SELECT payload,sha256,journal_sequence FROM execution_local_history WHERE resource_id=? AND generation=? AND revision=1",(resource,gen)).fetchone()
                if pair is None or pair[2] is not None or digest(pair[0])!=pair[1]:deny()
                claim=json.loads(pair[0])
                if claim["event"]!="CLAIM" or claim["ref"]!=body["ref"] or claim["previous_sha256"]!=rd:deny()
                if "d_request_sha256" in body["details"]:
                    from training_d_operations import composite
                    actual[seq]=composite(rd,pair[1])
                elif "e_request_sha256" in body["details"]:
                    from training_e_admission import composite
                    actual[seq]=composite(rd,pair[1])
                elif "e_intent_sha256" in body["details"]:
                    from training_e_interrupted import composite
                    actual[seq]=composite(rd,pair[1],body["details"]["e_intent_sha256"])
                elif "e_transfer_sha256" in body["details"]:
                    from training_e_transfer import journal_composite
                    actual[seq]=journal_composite(db,resource,gen,rd,pair[1],body["details"]["e_transfer_sha256"])
                elif "e_resume_sha256" in body["details"]:
                    from training_e_resume import journal_composite
                    actual[seq]=journal_composite(db,resource,gen,rd,pair[1],body["details"]["e_resume_sha256"])
                else:actual[seq]=inf.composite(rd,pair[1])
            else:actual[seq]=rd
        if self.control is not None:
            import training_worker_identity as wi
            for seq,rd in wi.journal_records(db,self.control,resource).items():
                if seq in actual:deny()
                actual[seq]=rd
            for seq,rd in inf.journal_records(db,self.control,resource).items():
                if seq in actual:deny()
                actual[seq]=rd
        if self.control is not None and self.control._d_profile is not None:
            from training_d_operations import journal_records
            for seq,rd in journal_records(db,self.control,resource).items():
                if seq in actual:deny()
                actual[seq]=rd
        if self.control is not None and self.control._e_profile is not None:
            from training_e_admission import journal_records
            for seq,rd in journal_records(db,resource).items():
                if seq in actual:deny()
                actual[seq]=rd
        if any(actual.get(seq)!=rd for seq,rd in expected.items()):deny()
        extra={s:r for s,r in actual.items() if s not in expected}
        if extra and (self.pending is None or extra!={self.pending[0]:self.pending[1]}):deny()
        if (proposed is None and self.pending is None and db.in_transaction
                and self.control is not None and self.control._e_profile is not None):
            from training_e_interrupted import reservation_state
            self._e_before=(db,self.seq,reservation_state(db,resource=resource))

    def ensure(self):
        if self.pending is not None:deny("LOCAL_COMMIT_HOLD")
        if os.fstat(self.fd).st_size+2*RECORD_MAX>JOURNAL_LIMIT:deny("LOCAL_JOURNAL_FULL")

    def _qualify_commit(self,db,resource,rd,*,tournament_event=None):
        self.check(db,resource,(self.seq+1,rd));self.ensure()
        # Every writer of a resource journal preserves a second pair while
        # a D owner awaits its immutable seal. Only the exact proposed seal
        # may consume that pair, after the complete SQL graph check.
        if self.control is not None and self.control._d_profile is not None:
            if db.execute("""SELECT 1 FROM execution_resource_claims c JOIN d_history d
                    ON c.resource_id=d.resource_id AND c.generation=d.generation
                    WHERE c.resource_id=? AND c.kind IN ('PREPARE_GGUF','BENCHMARK','MAINTENANCE')
                    AND d.seal=zeroblob(3072)""",(resource,)).fetchone():
                if os.fstat(self.fd).st_size+4*RECORD_MAX>JOURNAL_LIMIT:deny("D_SEAL_RESERVE")

        if self.control is not None and self.control._e_profile is not None:
            from training_e_interrupted import reserve_local
            before=self._e_before
            if (before is None or before[0] is not db or before[1]!=self.seq
                    or not db.in_transaction):deny("E_JOURNAL_RESERVE")
            if tournament_event is not None and (
                    tournament_event["resource"],tournament_event["resource_sequence"],tournament_event["resource_receipt_sha256"]
                    )!=(resource,self.seq+1,rd):deny("E_JOURNAL_RESERVE")
            reserve_local(db,resource,self.fd,before[2],tournament_event)
            # One completion pair and one contingency pair, in addition to
            # this writer's pair. Derived from exact admitted fixed history.
            if db.execute("""SELECT 1 FROM e_history WHERE resource_id=? AND subtype!='INTERRUPTED'
                    AND recovery=zeroblob(4096) AND transfer_out=zeroblob(3072)""",(resource,)).fetchone():
                if os.fstat(self.fd).st_size+6*RECORD_MAX>JOURNAL_LIMIT:deny("E_JOURNAL_RESERVE")
            else:
                # The sole designated completion can spend its reserved pair
                # only while one contingency pair remains available. Check
                # the exact proposed anchored record, not a caller flag.
                from training_e_admission import unpack
                from training_e_completion import seal_digest
                for blob, in db.execute("SELECT recovery FROM e_history WHERE resource_id=? AND subtype!='INTERRUPTED' AND recovery!=zeroblob(4096)",(resource,)):
                    record=unpack(blob,4096)
                    if record["journal_sequence"]==self.seq+1:
                        if seal_digest(record)!=rd or os.fstat(self.fd).st_size+4*RECORD_MAX>JOURNAL_LIMIT:deny("E_JOURNAL_RESERVE")

    def commit(self,db,resource,rd):
        self._qualify_commit(db,resource,rd)
        self._commit_qualified(db,rd)

    def _commit_qualified(self,db,rd):
        # The caller must close the qualified authorization savepoint
        # before any irreversible journal action.
        if getattr(db,"_auth_journal",None) is not None:
            deny("WORKER_AUTH_TRANSACTION")
        self.append("PENDING",rd);seq=self.seq
        try:db.commit()
        except sqlite3.Error as exc:
            if getattr(exc,"sqlite_errorcode",None)==sqlite3.SQLITE_BUSY and db.in_transaction:
                db.rollback();self.append("ROLLED_BACK",seq)
            raise
        self.append("COMMITTED",seq)


@contextmanager
def _journal(control,resource,deadline=None):
    if fcntl is None:deny("FIXTURE_PLATFORM_HOLD")
    identity=json.loads(control._identity)
    pin=next((x[1:] for x in identity["local_journals"] if x[0]==resource),None)
    if pin is None:deny("LOCAL_CONFIGURATION")
    path=_path(control.path.parent,resource);fd=None
    try:
        fd=os.open(path,os.O_RDWR|os.O_APPEND|os.O_NOFOLLOW)
        st=os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o077
                or [st.st_dev,st.st_ino]!=pin or st.st_blocks*512>JOURNAL_LIMIT+65536):
            deny("LOCAL_JOURNAL_HOLD")
        deadline=time.monotonic()+2 if deadline is None else deadline
        while True:
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:deny("LOCAL_JOURNAL_BUSY")
                time.sleep(.01)
        if not os.path.samestat(st,os.stat(path,follow_symlinks=False)):deny("LOCAL_JOURNAL_HOLD")
        header=_header(resource,control._store_uuid,sr.config_digest(control._local_aliases),
                       config_digest(control._local_producers),identity["schema_sha256"],pin)
        fs=os.statvfs(path.parent)
        # Separate local-only history and journal envelope. This is a
        # logical reservation plus independent current filesystem check.
        from training_worker_identity import IDENTITY_CAP
        reserve=IDENTITY_CAP if control._worker_identities else 0
        if fs.f_bavail*fs.f_frsize < JOURNAL_AGGREGATE+HISTORY_CAP+reserve or fs.f_favail<32:
            deny("LOCAL_STORAGE_HOLD")
        yield _Journal(fd,header,control)
    except OSError as exc:raise ContractError("LOCAL_JOURNAL_HOLD") from exc
    finally:
        if fd is not None:os.close(fd)


@dataclass(frozen=True)
class LocalRef:
    store_uuid:str
    namespace:str
    worker_id:str
    resource:str
    kind:str
    operation_id:str
    request_sha256:str
    generation:int
    lease:str
    mapping_rev:int=1

    def valid(self,uuid,aliases):
        return (_hex(self.store_uuid,32) and self.store_uuid==uuid
            and all(_id(x) for x in (self.namespace,self.worker_id,self.resource,self.operation_id))
            and type(self.kind) is str and self.kind in KINDS
            and (self.namespace,self.worker_id) in aliases
            and "local-"+aliases[(self.namespace,self.worker_id)]==self.resource
            and _hex(self.request_sha256,64) and _hex(self.lease,64)
            and _int(self.generation,1) and type(self.mapping_rev) is int and self.mapping_rev==1)


@dataclass(frozen=True)
class LocalReceipt:
    ref:LocalRef
    state:str
    revision:int
    receipt_sha256:str
    incarnation:str|None=None
    @property
    def synthetic(self):return True
    @property
    def live_allowed(self):return False


@dataclass(frozen=True)
class LocalTerminalEvidenceV1:
    ref:LocalRef
    producer_id:str
    observation_id:str
    sequence:int
    observed_at:int
    expected_rev:int
    incarnation:str
    execution_ended:bool
    joined:bool
    restart_fenced:bool
    signature:str
    schema:int=1
    origin:str="SYNTHETIC_FIXTURE"

    def body(self):
        value=asdict(self);del value["signature"]
        return raw(value)


def _verify(proof,uuid,aliases,config):
    if (type(proof) is not LocalTerminalEvidenceV1 or type(proof.ref) is not LocalRef
            or type(proof.schema) is not int or proof.schema!=1 or type(proof.origin) is not str or proof.origin!="SYNTHETIC_FIXTURE"
            or not proof.ref.valid(uuid,aliases) or not _id(proof.producer_id) or not _id(proof.observation_id)
            or not _int(proof.sequence,1) or not _int(proof.observed_at) or not _int(proof.expected_rev,1,3)
            or not _hex(proof.incarnation,64) or not _hex(proof.signature,64)
            or proof.execution_ended is not True or proof.joined is not True or proof.restart_fenced is not True):
        deny("LOCAL_TERMINAL_EVIDENCE")
    if proof.producer_id not in config or proof.ref.resource not in config[proof.producer_id][1]:
        deny("LOCAL_TERMINAL_UNAUTHORIZED")
    key=config[proof.producer_id][0]
    if not hmac.compare_digest(proof.signature,hmac.new(key,b"arena-local-terminal-v1\x00"+proof.body(),sha256).hexdigest()):
        deny("LOCAL_TERMINAL_SIGNATURE")


def _owner(ref,body,rd):
    return (ref.resource,ref.kind,"local-"+ref.lease,ref.generation,ref.lease,body["state"],body["revision"],rd)


def _payload(ref,event,state,revision,previous,sequence,details):
    return raw({"schema":1,"origin":"SYNTHETIC_FIXTURE","ref":asdict(ref),"event":event,"state":state,
        "revision":revision,"previous_sha256":previous,"journal_sequence":sequence,
        "details":details,"live_allowed":False})


def check_graph(db,uuid,aliases,config,control=None):
    """Validate complete local history and active projection from immutable
    receipts. No anchor, clock or filesystem access; used by independent STOP.
    """
    import training_d_profile as dp
    import training_e_profile as ep
    if ep.selected(db):
        if control is None or control._e_profile is None:deny("E_PROFILE_HOLD")
        from training_e_admission import precheck
        precheck(db)
    d_selected=dp.selected(db)
    if d_selected and (control is None or control._d_profile is None):deny()
    history={};active={};last={};operations=set();leases=set();observations=set();sequences={}
    journal_hi={};stop_ids=set();time_hi={}
    resources={r[2] for r in sr.alias_rows(aliases)}
    high={r:0 for r in resources}
    try:
        for resource,gen,rev,payload,rd,seq in db.execute("SELECT * FROM execution_local_history ORDER BY resource_id,generation,revision"):
            b=json.loads(payload);ref=LocalRef(**b["ref"]);event=b["event"];state=b["state"];details=b["details"]
            if (resource not in resources or not ref.valid(uuid,aliases) or ref.resource!=resource or ref.generation!=gen
                    or b["revision"]!=rev or not _int(rev,0,4) or b["journal_sequence"]!=seq
                    or type(payload) is not bytes or len(payload)>MAX_LOCAL_PAYLOAD or digest(payload)!=rd
                    or b["previous_sha256"]!=last.get(resource)
                    or payload!=_payload(ref,event,state,rev,last.get(resource),seq,details)):
                deny()
            if seq is not None:
                if not _int(seq,1) or seq%2!=1 or seq<=journal_hi.get(resource,0):deny()
                journal_hi[resource]=seq
            prior=active.get(resource)
            if event=="GRANT":
                if ep.selected(db) and ref.kind=="INFERENCE" and set(details) in ({"inference_sha256","e_intent_sha256"},{"inference_sha256","e_resume_sha256"}):
                    valid_details=all(_hex(v,64) for v in details.values())
                elif ep.selected(db) and ref.kind in ("UPDATE","MAINTENANCE") and set(details)=={"e_request_sha256"}:
                    valid_details=_hex(details["e_request_sha256"],64)
                elif ep.selected(db) and ref.kind=="UPDATE" and set(details)=={"e_transfer_sha256"}:
                    valid_details=_hex(details["e_transfer_sha256"],64)
                elif ep.selected(db) and ref.kind=="UPDATE":deny("E_ADAPTER_NOT_QUALIFIED")
                elif d_selected and ref.kind in dp.D_KINDS:
                    valid_details=set(details)=={"d_request_sha256"} and _hex(details["d_request_sha256"],64)
                else:
                    valid_details=details=={} or (ref.kind=="INFERENCE" and set(details)=={"inference_sha256"} and _hex(details["inference_sha256"],64))
                if (prior is not None or gen!=high[resource]+1 or state!="RESERVED" or rev!=0
                        or not _int(seq,1) or not valid_details or (resource,ref.operation_id) in operations
                        or ref.lease in leases or gen>MAX_GRANTS):
                    deny()
                high[resource]=gen;operations.add((resource,ref.operation_id));leases.add(ref.lease)
            else:
                if prior is None or prior[0]!=ref or rev!=prior[1]["revision"]+1:deny()
                old=prior[1]["state"]
                if event=="CLAIM":
                    paired=set(prior[1]["details"]) in ({"inference_sha256"},{"d_request_sha256"},{"e_request_sha256"},{"inference_sha256","e_intent_sha256"},{"e_transfer_sha256"},{"inference_sha256","e_resume_sha256"})
                    if (old!="RESERVED" or state!="DISPATCH_PENDING" or (seq is not None if paired else not _int(seq,1))
                            or set(details)!={"incarnation","claimed_at","nonce"} or not _int(details["claimed_at"])
                            or not _hex(details["nonce"],64)
                            or details["claimed_at"]<time_hi.get(resource,0)
                            or details["incarnation"]!=digest(raw([asdict(ref),details["claimed_at"],details["nonce"]]))):
                        deny()
                    time_hi[resource]=details["claimed_at"]
                elif event=="RECOVERY":
                    if old!="DISPATCH_PENDING" or state!="UNKNOWN" or seq is not None or details!={}:deny()
                elif event=="STOP":
                    if (old not in ("RESERVED","DISPATCH_PENDING","UNKNOWN") or state!=("STOPPED" if old=="RESERVED" else "STOPPING")
                            or seq is not None or set(details)!={"stop_id"} or not _id(details["stop_id"])
                            or (resource,details["stop_id"]) in stop_ids):deny()
                    stop_ids.add((resource,details["stop_id"]))
                elif event=="TERMINAL":
                    if (old not in ("DISPATCH_PENDING","UNKNOWN","STOPPING") or state!="STOPPED"
                            or seq is not None):deny()
                    marker=set(history[(resource,gen,0)][1]["details"])
                    if ep.selected(db) and (marker in ({"e_request_sha256"},{"e_transfer_sha256"}) or
                            (marker=={"inference_sha256","e_intent_sha256"} and set(details)=={"e_terminal_sha256","accepted_at"})):
                        if (set(details)!={"e_terminal_sha256","accepted_at"} or not _hex(details["e_terminal_sha256"],64)
                                or not _int(details["accepted_at"],time_hi.get(resource,0))):deny()
                    elif d_selected and ref.kind in dp.D_KINDS:
                        # Full signature, exact slot and historical state binding
                        # are checked by D projection below. Generic terminal
                        # remains forbidden for D in this profile.
                        if (set(details)!={"d_terminal_sha256","accepted_at"} or not _hex(details["d_terminal_sha256"],64)
                                or not _int(details["accepted_at"],time_hi.get(resource,0))):deny()
                    else:
                        if set(details)!={"proof","accepted_at"}:deny()
                        pd=dict(details["proof"]);pd["ref"]=LocalRef(**pd["ref"]);proof=LocalTerminalEvidenceV1(**pd)
                        _verify(proof,uuid,aliases,config)
                        claim=history[(resource,gen,1)][1]["details"]
                        key=(proof.producer_id,resource)
                        if (proof.ref!=ref or proof.expected_rev!=rev-1 or proof.incarnation!=claim["incarnation"]
                                or proof.observed_at<claim["claimed_at"] or not _int(details["accepted_at"],proof.observed_at)
                                or details["accepted_at"]-proof.observed_at>MAX_AGE
                                or details["accepted_at"]<time_hi.get(resource,0)
                                or (proof.producer_id,proof.observation_id) in observations
                                or proof.sequence<=sequences.get(key,0)):
                            deny()
                        observations.add((proof.producer_id,proof.observation_id));sequences[key]=proof.sequence
                    time_hi[resource]=details["accepted_at"]
                else:deny()
            history[(resource,gen,rev)]=(ref,b,rd)
            last[resource]=rd
            if state=="STOPPED":active.pop(resource,None)
            else:active[resource]=(ref,b,rd)
        if any(db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()!=(g,)
               for r,g in high.items()):deny()
        actual={r[0]:r for r in db.execute("SELECT * FROM execution_resource_claims WHERE kind!='TRAINING'")}
        expected={r:_owner(*v) for r,v in active.items()}
        if actual!=expected or any(r[0] in resources for r in db.execute("SELECT resource_id FROM execution_resource_claims WHERE kind='TRAINING'")):
            deny("RESERVATION_INCONSISTENT")
        from training_inference_fixture import check_projection
        check_projection(db,history,active)
        if d_selected:
            from training_d_operations import check_projection as check_d
            check_d(db,control,history,active)
        if ep.selected(db):
            from training_e_admission import projection
            projection(db,control,history,active)
        return history,active,last
    except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
        if isinstance(exc,ContractError):raise
        raise ContractError("SHARED_RESOURCE_HISTORY") from exc


def _budget(db):
    n=db.execute("SELECT count(*) FROM execution_local_history WHERE revision=0").fetchone()[0]
    used=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
        (SELECT name FROM sqlite_master WHERE tbl_name='execution_local_history')""").fetchone()[0]
    if not _int(n) or not _int(used) or 4*used>HISTORY_BYTES*(n+1) or HISTORY_BYTES*(n+1)>HISTORY_CAP:
        deny("LOCAL_STORAGE_HOLD")
    from training_inference_fixture import budget
    budget(db)


def _append(db,ref,event,state,rev,prev,seq,details,old):
    payload=_payload(ref,event,state,rev,prev,seq,details);rd=digest(payload)
    if len(payload)>MAX_LOCAL_PAYLOAD:deny("LOCAL_STORAGE_HOLD")
    # JI's retained history fences new INSERT even if the owner disappears.
    # Only the existing STOP/T6 transition may update its exact owner in place.
    from training_e_profile import selected as e_selected
    in_place=(old is not None and event in ("STOP","RECOVERY") and e_selected(db)
              and db.execute("SELECT 1 FROM e_history WHERE resource_id=? AND source_generation=? AND subtype='JOURNAL_INIT' AND transfer_out=zeroblob(3072)",(ref.resource,ref.generation)).fetchone() is not None)
    if in_place:
        if state not in ("UNKNOWN","STOPPING") or db.execute("""UPDATE execution_resource_claims SET state=?,state_rev=?,receipt_sha256=?
            WHERE resource_id=? AND kind=? AND owner_id=? AND generation=? AND lease_id=? AND state=? AND state_rev=? AND receipt_sha256=?""",
            (state,rev,rd,*_owner(*old))).rowcount!=1:deny("LOCAL_FENCED")
    elif old is not None:
        if db.execute("""DELETE FROM execution_resource_claims WHERE resource_id=? AND kind=? AND owner_id=?
                AND generation=? AND lease_id=? AND state=? AND state_rev=? AND receipt_sha256=?""",_owner(*old)).rowcount!=1:
            deny("LOCAL_FENCED")
    db.execute("INSERT INTO execution_local_history VALUES (?,?,?,?,?,?)",(ref.resource,ref.generation,rev,payload,rd,seq))
    if state!="STOPPED" and not in_place:
        db.execute("INSERT INTO execution_resource_claims VALUES (?,?,?,?,?,?,?,?)",_owner(ref,json.loads(payload),rd))
    return rd


def recover_all(db,uuid,aliases,config,control=None):
    """Trusted restart boundary; never poll, replay or read a journal."""
    _,active,last=check_graph(db,uuid,aliases,config,control)
    changed=0
    for resource,old in active.items():
        ref,b,_=old
        if b["state"]=="DISPATCH_PENDING":
            _append(db,ref,"RECOVERY","UNKNOWN",2,last[resource],None,{},old)
            changed+=1
    check_graph(db,uuid,aliases,config,control)
    return changed


class LocalResourceFixture:
    """Trusted in-process synthetic facade over independent store control."""
    def __init__(self,control,clock):
        from training_lifecycle import FixtureStopRecovery
        if type(control) is not FixtureStopRecovery or not callable(clock):
            deny("LOCAL_CONFIGURATION")
        self.control=control
        self.clock=clock

    def _auth(self,namespace,worker,authority,expected):
        c=self.control
        if authority is not expected or not _id(namespace) or not _id(worker) or (namespace,worker) not in c._local_aliases:
            deny("UNAUTHORIZED")
        return "local-"+c._local_aliases[(namespace,worker)]

    def _ref(self,ref,authority,expected):
        c=self.control
        if type(ref) is not LocalRef or not ref.valid(c._store_uuid,c._local_aliases):
            deny("LOCAL_FENCED")
        return self._auth(ref.namespace,ref.worker_id,authority,expected)

    def _graph(self,db):
        c=self.control;c._check_integrity(db)
        # Namespace-specific graph: local admission must not read cloud
        # quota/cost or need a functioning cloud admission journal.
        return check_graph(db,c._store_uuid,c._local_aliases,c._local_producers,c)

    @staticmethod
    def _receipt(history,ref):
        records=[v for (r,g,_),v in history.items() if r==ref.resource and g==ref.generation]
        if not records or records[0][0]!=ref:deny("LOCAL_FENCED")
        _,b,rd=records[-1]
        incarnation=next((v[1]["details"]["incarnation"] for v in records if v[1]["event"]=="CLAIM"),None)
        return LocalReceipt(ref,b["state"],b["revision"],rd,incarnation)

    @staticmethod
    def _clock_boundary(db,resource,history):
        # A missing watermark never defaults to zero. Accepted history
        # supplies an independent minimum for this SQL-only clock fence.
        minimum=max((b["details"]["claimed_at" if b["event"]=="CLAIM" else "accepted_at"]
                     for (r,_,_),(_,b,_) in history.items()
                     if r==resource and b["event"] in ("CLAIM","TERMINAL")),default=0)
        from training_worker_identity import minimum_time
        from training_inference_fixture import minimum_time as inference_time
        minimum=max(minimum,minimum_time(db,resource),inference_time(db,resource))
        from training_d_profile import selected
        if selected(db):
            from training_d_operations import minimum_time as d_time
            minimum=max(minimum,d_time(db,resource))
        from training_e_profile import selected as e_selected
        if e_selected(db):
            from training_e_admission import minimum_time as e_time
            minimum=max(minimum,e_time(db,resource))
        row=db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(resource,)).fetchone()
        if row is None or not _int(row[0],minimum):deny("LOCAL_CLOCK_HOLD")
        return row[0]

    def _time(self,db,resource,history):
        # Only the trusted synchronous fixture clock, after writer and
        # exact authorization/identity checks. Never called by STOP/T6.
        previous=self._clock_boundary(db,resource,history)
        try:now=self.clock()
        except Exception as exc:raise ContractError("LOCAL_CLOCK_HOLD") from exc
        if not _int(now,previous):deny("LOCAL_CLOCK_HOLD")
        if db.execute("UPDATE execution_local_clock SET clock_hi=? WHERE resource_id=? AND clock_hi=?",
                      (now,resource,previous)).rowcount!=1:
            deny("LOCAL_CLOCK_HOLD")
        return now

    @contextmanager
    def _timed(self,db,resource,history):
        # Like cloud admission: persist the qualified sample independently
        # of a deterministic rejection of the proposed domain mutation.
        # This savepoint must end BEFORE journal PENDING/COMMIT; ambiguous
        # commit outcomes and unexpected database errors are not rejections.
        now=self._time(db,resource,history)
        db.execute("SAVEPOINT local_action")
        try:
            yield now
        except ContractError:
            db.execute("ROLLBACK TO local_action")
            db.execute("RELEASE local_action")
            db.commit()
            raise
        else:
            db.execute("RELEASE local_action")

    def reserve(self,namespace,worker,kind,operation_id,request_sha256,*,authority):
        c=self.control;resource=self._auth(namespace,worker,authority,c._operator)
        if type(kind) is not str or kind not in KINDS or not _id(operation_id) or not _hex(request_sha256,64):
            deny("LOCAL_REQUEST")
        if getattr(c,"_e_profile",None) is not None and kind=="UPDATE":
            deny("E_ADAPTER_NOT_QUALIFIED")
        if c._d_profile is not None:
            from training_d_profile import D_KINDS
            if kind in D_KINDS:deny("D_ADAPTER_NOT_QUALIFIED")
        with _journal(c,resource) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                self._auth(namespace,worker,authority,c._operator)
                history,active,last=self._graph(db);j.check(db,resource)
                for (r,g,rev),(ref,b,rd) in history.items():
                    if r==resource and rev==0 and ref.operation_id==operation_id:
                        if (ref.namespace,ref.worker_id,ref.kind,ref.request_sha256)!=(namespace,worker,kind,request_sha256):
                            deny("ID_CONFLICT")
                        return self._receipt(history,ref)
                j.ensure()
                self._clock_boundary(db,resource,history)
                if resource in active or db.execute("SELECT 1 FROM execution_resource_claims WHERE resource_id=?",(resource,)).fetchone():
                    deny("RESOURCE_BUSY")
                hi=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(resource,)).fetchone()[0]
                if hi>=MAX_GRANTS:deny("LOCAL_HISTORY_FULL")
                ref=LocalRef(c._store_uuid,namespace,worker,resource,kind,operation_id,request_sha256,hi+1,secrets.token_hex(32))
                if db.execute("UPDATE training_resources SET generation_hi=? WHERE resource_id=? AND generation_hi=?",(hi+1,resource,hi)).rowcount!=1:
                    deny("LOCAL_FENCED")
                rd=_append(db,ref,"GRANT","RESERVED",0,last.get(resource),j.seq+1,{},None)
                self._graph(db);_budget(db)
                j.commit(db,resource,rd)
                return LocalReceipt(ref,"RESERVED",0,rd)

    def claim(self,ref,*,authority):
        c=self.control;resource=self._ref(ref,authority,c._operator)
        if c._d_profile is not None:
            from training_d_profile import D_KINDS
            if ref.kind in D_KINDS:deny("D_ADAPTER_NOT_QUALIFIED")
        with _journal(c,resource) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                self._ref(ref,authority,c._operator)
                history,active,last=self._graph(db);j.check(db,resource);j.ensure()
                old=active.get(resource)
                if old is None or old[0]!=ref or old[1]["state"]!="RESERVED":deny("LOCAL_FENCED")
                with self._timed(db,resource,history) as now:
                    nonce=secrets.token_hex(32);inc=digest(raw([asdict(ref),now,nonce]))
                    rd=_append(db,ref,"CLAIM","DISPATCH_PENDING",1,last[resource],j.seq+1,
                               {"claimed_at":now,"nonce":nonce,"incarnation":inc},old)
                    self._graph(db);_budget(db)
                    j._qualify_commit(db,resource,rd)
                j._commit_qualified(db,rd)
                return LocalReceipt(ref,"DISPATCH_PENDING",1,rd,inc)

    def stop(self,ref,stop_id,*,authority):
        c=self.control;resource=self._ref(ref,authority,c._stop)
        if not _id(stop_id):deny("LOCAL_REQUEST")
        c._prepare_control_db(local=True)
        with c._connection("rw") as db:
            self._ref(ref,authority,c._stop)
            history,active,last=self._graph(db)
            for (r,g,rev),(oldref,b,rd) in history.items():
                if r==resource and g==ref.generation and b["event"]=="STOP":
                    if oldref!=ref or b["details"]["stop_id"]!=stop_id:deny("LOCAL_FENCED")
                    return LocalReceipt(ref,b["state"],rev,rd)
            old=active.get(resource)
            if old is None or old[0]!=ref or old[1]["state"] not in ("RESERVED","DISPATCH_PENDING","UNKNOWN"):deny("LOCAL_FENCED")
            state="STOPPED" if old[1]["state"]=="RESERVED" else "STOPPING";rev=old[1]["revision"]+1
            rd=_append(db,ref,"STOP",state,rev,last[resource],None,{"stop_id":stop_id},old)
            self._graph(db)
            return LocalReceipt(ref,state,rev,rd)

    def recover(self,ref,*,authority):
        c=self.control;resource=self._ref(ref,authority,c._recovery)
        c._prepare_control_db(local=True)
        with c._connection("rw") as db:
            self._ref(ref,authority,c._recovery)
            history,active,last=self._graph(db);old=active.get(resource)
            if old is None or old[0]!=ref:deny("LOCAL_FENCED")
            if old[1]["state"]!="DISPATCH_PENDING":return self._receipt(history,ref)
            rd=_append(db,ref,"RECOVERY","UNKNOWN",2,last[resource],None,{},old)
            self._graph(db)
            return LocalReceipt(ref,"UNKNOWN",2,rd)

    @staticmethod
    def _terminal_history(history,proof):
        for (r,g,rev),(oldref,b,rd) in history.items():
            if b["event"]=="TERMINAL" and "proof" in b["details"] and b["details"]["proof"]["producer_id"]==proof.producer_id and b["details"]["proof"]["observation_id"]==proof.observation_id:
                if raw(b["details"]["proof"])!=raw(asdict(proof)):deny("LOCAL_TERMINAL_CONFLICT")
                return LocalReceipt(oldref,"STOPPED",rev,rd)
        return None

    def terminal(self,proof):
        c=self.control;_verify(proof,c._store_uuid,c._local_aliases,c._local_producers)
        ref=proof.ref;resource=ref.resource
        if c._e_profile is not None and ref.kind=="UPDATE":deny("E_ADAPTER_NOT_QUALIFIED")
        if c._d_profile is not None:
            from training_d_profile import D_KINDS
            if ref.kind in D_KINDS:deny("D_ADAPTER_NOT_QUALIFIED")
        c._prepare_control_db(local=True)
        with c._connection("ro") as db:
            _verify(proof,c._store_uuid,c._local_aliases,c._local_producers)
            history,_,_=self._graph(db)
            old_receipt=self._terminal_history(history,proof)
            grant=history.get((resource,ref.generation,0))
            e_source=grant is not None and set(grant[1]["details"])=={"inference_sha256","e_intent_sha256"}
            e_bound=e_source or (grant is not None and set(grant[1]["details"])=={"inference_sha256","e_resume_sha256"})
            if old_receipt is not None and not e_bound:return old_receipt
            bound=grant is not None and (set(grant[1]["details"])=={"inference_sha256"} or e_bound)
            if e_source and db.execute("SELECT applied_checkpoint FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(resource,ref.generation)).fetchone() in (None,(None,)):
                deny("E_TRANSFER_NOT_QUALIFIED")
            if bound and db.execute("SELECT 1 FROM execution_inference_jobs WHERE resource_id=? AND generation=? AND result_json IS NOT NULL AND applied_checkpoint IS NULL",(resource,ref.generation)).fetchone():
                deny("INFERENCE_RESULT_PENDING")
            binding=db.execute("SELECT tournament_id,generation,lease_id FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(resource,ref.generation)).fetchone() if bound else None
            if bound and binding is None:deny("LOCAL_FENCED")
        # Inference release qualifies the entire tournament chain, not
        # only the terminal resource. STOP/T6 do not acquire these locks.
        from training_tournament_chain import locked_chain
        context=(locked_chain(c,resource,t=binding[0]) if e_bound and old_receipt is not None
                 else locked_chain(c,resource,binding=binding) if bound else nullcontext(None))
        with context as chain:
            with c._connection("rw") as db:
                _verify(proof,c._store_uuid,c._local_aliases,c._local_producers)
                history,active,last=self._graph(db)
                old_receipt=self._terminal_history(history,proof)
                if old_receipt is not None:
                    if e_bound:chain.check(db,history)
                    return old_receipt
                old=active.get(resource)
                if old is None or old[0]!=ref or old[1]["state"] not in ("DISPATCH_PENDING","UNKNOWN","STOPPING") or old[1]["revision"]!=proof.expected_rev:
                    deny("LOCAL_FENCED")
                actual_details=set(history[(resource,ref.generation,0)][1]["details"])
                actual_bound=actual_details in ({"inference_sha256"},{"inference_sha256","e_intent_sha256"},{"inference_sha256","e_resume_sha256"})
                if e_bound!=(actual_details in ({"inference_sha256","e_intent_sha256"},{"inference_sha256","e_resume_sha256"})) or e_source!=(actual_details=={"inference_sha256","e_intent_sha256"}):deny("LOCAL_FENCED")
                if e_source and db.execute("SELECT applied_checkpoint FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(resource,ref.generation)).fetchone() in (None,(None,)):
                    deny("E_TRANSFER_NOT_QUALIFIED")
                if actual_bound!=bound:deny("LOCAL_FENCED")
                if chain is not None:
                    chain.check(db,history)
                claim=history[(resource,ref.generation,1)][1]["details"]
                if proof.incarnation!=claim["incarnation"] or proof.observed_at<claim["claimed_at"]:
                    deny("LOCAL_TERMINAL_BINDING")
                with self._timed(db,resource,history) as now:
                    if not 0<=now-proof.observed_at<=MAX_AGE:
                        deny("LOCAL_TERMINAL_BINDING")
                    rev=proof.expected_rev+1
                    rd=_append(db,ref,"TERMINAL","STOPPED",rev,last[resource],None,{"proof":asdict(proof),"accepted_at":now},old)
                    self._graph(db)
                    return LocalReceipt(ref,"STOPPED",rev,rd)
