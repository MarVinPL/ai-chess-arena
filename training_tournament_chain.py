"""Tournament-scoped evidence for the isolated v4 inference fixture.

This module has no ownership or dispatch authority, no SQL tables, and no
repair/backfill path. All participating resource journals precede the single
SQLite writer. A terminal receipt remains the only qualified release.
"""
import base64
from contextlib import contextmanager, ExitStack
import json
import os
import sqlite3
import stat
import struct
import time
from training_backend import ContractError, _int, _hex
import training_local_resources as lr
import training_shared_resources as sr

CAP = 128*1024
RECORD_MAX = 1024
OVERHEAD = 65536
MAX_TOURNAMENTS = 32
_PIN = struct.Struct(">QQQ")
_FIELDS = frozenset(("resource","generation","kind","resource_sequence",
    "resource_receipt_sha256","assignment_sha256","predecessor_sha256",
    "position_sha256","event_receipt_sha256"))
_KINDS = ("ASSIGN","RESULT","APPLY")
_UNSET = object()

def deny(code="TOURNAMENT_CHAIN_HOLD"):
    raise ContractError(code)

def normalize(ids, identities):
    if ids is None:
        ids = tuple(range(1,MAX_TOURNAMENTS+1)) if identities else ()
    if (type(ids) not in (tuple,list) or len(ids)>MAX_TOURNAMENTS
            or any(not _int(t,1) for t in ids) or len(set(ids))!=len(ids)
            or (ids and not identities)):
        deny("TOURNAMENT_CONFIGURATION")
    return tuple(sorted(ids))

def config_digest(ids):
    return lr.digest(lr.raw(list(ids)))

def _path(directory,t):
    return directory/("training-tournament-"+str(t)+".guard")

def _header(t,uuid,map_sha,schema_sha,config_sha,pin):
    return {"schema":1,"store_uuid":uuid,"tournament_id":t,
            "schema_sha256":schema_sha,"mapping_sha256":map_sha,
            "config_sha256":config_sha,"device":pin[0],"inode":pin[1]}

def reserve_bootstrap(directory,aliases,ids,identities):
    if not ids:return
    count=len({r[2] for r in sr.alias_rows(aliases)})
    reserve=count*(lr.JOURNAL_LIMIT+OVERHEAD)+len(ids)*(CAP+OVERHEAD)+OVERHEAD
    fs=os.statvfs(directory)
    from training_worker_identity import IDENTITY_CAP
    if (reserve>lr.JOURNAL_AGGREGATE
            or fs.f_bavail*fs.f_frsize<lr.JOURNAL_AGGREGATE+lr.HISTORY_CAP+(IDENTITY_CAP if identities else 0)
            or fs.f_favail<count+len(ids)+32):
        deny("LOCAL_STORAGE_HOLD")

def check_root(directory):
    st=os.stat(directory,follow_symlinks=False)
    if not stat.S_ISDIR(st.st_mode) or st.st_blocks*512>OVERHEAD:
        deny("LOCAL_STORAGE_HOLD")


def pack_pins(pins):
    return base64.b64encode(b"".join(_PIN.pack(t,*pin) for t,pin in sorted(pins.items()))).decode("ascii")

def check_pins(value,ids,local_pins,db_pin):
    if type(value) is not str or len(value)>1024:deny("FIXTURE_SCHEMA_OR_MAPPING")
    try:
        raw=base64.b64decode(value,validate=True)
        rows=list(_PIN.iter_unpack(raw))
    except (ValueError,TypeError,struct.error) as exc:
        raise ContractError("FIXTURE_SCHEMA_OR_MAPPING") from exc
    if (tuple(t for t,_,_ in rows)!=ids or any(not i for _,_,i in rows)
            or len({(d,i) for _,d,i in rows})!=len(rows)):
        deny("FIXTURE_SCHEMA_OR_MAPPING")
    pins={t:(d,i) for t,d,i in rows}
    forbidden={tuple(p[1:]) for p in local_pins}|{tuple(db_pin)}
    if set(pins.values())&forbidden or pack_pins(pins)!=value:
        deny("FIXTURE_SCHEMA_OR_MAPPING")
    return pins

