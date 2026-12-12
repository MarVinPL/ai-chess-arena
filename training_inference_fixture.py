"""Bounded v4-only inference fixture. No HTTP, dispatch or legacy writers.

The shared owner remains the only execution authority. The domain history
is retained, including applied results; applying a move is NOT a terminal.
"""
from dataclasses import asdict, dataclass
import json
import secrets
import struct
from hashlib import sha256
from training_backend import ContractError, _id, _int, _hex
import training_shared_resources as sr
import training_tournament_chain as tc

# Closed, intentionally narrower fixture profile. Never truncate a source
# checkpoint to fit. Larger/other source profiles remain unqualified.
JOB_MAX=4096
CHECKPOINT_MAX=8192
RESULT_MAX=512
READY_SLOTS=8
_READY=struct.Struct(">32sQIB")
READY_EMPTY=bytes(_READY.size*READY_SLOTS)
DDL="""
CREATE TABLE execution_inference_readiness(
 namespace TEXT NOT NULL, worker_id TEXT NOT NULL,
 cursor BLOB NOT NULL CHECK(length(cursor)=1),
 history BLOB NOT NULL CHECK(length(history)=360),
 PRIMARY KEY(namespace,worker_id),
 FOREIGN KEY(namespace,worker_id) REFERENCES execution_worker_identities(namespace,worker_id)
) WITHOUT ROWID;
CREATE TABLE execution_inference_jobs(
 resource_id TEXT NOT NULL, generation INTEGER NOT NULL,
 namespace TEXT NOT NULL, worker_id TEXT NOT NULL,
 job_id TEXT NOT NULL UNIQUE, lease_id TEXT NOT NULL UNIQUE,
 assigned_at INTEGER NOT NULL, credential_generation INTEGER NOT NULL,
 tournament_id INTEGER NOT NULL, pairing_id INTEGER NOT NULL,
 job_json BLOB NOT NULL CHECK(length(job_json)<=4096),
 predecessor BLOB NOT NULL CHECK(length(predecessor)<=8192),
 assignment_sha256 TEXT NOT NULL,
 result_json BLOB CHECK(result_json IS NULL OR length(result_json)<=512),
 result_at INTEGER, result_credential INTEGER, result_sequence INTEGER,
 result_sha256 TEXT,
 applied_checkpoint BLOB CHECK(applied_checkpoint IS NULL OR length(applied_checkpoint)<=8192),
 applied_at INTEGER, applied_sequence INTEGER, applied_sha256 TEXT,
 PRIMARY KEY(resource_id,generation),
 FOREIGN KEY(namespace,worker_id) REFERENCES execution_worker_identities(namespace,worker_id),
 FOREIGN KEY(resource_id) REFERENCES training_resources(resource_id)
);
CREATE TABLE execution_inference_positions(
 tournament_id INTEGER PRIMARY KEY,
 payload BLOB NOT NULL CHECK(length(payload)<=8192),
 sha256 TEXT NOT NULL
);
"""
raw=sr.canonical
digest=sr.hashed
def deny(code="INFERENCE_HISTORY"):
    raise ContractError(code)

def _bytes(value,limit):
    # The fixture admits JSON primitives only, not mutable custom objects,
    # arbitrary callbacks or nonfinite numeric values. Snapshot once.
    remaining=limit
    def walk(v,depth=0):
        nonlocal remaining
        remaining-=1
        if depth>16 or remaining<0:deny("INFERENCE_PROFILE")
        if type(v) is dict:
            if len(v)>128 or any(type(k) is not str or len(k)>96 for k in v):deny("INFERENCE_PROFILE")
            remaining-=sum(len(k) for k in v)
            if remaining<0:deny("INFERENCE_PROFILE")
            return {k:walk(x,depth+1) for k,x in v.items()}
        if type(v) is list:
            if len(v)>1024:deny("INFERENCE_PROFILE")
            return [walk(x,depth+1) for x in v]
        if v is None or type(v) in (str,int,float,bool):
            if type(v) is str:
                remaining-=len(v)
                if remaining<0:deny("INFERENCE_PROFILE")
            if type(v) is int and not -(2**53-1)<=v<=2**53-1:deny("INFERENCE_PROFILE")
            return v
        deny("INFERENCE_PROFILE")
    try:b=raw(walk(value))
    except (ValueError,TypeError,OverflowError,UnicodeError) as e:
        if isinstance(e,ContractError):raise
        raise ContractError("INFERENCE_PROFILE") from e
    if len(b)>limit:deny("INFERENCE_PROFILE")
    return b

def _decode(b,limit):
    if type(b) is not bytes or len(b)>limit:deny()
    v=json.loads(b)
    if _bytes(v,limit)!=b:deny()
    return v

