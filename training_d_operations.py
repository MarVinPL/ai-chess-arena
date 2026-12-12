"""Bounded group-D fixture admission and cleanup; no real operation."""
from dataclasses import asdict, dataclass
import hmac
import json
import secrets
from hashlib import sha256

from training_backend import _id, _int, _hex
import training_d_profile as dp
import training_local_resources as lr
import training_worker_identity as wi
import training_inference_fixture as inf
from training_shared_resources import canonical as raw, hashed as digest

IDLE_MAX=1536
REQUEST_MAX=2048
EMPTY_PROOF=bytes(3072)
IDLE_DOMAIN=b"arena-d-idle-v1\x00"
MARKER="d_request_sha256"
_IDLE_FIELDS={"schema","origin","store_uuid","scope","worker_origin","resource","mapping_rev","owner_generation",
              "credential_generation","producer_id","observation_id","sequence","observed_at","joined",
              "partial_absent","execution_absent","restart_fenced","observation_sha256","signature"}

def deny(code="D_ADAPTER_NOT_QUALIFIED"):
    dp.deny(code)

def _pack(value,cap):
    data=raw(value)
    if len(data)+4>cap:deny("D_STORAGE_HOLD")
    return len(data).to_bytes(4,"big")+data+bytes(cap-4-len(data))

def _unpack(data,cap):
    if type(data) is not bytes or len(data)!=cap:deny()
    n=int.from_bytes(data[:4],"big")
    if not 0<n<=cap-4 or any(data[4+n:]):deny()
    try:body=json.loads(data[4:4+n])
    except (ValueError,TypeError,RecursionError):deny()
    if type(body) is not dict or _pack(body,cap)!=data:deny()
    return body

def composite(grant,claim):
    return digest(raw({"kind":"D_GRANT_CLAIM","grant":grant,"claim":claim}))

def _idle_proof(c,p):
    if (type(p) is not dict or set(p)!=_IDLE_FIELDS or type(p["schema"]) is not int or p["schema"]!=1
            or p["origin"]!="SYNTHETIC_FIXTURE" or p["store_uuid"]!=c._store_uuid
            or type(p["scope"]) is not list or len(p["scope"])!=2 or not all(_id(x) for x in p["scope"])
            or not _id(p["resource"]) or type(p["mapping_rev"]) is not int or p["mapping_rev"]!=1
            or not _int(p["owner_generation"],0,lr.MAX_GRANTS)
            or not _int(p["credential_generation"],1,wi.MAX_GENERATIONS)
            or not _id(p["producer_id"]) or not _id(p["observation_id"]) or not _int(p["sequence"],1)
            or not _int(p["observed_at"]) or not _hex(p["observation_sha256"],64) or not _hex(p["signature"],64)
            or any(p[k] is not True for k in ("joined","partial_absent","execution_absent","restart_fenced"))):deny()
    scope=tuple(p["scope"])
    if (scope not in c._worker_identities or p["worker_origin"]!=c._worker_identities[scope][0]
            or p["resource"]!="local-"+c._local_aliases[scope]):deny()
    matches=[(pid,key) for r,pid,key in c._d_profile.producers if r==p["resource"]]
    if len(matches)!=1 or matches[0][0]!=p["producer_id"]:deny()
    signed=raw({k:v for k,v in p.items() if k!="signature"})
    if not hmac.compare_digest(p["signature"],hmac.new(matches[0][1],IDLE_DOMAIN+signed,sha256).hexdigest()):deny()
    return scope

def _credential_at(rows,scope,g,seq,at):
    cursor,_,slots=rows[scope]
    if not _int(g,1,cursor[0]):deny()
    _,expiry,issue,revoke,issued,_=slots[g-1]
    if not issue<seq or not issued<=at<expiry or (revoke and revoke<seq):deny()
    if g<cursor[0] and slots[g][2]<seq:deny()
    return issued

