"""Synthetic E_RECOVERY / E_RESUME. No live installer, runtime or legacy routes."""
from dataclasses import asdict
import json
import secrets
from training_backend import ContractError,_id,_int,_hex
from training_shared_resources import canonical as raw,hashed as digest
import training_e_admission as e
import training_e_profile as ep
import training_e_interrupted as intr
import training_e_transfer as tr
import training_local_resources as lr
import training_inference_fixture as inf
import training_tournament_chain as tc
import training_worker_identity as wi
import training_d_operations as d

MARKER="e_resume_sha256"
DETAILS={"inference_sha256",MARKER}
COMMON={"schema","origin","ref","intent_sha256","incarnation","expected_rev","producer_id","observation_id",
        "sequence","observed_at","joined","partial_absent","execution_ended","restart_fenced",
        "source_job_id","position_sha256","checkpoint_sha256","target","request_id",
        "hold_sha256","release_operation_id","transfer_sha256","signature"}
RECOVERY=COMMON|{"installation_receipt_sha256","cleanup_receipt_sha256"}
RESUME=RECOVERY|{"recovery_sha256","new_job_id","draft_sha256","credential_generation","model_sha256","liveness"}

def deny(code="E_RESUME_HOLD"):
    raise ContractError(code)

def proof_ref(c,p,domain):
    if (type(p) is not dict or set(p)!=(RECOVERY if domain=="recovery" else RESUME)
            or not _int(p["schema"],1,1) or p["origin"]!="SYNTHETIC_FIXTURE"
            or type(p["ref"]) is not dict or set(p["ref"])!=set(lr.LocalRef.__dataclass_fields__)
            or not _int(p["expected_rev"],1,3) or not _int(p["sequence"],1) or not _int(p["observed_at"])
            or not _id(p["producer_id"]) or not _id(p["observation_id"]) or not tr._signature(p["signature"])
            or any(p[k] is not True for k in ("joined","partial_absent","execution_ended","restart_fenced"))
            or not _hex(p["request_id"],32)
            or any(not _hex(p[k],64) for k in ("intent_sha256","incarnation","position_sha256","checkpoint_sha256",
                "hold_sha256","release_operation_id","transfer_sha256","installation_receipt_sha256","cleanup_receipt_sha256"))
            or type(p["source_job_id"]) is not str or not intr.SOURCE_ID.fullmatch(p["source_job_id"])):deny()
    e.target(p["target"])
    ref=lr.LocalRef(**p["ref"])
    if not ref.valid(c._store_uuid,c._local_aliases) or ref.kind!="UPDATE":deny()
    if domain=="resume":
        if (p["liveness"] is not True or not _int(p["credential_generation"],1,8)
                or any(not _hex(p[k],64) for k in ("recovery_sha256","draft_sha256","model_sha256"))
                or type(p["new_job_id"]) is not str or not intr.SOURCE_ID.fullmatch(p["new_job_id"])
                or p["new_job_id"]==p["source_job_id"]):deny()
    ep._verify_signature(c._e_profile,ref.resource,p["producer_id"],domain,
        raw({k:v for k,v in p.items() if k!="signature"}),bytes.fromhex(p["signature"]))
    return ref

def recovery_digest(record):
    return digest(raw({"kind":"E_RECOVERY","record":record}))

def recovery_composite(record):
    return digest(raw({"kind":"E_RECOVERY_COMPOSITE","recovery_sha256":recovery_digest(record)}))

def resume_digest(record):
    return digest(raw({"kind":"E_RESUME","record":record}))

def transfer_digest(record):
    return digest(raw({"kind":"E_RESUME_TRANSFER","record":record}))

def composite(record):
    return digest(raw({"kind":"E_RESUME_COMPOSITE","terminal":record["old_terminal_sha256"],
        "grant":record["successor_grant_sha256"],"claim":record["successor_claim_sha256"],
        "transfer":transfer_digest(record)}))

def bind(c,p,domain,ref,value,transfer,history,at):
    if (proof_ref(c,p,domain)!=ref or not _int(at,p["observed_at"])
            or at-p["observed_at"]>lr.MAX_AGE or p["observed_at"]<transfer["accepted_at"]):deny()
    claim=history.get((ref.resource,ref.generation,1))
    current=history.get((ref.resource,ref.generation,p["expected_rev"]))
    if (not claim or not current or current[0]!=ref or current[1]["state"] not in ("DISPATCH_PENDING","UNKNOWN","STOPPING")
            or p["incarnation"]!=claim[1]["details"]["incarnation"]
            or p["observed_at"]<claim[1]["details"]["claimed_at"]
            or p["intent_sha256"]!=digest(raw(value)) or p["transfer_sha256"]!=tr.transfer_digest(transfer)
            or p["source_job_id"]!=value["job_id"] or p["checkpoint_sha256"]!=value["resume_sha256"]
            or any(p[k]!=value[k] for k in ("position_sha256","target","request_id","hold_sha256","release_operation_id"))):deny()

