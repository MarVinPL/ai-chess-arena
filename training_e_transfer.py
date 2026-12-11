"""Isolated E_TRANSFER; no physical operation, recovery or resume authority."""
from dataclasses import asdict
import json
import secrets
from training_backend import ContractError,_id,_int,_hex
from training_shared_resources import canonical as raw,hashed as digest
import training_e_admission as e
import training_e_profile as ep
import training_e_interrupted as intr
import training_local_resources as lr
import training_inference_fixture as inf
import training_tournament_chain as tc
import training_worker_identity as wi
import training_d_operations as d

MARKER="e_transfer_sha256"
FIELDS={"schema","origin","ref","intent_sha256","incarnation","expected_rev",
        "producer_id","observation_id","sequence","observed_at","joined","execution_ended",
        "restart_fenced","source_job_id","request_id","lease_sha256","assignment_sha256",
        "position_sha256","checkpoint_sha256","stop_receipt_sha256","observer_instance_id",
        "observer_signature_hex","signature"}

def deny(code="E_STOP_PROOF_HOLD"):
    raise ContractError(code)

def _signature(v):
    return type(v) is str and 16<=len(v)<=144 and len(v)%2==0 and _hex(v,len(v))

def proof_ref(c,p):
    from remote_worker_stop_observer import observation_bytes,verify_observation
    if (type(p) is not dict or set(p)!=FIELDS or not _int(p["schema"],1,1)
            or p["origin"]!="SYNTHETIC_FIXTURE" or type(p["ref"]) is not dict
            or set(p["ref"])!=set(lr.LocalRef.__dataclass_fields__)
            or not _int(p["expected_rev"],2,3) or not _int(p["observed_at"])
            or not _int(p["sequence"],1) or not _id(p["producer_id"]) or not _id(p["observation_id"])
            or not _hex(p["request_id"],32) or not _hex(p["observer_instance_id"],32)
            or any(not _hex(p[k],64) for k in ("intent_sha256","incarnation","lease_sha256",
                  "assignment_sha256","position_sha256","checkpoint_sha256","stop_receipt_sha256"))
            or any(p[k] is not True for k in ("joined","execution_ended","restart_fenced"))
            or not _signature(p["signature"]) or not _signature(p["observer_signature_hex"])
            or type(p["source_job_id"]) is not str or not intr.SOURCE_ID.fullmatch(p["source_job_id"])):
        deny()
    ref=lr.LocalRef(**p["ref"])
    if not ref.valid(c._store_uuid,c._local_aliases) or ref.kind!="INFERENCE":deny()
    s=(ref.namespace,ref.worker_id)
    if s not in c._worker_identities:deny()
    evidence={"worker_id":ref.worker_id,"job_id":p["source_job_id"],"lease_sha256":p["lease_sha256"],
              "instance_id":p["observer_instance_id"],"request_id":p["request_id"]}
    try:
        verify_observation(c._worker_identities[s][1],observation_bytes("terminated",evidence),
                           bytes.fromhex(p["observer_signature_hex"]))
    except (ValueError,TypeError) as exc:raise ContractError("E_NATIVE_STOP_HOLD") from exc
    ep._verify_signature(c._e_profile,ref.resource,p["producer_id"],"stop",
                         raw({k:v for k,v in p.items() if k!="signature"}),bytes.fromhex(p["signature"]))
    return ref

def bind(c,p,ref,value,history,at):
    if proof_ref(c,p)!=ref or not _int(at,p["observed_at"]) or at-p["observed_at"]>lr.MAX_AGE:deny()
    stop=history.get((ref.resource,ref.generation,p["expected_rev"]))
    claim=history.get((ref.resource,ref.generation,1))
    if (not stop or not claim or stop[0]!=ref or stop[1]["event"]!="STOP" or stop[1]["state"]!="STOPPING"
            or stop[1]["details"]!={"stop_id":value["request_id"]}
            or p["stop_receipt_sha256"]!=stop[2]
            or p["incarnation"]!=claim[1]["details"]["incarnation"]
            or p["observed_at"]<claim[1]["details"]["claimed_at"]
            or p["intent_sha256"]!=digest(raw(value))
            or p["source_job_id"]!=value["job_id"] or p["request_id"]!=value["request_id"]
            or p["lease_sha256"]!=value["lease_sha256"] or p["assignment_sha256"]!=value["assignment_sha256"]
            or p["position_sha256"]!=value["position_sha256"] or p["checkpoint_sha256"]!=value["resume_sha256"]):deny()

def stop_digest(record):
    return digest(raw({"kind":"E_STOP","record":record}))

def transfer_digest(record):
    return digest(raw({"kind":"E_TRANSFER","record":record}))

