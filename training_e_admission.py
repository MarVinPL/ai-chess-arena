"""Isolated E single-operation admission and retained projection."""
from dataclasses import asdict, dataclass
import json
import re
import secrets
from training_backend import ContractError, _id, _int, _hex
import training_e_profile as ep
import training_local_resources as lr
import training_worker_identity as wi
import training_inference_fixture as inf
import training_d_operations as d
from training_shared_resources import canonical as raw, hashed as digest

MARKER="e_request_sha256"
KINDS={"IDLE_UPDATE":"UPDATE","JOURNAL_INIT":"MAINTENANCE"}
ZERO4=bytes(4096)
ZERO3=bytes(3072)
BASE_FIELDS={"schema","origin","store_uuid","scope","resource","worker_origin","mapping_rev",
             "credential_generation","version_code","producer_id","observation_id","sequence",
             "observed_at","owner_generation","nonce","signature"}
TARGET_FIELDS={"package","version_code","apk_sha256","signer_sha256","candidate_id","channel"}

def deny(code="E_ADAPTER_NOT_QUALIFIED"):
    raise ContractError(code)

def pack(body,cap):
    try:
        v=raw(body)
        if len(v)+4>cap:deny("E_STORAGE_HOLD")
        return len(v).to_bytes(4,"big")+v+bytes(cap-len(v)-4)
    except (ValueError,TypeError,OverflowError,RecursionError):deny()

def unpack(blob,cap):
    if type(blob) is not bytes or len(blob)!=cap:deny()
    n=int.from_bytes(blob[:4],"big")
    if not 0<n<=cap-4 or any(blob[n+4:]):deny()
    try:
        body=json.loads(blob[4:4+n])
        if type(body) is not dict or pack(body,cap)!=blob:deny()
        return body
    except (ValueError,TypeError,RecursionError,OverflowError):deny()

def target(v):
    if (type(v) is not dict or set(v)!=TARGET_FIELDS
            or type(v["package"]) is not str or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.]{0,127}",v["package"])
            or not _int(v["version_code"],1) or not _hex(v["apk_sha256"],64) or not _hex(v["signer_sha256"],64)
            or not _id(v["candidate_id"]) or v["channel"] not in ("STABLE","PRERELEASE")):deny("E_REQUEST")
    return v

def baseline_proof(c,p):
    if (type(p) is not dict or set(p)!=BASE_FIELDS or not _int(p["schema"],1,1)
            or p["origin"]!="SYNTHETIC_FIXTURE" or p["store_uuid"]!=c._store_uuid
            or type(p["scope"]) is not list or len(p["scope"])!=2 or not all(_id(x) for x in p["scope"])
            or not _int(p["mapping_rev"],1,1) or not _int(p["credential_generation"],1,wi.MAX_GENERATIONS)
            or not _int(p["version_code"],1) or not _int(p["owner_generation"],0,lr.MAX_GRANTS)
            or not _int(p["sequence"],1) or not _int(p["observed_at"])
            or not _id(p["resource"]) or not _id(p["producer_id"]) or not _id(p["observation_id"])
            or not _hex(p["nonce"],32) or type(p["signature"]) is not str or not 16<=len(p["signature"])<=144
            or len(p["signature"])%2 or not _hex(p["signature"],len(p["signature"]))):deny("E_BASELINE_HOLD")
    scope=tuple(p["scope"])
    if (scope not in c._worker_identities or p["worker_origin"]!=c._worker_identities[scope][0]
            or p["resource"]!="local-"+c._local_aliases[scope]):deny("E_BASELINE_HOLD")
    ep._verify_signature(c._e_profile,p["resource"],p["producer_id"],"baseline",
                         raw({k:v for k,v in p.items() if k!="signature"}),bytes.fromhex(p["signature"]))
    return scope

def baseline_digest(record):
    return digest(raw({"kind":"E_BASELINE","record":record}))

def composite(grant,claim):
    return digest(raw({"kind":"E_GRANT_CLAIM","grant":grant,"claim":claim}))

def pair_marker(origin,worker,token_digest,nonce):
    from hashlib import sha256
    return sha256(b"\0".join((origin.encode("ascii"),worker.encode("ascii"),token_digest,nonce.encode("ascii")))).hexdigest()

def request_hash(scope,origin,subtype,operation,parameters,ttl,cred):
    return digest(raw([list(scope),origin,subtype,operation,parameters,ttl,cred]))