def _job(job):
    from remote_worker_protocol import validate_job,ProtocolError
    try:v=validate_job(job)
    except ProtocolError as e:raise ContractError("INFERENCE_JOB") from e
    if v["version"]!=4 or v["variant"]!="standard":deny("INFERENCE_PROFILE")
    return v

def _move(result,job):
    from remote_worker_protocol import validate_result,ProtocolError
    from elimination_chess import board_for_variant
    try:return validate_result(result,job,board_for_variant(job["fen"],job["variant"])).uci()
    except ProtocolError as e:raise ContractError("INFERENCE_RESULT") from e

def _checkpoint(cp,job,t,p):
    from remote_worker_checkpoint_verifier import verify_chess_checkpoint
    import chess
    if (type(cp) is not dict or type(cp.get("schema_version")) is not int or cp["schema_version"]!=1
        or type(cp.get("tournament_id")) is not int or cp["tournament_id"]!=t
        or cp.get("phase")!="game" or cp.get("variant","standard")!="standard"
        or type(cp.get("pairing")) is not dict or type(cp["pairing"].get("id")) is not int or cp["pairing"]["id"]!=p
        or cp.get("fen")!=job["fen"] or type(cp.get("moves")) is not list
        or type(cp.get("move_times")) is not list or len(cp["moves"])!=len(cp["move_times"])
        or any(type(m) is not dict or type(m.get("uci")) is not str for m in cp["moves"])):
        deny("INFERENCE_CHECKPOINT")
    proof={"schema_version":1,"job_id":job["job_id"],"resume_mode":"resume","payload":{
        "initial_fen":chess.STARTING_FEN,"moves_uci":[m["uci"] for m in cp["moves"]],"current_fen":cp["fen"]}}
    if not verify_chess_checkpoint(proof):deny("INFERENCE_CHECKPOINT")
    board=chess.Board(cp["fen"])
    if cp.get("side_to_move")!=("white" if board.turn else "black"):deny("INFERENCE_CHECKPOINT")

def _next_checkpoint(old,new,job,result,t,p):
    from elimination_chess import board_for_variant
    _checkpoint(old,job,t,p)
    mutable={"moves","move_times","fen","side_to_move","updated_at"}
    if (type(new) is not dict or set(new)!=set(old)
        or any(old[k]!=new[k] for k in old if k not in mutable)
        or type(new.get("moves")) is not list or type(new.get("move_times")) is not list
        or new["moves"][:-1]!=old["moves"] or len(new["moves"])!=len(old["moves"])+1
        or new["move_times"][:-1]!=old["move_times"] or len(new["move_times"])!=len(old["move_times"])+1):
        deny("INFERENCE_CHECKPOINT")
    move=_move(result,job)
    board=board_for_variant(job["fen"],job["variant"]);color="white" if board.turn else "black"
    board.push_uci(move)
    m=new["moves"][-1];seconds=new["move_times"][-1]
    if (type(m) is not dict or m.get("uci")!=move or m.get("fen")!=board.fen()
        or type(m.get("ply")) is not int or m["ply"]!=len(new["moves"]) or m.get("color")!=color
        or type(seconds) not in (int,float) or not 0<=seconds<=3600 or m.get("seconds")!=seconds
        or new.get("fen")!=board.fen() or new.get("side_to_move")!=("white" if board.turn else "black")):
        deny("INFERENCE_CHECKPOINT")
    _checkpoint(new,{**job,"fen":board.fen()},t,p)
    return move

def _assignment_digest(db,ref,job,cp,t,p,now,cred):
    pinned=db.execute("SELECT origin,public_key_der FROM execution_worker_identities WHERE namespace=? AND worker_id=?",
                      (ref.namespace,ref.worker_id)).fetchone()
    if pinned is None:deny()
    return digest(raw({"event":"ASSIGN","ref":asdict(ref),"job_sha256":digest(job),
        "predecessor_sha256":digest(cp),"tournament_id":t,"pairing_id":p,
        "origin":pinned[0],"observer_sha256":digest(pinned[1]),
        "assigned_at":now,"credential_generation":cred,"live_allowed":False}))

def _event_digest(assignment,event,payload,now,seq,cred=None,previous=None):
    return digest(raw({"assignment":assignment,"event":event,"payload_sha256":digest(payload),
        "accepted_at":now,"journal_sequence":seq,"credential_generation":cred,
        "previous":previous,"live_allowed":False}))

def composite(grant,claim):
    return digest(raw({"kind":"INFERENCE_GRANT_CLAIM","grant":grant,"claim":claim}))