def composite(record):
    return digest(raw({"kind":"E_TRANSFER_COMPOSITE","terminal":record["old_terminal_sha256"],
                       "grant":record["successor_grant_sha256"],"claim":record["successor_claim_sha256"],
                       "transfer":transfer_digest(record)}))

def successor_ref(ref,value,record,lease):
    return lr.LocalRef(ref.store_uuid,ref.namespace,ref.worker_id,ref.resource,"UPDATE",
        "e-transfer-"+value["release_operation_id"],
        digest(raw({"kind":"E_UPDATE_REQUEST","source_ref":asdict(ref),"stop_sha256":stop_digest(record)})),
        ref.generation+1,lease)

def transfer_record(ref,dest,value,record,terminal,grant,claim):
    return {"source_ref":asdict(ref),"successor_ref":asdict(dest),"intent_sha256":digest(raw(value)),
            "proof_sha256":stop_digest(record),"old_terminal_sha256":terminal,
            "successor_grant_sha256":grant,"successor_claim_sha256":claim,
            "position_sha256":value["position_sha256"],"accepted_at":record["accepted_at"],
            "journal_sequence":record["journal_sequence"]}

def projection_row(db,c,ref,value,row,history,active,creds,stop_blob,transfer_blob,events,*,resumed=False):
    r,g=ref.resource,ref.generation
    record=e.unpack(stop_blob,4096);tr=e.unpack(transfer_blob,3072)
    if set(record)!={"proof","accepted_at","journal_sequence","credential_generation","expires_at"}:deny()
    p=record["proof"];at=record["accepted_at"];seq=record["journal_sequence"];cg=record["credential_generation"]
    bind(c,p,ref,value,history,at)
    if not _int(record["expires_at"],at+30,min(at+900,2**53-1)) or not _int(seq,history[(r,g,0)][1]["journal_sequence"]+2) or seq%2!=1:deny()
    d._credential_at(creds,(ref.namespace,ref.worker_id),cg,seq,at)
    if row[13] is not None or row[18] is not None:deny()
    if not resumed and db.execute("SELECT payload,sha256 FROM execution_inference_positions WHERE tournament_id=?",(row[8],)).fetchone()!=(row[11],value["position_sha256"]):deny()
    terminal=history.get((r,g,p["expected_rev"]+1));grant=history.get((r,g+1,0));claim=history.get((r,g+1,1))
    if terminal is None or grant is None or claim is None:deny()
    dest=successor_ref(ref,value,record,grant[0].lease)
    if (dest!=grant[0] or dest!=claim[0] or terminal[0]!=ref
            or terminal[1]["event"]!="TERMINAL" or terminal[1]["state"]!="STOPPED"
            or terminal[1]["details"]!={"e_terminal_sha256":stop_digest(record),"accepted_at":at}
            or grant[1]["details"]!={MARKER:stop_digest(record)} or grant[1]["journal_sequence"]!=seq
            or grant[1]["event"]!="GRANT" or claim[1]["event"]!="CLAIM" or claim[1]["journal_sequence"] is not None
            or claim[1]["details"]["claimed_at"]!=at or dest.lease==ref.lease
            or (not resumed and (r not in active or active[r][0]!=dest
                or active[r][1]["state"] not in ("DISPATCH_PENDING","UNKNOWN","STOPPING")))
            or raw(tr)!=raw(transfer_record(ref,dest,value,record,terminal[2],grant[2],claim[2]))):deny()
    events.setdefault(r,[]).append((g,0,0,record))
    return (r,g+1)

def journal_composite(db,r,g,grant,claim,marker):
    row=db.execute("SELECT stop_proof,transfer_in FROM e_history WHERE resource_id=? AND source_generation=? AND subtype='INTERRUPTED'",(r,g-1)).fetchone()
    if not row:deny()
    stop=e.unpack(row[0],4096);tr=e.unpack(row[1],3072)
    if (stop_digest(stop)!=marker or tr["proof_sha256"]!=marker
            or tr["successor_grant_sha256"]!=grant or tr["successor_claim_sha256"]!=claim):deny()
    return composite(tr)