def parameters(subtype,v):
    if subtype=="IDLE_UPDATE":
        if (type(v) is not dict or set(v)!={"target","request_id","release_operation_id","hold_sha256"}
                or not _hex(v["request_id"],32) or not _hex(v["release_operation_id"],64)
                or not _hex(v["hold_sha256"],64)):deny("E_REQUEST")
        target(v["target"])
    elif subtype=="JOURNAL_INIT":
        if (type(v) is not dict or set(v)!={"baseline_sha256","version_code","nonce"}
                or not _hex(v["baseline_sha256"],64) or not _int(v["version_code"],1) or not _hex(v["nonce"],32)):
            deny("E_REQUEST")
    else:deny("E_REQUEST")
    return v

def precheck(db):
    # Bounded preliminary stage gate; full graph validates binding/history.
    if not _int(db.execute("SELECT count(*) FROM e_history").fetchone()[0],0,28) or not _int(db.execute("SELECT count(*) FROM e_baseline").fetchone()[0],0,8):deny()
    for r,g,t,k,intent,stop,recovery,resume,ti,to in db.execute("SELECT * FROM e_history"):
        if k=="INTERRUPTED":
            if (not _int(t,1) or (stop==ZERO4)!=(ti==ZERO3)
                    or (resume==ZERO4)!=(to==ZERO3)
                    or (recovery!=ZERO4 and ti==ZERO3)
                    or (resume!=ZERO4 and recovery==ZERO4)):deny()
            if stop!=ZERO4:unpack(stop,4096);unpack(ti,3072)
            if resume!=ZERO4:unpack(resume,4096)
        elif t is not None or k not in KINDS or (stop,resume,ti)!=(ZERO4,ZERO4,ZERO3):deny()
        unpack(intent,4096)
        if recovery!=ZERO4:unpack(recovery,4096)
        if to!=ZERO3:unpack(to,3072)
    for r,b in db.execute("SELECT * FROM e_baseline"):unpack(b,1536)
    if db.execute("""SELECT 1 FROM execution_resource_claims c WHERE c.kind='UPDATE' AND NOT EXISTS
                  (SELECT 1 FROM e_history h WHERE h.resource_id=c.resource_id AND
                    ((h.source_generation=c.generation AND h.subtype='IDLE_UPDATE') OR
                     (h.source_generation+1=c.generation AND h.subtype='INTERRUPTED' AND h.transfer_in!=zeroblob(3072))))""").fetchone():deny()

def _free(db,r,active):
    if r in active or db.execute("SELECT 1 FROM execution_resource_claims WHERE resource_id=?",(r,)).fetchone():deny("RESOURCE_BUSY")
    if (db.execute("SELECT 1 FROM training_resource_map WHERE resource_id=?",(r,)).fetchone()
            or db.execute("SELECT 1 FROM training_attempts WHERE resource_id=?",(r,)).fetchone()
            or db.execute("SELECT 1 FROM training_active_locks WHERE lock_kind='resource' AND lock_key=?",(r,)).fetchone()
            or db.execute("SELECT 1 FROM execution_inference_jobs WHERE resource_id=? AND result_json IS NOT NULL AND applied_checkpoint IS NULL",(r,)).fetchone()):deny("E_CONFLICT_HOLD")

def _idle(idle,r,scope,g,cg,at,seq):
    candidates=[(v,b) for v,b in idle.get(r,[]) if b["journal_sequence"]<seq]
    if not candidates:deny("E_IDLE_HOLD")
    rd,b=candidates[-1];p=b["proof"]
    if (p["scope"]!=list(scope) or p["owner_generation"]!=g or p["credential_generation"]!=cg
            or not 0<=at-b["accepted_at"]<30 or not 0<=at-p["observed_at"]<30):deny("E_IDLE_HOLD")
    return rd