def initialize(db,config):
    db.executemany("INSERT INTO execution_inference_readiness VALUES (?,?,?,?)",
        [(*s,b"\0",READY_EMPTY) for s in sorted(config)])

def _ready_digest(uuid,resource,scope,slot,ordinal):
    model,when,seq,cred=slot
    return digest(raw({"kind":"INFERENCE_READY","store_uuid":uuid,"resource":resource,
        "scope":list(scope),"model_sha256":model.hex(),"checked_at":when,
        "sequence":seq,"credential_generation":cred,"ordinal":ordinal,"live_allowed":False}))

def readiness(db,control,resource=None):
    rows={};commits={}
    for ns,w,cursor,history in db.execute("SELECT * FROM execution_inference_readiness"):
        s=(ns,w)
        if s not in control._worker_identities or type(cursor) is not bytes or len(cursor)!=1 or cursor[0]>READY_SLOTS or type(history) is not bytes or len(history)!=len(READY_EMPTY):deny()
        r="local-"+control._local_aliases[s]
        slots=list(_READY.iter_unpack(history));last=0;last_time=0
        for i,slot in enumerate(slots,1):
            model,when,seq,cred=slot
            if i>cursor[0]:
                if slot!=(bytes(32),0,0,0):deny()
            else:
                if not _int(when,last_time) or not _int(seq,last+1,2**32-1) or seq%2!=1 or not _int(cred,1,8):deny()
                last=seq;last_time=when
                if resource is None or r==resource:
                    k=(r,seq)
                    if k in commits:deny()
                    commits[k]=_ready_digest(control._store_uuid,r,s,slot,i)
        rows[s]=(cursor,history,slots)
    if set(rows)!=set(control._worker_identities):deny()
    return rows,commits

# Exactly one retained row per bound inference generation. Position and
# application checks use only domain data, never START token/clock/journal.
def check_projection(db,history,active):
    assignments={}
    for (resource,g,rev),(ref,b,rd) in history.items():
        if rev==0 and b["details"]:
            if set(b["details"]) in ({"d_request_sha256"},{"e_request_sha256"},{"e_transfer_sha256"}):continue
            details=set(b["details"])
            if details!={"inference_sha256"}:
                from training_e_profile import selected as e_selected
                if not e_selected(db) or details not in ({"inference_sha256","e_intent_sha256"},{"inference_sha256","e_resume_sha256"}):deny()
            if ref.kind!="INFERENCE":deny()
            assignments[(resource,g)]=(ref,b["details"]["inference_sha256"])
    jobs={};chains={};active_tournaments=set()
    for row in db.execute("SELECT * FROM execution_inference_jobs"):
        (r,g,ns,w,jid,lease,at,cred,t,p,job_raw,old_raw,assignment,
         result,result_at,result_cred,result_seq,result_sha,new_raw,new_at,new_seq,new_sha)=row
        key=(r,g)
        if key not in assignments:deny()
        ref,expected=assignments[key]
        claim=history.get((r,g,1))
        if (not claim or claim[1]["event"]!="CLAIM" or claim[1]["journal_sequence"] is not None
            or (ns,w,lease)!=(ref.namespace,ref.worker_id,ref.lease)
            or not _int(at) or at!=claim[1]["details"]["claimed_at"] or not _int(cred,1,8)
            or not _int(t,1) or not _int(p,1)):deny()
        job=_job(_decode(job_raw,JOB_MAX));old=_decode(old_raw,CHECKPOINT_MAX)
        if job["job_id"]!=jid or job["lease_token"]!=lease:deny()
        _checkpoint(old,job,t,p)
        draft={k:v for k,v in job.items() if k!="lease_token"}
        if (ref.request_sha256!=digest(raw([draft,digest(old_raw),t,p]))
            or assignment!=expected or assignment!=_assignment_digest(db,ref,job_raw,old_raw,t,p,at,cred)):deny()
        if result is None:
            if any(v is not None for v in (result_at,result_cred,result_seq,result_sha,new_raw,new_at,new_seq,new_sha)):deny()
        else:
            rv=_decode(result,RESULT_MAX);_move(rv,job)
            if (not _int(result_at,at,at+job["timeout_seconds"]-1) or not _int(result_cred,1,8)
                or not _int(result_seq,history[(r,g,0)][1]["journal_sequence"]+1) or result_seq%2!=1
                or result_sha!=_event_digest(assignment,"RESULT",result,result_at,result_seq,result_cred,claim[2])):deny()
            if new_raw is None:
                if any(v is not None for v in (new_at,new_seq,new_sha)):deny()
                if r not in active or active[r][0]!=ref:deny("INFERENCE_RESULT_PENDING")
            else:
                _next_checkpoint(old,_decode(new_raw,CHECKPOINT_MAX),job,rv,t,p)
                if (not _int(new_at,result_at,at+job["timeout_seconds"]-1)
                    or not _int(new_seq,result_seq+1) or new_seq%2!=1
                    or new_sha!=_event_digest(assignment,"APPLY",new_raw,new_at,new_seq,previous=result_sha)):deny()
        current=(r in active and active[r][0]==ref)
        if not current and r in active and active[r][0].kind=="UPDATE":
            from training_e_profile import selected as e_selected
            if e_selected(db):
                current=(active[r][0].generation==g+1 and db.execute("""SELECT 1 FROM e_history
                    WHERE resource_id=? AND source_generation=? AND subtype='INTERRUPTED'
                    AND transfer_in!=zeroblob(3072)""",(r,g)).fetchone() is not None)
        if current:
            if t in active_tournaments:deny()
            active_tournaments.add(t)
        chains.setdefault(t,[]).append((digest(old_raw),old_raw,new_raw,current))
        jobs[key]=row
    if set(jobs)!=set(assignments):deny()
    actual={t:(b,h) for t,b,h in db.execute("SELECT * FROM execution_inference_positions")}
    if set(actual)!=set(chains):deny()
    for t,rows in chains.items():
        payloads={h:b for h,b,_,_ in rows};edges={};targets=set()
        for h,b,new,current in rows:
            if new is not None:
                nh=digest(new)
                if h in edges or nh in targets or nh==h:deny()
                edges[h]=nh;targets.add(nh);payloads[nh]=new
        roots=set(payloads)-targets
        if len(roots)!=1:deny()
        node=next(iter(roots));seen=set()
        while True:
            if node in seen:deny()
            seen.add(node)
            if node not in edges:break
            node=edges[node]
        if seen!=set(payloads) or actual[t]!=(payloads[node],node):deny()
        for h,b,new,current in rows:
            if current and node!=(digest(new) if new is not None else h):deny()
    return jobs