def _idle_rows(db,c,history,active):
    if not _int(db.execute("SELECT count(*) FROM d_idle").fetchone()[0],0,128):deny()
    creds,_,_=wi.records(db,c._store_uuid,c._worker_identities,c._local_aliases)
    by_resource={};receipts={};obsids=set()
    for r,ordinal,payload in db.execute("SELECT * FROM d_idle ORDER BY resource_id,seq"):
        b=_unpack(payload,IDLE_MAX)
        if set(b)!={"proof","accepted_at","journal_sequence"}:deny()
        p=b["proof"];s=_idle_proof(c,p);at=b["accepted_at"];seq=b["journal_sequence"];g=p["owner_generation"]
        prev=by_resource.get(r,[])
        if (p["resource"]!=r or not _int(ordinal,1,16) or ordinal!=len(prev)+1
                or not _int(seq,1) or seq%2!=1 or not _int(at,p["observed_at"],min(2**53-1,p["observed_at"]+29))
                or (prev and (seq<=prev[-1][1]["journal_sequence"] or p["sequence"]<=prev[-1][1]["proof"]["sequence"]
                or at<prev[-1][1]["accepted_at"] or p["observed_at"]<prev[-1][1]["proof"]["observed_at"]
                or g<prev[-1][1]["proof"]["owner_generation"]))
                or (p["producer_id"],p["observation_id"]) in obsids):deny()
        if p["observed_at"]<_credential_at(creds,s,p["credential_generation"],seq,at):deny()
        if g:
            prior=[v for (rr,gg,_),v in history.items() if (rr,gg)==(r,g)]
            if not prior or prior[-1][1]["state"]!="STOPPED":deny()
            if any(v[1]["journal_sequence"] is not None and v[1]["journal_sequence"]>=seq for v in prior):deny()
            if p["observed_at"]<prior[-1][1]["details"].get("accepted_at",0):deny()
        next_grant=history.get((r,g+1,0))
        if next_grant is not None:
            if seq>=next_grant[1]["journal_sequence"]:deny()
            next_claim=history.get((r,g+1,1))
            if next_claim and next_claim[1]["event"]=="CLAIM" and at>next_claim[1]["details"]["claimed_at"]:deny()
        elif db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()!=(g,):deny()
        rd=digest(raw({"kind":"D_IDLE","ordinal":ordinal,"record":b}))
        if (r,seq) in receipts:deny()
        receipts[(r,seq)]=rd;obsids.add((p["producer_id"],p["observation_id"]))
        by_resource.setdefault(r,[]).append((rd,b))
    return by_resource,receipts,creds

def _request_hash(scope,origin,kind,operation,artifact,ttl,cred):
    return digest(raw([list(scope),origin,kind,operation,artifact,ttl,cred]))

# Independent, fixture-only cleanup envelope. Existing signed domains untouched.
CLEANUP_DOMAIN=b"arena-d-cleanup-v1\x00"
PROOF_MAX=3072
TERMINAL_MARKER="d_terminal_sha256"
_CLEANUP_FIELDS={"schema","origin","ref","worker_origin","admission_sha256","credential_generation",
                 "issued_at","expires_at","incarnation","expected_rev","producer_id","observation_id",
                 "sequence","observed_at","joined","partial_absent","execution_ended","restart_fenced",
                 "observation_sha256","signature"}

def admission_digest(artifact):
    return digest(raw(artifact if artifact is not None else {"kind":"D_NO_ARTIFACT_V1"}))