def projection(db,c,history,active):
    """Complete SQL-only E admission projection; no current clock or journal."""
    precheck(db)
    idle,_,creds=d._idle_rows(db,c,history,active)
    bases={};out={};events={}
    for r,payload in db.execute("SELECT * FROM e_baseline"):
        b=unpack(payload,1536)
        if set(b)!={"proof","accepted_at","journal_sequence"}:deny()
        p=b["proof"];s=baseline_proof(c,p);at=b["accepted_at"];seq=b["journal_sequence"];g=p["owner_generation"]
        if (p["resource"]!=r or not _int(seq,1) or seq%2!=1
                or not _int(at,p["observed_at"],min(2**53-1,p["observed_at"]+30))):deny()
        if p["observed_at"]<d._credential_at(creds,s,p["credential_generation"],seq,at):deny()
        previous=[v for (rr,gg,rev),v in history.items() if rr==r and rev==0 and v[1]["journal_sequence"]<seq]
        if len(previous)!=g:deny()
        if g:
            prior=[v for (rr,gg,_),v in history.items() if rr==r and gg==g]
            if prior[-1][1]["state"]!="STOPPED" or p["observed_at"]<prior[-1][1]["details"].get("accepted_at",0):deny()
        nxt=history.get((r,g+1,0))
        if nxt:
            if nxt[1]["journal_sequence"]<=seq:deny()
            claim=history.get((r,g+1,1))
            if claim and at>claim[1]["details"]["claimed_at"]:deny()
        rd=baseline_digest(b);out[(r,seq)]=rd;bases[r]=(rd,b)
        events.setdefault(r,[]).append((g,2,0,b))
    expected={(r,g):v for (r,g,rev),v in history.items() if rev==0 and set(v[1]["details"])=={MARKER}}
    seen=set()
    for r,g,t,k,intent,stop,recovery,resume,ti,to in db.execute("SELECT * FROM e_history WHERE subtype!='INTERRUPTED' ORDER BY resource_id,source_generation"):
        if (r,g) not in expected or (r,g) in seen:deny()
        ref,b,rd=expected[(r,g)];body=unpack(intent,4096)
        if set(body)!={"schema","origin","ref","subtype","parameters","worker_origin","credential_generation","issued_at","expires_at","incarnation","idle_sha256","pair_marker"}:deny()
        claim=history.get((r,g,1));s=(ref.namespace,ref.worker_id);cg=body["credential_generation"];at=body["issued_at"];exp=body["expires_at"];seq=b["journal_sequence"]
        par=parameters(k,body["parameters"])
        if (not _int(body["schema"],1,1) or body["origin"]!="SYNTHETIC_FIXTURE" or body["ref"]!=asdict(ref)
                or body["subtype"]!=k or ref.kind!=KINDS[k] or b["details"]!={MARKER:digest(raw(body))}
                or not claim or claim[1]["event"]!="CLAIM" or claim[1]["journal_sequence"] is not None
                or claim[1]["details"]["incarnation"]!=body["incarnation"] or claim[1]["details"]["claimed_at"]!=at
                or s not in c._worker_identities or body["worker_origin"]!=c._worker_identities[s][0]
                or not _int(at) or (k=="IDLE_UPDATE" and not _int(exp,at+30,min(at+900,2**53-1)))
                or (k=="JOURNAL_INIT" and exp is not None)
                or ref.request_sha256!=request_hash(s,body["worker_origin"],k,ref.operation_id,par,None if exp is None else exp-at,cg)
):deny()
        d._credential_at(creds,s,cg,seq,at)
        if body["idle_sha256"]!=_idle(idle,r,s,g-1,cg,at,seq):deny()
        if k=="JOURNAL_INIT":
            if r not in bases:deny()
            bd,base=bases[r];p=base["proof"]
            if (par!={"baseline_sha256":bd,"version_code":p["version_code"],"nonce":p["nonce"]}
                    or p["scope"]!=list(s) or p["owner_generation"]!=g-1 or p["credential_generation"]!=cg
                    or base["journal_sequence"]>=seq or not 0<=at-base["accepted_at"]<=30
                    or not 0<=at-p["observed_at"]<=30
                    or body["pair_marker"]!=pair_marker(body["worker_origin"],s[1],creds[s][2][cg-1][0],p["nonce"])):deny()
        elif body["pair_marker"] is not None:deny()
        from training_e_completion import projection_row,seal_digest,check_readiness_history
        seal,terminal=projection_row(c,ref,body,b,history,active,recovery,to,creds)
        if seal is not None:
            sq=seal["journal_sequence"]
            if (r,sq) in out:deny()
            out[(r,sq)]=seal_digest(seal)
            events.setdefault(r,[]).append((g,0,0,seal))
            if terminal is not None:
                if raw(terminal["proof"])!=raw(seal["proof"]):events.setdefault(r,[]).append((g,1,0,terminal))
                for _,slot in idle.get(r,[]):
                    if slot["proof"]["owner_generation"]>=g and (slot["journal_sequence"]<=sq or slot["proof"]["observed_at"]<terminal["accepted_at"]):deny()
                if r in bases and bases[r][1]["proof"]["owner_generation"]>=g:
                    ba=bases[r][1]
                    if ba["journal_sequence"]<=sq or ba["proof"]["observed_at"]<terminal["accepted_at"]:deny()
        seen.add((r,g))
    if seen!=set(expected):deny()
    from training_e_interrupted import projection as interrupted_projection
    interrupted_projection(db,c,history,active,creds,events)
    d._check_producer_order(events)
    from training_e_completion import check_readiness_history
    check_readiness_history(db,c,history)
    return bases,out