def journal_records(db,control,resource):
    _,ready=readiness(db,control,resource)
    out={s:rd for (r,s),rd in ready.items()}
    for result_seq,result_sha,new_seq,new_sha in db.execute(
        "SELECT result_sequence,result_sha256,applied_sequence,applied_sha256 FROM execution_inference_jobs WHERE resource_id=?",(resource,)):
        for seq,rd in ((result_seq,result_sha),(new_seq,new_sha)):
            if seq is not None:
                if seq in out or not _hex(rd,64):deny()
                out[seq]=rd
    return out

def minimum_time(db,resource):
    minimum=0
    for history, in db.execute("""SELECT i.history FROM execution_inference_readiness i
        JOIN execution_resource_aliases a USING(namespace,worker_id) WHERE a.resource_id=?""",(resource,)):
        if type(history) is not bytes or len(history)!=len(READY_EMPTY):deny()
        for _,when,seq,_ in _READY.iter_unpack(history):
            if seq:minimum=max(minimum,when)
    for at,result_at,applied_at in db.execute("SELECT assigned_at,result_at,applied_at FROM execution_inference_jobs WHERE resource_id=?",(resource,)):
        if not _int(at) or (result_at is not None and not _int(result_at,at)) or (applied_at is not None and not _int(applied_at,result_at or at)):deny()
        minimum=max(minimum,at,result_at or 0,applied_at or 0)
    return minimum