def initialize(directory,ids,uuid,map_sha,schema_sha):
    pins={}
    for t in ids:
        fd=os.open(_path(directory,t),os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        try:
            st=os.fstat(fd);pin=(st.st_dev,st.st_ino)
            b=lr._line(_header(t,uuid,map_sha,schema_sha,config_digest(ids),pin),"0"*64)
            if len(b)>RECORD_MAX or os.write(fd,b)!=len(b):deny()
            os.fsync(fd)
            if os.fstat(fd).st_blocks*512>CAP+OVERHEAD:deny("LOCAL_STORAGE_HOLD")
            pins[t]=pin
        finally:os.close(fd)
    return pack_pins(pins)

def _valid(event,resources,e_enabled=False,*,transfer_enabled=False,resume_enabled=False):
    # The E_ASSIGN-only parser remains the default compatibility revision.
    # Only an explicitly qualified schema10 anchor selects the transfer revision.
    return (type(event) is dict and set(event)==_FIELDS
            and type(event["resource"]) is str and event["resource"] in resources
            and _int(event["generation"],1,lr.MAX_GRANTS)
            and event["kind"] in (_KINDS+("E_ASSIGN",)+(("E_TRANSFER",) if transfer_enabled else ())+(("E_RECOVERY","E_RESUME") if transfer_enabled and resume_enabled else ()) if e_enabled else _KINDS)
            and _int(event["resource_sequence"],1) and event["resource_sequence"]%2==1
            and all(_hex(event[k],64) for k in _FIELDS-{"resource","generation","kind","resource_sequence"}))

class _Anchor:
    def __init__(self,fd,header,resources,e_enabled=False):
        self.fd=fd;self.resources=resources;self.e_enabled=e_enabled
        self.last="0"*64;self.seq=-1;self.pending=None;self.events=[];self.outcomes=[]
        st=os.fstat(fd)
        if not 0<st.st_size<=CAP:deny()
        os.lseek(fd,0,os.SEEK_SET);data=bytearray()
        while len(data)<st.st_size:
            b=os.read(fd,st.st_size-len(data))
            if not b:deny()
            data.extend(b)
        if not data.endswith(b"\n"):deny()
        self.snapshot_sha256=lr.digest(data)
        self.pin=(header["device"],header["inode"])
        self.t=header["tournament_id"]
        try:
            for i,line in enumerate(data.splitlines(keepends=True)):
                event,chain=json.loads(line)
                if len(line)>RECORD_MAX or lr._line(event,self.last)!=line:deny()
                if i==0:
                    if lr.raw(event)!=lr.raw(header):deny()
                else:self._apply(event)
                self.seq=i;self.last=chain
        except (ValueError,TypeError,KeyError,IndexError) as exc:
            if isinstance(exc,ContractError):raise
            raise ContractError("TOURNAMENT_CHAIN_HOLD") from exc
        os.fsync(fd)

    def _apply(self,event):
        if type(event) is not list or len(event)!=3 or not _int(event[0],1) or event[0]!=self.seq+1:deny()
        seq,kind,body=event
        if kind=="PENDING" and self.pending is None and _valid(body,self.resources,self.e_enabled,transfer_enabled=self.e_enabled,resume_enabled=self.e_enabled):
            self.pending=(seq,body)
        elif kind in ("COMMITTED","ROLLED_BACK") and self.pending is not None and type(body) is int and body==self.pending[0]:
            self.outcomes.append((body,kind,self.pending[1]))
            if kind=="COMMITTED":
                if len(self.events)>=3*MAX_TOURNAMENTS:deny()
                self.events.append(self.pending[1])
            self.pending=None
        else:deny()

    def recheck(self,control):
        lr._recheck_snapshot(self.fd,_path(control.path.parent,self.t),self.pin,
                             CAP,OVERHEAD,self.snapshot_sha256,"TOURNAMENT_CHAIN_HOLD")

    def participants(self):
        return {event["resource"] for _,_,event in self.outcomes}

    def ensure(self):
        if self.pending is not None:deny("LOCAL_COMMIT_HOLD")
        if len(self.events)>=3*MAX_TOURNAMENTS or os.fstat(self.fd).st_size+2*RECORD_MAX>CAP:
            deny("TOURNAMENT_CHAIN_FULL")

    def append(self,kind,value):
        event=[self.seq+1,kind,value];line=lr._line(event,self.last)
        if len(line)>RECORD_MAX or os.fstat(self.fd).st_size+len(line)>CAP:deny("TOURNAMENT_CHAIN_FULL")
        if os.write(self.fd,line)!=len(line):deny()
        os.fsync(self.fd)
        if os.fstat(self.fd).st_blocks*512>CAP+OVERHEAD:deny("LOCAL_STORAGE_HOLD")
        self._apply(event);self.seq+=1;self.last=json.loads(line)[1]

@contextmanager
def _anchor(control,t,deadline):
    if t not in control._tournaments:deny("TOURNAMENT_CONFIGURATION")
    check_root(control.path.parent)
    identity=json.loads(control._identity)
    pins=check_pins(identity["tournament_pins_v1"],control._tournaments,identity["local_journals"],
                    (identity["device"],identity["inode"]))
    pin=pins[t];path=_path(control.path.parent,t);fd=None
    try:
        fd=os.open(path,os.O_RDWR|os.O_APPEND|os.O_NOFOLLOW)
        st=os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o077
                or (st.st_dev,st.st_ino)!=pin or st.st_blocks*512>CAP+OVERHEAD):
            deny()
        while True:
            try:lr.fcntl.flock(fd,lr.fcntl.LOCK_EX|lr.fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:deny("TOURNAMENT_CHAIN_BUSY")
                time.sleep(.01)
        if not os.path.samestat(st,os.stat(path,follow_symlinks=False)):deny()
        header=_header(t,control._store_uuid,identity["mapping_sha256"],identity["schema_sha256"],
                       identity["tournament_config_sha256"],pin)
        yield _Anchor(fd,header,{p[0] for p in identity["local_journals"]},control._e_profile is not None)
    except OSError as exc:raise ContractError("TOURNAMENT_CHAIN_HOLD") from exc
    finally:
        if fd is not None:os.close(fd)

def projection(db,t,history):
    from training_inference_fixture import composite
    out=[]
    for row in db.execute("SELECT * FROM execution_inference_jobs WHERE tournament_id=?",(t,)):
        r,g=row[:2];grant=history.get((r,g,0));claim=history.get((r,g,1))
        if grant is None or claim is None:deny()
        old=lr.digest(row[11]);asgn=row[12]
        details=grant[1]["details"]
        if "e_intent_sha256" in details:
            from training_e_profile import selected
            from training_e_interrupted import composite as e_composite
            if not selected(db):deny()
            intent=details["e_intent_sha256"]
            initial=("E_ASSIGN",grant[1]["journal_sequence"],e_composite(grant[2],claim[2],intent),old,intent)
        elif "e_resume_sha256" in details:
            from training_e_profile import selected
            from training_e_admission import unpack
            from training_e_resume import composite as resume_composite,transfer_digest
            if not selected(db):deny()
            rec=db.execute("SELECT transfer_out FROM e_history WHERE resource_id=? AND source_generation=? AND subtype='INTERRUPTED'",(r,g-2)).fetchone()
            if not rec:deny()
            tr=unpack(rec[0],3072)
            initial=("E_RESUME",grant[1]["journal_sequence"],resume_composite(tr),old,transfer_digest(tr))
        else:
            initial=("ASSIGN",grant[1]["journal_sequence"],composite(grant[2],claim[2]),old,asgn)
        for kind,seq,receipt,position,event_rd in (
            initial,
            ("RESULT",row[16],row[17],old,row[17]),
            ("APPLY",row[20],row[21],lr.digest(row[18]) if row[18] is not None else None,row[21])):
            if seq is not None:
                out.append({"resource":r,"generation":g,"kind":kind,"resource_sequence":seq,
                            "resource_receipt_sha256":receipt,"assignment_sha256":asgn,
                            "predecessor_sha256":old,"position_sha256":position,"event_receipt_sha256":event_rd})
    from training_e_profile import selected
    if selected(db):
        from training_e_admission import unpack
        from training_e_transfer import transfer_digest,composite as transfer_composite
        for r,g,intent,ti,recovery in db.execute("""SELECT resource_id,source_generation,intent,transfer_in,recovery FROM e_history
                WHERE tournament_id=? AND subtype='INTERRUPTED' AND transfer_in!=zeroblob(3072)""",(t,)):
            value=unpack(intent,4096);tr=unpack(ti,3072)
            out.append({"resource":r,"generation":g+1,"kind":"E_TRANSFER","resource_sequence":tr["journal_sequence"],
                        "resource_receipt_sha256":transfer_composite(tr),"assignment_sha256":value["assignment_sha256"],
                        "predecessor_sha256":value["position_sha256"],"position_sha256":value["position_sha256"],
                        "event_receipt_sha256":transfer_digest(tr)})
            if recovery!=bytes(4096):
                from training_e_resume import recovery_digest,recovery_composite
                rec=unpack(recovery,4096)
                out.append({"resource":r,"generation":g+1,"kind":"E_RECOVERY","resource_sequence":rec["journal_sequence"],
                            "resource_receipt_sha256":recovery_composite(rec),"assignment_sha256":value["assignment_sha256"],
                            "predecessor_sha256":value["position_sha256"],"position_sha256":value["position_sha256"],
                            "event_receipt_sha256":recovery_digest(rec)})
    return out

def _active_binding(db,r):
    ordinary=db.execute("""SELECT i.tournament_id,i.generation,i.lease_id
        FROM execution_inference_jobs i JOIN execution_resource_claims c
        ON c.resource_id=i.resource_id AND c.generation=i.generation
        WHERE i.resource_id=?""",(r,)).fetchone()
    from training_e_profile import selected
    if not selected(db):return ordinary
    transfers=db.execute("""SELECT h.tournament_id,c.generation,c.lease_id
        FROM e_history h JOIN execution_resource_claims c ON c.resource_id=h.resource_id
        AND c.generation=h.source_generation+1 WHERE h.resource_id=? AND h.subtype='INTERRUPTED'
        AND h.transfer_in!=zeroblob(3072) AND c.kind='UPDATE'""",(r,)).fetchall()
    if len(transfers)>1 or (ordinary is not None and transfers):deny()
    return transfers[0] if transfers else ordinary

class _Chain:
    def __init__(self,t,r,anchor,journals,binding):
        self.t=t;self.target=r;self.anchor=anchor;self.journals=journals
        self.binding=binding;self.j=journals[r];self._e_before=None

    def _ordered(self,db,history,events):
        tip=None;previous=None;phase=None;seen=set();seqs={};assignment=None
        for e in events:
            key=(e["resource"],e["generation"]);kind=e["kind"]
            r=e["resource"];seq=e["resource_sequence"]
            if seq<=seqs.get(r,0):deny()
            seqs[r]=seq
            if kind in ("ASSIGN","E_ASSIGN"):
                if key in seen:deny()
                if previous is not None:
                    if phase=="RESULT":deny()
                    last=max((rev for rr,g,rev in history if (rr,g)==previous),default=-1)
                    if last<0 or history[(*previous,last)][1]["event"]!="TERMINAL":deny()
                if tip is not None and e["predecessor_sha256"]!=tip:deny()
                tip=e["predecessor_sha256"];previous=key;phase=kind;seen.add(key);assignment=e["assignment_sha256"]
            elif kind=="E_TRANSFER":
                if (phase!="E_ASSIGN" or previous!=(r,key[1]-1) or key in seen
                        or e["assignment_sha256"]!=assignment or e["predecessor_sha256"]!=tip or e["position_sha256"]!=tip):deny()
                last=max((rev for rr,g,rev in history if (rr,g)==previous),default=-1)
                if last<0 or history[(*previous,last)][1]["event"]!="TERMINAL":deny()
                previous=key;phase=kind;seen.add(key)
            elif kind=="E_RECOVERY":
                if (phase!="E_TRANSFER" or previous!=key or e["assignment_sha256"]!=assignment
                        or e["predecessor_sha256"]!=tip or e["position_sha256"]!=tip):deny()
                phase=kind
            elif kind=="E_RESUME":
                if (phase!="E_RECOVERY" or previous!=(r,key[1]-1) or key in seen
                        or e["predecessor_sha256"]!=tip or e["position_sha256"]!=tip):deny()
                last=max((rev for rr,g,rev in history if (rr,g)==previous),default=-1)
                if last<0 or history[(*previous,last)][1]["event"]!="TERMINAL":deny()
                previous=key;phase=kind;seen.add(key);assignment=e["assignment_sha256"]
            elif (previous!=key or e["predecessor_sha256"]!=tip
                    or (kind=="RESULT" and phase not in ("ASSIGN","E_ASSIGN","E_RESUME")) or (kind=="APPLY" and phase!="RESULT")):
                deny()
            else:
                if kind=="APPLY":tip=e["position_sha256"]
                phase=kind
        row=db.execute("SELECT sha256 FROM execution_inference_positions WHERE tournament_id=?",(self.t,)).fetchone()
        if row!=(None if tip is None else (tip,)):deny()

    def check(self,db,history,proposed=None):
        if self.binding is not _UNSET and _active_binding(db,self.target)!=self.binding:
            deny("INFERENCE_FENCED")
        if self.anchor is None:
            if proposed is not None:deny()
            self.j.check(db,self.target)
            if self.j.pending is not None:deny("LOCAL_COMMIT_HOLD")
            return
        if self.anchor.pending is not None:deny("LOCAL_COMMIT_HOLD")
        # No persistent qualification or authority: every caller holds the
        # exact descriptors and validates their current bytes in this writer.
        self.anchor.recheck(self.j.control)
        for j in self.journals.values():j.recheck()
        events=list(self.anchor.events)
        actual=projection(db,self.t,history)
        prior={lr.raw(e) for e in events};observed={lr.raw(e) for e in actual}
        if len(prior)!=len(events) or len(observed)!=len(actual):deny()
        new=None
        if proposed is not None:
            kind,rd=proposed
            extra=[e for e in actual if lr.raw(e) not in prior]
            if len(extra)!=1:deny("SHARED_RESOURCE_HISTORY")
            new=extra[0]
            if (new["resource"],new["kind"],new["resource_sequence"],new["resource_receipt_sha256"])!=(self.target,kind,self.j.seq+1,rd):
                deny()
            events.append(new)
        if {lr.raw(e) for e in events}!=observed:deny("SHARED_RESOURCE_HISTORY")
        if self.anchor.participants()|{self.target}!=set(self.journals):deny()
        self._ordered(db,history,events)
        for r,j in self.journals.items():
            if j.pending is not None:deny("LOCAL_COMMIT_HOLD")
            if proposed is not None and r==self.target:j._qualify_commit(db,r,proposed[1],tournament_event=new)
            else:j.check(db,r)
        # Every historical outcome, including a rollback-only dependency,
        # must pair with the exact resource sequence, hash and disposition.
        # j.check above proves all committed resource sequences against SQL;
        # with no pending it also rejects any SQL receipt at rolled-back seq.
        seqs={}
        for _,kind,e in self.anchor.outcomes:
            r=e["resource"];seq=e["resource_sequence"];j=self.journals[r]
            if seq<=seqs.get(r,0):deny()
            seqs[r]=seq
            if j.outcomes.get(seq)!=(kind,e["resource_receipt_sha256"]):deny()
            if kind=="ROLLED_BACK" and seq in j.committed:deny()
        if new is not None:
            self.anchor.ensure()
            if self.j.control._e_profile is not None:
                from training_e_interrupted import reserve_tournament
                before=self._e_before
                if (before is None or before[0] is not db or before[1]!=self.anchor.seq
                        or not db.in_transaction):deny("E_JOURNAL_RESERVE")
                reserve_tournament(db,self.t,self.anchor,events,before[2],new)
        elif self.j.control._e_profile is not None and db.in_transaction:
            from training_e_interrupted import reservation_state
            self._e_before=(db,self.anchor.seq,reservation_state(db,tournament=self.t))
        return new

    def commit(self,db,event):
        if (self.anchor is None or event is None or not db.in_transaction
                or getattr(db,"_auth_journal",None) is not None):deny()
        # Prequalified exact event, both locks still held. One SQL COMMIT.
        self.anchor.append("PENDING",event);tseq=self.anchor.seq
        self.j.append("PENDING",event["resource_receipt_sha256"]);rseq=self.j.seq
        try:db.commit()
        except sqlite3.Error as exc:
            if getattr(exc,"sqlite_errorcode",None)==sqlite3.SQLITE_BUSY and db.in_transaction:
                db.rollback()
                if db.in_transaction:raise
                self.j.append("ROLLED_BACK",rseq)
                self.anchor.append("ROLLED_BACK",tseq)
            raise
        self.j.append("COMMITTED",rseq)
        self.anchor.append("COMMITTED",tseq)

@contextmanager
def locked_chain(control,r,t=None,binding=_UNSET):
    # Preflight reads are non-authorizing. The same binding must be
    # validated inside the writer before any executable observation.
    if binding is not _UNSET:t=None if binding is None else binding[0]
    deadline=time.monotonic()+2
    with ExitStack() as stack:
        anchor=stack.enter_context(_anchor(control,t,deadline)) if t is not None else None
        if anchor is not None and anchor.pending is not None:deny("LOCAL_COMMIT_HOLD")
        resources=sorted({r}|(anchor.participants() if anchor else set()))
        journals={v:stack.enter_context(lr._journal(control,v,deadline=deadline)) for v in resources}
        yield _Chain(t,r,anchor,journals,binding)

@contextmanager
def route(control,r):
    control._prepare_control_db(local=True)
    with control._connection("ro") as db:
        binding=_active_binding(db,r)
    with locked_chain(control,r,binding=binding) as chain:yield chain