def _cleanup_ref(c,p):
    if (type(p) is not dict or set(p)!=_CLEANUP_FIELDS or type(p["ref"]) is not dict
            or set(p["ref"])!=set(lr.LocalRef.__dataclass_fields__)
            or not _int(p["schema"],1,1) or p["origin"]!="SYNTHETIC_FIXTURE"
            or not _int(p["credential_generation"],1,wi.MAX_GENERATIONS)
            or not _int(p["issued_at"]) or not _int(p["expires_at"],p["issued_at"]+30,min(p["issued_at"]+900,2**53-1))
            or not _int(p["expected_rev"],1,3) or not _int(p["sequence"],1)
            or not _int(p["observed_at"],p["issued_at"])
            or not _hex(p["admission_sha256"],64) or not _hex(p["incarnation"],64)
            or not _hex(p["observation_sha256"],64) or not _hex(p["signature"],64)
            or not _id(p["producer_id"]) or not _id(p["observation_id"])
            or any(p[k] is not True for k in ("joined","partial_absent","execution_ended","restart_fenced"))):deny("D_CLEANUP_HOLD")
    ref=lr.LocalRef(**p["ref"])
    if not ref.valid(c._store_uuid,c._local_aliases) or ref.kind not in dp.D_KINDS:deny("D_CLEANUP_HOLD")
    scope=(ref.namespace,ref.worker_id)
    if scope not in c._worker_identities or p["worker_origin"]!=c._worker_identities[scope][0]:deny("D_CLEANUP_HOLD")
    matches=[(pid,key) for r,pid,key in c._d_profile.producers if r==ref.resource]
    if len(matches)!=1 or matches[0][0]!=p["producer_id"]:deny("D_CLEANUP_HOLD")
    signed=raw({k:v for k,v in p.items() if k!="signature"})
    if not hmac.compare_digest(p["signature"],hmac.new(matches[0][1],CLEANUP_DOMAIN+signed,sha256).hexdigest()):deny("D_CLEANUP_HOLD")
    return ref

def _cleanup_bound(c,p,body,ref,at):
    if (_cleanup_ref(c,p)!=ref or p["admission_sha256"]!=admission_digest(body["admission"])
            or any(p[k]!=body[k] for k in ("worker_origin","credential_generation","issued_at","expires_at","incarnation"))
            or not _int(at,p["observed_at"]) or at-p["observed_at"]>lr.MAX_AGE):deny("D_CLEANUP_HOLD")

def _seal_digest(record):
    return digest(raw({"kind":"D_SEAL","record":record}))

def _terminal_digest(record):
    return digest(raw({"kind":"D_CONSUME","record":record}))

def _cleanup_projection(c,ref,body,grant,history,active,seal_raw,terminal_raw):
    """Pure SQL graph projection, no current admission, clock or anchor access."""
    r,g=ref.resource,ref.generation
    records=[v for (rr,gg,_),v in history.items() if (rr,gg)==(r,g)]
    last=records[-1][1]
    sealed=None;terminal=None
    if seal_raw!=EMPTY_PROOF:
        sealed=_unpack(seal_raw,PROOF_MAX)
        if set(sealed)!={"proof","accepted_at","journal_sequence"}:deny()
        p=sealed["proof"];at=sealed["accepted_at"];seq=sealed["journal_sequence"]
        _cleanup_bound(c,p,body,ref,at)
        previous=history.get((r,g,p["expected_rev"]))
        if (not previous or previous[1]["state"] not in ("DISPATCH_PENDING","UNKNOWN","STOPPING")
                or not _int(seq,grant["journal_sequence"]+1) or seq%2!=1):deny()
        next_grant=history.get((r,g+1,0))
        if next_grant is not None and seq>=next_grant[1]["journal_sequence"]:deny()
    if terminal_raw!=EMPTY_PROOF:
        terminal=_unpack(terminal_raw,PROOF_MAX)
        if not sealed or set(terminal)!={"proof","accepted_at","seal_sha256"}:deny()
        p=terminal["proof"];at=terminal["accepted_at"]
        _cleanup_bound(c,p,body,ref,at)
        if (terminal["seal_sha256"]!=_seal_digest(sealed) or last["event"]!="TERMINAL" or last["state"]!="STOPPED"
                or p["expected_rev"]!=last["revision"]-1 or at<sealed["accepted_at"]
                or p["observed_at"]<sealed["proof"]["observed_at"]
                or last["details"]!={TERMINAL_MARKER:_terminal_digest(terminal),"accepted_at":at}
                or (r in active and active[r][0]==ref)):deny()
        if raw(p)!=raw(sealed["proof"]) and (p["sequence"]<=sealed["proof"]["sequence"]
                or p["observation_id"]==sealed["proof"]["observation_id"]):deny()
    elif r not in active or active[r][0]!=ref or last["state"] not in ("DISPATCH_PENDING","UNKNOWN","STOPPING"):
        deny()
    return sealed,terminal