def budget(db):
    import training_local_resources as lr
    n=db.execute("SELECT count(*) FROM execution_local_history WHERE revision=0").fetchone()[0]
    bound=db.execute("SELECT count(*) FROM execution_inference_jobs").fetchone()[0]
    # Existing 512KiB per grant remains reserved for its local history.
    # Each domain-bound grant consumes ANOTHER retained slot in the same
    # already approved local-only cap. No CP or identity borrowing, no
    # new cap. New grants HOLD when the weighted lifetime slots run out.
    # 32 logical pages per local history + 32 per bound domain record;
    # fourfold allowance for SQLite/rollback. Base pays static readiness.
    used=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
        (SELECT name FROM sqlite_master WHERE tbl_name IN
        ('execution_local_history','execution_inference_readiness','execution_inference_jobs','execution_inference_positions'))""").fetchone()[0]
    if not _int(n) or not _int(bound,0,n) or not _int(used):
        deny("INFERENCE_STORAGE_HOLD")
    import training_d_profile as dp
    d_selected=dp.selected(db)
    d=0
    if d_selected:
        d,d_pages=dp.domain_budget(db)
        if d>n-bound:deny("INFERENCE_STORAGE_HOLD")
        used+=dp.static_budget(db)+max(0,d_pages-3*4096)
    import training_e_profile as ep
    if ep.selected(db):
        from training_e_admission import precheck
        precheck(db)
        from training_e_interrupted import counts
        e,interrupted,transferred=counts(db)
        used+=ep.static_budget(db)+ep.domain_budget(db,e+interrupted)
        resumed=db.execute("SELECT count(*) FROM e_history WHERE subtype='INTERRUPTED' AND transfer_out!=zeroblob(3072)").fetchone()[0]
        charge=lr.HISTORY_BYTES*(1+ep.weighted(n,bound,d,e+transferred,4*interrupted-2*transferred-2*resumed))
    else:
        charge=lr.HISTORY_BYTES*(n+bound+d+1+(dp.STATIC_SLOTS if d_selected else 0))
    if 4*used>charge or charge>lr.HISTORY_CAP:
        deny("INFERENCE_STORAGE_HOLD")
    # Distinct bounded partitions, not a way to fund static readiness
    # from future domain jobs. All roots and readiness pages in base.
    ready=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
        (SELECT name FROM sqlite_master WHERE tbl_name='execution_inference_readiness')""").fetchone()[0]
    history_bytes=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
        (SELECT name FROM sqlite_master WHERE tbl_name='execution_local_history')""").fetchone()[0]
    domain=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
        (SELECT name FROM sqlite_master WHERE tbl_name IN ('execution_inference_jobs','execution_inference_positions'))""").fetchone()[0]
    if (not _int(ready) or 4*(ready+10*4096)>lr.HISTORY_BYTES
        or not _int(history_bytes) or history_bytes>(3+32*n)*4096
        or not _int(domain) or domain>(5+32*bound)*4096):deny("INFERENCE_STORAGE_HOLD")
    sr.check_metadata_budget(db,db.execute("SELECT count(*) FROM training_checkpoints").fetchone()[0])
    return used

@dataclass(frozen=True)
class InferenceObservation:
    state:str
    job:dict|None=None
    receipt_sha256:str|None=None
    live_allowed:bool=False