def journal_records(db,resource):
    out={}
    for payload, in db.execute("SELECT approval FROM e_baseline WHERE resource_id=?",(resource,)):
        b=unpack(payload,1536);out[b["journal_sequence"]]=baseline_digest(b)
    from training_e_completion import seal_digest
    from training_e_resume import recovery_composite
    for subtype,recovery in db.execute("SELECT subtype,recovery FROM e_history WHERE resource_id=?",(resource,)):
        if recovery==ZERO4:continue
        b=unpack(recovery,4096);seq=b["journal_sequence"]
        if seq in out:deny()
        out[seq]=recovery_composite(b) if subtype=="INTERRUPTED" else seal_digest(b)
    return out

def minimum_time(db,resource):
    times=[unpack(p,1536)["accepted_at"] for p, in db.execute("SELECT approval FROM e_baseline WHERE resource_id=?",(resource,))]
    for recovery,terminal in db.execute("SELECT recovery,transfer_out FROM e_history WHERE resource_id=?",(resource,)):
        if recovery!=ZERO4:times.append(unpack(recovery,4096)["accepted_at"])
        if terminal!=ZERO3:times.append(unpack(terminal,3072)["accepted_at"])
    return max(times,default=0)

@dataclass(frozen=True)
class EObservation:
    state:str
    receipt_sha256:str
    live_allowed:bool=False