def resume_bound(db,c,p,ref,value,transfer,recovery,history,creds,at,seq,draft,cp,t,pair,cred):
    bind(c,p,"resume",ref,value,transfer,history,at)
    rp=recovery["proof"]
    if (p["recovery_sha256"]!=recovery_digest(recovery) or p["sequence"]<=rp["sequence"]
            or p["observation_id"]==rp["observation_id"] or p["observed_at"]<recovery["accepted_at"]
            or p["expected_rev"]<rp["expected_rev"] or p["credential_generation"]!=cred
            or p["new_job_id"]!=draft["job_id"] or p["draft_sha256"]!=digest(raw(draft))
            or p["model_sha256"]!=draft["model_sha256"]
            or any(p[k]!=rp[k] for k in ("installation_receipt_sha256","cleanup_receipt_sha256"))):deny()
    if p["observed_at"]<d._credential_at(creds,(ref.namespace,ref.worker_id),cred,seq,at):deny()
    if not _int(seq,recovery["journal_sequence"]+2) or seq%2!=1:deny()
    inf._checkpoint(inf._decode(cp,inf.CHECKPOINT_MAX),draft,t,pair)
    if digest(cp)!=value["position_sha256"]:deny("E_CHECKPOINT_HOLD")
    # Explicit resume proof replaces readiness only for this exact successor.
    from training_e_completion import readiness_boundary as e_boundary
    for boundary in (d.readiness_boundary(db,ref.resource,ref.generation+1),
                     e_boundary(db,ref.resource,ref.generation+1)):
        if seq<=boundary[0] or p["observed_at"]<boundary[1]:deny("INFERENCE_NOT_READY")

def transfer_record(ref,dest,value,record,terminal,grant,claim):
    return {"source_ref":asdict(ref),"successor_ref":asdict(dest),"intent_sha256":digest(raw(value)),
            "proof_sha256":resume_digest(record),"old_terminal_sha256":terminal,
            "successor_grant_sha256":grant,"successor_claim_sha256":claim,
            "position_sha256":value["position_sha256"],"accepted_at":record["accepted_at"],
            "journal_sequence":record["journal_sequence"]}