class InferenceFixture:
    def __init__(self,control,clock):
        import training_worker_identity as wi
        self.control=control;self.clock=clock
        self.identity=wi.WorkerIdentityFixture(control,clock)

    def _scope(self,scope,origin,authority,expected):
        return self.identity._scope(scope,origin,authority,expected)

    def _graph(self,db):
        import training_local_resources as lr
        return lr.LocalResourceFixture(self.control,self.clock)._graph(db)

    def _auth(self,db,j,scope,origin,token,authority):
        obs=self.identity._authenticate_in_snapshot(db,j,scope,origin,token,authority=authority)
        now=db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(obs.resource_id,)).fetchone()[0]
        return obs,now

    def _commit(self,db,j,r,rd):
        budget(db);j._qualify_commit(db,r,rd);db._finish_auth();j._commit_qualified(db,rd)

    def ready_fixture(self,scope,origin,token,model_sha256,*,authority):
        import training_local_resources as lr
        c=self.control;r=self._scope(scope,origin,authority,c._reader)
        if not _hex(model_sha256,64):deny("INFERENCE_MODEL")
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                obs,now=self._auth(db,j,scope,origin,token,authority)
                history,active,last=self._graph(db)
                if r in active:return InferenceObservation("blocked")
                rows,_=readiness(db,c);cursor,old,slots=rows[scope]
                i=cursor[0]
                if i>=READY_SLOTS:deny("INFERENCE_READY_FULL")
                slot=(bytes.fromhex(model_sha256),now,j.seq+1,obs.credential_generation)
                slots[i]=slot;new=b"".join(_READY.pack(*s) for s in slots)
                if db.execute("UPDATE execution_inference_readiness SET cursor=?,history=? WHERE namespace=? AND worker_id=? AND cursor=? AND history=?",
                    (bytes([i+1]),new,*scope,cursor,old)).rowcount!=1:deny()
                rd=_ready_digest(c._store_uuid,r,scope,slot,i+1)
                self._commit(db,j,r,rd)
                return InferenceObservation("ready",receipt_sha256=rd)

    def assign_fixture(self,scope,origin,operation_id,job,checkpoint,*,authority,interrupted=None):
        import training_local_resources as lr
        import training_worker_identity as wi
        c=self.control;r=self._scope(scope,origin,authority,c._operator)
        if not _id(operation_id):deny("INFERENCE_JOB")
        draft=_decode(_bytes(job,JOB_MAX),JOB_MAX)
        if type(draft) is not dict or "lease_token" in draft:deny("INFERENCE_JOB")
        if draft.get("version")!=4:deny("INFERENCE_PROFILE")
        _job({**draft,"lease_token":"f"*64})
        cp_raw=_bytes(checkpoint,CHECKPOINT_MAX);cp=_decode(cp_raw,CHECKPOINT_MAX)
        if type(cp) is not dict:deny("INFERENCE_CHECKPOINT")
        t=cp.get("tournament_id");p=cp.get("pairing",{}).get("id") if type(cp.get("pairing")) is dict else None
        if not _int(t,1) or not _int(p,1):deny("INFERENCE_CHECKPOINT")
        _checkpoint(cp,draft,t,p)
        from training_e_interrupted import options as e_options,checkpoint_projection as e_checkpoint
        if interrupted is not None and c._e_profile is None:deny("E_ADAPTER_NOT_QUALIFIED")
        params=e_options(interrupted) if interrupted is not None else None
        position_e=e_checkpoint(cp_raw,draft,t,p) if params is not None else None
        request=digest(raw([draft,digest(cp_raw),t,p]))
        ctl=lr.LocalResourceFixture(c,self.clock)
        with tc.locked_chain(c,r,t) as chain:
            j=chain.j
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                self._scope(scope,origin,authority,c._operator)
                history,active,last=self._graph(db);chain.check(db,history);j.ensure()
                for (resource,g,rev),(ref,b,rd) in history.items():
                    if resource==r and rev==0 and ref.operation_id==operation_id:
                        if (ref.namespace,ref.worker_id,ref.kind,ref.request_sha256)!=(*scope,"INFERENCE",request):deny("ID_CONFLICT")
                        if "e_resume_sha256" in b["details"]:deny("ID_CONFLICT")
                        is_e=set(b["details"])=={"inference_sha256","e_intent_sha256"}
                        if is_e!=(params is not None):deny("ID_CONFLICT")
                        if is_e:
                            from training_e_admission import unpack
                            from training_e_interrupted import bound
                            stored=unpack(bound(db,resource,g)[0],4096)
                            if any(stored[k]!=v for k,v in params.items()):deny("ID_CONFLICT")
                        # History only; never returns a wire payload or a new lease.
                        return ctl._receipt(history,ref)
                if r in active:deny("RESOURCE_BUSY")
                with ctl._timed(db,r,history) as now:
                    rows,_,_=wi.records(db,c._store_uuid,c._worker_identities,c._local_aliases)
                    cursor,_,slots=rows[scope];cred=cursor[0]
                    if not cred:deny("UNAUTHORIZED")
                    dg,expires,_,revoked,issued_at,_=slots[cred-1]
                    if revoked or not issued_at<=now<expires:deny("UNAUTHORIZED")
                    ready,_=readiness(db,c);rc,_,rs=ready[scope]
                    if not rc[0]:deny("INFERENCE_NOT_READY")
                    model,checked,ready_seq,cg=rs[rc[0]-1]
                    if c._d_profile is not None:
                        from training_d_operations import readiness_boundary
                        hi=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()[0]
                        boundary,terminal_at=readiness_boundary(db,r,hi+1)
                        if boundary and (ready_seq<=boundary or checked<terminal_at):deny("INFERENCE_NOT_READY")
                    if c._e_profile is not None:
                        from training_e_completion import readiness_boundary as e_boundary
                        hi=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()[0]
                        boundary,terminal_at=e_boundary(db,r,hi+1)
                        if boundary and (ready_seq<=boundary or checked<terminal_at):deny("INFERENCE_NOT_READY")
                    if cg!=cred or model.hex()!=draft["model_sha256"] or not 0<=now-checked<=30:deny("INFERENCE_NOT_READY")
                    if db.execute("SELECT 1 FROM execution_inference_jobs WHERE job_id=?",(draft["job_id"],)).fetchone():deny("ID_CONFLICT")
                    if any((binding:=tc._active_binding(db,ar)) is not None and binding[0]==t
                           for ar in active):deny("INFERENCE_POSITION_BUSY")
                    position=db.execute("SELECT payload,sha256 FROM execution_inference_positions WHERE tournament_id=?",(t,)).fetchone()
                    if position is None:db.execute("INSERT INTO execution_inference_positions VALUES (?,?,?)",(t,cp_raw,digest(cp_raw)))
                    elif position!=(cp_raw,digest(cp_raw)):deny("INFERENCE_CHECKPOINT")
                    hi=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()[0]
                    if hi>=lr.MAX_GRANTS:deny("LOCAL_HISTORY_FULL")
                    if params is not None and hi>lr.MAX_GRANTS-3:deny("E_GENERATION_RESERVE")
                    lease=secrets.token_hex(32)
                    ref=lr.LocalRef(c._store_uuid,*scope,r,"INFERENCE",operation_id,request,hi+1,lease)
                    payload=_bytes(_job({**draft,"lease_token":lease}),JOB_MAX)
                    rd=_assignment_digest(db,ref,payload,cp_raw,t,p,now,cred)
                    details={"inference_sha256":rd}
                    if params is not None:
                        from training_e_interrupted import intent
                        from training_e_admission import pack,ZERO4,ZERO3
                        value=intent(ref,origin,draft,t,p,now,cred,rd,params,position_e)
                        details["e_intent_sha256"]=digest(raw(value))
                        intent_blob=pack(value,4096)
                    if db.execute("UPDATE training_resources SET generation_hi=? WHERE resource_id=? AND generation_hi=?",(hi+1,r,hi)).rowcount!=1:deny()
                    seq=j.seq+1
                    grant=lr._append(db,ref,"GRANT","RESERVED",0,last.get(r),seq,details,None)
                    old=(ref,json.loads(lr._payload(ref,"GRANT","RESERVED",0,last.get(r),seq,details)),grant)
                    nonce=secrets.token_hex(32);inc=digest(raw([asdict(ref),now,nonce]))
                    claim=lr._append(db,ref,"CLAIM","DISPATCH_PENDING",1,grant,None,{"claimed_at":now,"nonce":nonce,"incarnation":inc},old)
                    db.execute("""INSERT INTO execution_inference_jobs
                        (resource_id,generation,namespace,worker_id,job_id,lease_id,assigned_at,credential_generation,tournament_id,pairing_id,job_json,predecessor,assignment_sha256)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",(r,hi+1,*scope,draft["job_id"],lease,now,cred,t,p,payload,cp_raw,rd))
                    if params is not None:
                        from training_e_interrupted import composite as e_composite
                        db.execute("INSERT INTO e_history VALUES (?,?,?,?,?,?,?,?,?,?)",(r,hi+1,t,"INTERRUPTED",intent_blob,ZERO4,ZERO4,ZERO4,ZERO3,ZERO3))
                        combined=e_composite(grant,claim,details["e_intent_sha256"]);kind="E_ASSIGN"
                    else:
                        combined=composite(grant,claim);kind="ASSIGN"
                    history,_,_=self._graph(db);budget(db)
                    event=chain.check(db,history,(kind,combined))
                chain.commit(db,event)
                return lr.LocalReceipt(ref,"DISPATCH_PENDING",1,claim,inc)

    def _active_job(self,db,scope,r,now):
        history,active,last=self._graph(db)
        old=active.get(r)
        if old is None:return "none",None
        ref,b,rd=old
        if (ref.namespace,ref.worker_id)!=scope or ref.kind!="INFERENCE" or b["state"]!="DISPATCH_PENDING":return "blocked",None
        row=db.execute("SELECT * FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(r,ref.generation)).fetchone()
        if row is None:return "blocked",None
        job=_decode(row[10],JOB_MAX)
        if row[18] is not None:return "awaiting_terminal",row
        if row[13] is not None:return "awaiting_arena",row
        if now>=row[6]+job["timeout_seconds"]:return "expired",row
        return "assigned",row

    def poll_fixture(self,scope,origin,token,*,authority):
        import training_local_resources as lr
        c=self.control;r=self._scope(scope,origin,authority,c._reader)
        with tc.route(c,r) as chain:
            j=chain.j
            with c._connection("rw") as db:
                obs,now=self._auth(db,j,scope,origin,token,authority)
                history,_,_=self._graph(db);chain.check(db,history)
                state,row=self._active_job(db,scope,r,now)
                return InferenceObservation(state,_decode(row[10],JOB_MAX) if state=="assigned" else None)

    def result_fixture(self,scope,origin,token,result,*,authority):
        import training_local_resources as lr
        c=self.control;r=self._scope(scope,origin,authority,c._reader)
        # Freeze payload before acquiring writer; invalid shape is classified
        # only after auth so deterministic #608 denials retain the clock.
        try:frozen=_bytes(result,RESULT_MAX);value=_decode(frozen,RESULT_MAX)
        except ContractError:value=None
        with tc.route(c,r) as chain:
            j=chain.j
            with c._connection("rw") as db:
                obs,now=self._auth(db,j,scope,origin,token,authority)
                history,_,_=self._graph(db);chain.check(db,history)
                if type(value) is not dict:deny("INFERENCE_RESULT")
                state,row=self._active_job(db,scope,r,now)
                if state not in ("assigned","awaiting_arena") or row is None:deny("INFERENCE_FENCED")
                job=_decode(row[10],JOB_MAX)
                if now>=row[6]+job["timeout_seconds"]:deny("INFERENCE_FENCED")
                move=_move(value,job)
                canonical=raw({"version":2,"job_id":job["job_id"],"uci":move,"lease_token":job["lease_token"]})
                if row[13] is not None:
                    if row[13]!=canonical:deny("INFERENCE_RESULT_CONFLICT")
                    return InferenceObservation("already_received",receipt_sha256=row[17])
                claim=db.execute("SELECT sha256 FROM execution_local_history WHERE resource_id=? AND generation=? AND revision=1",(r,row[1])).fetchone()
                if claim is None:deny()
                seq=j.seq+1;rd=_event_digest(row[12],"RESULT",canonical,now,seq,obs.credential_generation,claim[0])
                if db.execute("""UPDATE execution_inference_jobs SET result_json=?,result_at=?,result_credential=?,result_sequence=?,result_sha256=?
                    WHERE resource_id=? AND generation=? AND result_json IS NULL""",
                    (canonical,now,obs.credential_generation,seq,rd,r,row[1])).rowcount!=1:deny()
                history,_,_=self._graph(db);budget(db)
                event=chain.check(db,history,("RESULT",rd))
                db._finish_auth();chain.commit(db,event)
                return InferenceObservation("received_not_applied",receipt_sha256=rd)

    def read_result_fixture(self,scope,origin,job_id,*,authority):
        """Trusted coordinator observation, never a Worker endpoint."""
        import training_local_resources as lr
        c=self.control;r=self._scope(scope,origin,authority,c._operator)
        if not _id(job_id):deny("INFERENCE_JOB")
        ctl=lr.LocalResourceFixture(c,self.clock)
        with tc.route(c,r) as chain:
            j=chain.j
            with c._connection("rw") as db:
                self._scope(scope,origin,authority,c._operator)
                history,active,last=self._graph(db);chain.check(db,history);j.ensure()
                with ctl._timed(db,r,history) as now:
                    state,row=self._active_job(db,scope,r,now)
                    if row is None or row[4]!=job_id or now>=row[6]+_decode(row[10],JOB_MAX)["timeout_seconds"]:
                        deny("INFERENCE_FENCED")
                    if state=="assigned":return None
                    if state!="awaiting_arena":deny("INFERENCE_FENCED")
                    return _move(_decode(row[13],RESULT_MAX),_decode(row[10],JOB_MAX))

    def apply_fixture(self,scope,origin,job_id,checkpoint,*,authority):
        import training_local_resources as lr
        c=self.control;r=self._scope(scope,origin,authority,c._operator)
        proposed=_bytes(checkpoint,CHECKPOINT_MAX)
        ctl=lr.LocalResourceFixture(c,self.clock)
        with tc.route(c,r) as chain:
            j=chain.j
            with c._connection("rw") as db:
                self._scope(scope,origin,authority,c._operator)
                history,active,last=self._graph(db);chain.check(db,history);j.ensure()
                with ctl._timed(db,r,history) as now:
                    state,row=self._active_job(db,scope,r,now)
                    if row is None or row[4]!=job_id:deny("INFERENCE_FENCED")
                    if row[18] is not None:
                        if row[18]!=proposed:deny("INFERENCE_CHECKPOINT")
                        return InferenceObservation("already_applied",receipt_sha256=row[21])
                    if state!="awaiting_arena" or now>=row[6]+_decode(row[10],JOB_MAX)["timeout_seconds"]:deny("INFERENCE_FENCED")
                    job=_decode(row[10],JOB_MAX);old=_decode(row[11],CHECKPOINT_MAX);result=_decode(row[13],RESULT_MAX)
                    _next_checkpoint(old,_decode(proposed,CHECKPOINT_MAX),job,result,row[8],row[9])
                    if db.execute("UPDATE execution_inference_positions SET payload=?,sha256=? WHERE tournament_id=? AND payload=? AND sha256=?",
                        (proposed,digest(proposed),row[8],row[11],digest(row[11]))).rowcount!=1:deny("INFERENCE_CHECKPOINT")
                    seq=j.seq+1;rd=_event_digest(row[12],"APPLY",proposed,now,seq,previous=row[17])
                    if db.execute("""UPDATE execution_inference_jobs SET applied_checkpoint=?,applied_at=?,applied_sequence=?,applied_sha256=?
                        WHERE resource_id=? AND generation=? AND applied_checkpoint IS NULL""",(proposed,now,seq,rd,r,row[1])).rowcount!=1:deny()
                    history,_,_=self._graph(db);budget(db)
                    event=chain.check(db,history,("APPLY",rd))
                chain.commit(db,event)
                # Independent terminal proof still required, even after CAS.
                return InferenceObservation("applied_owner_retained",receipt_sha256=rd)