def _check_producer_order(events):
    # Idle at high-water g follows any cleanup of g and precedes grant g+1.
    # A byte-identical fresh seal proof consumed once is the sole reuse.
    for r,rows in events.items():
        seen=set();sequence=0;observed=0;accepted=0
        for g,phase,ordinal,record in sorted(rows,key=lambda x:x[:3]):
            p=record["proof"]
            if (p["sequence"]<=sequence or p["observation_id"] in seen or p["observed_at"]<observed
                    or record["accepted_at"]<accepted):deny("D_CLEANUP_HOLD")
            seen.add(p["observation_id"]);sequence=p["sequence"];observed=p["observed_at"];accepted=record["accepted_at"]

def _check_conflicts(db,ref,old):
    # E/F legacy barriers cannot be represented in the exact pinned schema.
    # Reject foreign schema before entering here; all representable local
    # UPDATE/INFERENCE/etc owners share the single canonical PK, and the full
    # graph also detects historical unapplied inference even without an owner.
    if db.execute("SELECT * FROM execution_resource_claims WHERE resource_id=?",(ref.resource,)).fetchall()!=[lr._owner(*old)]:
        deny("D_CONFLICT_HOLD")
    if (db.execute("SELECT 1 FROM training_resource_map WHERE resource_id=?",(ref.resource,)).fetchone()
            or db.execute("SELECT 1 FROM training_attempts WHERE resource_id=?",(ref.resource,)).fetchone()
            or db.execute("SELECT 1 FROM training_active_locks WHERE lock_kind='resource' AND lock_key=?",(ref.resource,)).fetchone()
            or db.execute("SELECT 1 FROM execution_inference_jobs WHERE resource_id=? AND result_json IS NOT NULL AND applied_checkpoint IS NULL",(ref.resource,)).fetchone()):
        deny("D_CONFLICT_HOLD")

def readiness_boundary(db,r,g):
    """Latest completed D generation preceding an inference grant."""
    row=db.execute("SELECT seal,terminal FROM d_history WHERE resource_id=? AND generation<? ORDER BY generation DESC LIMIT 1",(r,g)).fetchone()
    if row is None:return 0,0
    seal,terminal=(_unpack(p,PROOF_MAX) for p in row)
    return seal["journal_sequence"],terminal["accepted_at"]