class EInterruptedFixture:
    def __init__(self,control,clock):
        from training_lifecycle import FixtureStopRecovery
        if type(control) is not FixtureStopRecovery or control._e_profile is None or not callable(clock):deny("E_ADAPTER_NOT_QUALIFIED")
        self.c=control;self.local=lr.LocalResourceFixture(control,clock)
        self.identity=wi.WorkerIdentityFixture(control,clock)

    @staticmethod
    def _snapshot(db,ref):
        h=db.execute("SELECT * FROM e_history WHERE resource_id=? AND source_generation=? AND subtype='INTERRUPTED'",(ref.resource,ref.generation)).fetchone()
        row=db.execute("SELECT * FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(ref.resource,ref.generation)).fetchone()
        if not h or not row:deny("E_FENCED")
        value=e.unpack(h[4],4096)
        if value["ref"]!=asdict(ref) or row[8]!=h[2]:deny("E_FENCED")
        return h,row,value

    def transfer_fixture(self,proof,token,ttl,*,authority,reader_authority):
        c=self.c
        if authority is not c._operator or reader_authority is not c._reader:deny("UNAUTHORIZED")
        if not _int(ttl,30,900):deny("E_REQUEST")
        p=json.loads(inf._bytes(proof,4092));ref=proof_ref(c,p);r=ref.resource
        scope=(ref.namespace,ref.worker_id)
        c._prepare_control_db(local=True)
        with c._connection("ro") as db:
            h,row,value=self._snapshot(db,ref)
            frozen=(h[4],row[10],row[11],row[12],row[8],row[9])
        # Source-derived checkpoint checked outside the journal locks.
        position=intr.checkpoint_projection(row[11],inf._decode(row[10],inf.JOB_MAX),row[8],row[9])
        if any(value[k]!=v for k,v in position.items()):deny("E_CHECKPOINT_HOLD")
        with tc.locked_chain(c,r,t=row[8]) as chain:
            j=chain.j
            with c._connection("rw") as db:
                if authority is not c._operator or reader_authority is not c._reader:deny("UNAUTHORIZED")
                obs=self.identity._authenticate_in_snapshot(db,j,scope,value["worker_origin"],token,authority=reader_authority)
                now=db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(r,)).fetchone()[0]
                history,active,last=self.local._graph(db);chain.check(db,history)
                h,row,value=self._snapshot(db,ref)
                if frozen!=(h[4],row[10],row[11],row[12],row[8],row[9]):deny("E_FENCED")
                if h[8]!=e.ZERO3:
                    record=e.unpack(h[5],4096);tr=e.unpack(h[8],3072)
                    if raw(record["proof"])!=raw(p) or record["expires_at"]-record["accepted_at"]!=ttl:deny("E_TRANSFER_CONFLICT")
                    return e.EObservation("historical",transfer_digest(tr))
                old=active.get(r)
                if (old is None or old[0]!=ref or old[1]["state"]!="STOPPING" or old[1]["revision"]!=p["expected_rev"]
                        or row[13] is not None or row[18] is not None or ref.generation>lr.MAX_GRANTS-2):deny("E_FENCED")
                if db.execute("SELECT payload,sha256 FROM execution_inference_positions WHERE tournament_id=?",(row[8],)).fetchone()!=(row[11],value["position_sha256"]):deny("E_CHECKPOINT_HOLD")
                d._check_conflicts(db,ref,old);bind(c,p,ref,value,history,now)
                if not _int(now+ttl):deny("E_REQUEST")
                record={"proof":p,"accepted_at":now,"journal_sequence":j.seq+1,
                        "credential_generation":obs.credential_generation,"expires_at":now+ttl}
                stop_blob=e.pack(record,4096)
                dest=successor_ref(ref,value,record,secrets.token_hex(32))
                if db.execute("UPDATE training_resources SET generation_hi=? WHERE resource_id=? AND generation_hi=?",
                              (dest.generation,r,ref.generation)).rowcount!=1:deny("E_FENCED")
                stop_sha=stop_digest(record);details={MARKER:stop_sha}
                terminal=lr._append(db,ref,"TERMINAL","STOPPED",p["expected_rev"]+1,last[r],None,
                                    {"e_terminal_sha256":stop_sha,"accepted_at":now},old)
                grant=lr._append(db,dest,"GRANT","RESERVED",0,terminal,j.seq+1,details,None)
                before=(dest,json.loads(lr._payload(dest,"GRANT","RESERVED",0,terminal,j.seq+1,details)),grant)
                nonce=secrets.token_hex(32);inc=digest(raw([asdict(dest),now,nonce]))
                claim=lr._append(db,dest,"CLAIM","DISPATCH_PENDING",1,grant,None,{"claimed_at":now,"nonce":nonce,"incarnation":inc},before)
                tr=transfer_record(ref,dest,value,record,terminal,grant,claim)
                if db.execute("""UPDATE e_history SET stop_proof=?,transfer_in=? WHERE resource_id=? AND source_generation=?
                    AND subtype='INTERRUPTED' AND intent=? AND stop_proof=? AND recovery=? AND resume=? AND transfer_in=? AND transfer_out=?""",
                    (stop_blob,e.pack(tr,3072),r,ref.generation,*h[4:])).rowcount!=1:deny("E_FENCED")
                history,_,_=self.local._graph(db);inf.budget(db)
                event=chain.check(db,history,("E_TRANSFER",composite(tr)))
                db._finish_auth();chain.commit(db,event)
                return lr.LocalReceipt(dest,"DISPATCH_PENDING",1,claim,inc)