def projection_row(db,c,ref,value,row,history,active,creds,transfer,recovery_blob,resume_blob,out_blob,events):
    r,g=ref.resource,ref.generation
    if recovery_blob==e.ZERO4:
        if resume_blob!=e.ZERO4 or out_blob!=e.ZERO3:deny()
        return None
    rec=e.unpack(recovery_blob,4096)
    if set(rec)!={"proof","accepted_at","journal_sequence"}:deny()
    p=rec["proof"];at=rec["accepted_at"];seq=rec["journal_sequence"]
    bind(c,p,"recovery",ref,value,transfer,history,at)
    if not _int(seq,transfer["journal_sequence"]+2) or seq%2!=1:deny()
    events.setdefault(r,[]).append((g,0,0,rec))
    if out_blob==e.ZERO3:
        if resume_blob!=e.ZERO4:deny()
        return None
    res=e.unpack(resume_blob,4096);out=e.unpack(out_blob,3072)
    if set(res)!={"proof","accepted_at","journal_sequence"}:deny()
    pp=res["proof"];now=res["accepted_at"];s=res["journal_sequence"]
    terminal=history.get((r,g,pp["expected_rev"]+1));grant=history.get((r,g+1,0));claim=history.get((r,g+1,1))
    destrow=db.execute("SELECT * FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(r,g+1)).fetchone()
    if not terminal or not grant or not claim or not destrow:deny()
    dest=grant[0];draft=inf._decode(destrow[10],inf.JOB_MAX);draft={k:v for k,v in draft.items() if k!="lease_token"}
    resume_bound(db,c,pp,ref,value,transfer,rec,history,creds,now,s,draft,destrow[11],row[8],row[9],destrow[7])
    if (terminal[0]!=ref or terminal[1]["event"]!="TERMINAL" or terminal[1]["state"]!="STOPPED"
            or terminal[1]["details"]!={"e_terminal_sha256":resume_digest(res),"accepted_at":now}
            or dest.kind!="INFERENCE" or (dest.namespace,dest.worker_id)!=(ref.namespace,ref.worker_id)
            or dest.lease in (ref.lease,value["ref"]["lease"]) or dest.operation_id!="e-resume-"+value["release_operation_id"]
            or grant[1]["details"]!={"inference_sha256":destrow[12],MARKER:resume_digest(res)}
            or grant[1]["journal_sequence"]!=s or claim[0]!=dest or claim[1]["details"]["claimed_at"]!=now
            or (destrow[6],destrow[8],destrow[9],destrow[11])!=(now,row[8],row[9],row[11])
            or raw(out)!=raw(transfer_record(ref,dest,value,res,terminal[2],grant[2],claim[2]))):deny()
    tail=[b for (rr,gg,_),(_,b,_) in history.items() if (rr,gg)==(r,g+1)][-1]
    if tail["state"]!="STOPPED" and (r not in active or active[r][0]!=dest):deny()
    events[r].append((g,1,0,res))
    return r,g+1

def journal_composite(db,r,g,grant,claim,marker):
    row=db.execute("SELECT resume,transfer_out FROM e_history WHERE resource_id=? AND source_generation=? AND subtype='INTERRUPTED'",(r,g-2)).fetchone()
    if not row:deny()
    res=e.unpack(row[0],4096);out=e.unpack(row[1],3072)
    if (resume_digest(res)!=marker or out["proof_sha256"]!=marker
            or out["successor_grant_sha256"]!=grant or out["successor_claim_sha256"]!=claim):deny()
    return composite(out)

class EResumeFixture:
    def __init__(self,control,clock):
        from training_lifecycle import FixtureStopRecovery
        if type(control) is not FixtureStopRecovery or control._e_profile is None or not callable(clock):deny("E_ADAPTER_NOT_QUALIFIED")
        self.c=control;self.local=lr.LocalResourceFixture(control,clock)
        self.identity=wi.WorkerIdentityFixture(control,clock)

    @staticmethod
    def _snapshot(db,ref):
        h=db.execute("SELECT * FROM e_history WHERE resource_id=? AND source_generation=? AND subtype='INTERRUPTED'",(ref.resource,ref.generation-1)).fetchone()
        row=db.execute("SELECT * FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(ref.resource,ref.generation-1)).fetchone()
        if not h or not row:deny()
        value=e.unpack(h[4],4096);transfer=e.unpack(h[8],3072)
        if transfer["successor_ref"]!=asdict(ref) or row[8]!=h[2]:deny()
        return h,row,value,transfer

    def _input(self,proof,domain,authority):
        if authority is not self.c._operator:deny("UNAUTHORIZED")
        p=json.loads(inf._bytes(proof,4092))
        return p,proof_ref(self.c,p,domain)

    def record_recovery_fixture(self,proof,*,authority):
        c=self.c;p,ref=self._input(proof,"recovery",authority);r=ref.resource
        c._prepare_control_db(local=True)
        with c._connection("ro") as db:
            h,row,value,transfer=self._snapshot(db,ref);t=row[8]
        with tc.locked_chain(c,r,t=t) as chain:
            j=chain.j
            with c._connection("rw") as db:
                if authority is not c._operator:deny("UNAUTHORIZED")
                history,active,_=self.local._graph(db);chain.check(db,history)
                h,row,value,transfer=self._snapshot(db,ref)
                if row[8]!=t:deny()
                if h[6]!=e.ZERO4:
                    rec=e.unpack(h[6],4096)
                    if raw(rec["proof"])!=raw(p):deny("E_RECOVERY_IMMUTABLE")
                    return e.EObservation("historical",recovery_digest(rec))
                old=active.get(r)
                if old is None or old[0]!=ref or old[1]["revision"]!=p["expected_rev"]:deny()
                d._check_conflicts(db,ref,old)
                with self.local._timed(db,r,history) as now:
                    bind(c,p,"recovery",ref,value,transfer,history,now)
                    rec={"proof":p,"accepted_at":now,"journal_sequence":j.seq+1}
                    if db.execute("""UPDATE e_history SET recovery=? WHERE resource_id=? AND source_generation=?
                        AND intent=? AND stop_proof=? AND recovery=? AND resume=? AND transfer_in=? AND transfer_out=?""",
                        (e.pack(rec,4096),r,ref.generation-1,*h[4:])).rowcount!=1:deny()
                    history,_,_=self.local._graph(db);inf.budget(db)
                    event=chain.check(db,history,("E_RECOVERY",recovery_composite(rec)))
                chain.commit(db,event)
                return e.EObservation("recovered",recovery_digest(rec))

    def resume_assignment_fixture(self,proof,token,job,*,authority,reader_authority):
        c=self.c;p,ref=self._input(proof,"resume",authority);r=ref.resource
        if reader_authority is not c._reader:deny("UNAUTHORIZED")
        draft=inf._decode(inf._bytes(job,inf.JOB_MAX),inf.JOB_MAX)
        if type(draft) is not dict or "lease_token" in draft:deny("INFERENCE_JOB")
        inf._job({**draft,"lease_token":"f"*64})
        c._prepare_control_db(local=True)
        with c._connection("ro") as db:
            h,row,value,transfer=self._snapshot(db,ref);t=row[8];pair=row[9]
            frozen=(h[4],h[5],h[8],row[10],row[11],row[12],t,pair)
        inf._checkpoint(inf._decode(row[11],inf.CHECKPOINT_MAX),draft,t,pair)
        with tc.locked_chain(c,r,t=t) as chain:
            j=chain.j
            with c._connection("rw") as db:
                if authority is not c._operator or reader_authority is not c._reader:deny("UNAUTHORIZED")
                scope=(ref.namespace,ref.worker_id)
                obs=self.identity._authenticate_in_snapshot(db,j,scope,value["worker_origin"],token,authority=reader_authority)
                now=db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(r,)).fetchone()[0]
                history,active,last=self.local._graph(db);chain.check(db,history)
                h,row,value,transfer=self._snapshot(db,ref)
                if frozen!=(h[4],h[5],h[8],row[10],row[11],row[12],row[8],row[9]):deny()
                if h[9]!=e.ZERO3:
                    rec=e.unpack(h[7],4096);out=e.unpack(h[9],3072)
                    if raw(rec["proof"])!=raw(p) or p["draft_sha256"]!=digest(raw(draft)):deny("E_RESUME_CONFLICT")
                    return e.EObservation("historical",transfer_digest(out))
                old=active.get(r)
                if (old is None or old[0]!=ref or old[1]["revision"]!=p["expected_rev"]
                        or h[6]==e.ZERO4 or h[7]!=e.ZERO4 or ref.generation>=lr.MAX_GRANTS):deny()
                if db.execute("SELECT payload,sha256 FROM execution_inference_positions WHERE tournament_id=?",(t,)).fetchone()!=(row[11],value["position_sha256"]):deny()
                if db.execute("SELECT 1 FROM execution_inference_jobs WHERE job_id=?",(draft["job_id"],)).fetchone():deny("ID_CONFLICT")
                d._check_conflicts(db,ref,old)
                rec=e.unpack(h[6],4096);creds,_,_=wi.records(db,c._store_uuid,c._worker_identities,c._local_aliases)
                seq=j.seq+1;cred=obs.credential_generation
                resume_bound(db,c,p,ref,value,transfer,rec,history,creds,now,seq,draft,row[11],t,pair,cred)
                res={"proof":p,"accepted_at":now,"journal_sequence":seq};res_sha=resume_digest(res)
                lease=secrets.token_hex(32)
                dest=lr.LocalRef(c._store_uuid,*scope,r,"INFERENCE","e-resume-"+value["release_operation_id"],
                    digest(raw([draft,digest(row[11]),t,pair])),ref.generation+1,lease)
                payload=inf._bytes(inf._job({**draft,"lease_token":lease}),inf.JOB_MAX)
                assignment=inf._assignment_digest(db,dest,payload,row[11],t,pair,now,cred)
                if db.execute("UPDATE training_resources SET generation_hi=? WHERE resource_id=? AND generation_hi=?",
                    (dest.generation,r,ref.generation)).rowcount!=1:deny()
                terminal=lr._append(db,ref,"TERMINAL","STOPPED",p["expected_rev"]+1,last[r],None,
                    {"e_terminal_sha256":res_sha,"accepted_at":now},old)
                details={"inference_sha256":assignment,MARKER:res_sha}
                grant=lr._append(db,dest,"GRANT","RESERVED",0,terminal,seq,details,None)
                before=(dest,json.loads(lr._payload(dest,"GRANT","RESERVED",0,terminal,seq,details)),grant)
                nonce=secrets.token_hex(32);inc=digest(raw([asdict(dest),now,nonce]))
                claim=lr._append(db,dest,"CLAIM","DISPATCH_PENDING",1,grant,None,{"claimed_at":now,"nonce":nonce,"incarnation":inc},before)
                db.execute("""INSERT INTO execution_inference_jobs
                    (resource_id,generation,namespace,worker_id,job_id,lease_id,assigned_at,credential_generation,tournament_id,pairing_id,job_json,predecessor,assignment_sha256)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",(r,dest.generation,*scope,draft["job_id"],lease,now,cred,t,pair,payload,row[11],assignment))
                out=transfer_record(ref,dest,value,res,terminal,grant,claim)
                if db.execute("""UPDATE e_history SET resume=?,transfer_out=? WHERE resource_id=? AND source_generation=?
                    AND intent=? AND stop_proof=? AND recovery=? AND resume=? AND transfer_in=? AND transfer_out=?""",
                    (e.pack(res,4096),e.pack(out,3072),r,ref.generation-1,*h[4:])).rowcount!=1:deny()
                history,_,_=self.local._graph(db);inf.budget(db)
                event=chain.check(db,history,("E_RESUME",composite(out)))
                db._finish_auth();chain.commit(db,event)
                return lr.LocalReceipt(dest,"DISPATCH_PENDING",1,claim,inc)