def _check_readiness_history(db,c,history):
    rows=None
    for (r,g,rev),(ref,b,rd) in history.items():
        if rev!=0 or ref.kind!="INFERENCE" or not b["details"] or "e_resume_sha256" in b["details"]:continue
        boundary,when=readiness_boundary(db,r,g)
        if not boundary:continue
        if rows is None:rows,_=inf.readiness(db,c)
        row=db.execute("SELECT assigned_at,credential_generation,job_json FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(r,g)).fetchone()
        if not row:deny()
        assigned,cred,job=row
        model=json.loads(job)["model_sha256"]
        cursor,_,slots=rows[(ref.namespace,ref.worker_id)]
        candidates=[(m,t,seq,cg) for m,t,seq,cg in slots[:cursor[0]] if seq<b["journal_sequence"]]
        if not candidates:deny()
        m,t,seq,cg=candidates[-1]
        if not (boundary<seq and when<=t<=assigned<=t+30 and cg==cred and m.hex()==model):deny()


def check_projection(db,c,history,active):
    # SQL-only graph, including signatures. Never resolve current catalogue,
    # open anchors, consult a clock or require current credentials for STOP.
    if c is None or c._d_profile is None:deny()
    idle,receipts,creds=_idle_rows(db,c,history,active)
    expected={(r,g):v for (r,g,rev),v in history.items() if rev==0 and v[0].kind in dp.D_KINDS and set(v[1]["details"])=={MARKER}}
    if not _int(db.execute("SELECT count(*) FROM d_history").fetchone()[0],0,30):deny()
    events={r:[(x["proof"]["owner_generation"],2,i,x) for i,(_,x) in enumerate(rows)]
            for r,rows in idle.items()}
    seen=set()
    for r,g,request,seal,terminal in db.execute("SELECT * FROM d_history ORDER BY resource_id,generation"):
        key=(r,g)
        if key not in expected or key in seen:deny()
        ref,b,rd=expected[key];body=_unpack(request,REQUEST_MAX)
        if set(body)!={"schema","origin","ref","admission","credential_generation","issued_at","expires_at",
                       "incarnation","idle_sha256","worker_origin"}:deny()
        claim=history.get((r,g,1))
        s=(ref.namespace,ref.worker_id);cg=body["credential_generation"];at=body["issued_at"];exp=body["expires_at"]
        if (type(body["schema"]) is not int or body["schema"]!=1 or body["origin"]!="SYNTHETIC_FIXTURE"
                or body["ref"]!=asdict(ref) or b["details"]!={MARKER:digest(raw(body))}
                or not claim or claim[1]["event"]!="CLAIM" or claim[1]["journal_sequence"] is not None
                or body["incarnation"]!=claim[1]["details"]["incarnation"] or at!=claim[1]["details"]["claimed_at"]
                or not _int(at) or not _int(exp,at+30,min(at+900,2**53-1)) or s not in c._worker_identities
                or body["worker_origin"]!=c._worker_identities[s][0]
                or (ref.kind=="MAINTENANCE")!=(body["admission"] is None)
                or ref.request_sha256!=_request_hash(s,body["worker_origin"],ref.kind,ref.operation_id,body["admission"],exp-at,cg)):deny()
        issued=_credential_at(creds,s,cg,b["journal_sequence"],at)
        candidates=[(v,x) for v,x in idle.get(r,[]) if x["journal_sequence"]<b["journal_sequence"]]
        if not candidates:deny()
        v,x=candidates[-1];p=x["proof"]
        if (v!=body["idle_sha256"] or p["scope"]!=list(s) or p["credential_generation"]!=cg
                or p["owner_generation"]!=g-1 or p["observed_at"]<issued
                or not 0<=at-x["accepted_at"]<30 or not 0<=at-p["observed_at"]<30):deny()
        sealed,consumed=_cleanup_projection(c,ref,body,b,history,active,seal,terminal)
        if sealed is not None:
            seq=sealed["journal_sequence"]
            if (r,seq) in receipts:deny()
            receipts[(r,seq)]=_seal_digest(sealed)
            events.setdefault(r,[]).append((g,0,0,sealed))
            if any(x["proof"]["owner_generation"]>=g and x["journal_sequence"]<=seq for _,x in idle.get(r,[])):deny()
        if consumed is not None and raw(consumed["proof"])!=raw(sealed["proof"]):
            events.setdefault(r,[]).append((g,1,0,consumed))
        seen.add(key)
    if seen!=set(expected):deny()
    _check_producer_order(events)
    if expected:_check_readiness_history(db,c,history)
    return idle,receipts

def journal_records(db,c,resource):
    # The caller qualifies the complete graph first. Here reconstruct exact
    # idle journal digests; grant/claim are handled by the shared journal.
    out={}
    for ordinal,payload in db.execute("SELECT seq,payload FROM d_idle WHERE resource_id=? ORDER BY seq",(resource,)):
        b=_unpack(payload,IDLE_MAX);seq=b["journal_sequence"]
        if seq in out:deny()
        out[seq]=digest(raw({"kind":"D_IDLE","ordinal":ordinal,"record":b}))
    for seal, in db.execute("SELECT seal FROM d_history WHERE resource_id=?",(resource,)):
        if seal==EMPTY_PROOF:continue
        record=_unpack(seal,PROOF_MAX);seq=record["journal_sequence"]
        if seq in out:deny()
        out[seq]=_seal_digest(record)
    return out

def minimum_time(db,resource):
    times=[_unpack(p,IDLE_MAX)["accepted_at"] for p, in db.execute(
        "SELECT payload FROM d_idle WHERE resource_id=?",(resource,))]
    for seal,terminal in db.execute("SELECT seal,terminal FROM d_history WHERE resource_id=?",(resource,)):
        for record in (seal,terminal):
            if record!=EMPTY_PROOF:times.append(_unpack(record,PROOF_MAX)["accepted_at"])
    return max(times,default=0)

@dataclass(frozen=True)
class DObservation:
    state:str
    receipt_sha256:str
    live_allowed:bool=False

class DOperationsFixture:
    """Trusted in-process facade. Every result is synthetic; no executable payload."""
    def __init__(self,control,clock):
        from training_lifecycle import FixtureStopRecovery
        if type(control) is not FixtureStopRecovery or control._d_profile is None or not callable(clock):deny()
        self.c=control;self.clock=clock
        self.identity=wi.WorkerIdentityFixture(control,clock)
        self.local=lr.LocalResourceFixture(control,clock)

    def _auth(self,db,j,scope,origin,token,reader):
        obs=self.identity._authenticate_in_snapshot(db,j,scope,origin,token,authority=reader)
        now=db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(obs.resource_id,)).fetchone()[0]
        return obs,now

    def idle_fixture(self,scope,origin,token,proof,*,authority):
        c=self.c;r=self.identity._scope(scope,origin,authority,c._reader)
        proof=json.loads(inf._bytes(proof,IDLE_MAX-4))
        if _idle_proof(c,proof)!=scope:deny("D_IDLE_HOLD")
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                obs,now=self._auth(db,j,scope,origin,token,authority)
                history,active,_=self.local._graph(db)
                if r in active:deny("RESOURCE_BUSY")
                hi=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()[0]
                if (proof["owner_generation"]!=hi or proof["credential_generation"]!=obs.credential_generation
                        or not 0<=now-proof["observed_at"]<30):deny("D_IDLE_HOLD")
                ordinal=db.execute("SELECT count(*) FROM d_idle WHERE resource_id=?",(r,)).fetchone()[0]+1
                if ordinal>16:deny("D_IDLE_FULL")
                record={"proof":proof,"accepted_at":now,"journal_sequence":j.seq+1}
                payload=_pack(record,IDLE_MAX)
                rd=digest(raw({"kind":"D_IDLE","ordinal":ordinal,"record":record}))
                db.execute("INSERT INTO d_idle VALUES(?,?,?)",(r,ordinal,payload))
                self.local._graph(db);inf.budget(db);j._qualify_commit(db,r,rd)
                db._finish_auth();j._commit_qualified(db,rd)
                return DObservation("idle",rd)

    def reserve_fixture(self,scope,origin,token,kind,operation,artifact,ttl,*,authority,reader_authority):
        c=self.c;r=self.identity._scope(scope,origin,authority,c._operator)
        if (type(kind) is not str or kind not in dp.D_KINDS or not _id(operation)
                or not _int(ttl,30,900) or (kind=="MAINTENANCE")!=(artifact is None)):deny("D_REQUEST")
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                self.identity._scope(scope,origin,authority,c._operator)
                obs,now=self._auth(db,j,scope,origin,token,reader_authority)
                if artifact is not None:
                    artifact=json.loads(inf._bytes(artifact,1024))
                    dp.resolve(db,c._d_profile,artifact)
                else:dp.check_catalogue(db,c._d_profile)
                if not _int(now+ttl):deny("D_REQUEST")
                history,active,last=self.local._graph(db)
                request=_request_hash(scope,origin,kind,operation,artifact,ttl,obs.credential_generation)
                for (rr,g,rev),(ref,b,rd) in history.items():
                    if rr==r and rev==0 and ref.operation_id==operation:
                        if (ref.namespace,ref.worker_id,ref.kind,ref.request_sha256)!=(*scope,kind,request):deny("ID_CONFLICT")
                        return DObservation("historical",self.local._receipt(history,ref).receipt_sha256)
                if r in active:deny("RESOURCE_BUSY")
                hi=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(r,)).fetchone()[0]
                if hi>=lr.MAX_GRANTS:deny("LOCAL_HISTORY_FULL")
                idle,_=check_projection(db,c,history,active)
                if not idle.get(r):deny("D_IDLE_HOLD")
                idle_sha,slot=idle[r][-1];p=slot["proof"]
                if (p["scope"]!=list(scope) or p["owner_generation"]!=hi or p["credential_generation"]!=obs.credential_generation
                        or not 0<=now-slot["accepted_at"]<30 or not 0<=now-p["observed_at"]<30):deny("D_IDLE_HOLD")
                ref=lr.LocalRef(c._store_uuid,*scope,r,kind,operation,request,hi+1,secrets.token_hex(32))
                nonce=secrets.token_hex(32);inc=digest(raw([asdict(ref),now,nonce]))
                body={"schema":1,"origin":"SYNTHETIC_FIXTURE","ref":asdict(ref),"admission":artifact,
                      "credential_generation":obs.credential_generation,"issued_at":now,"expires_at":now+ttl,
                      "incarnation":inc,"idle_sha256":idle_sha,"worker_origin":origin}
                payload=_pack(body,REQUEST_MAX)
                if db.execute("UPDATE training_resources SET generation_hi=? WHERE resource_id=? AND generation_hi=?",
                              (hi+1,r,hi)).rowcount!=1:deny("D_FENCED")
                seq=j.seq+1;details={MARKER:digest(raw(body))}
                grant=lr._append(db,ref,"GRANT","RESERVED",0,last.get(r),seq,details,None)
                old=(ref,json.loads(lr._payload(ref,"GRANT","RESERVED",0,last.get(r),seq,details)),grant)
                claim=lr._append(db,ref,"CLAIM","DISPATCH_PENDING",1,grant,None,
                                {"claimed_at":now,"nonce":nonce,"incarnation":inc},old)
                db.execute("INSERT INTO d_history VALUES(?,?,?,?,?)",(r,hi+1,payload,EMPTY_PROOF,EMPTY_PROOF))
                self.local._graph(db);inf.budget(db);j._qualify_commit(db,r,composite(grant,claim))
                db._finish_auth();j._commit_qualified(db,composite(grant,claim))
                return lr.LocalReceipt(ref,"DISPATCH_PENDING",1,claim,inc)

    def validate_fixture(self,scope,origin,token,ref,artifact,*,authority,operator_authority=None):
        c=self.c;r=self.identity._scope(scope,origin,authority,c._reader)
        if (type(ref) is not lr.LocalRef or not ref.valid(c._store_uuid,c._local_aliases)
                or (ref.namespace,ref.worker_id,ref.resource)!=(*scope,r) or ref.kind not in dp.D_KINDS
                or (ref.kind=="MAINTENANCE" and operator_authority is not c._operator)):deny("D_FENCED")
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                obs,now=self._auth(db,j,scope,origin,token,authority)
                _,active,_=self.local._graph(db)
                old=active.get(r)
                if not old or old[0]!=ref or old[1]["state"]!="DISPATCH_PENDING":deny("D_FENCED")
                row=db.execute("SELECT request,seal,terminal FROM d_history WHERE resource_id=? AND generation=?",
                               (r,ref.generation)).fetchone()
                if not row or row[1:]!=(EMPTY_PROOF,EMPTY_PROOF):deny("D_FENCED")
                b=_unpack(row[0],REQUEST_MAX)
                artifact=json.loads(inf._bytes(artifact,1024))
                if (b["credential_generation"]!=obs.credential_generation or not b["issued_at"]<=now<b["expires_at"]
                        or raw(b["admission"])!=inf._bytes(artifact,1024)):deny("D_FENCED")
                if artifact is not None:dp.resolve(db,c._d_profile,artifact)
                else:dp.check_catalogue(db,c._d_profile)
                return DObservation("qualified",old[2])

    def _cleanup_input(self,proof,authority):
        if authority is not self.c._operator:deny("UNAUTHORIZED")
        proof=json.loads(inf._bytes(proof,PROOF_MAX-4))
        ref=_cleanup_ref(self.c,proof)
        return proof,ref

    def seal_fixture(self,proof,*,authority):
        c=self.c;p,ref=self._cleanup_input(proof,authority);r=ref.resource
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                if authority is not c._operator:deny("UNAUTHORIZED")
                history,active,_=self.local._graph(db);j.check(db,r)
                if j.pending is not None:deny("LOCAL_COMMIT_HOLD")
                row=db.execute("SELECT request,seal,terminal FROM d_history WHERE resource_id=? AND generation=?",(r,ref.generation)).fetchone()
                if not row or _unpack(row[0],REQUEST_MAX)["ref"]!=asdict(ref):deny("D_FENCED")
                if row[1]!=EMPTY_PROOF:
                    old=_unpack(row[1],PROOF_MAX)
                    if raw(old["proof"])!=raw(p):deny("D_SEAL_IMMUTABLE")
                    return DObservation("historical",_seal_digest(old))
                old=active.get(r)
                if not old or old[0]!=ref or old[1]["revision"]!=p["expected_rev"] or row[2]!=EMPTY_PROOF:deny("D_FENCED")
                _check_conflicts(db,ref,old)
                with self.local._timed(db,r,history) as now:
                    _cleanup_bound(c,p,_unpack(row[0],REQUEST_MAX),ref,now)
                    record={"proof":p,"accepted_at":now,"journal_sequence":j.seq+1}
                    payload=_pack(record,PROOF_MAX);rd=_seal_digest(record)
                    if db.execute("UPDATE d_history SET seal=? WHERE resource_id=? AND generation=? AND request=? AND seal=? AND terminal=?",
                                  (payload,r,ref.generation,*row)).rowcount!=1:deny("D_FENCED")
                    self.local._graph(db);inf.budget(db);j._qualify_commit(db,r,rd)
                j._commit_qualified(db,rd)
                return DObservation("sealed",rd)

    def consume_fixture(self,proof,*,authority):
        c=self.c;p,ref=self._cleanup_input(proof,authority);r=ref.resource
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                if authority is not c._operator:deny("UNAUTHORIZED")
                history,active,last=self.local._graph(db);j.check(db,r)
                if j.pending is not None:deny("LOCAL_COMMIT_HOLD")
                row=db.execute("SELECT request,seal,terminal FROM d_history WHERE resource_id=? AND generation=?",(r,ref.generation)).fetchone()
                if not row or _unpack(row[0],REQUEST_MAX)["ref"]!=asdict(ref) or row[1]==EMPTY_PROOF:deny("D_FENCED")
                if row[2]!=EMPTY_PROOF:
                    terminal=_unpack(row[2],PROOF_MAX)
                    if raw(terminal["proof"])!=raw(p):deny("D_CONSUME_CONFLICT")
                    return DObservation("historical",self.local._receipt(history,ref).receipt_sha256)
                old=active.get(r)
                if not old or old[0]!=ref or old[1]["revision"]!=p["expected_rev"]:deny("D_FENCED")
                _check_conflicts(db,ref,old)
                with self.local._timed(db,r,history) as now:
                    _cleanup_bound(c,p,_unpack(row[0],REQUEST_MAX),ref,now)
                    sealed=_unpack(row[1],PROOF_MAX)
                    record={"proof":p,"accepted_at":now,"seal_sha256":_seal_digest(sealed)}
                    payload=_pack(record,PROOF_MAX)
                    if db.execute("UPDATE d_history SET terminal=? WHERE resource_id=? AND generation=? AND request=? AND seal=? AND terminal=?",
                                  (payload,r,ref.generation,*row)).rowcount!=1:deny("D_FENCED")
                    rd=lr._append(db,ref,"TERMINAL","STOPPED",p["expected_rev"]+1,last[r],None,
                                  {TERMINAL_MARKER:_terminal_digest(record),"accepted_at":now},old)
                    self.local._graph(db);inf.budget(db)
                # Explicit one-domain SQL commit, no new journal record.
                db.commit()
                return DObservation("STOPPED",rd)

    def terminal_receipt_fixture(self,proof,*,authority):
        """Read-only historical lookup after an uncertain SQL outcome."""
        c=self.c;p,ref=self._cleanup_input(proof,authority);r=ref.resource
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("ro") as db:
                if authority is not c._operator:deny("UNAUTHORIZED")
                history,_,_=self.local._graph(db);j.check(db,r)
                if j.pending is not None:deny("LOCAL_COMMIT_HOLD")
                row=db.execute("SELECT terminal FROM d_history WHERE resource_id=? AND generation=?",(r,ref.generation)).fetchone()
                if not row or row[0]==EMPTY_PROOF:deny("D_TERMINAL_UNKNOWN")
                terminal=_unpack(row[0],PROOF_MAX)
                if raw(terminal["proof"])!=raw(p):deny("D_CONSUME_CONFLICT")
                return DObservation("historical",self.local._receipt(history,ref).receipt_sha256)