class EAdmissionFixture:
    def __init__(self,control,clock):
        from training_lifecycle import FixtureStopRecovery
        if type(control) is not FixtureStopRecovery or control._e_profile is None or not callable(clock):deny()
        self.c=control;self.local=lr.LocalResourceFixture(control,clock)
        self.identity=wi.WorkerIdentityFixture(control,clock)

    def approve_baseline_fixture(self,scope,origin,token,proof,*,authority,reader_authority):
        c=self.c;r=self.identity._scope(scope,origin,authority,c._operator)
        proof=json.loads(inf._bytes(proof,1532))
        if baseline_proof(c,proof)!=scope:deny("E_BASELINE_HOLD")
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                self.identity._scope(scope,origin,authority,c._operator)
                obs=self.identity._authenticate_in_snapshot(db,j,scope,origin,token,authority=reader_authority)
                now=db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(r,)).fetchone()[0]
                history,active,_=self.local._graph(db)
                existing=db.execute("SELECT approval FROM e_baseline WHERE resource_id=?",(r,)).fetchone()
                if existing:
                    b=unpack(existing[0],1536)
                    if raw(b["proof"])!=raw(proof):deny("E_BASELINE_IMMUTABLE")
                    return EObservation("historical",baseline_digest(b))
                _free(db,r,active)
                hi=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()[0]
                if (proof["owner_generation"]!=hi or proof["credential_generation"]!=obs.credential_generation
                        or not 0<=now-proof["observed_at"]<=30):deny("E_BASELINE_HOLD")
                b={"proof":proof,"accepted_at":now,"journal_sequence":j.seq+1};rd=baseline_digest(b)
                db.execute("INSERT INTO e_baseline VALUES (?,?)",(r,pack(b,1536)))
                self.local._graph(db);inf.budget(db);j._qualify_commit(db,r,rd)
                db._finish_auth();j._commit_qualified(db,rd)
                return EObservation("approved",rd)

    def reserve_fixture(self,scope,origin,token,subtype,operation,params,ttl,*,authority,reader_authority):
        c=self.c;r=self.identity._scope(scope,origin,authority,c._operator)
        if type(subtype) is not str or subtype not in KINDS or not _id(operation):deny("E_REQUEST")
        params=parameters(subtype,json.loads(inf._bytes(params,2048)))
        if (subtype=="IDLE_UPDATE" and not _int(ttl,30,900)) or (subtype=="JOURNAL_INIT" and ttl is not None):deny("E_REQUEST")
        kind=KINDS[subtype]
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                self.identity._scope(scope,origin,authority,c._operator)
                obs=self.identity._authenticate_in_snapshot(db,j,scope,origin,token,authority=reader_authority)
                now=db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(r,)).fetchone()[0]
                history,active,last=self.local._graph(db);cg=obs.credential_generation
                req=request_hash(scope,origin,subtype,operation,params,ttl,cg)
                for (rr,g,rev),(ref,b,rd) in history.items():
                    if rr==r and rev==0 and ref.operation_id==operation:
                        if (ref.namespace,ref.worker_id,ref.kind,ref.request_sha256)!=(*scope,kind,req) or set(b["details"])!={MARKER}:deny("ID_CONFLICT")
                        return EObservation("historical",self.local._receipt(history,ref).receipt_sha256)
                _free(db,r,active)
                hi=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()[0]
                if hi>=lr.MAX_GRANTS:deny("LOCAL_HISTORY_FULL")
                if ttl is not None and not _int(now+ttl):deny("E_REQUEST")
                idle,_,creds=d._idle_rows(db,c,history,active)
                idle_sha=_idle(idle,r,scope,hi,cg,now,j.seq+1)
                marker=None
                if subtype=="JOURNAL_INIT":
                    bases,_=projection(db,c,history,active)
                    if r not in bases:deny("E_BASELINE_HOLD")
                    bd,b=bases[r];p=b["proof"]
                    if (params!={"baseline_sha256":bd,"version_code":p["version_code"],"nonce":p["nonce"]}
                            or p["scope"]!=list(scope) or p["owner_generation"]!=hi or p["credential_generation"]!=cg
                            or not 0<=now-b["accepted_at"]<=30 or not 0<=now-p["observed_at"]<=30):deny("E_BASELINE_HOLD")
                    marker=pair_marker(origin,scope[1],creds[scope][2][cg-1][0],p["nonce"])
                ref=lr.LocalRef(c._store_uuid,*scope,r,kind,operation,req,hi+1,secrets.token_hex(32))
                nonce=secrets.token_hex(32);inc=digest(raw([asdict(ref),now,nonce]))
                body={"schema":1,"origin":"SYNTHETIC_FIXTURE","ref":asdict(ref),"subtype":subtype,"parameters":params,
                      "worker_origin":origin,"credential_generation":cg,"issued_at":now,"expires_at":None if ttl is None else now+ttl,
                      "incarnation":inc,"idle_sha256":idle_sha,"pair_marker":marker}
                payload=pack(body,4096)
                if db.execute("UPDATE training_resources SET generation_hi=? WHERE resource_id=? AND generation_hi=?",(hi+1,r,hi)).rowcount!=1:deny("E_FENCED")
                seq=j.seq+1;details={MARKER:digest(raw(body))}
                grant=lr._append(db,ref,"GRANT","RESERVED",0,last.get(r),seq,details,None)
                old=(ref,json.loads(lr._payload(ref,"GRANT","RESERVED",0,last.get(r),seq,details)),grant)
                claim=lr._append(db,ref,"CLAIM","DISPATCH_PENDING",1,grant,None,{"claimed_at":now,"nonce":nonce,"incarnation":inc},old)
                db.execute("INSERT INTO e_history VALUES (?,?,?,?,?,?,?,?,?,?)",(r,hi+1,None,subtype,payload,ZERO4,ZERO4,ZERO4,ZERO3,ZERO3))
                self.local._graph(db);inf.budget(db);rd=composite(grant,claim);j._qualify_commit(db,r,rd)
                db._finish_auth();j._commit_qualified(db,rd)
                return lr.LocalReceipt(ref,"DISPATCH_PENDING",1,claim,inc)

    def validate_fixture(self,scope,origin,token,ref,params,*,authority,operator_authority):
        """Non-authorizing current reservation observation; no raw capability."""
        c=self.c;r=self.identity._scope(scope,origin,authority,c._reader)
        if (operator_authority is not c._operator or type(ref) is not lr.LocalRef
                or not ref.valid(c._store_uuid,c._local_aliases)
                or (ref.namespace,ref.worker_id,ref.resource)!=(*scope,r)):deny("E_FENCED")
        params=json.loads(inf._bytes(params,2048))
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                if operator_authority is not c._operator:deny("UNAUTHORIZED")
                obs=self.identity._authenticate_in_snapshot(db,j,scope,origin,token,authority=authority)
                now=db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(r,)).fetchone()[0]
                _,active,_=self.local._graph(db)
                old=active.get(r)
                if old is None or old[0]!=ref or old[1]["state"]!="DISPATCH_PENDING":deny("E_FENCED")
                row=db.execute("SELECT intent,recovery,transfer_out FROM e_history WHERE resource_id=? AND source_generation=?",(r,ref.generation)).fetchone()
                if not row or row[1:]!=(ZERO4,ZERO3):deny("E_FENCED")
                b=unpack(row[0],4096)
                if (b["credential_generation"]!=obs.credential_generation
                        or b["parameters"]!=parameters(b["subtype"],params)
                        or now<b["issued_at"] or (b["expires_at"] is not None and now>=b["expires_at"])):deny("E_FENCED")
                return EObservation("qualified",old[2])
