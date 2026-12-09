"""Opt-in interrupted cycle and complete retained E projection."""
from dataclasses import asdict
import json
import re
from training_backend import ContractError,_int,_hex
from training_shared_resources import canonical as raw,hashed as digest
import training_e_admission as e
import training_e_profile as ep
import training_local_resources as lr
import training_inference_fixture as inf
import training_d_operations as d

MARKER="e_intent_sha256"
DETAILS={"inference_sha256",MARKER}
SOURCE_ID=re.compile(r"[A-Za-z0-9_-]{8,96}\Z")

def deny(code="E_INTERRUPTED_HOLD"):
    raise ContractError(code)

def options(value):
    return e.parameters("IDLE_UPDATE",json.loads(inf._bytes(value,2048)))

def checkpoint_projection(cp_raw,job,t,p):
    """Pure source-derived projection; no duplicate retained payload."""
    from remote_worker_update_pause import WorkerUpdatePause
    from remote_worker_checkpoint_verifier import verify_chess_checkpoint
    import chess
    try:
        cp=inf._decode(cp_raw,inf.CHECKPOINT_MAX)
        inf._checkpoint(cp,job,t,p)
        source=WorkerUpdatePause._canonical_checkpoint(cp).encode("utf-8")
        wrapper={"schema_version":1,"job_id":job["job_id"],"resume_mode":"resume","payload":{
            "initial_fen":chess.STARTING_FEN,"moves_uci":[m["uci"] for m in cp["moves"]],"current_fen":cp["fen"]}}
        if not verify_chess_checkpoint(wrapper):deny("E_CHECKPOINT_HOLD")
        resume=WorkerUpdatePause._canonical_checkpoint(wrapper).encode("utf-8")
        if not all(0<len(b)<=inf.CHECKPOINT_MAX for b in (cp_raw,source,resume)):deny("E_CHECKPOINT_HOLD")
        return {"position_sha256":digest(cp_raw),"position_bytes":len(cp_raw),
                "source_position_sha256":digest(source),"source_position_bytes":len(source),
                "resume_sha256":digest(resume),"resume_bytes":len(resume)}
    except (ValueError,TypeError,KeyError,UnicodeError,OverflowError,RecursionError) as exc:
        if isinstance(exc,ContractError):raise
        raise ContractError("E_CHECKPOINT_HOLD") from exc

def intent(ref,origin,job,t,p,at,cred,assignment,params,position):
    if (ref.kind!="INFERENCE" or not 1<=ref.generation<=lr.MAX_GRANTS-2
            or not SOURCE_ID.fullmatch(ref.worker_id) or not SOURCE_ID.fullmatch(job["job_id"])):
        deny("E_INTERRUPTED_BINDING")
    return {"schema":1,"origin":"SYNTHETIC_FIXTURE","ref":asdict(ref),"worker_origin":origin,
            "job_id":job["job_id"],"tournament_id":t,"pairing_id":p,"issued_at":at,
            "credential_generation":cred,"assignment_sha256":assignment,
            "lease_sha256":digest(ref.lease.encode("ascii")),**params,**position}

def composite(grant,claim,intent_sha):
    return digest(raw({"kind":"E_ASSIGN","grant":grant,"claim":claim,"intent_sha256":intent_sha}))

def bound(db,r,g):
    return db.execute("SELECT intent FROM e_history WHERE resource_id=? AND source_generation=? AND subtype='INTERRUPTED'",(r,g)).fetchone()

def projection(db,c,history,active,creds,events):
    expected={(r,g):v for (r,g,rev),v in history.items() if rev==0 and set(v[1]["details"])==DETAILS}
    seen=set();readiness=None;transferred=set();resumed=set()
    expected_transfers={(r,g) for (r,g,rev),v in history.items() if rev==0 and set(v[1]["details"])=={"e_transfer_sha256"}}
    expected_resumes={(r,g) for (r,g,rev),v in history.items() if rev==0 and set(v[1]["details"])=={"inference_sha256","e_resume_sha256"}}
    for r,g,t,payload,stop,transfer,recovery,resume,out in db.execute("SELECT resource_id,source_generation,tournament_id,intent,stop_proof,transfer_in,recovery,resume,transfer_out FROM e_history WHERE subtype='INTERRUPTED' ORDER BY resource_id,source_generation"):
        if (r,g) not in expected or (r,g) in seen:deny()
        ref,b,rd=expected[(r,g)];value=e.unpack(payload,4096)
        row=db.execute("SELECT * FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(r,g)).fetchone()
        if row is None or t!=row[8] or digest(raw(value))!=b["details"][MARKER]:deny()
        job=inf._decode(row[10],inf.JOB_MAX)
        params=options({k:value[k] for k in ("target","request_id","release_operation_id","hold_sha256")})
        scope=(ref.namespace,ref.worker_id)
        if scope not in c._worker_identities:deny()
        at,cg=row[6:8];seq=b["journal_sequence"]
        derived=intent(ref,c._worker_identities[scope][0],job,t,row[9],at,cg,row[12],params,
                       checkpoint_projection(row[11],job,t,row[9]))
        if raw(derived)!=raw(value):deny()
        d._credential_at(creds,scope,cg,seq,at)
        if readiness is None:readiness,_=inf.readiness(db,c)
        cursor,_,slots=readiness[scope]
        candidates=[(m,when,s,cred) for m,when,s,cred in slots[:cursor[0]] if s<seq]
        if not candidates:deny()
        m,when,_,cred=candidates[-1]
        if not (when<=at<=when+30 and cred==cg and m.hex()==job["model_sha256"]):deny()
        # At this slice no transfer or cancellation terminal is qualified.
        # Ordinary result that wins first can complete through existing APPLY.
        records=[v for (rr,gg,_),v in history.items() if (rr,gg)==(r,g)]
        tail=records[-1][1]
        if transfer!=e.ZERO3:
            from training_e_transfer import projection_row
            if tail["state"]!="STOPPED":deny()
            transferred.add(projection_row(db,c,ref,value,row,history,active,creds,stop,transfer,events,resumed=out!=e.ZERO3))
            from training_e_resume import projection_row as resume_projection
            tr=e.unpack(transfer,3072);dest=lr.LocalRef(**tr["successor_ref"])
            new=resume_projection(db,c,dest,value,row,history,active,creds,tr,recovery,resume,out,events)
            if new is not None:resumed.add(new)
        elif tail["state"]=="STOPPED":
            if tail["event"]!="TERMINAL" or row[18] is None or "proof" not in tail["details"]:deny()
        elif r not in active or active[r][0]!=ref:deny()
        seen.add((r,g))
    if seen!=set(expected) or transferred!=expected_transfers or resumed!=expected_resumes:deny()

def counts(db):
    return db.execute("""SELECT count(CASE WHEN subtype!='INTERRUPTED' THEN 1 END),
        count(CASE WHEN subtype='INTERRUPTED' THEN 1 END),
        count(CASE WHEN subtype='INTERRUPTED' AND transfer_in!=zeroblob(3072) THEN 1 END) FROM e_history""").fetchone()

def reservation_state(db,*,resource=None,tournament=None):
    """Exact active lane identity and remaining successful pairs.
    Unused transfer pairs are not retired when RESULT/APPLY wins.
    Final SQL graph must already have been qualified by caller.
    """
    if (resource is None)==(tournament is None):deny()
    where,argument=("h.resource_id",resource) if resource is not None else ("h.tournament_id",tournament)
    rows=db.execute("""SELECT h.resource_id,h.source_generation,h.tournament_id,i.result_json IS NOT NULL,i.applied_checkpoint IS NOT NULL,h.transfer_in!=zeroblob(3072),
        h.recovery!=zeroblob(4096),h.transfer_out!=zeroblob(3072),
        j.result_json IS NOT NULL,j.applied_checkpoint IS NOT NULL
       FROM e_history h JOIN execution_inference_jobs i ON i.resource_id=h.resource_id AND i.generation=h.source_generation
       LEFT JOIN execution_inference_jobs j ON j.resource_id=h.resource_id AND j.generation=h.source_generation+2
       JOIN execution_resource_claims c ON c.resource_id=h.resource_id AND
       ((c.generation=h.source_generation AND h.transfer_in=zeroblob(3072)) OR
        (c.generation=h.source_generation+1 AND h.transfer_in!=zeroblob(3072) AND h.transfer_out=zeroblob(3072)) OR
        (c.generation=h.source_generation+2 AND h.transfer_out!=zeroblob(3072)))
       WHERE h.subtype='INTERRUPTED' AND """+where+"=?",(argument,)).fetchall()
    if len(rows)>1:deny()
    if not rows:return None
    r,g,t,*flags=rows[0];q=5-sum(flags)
    if not _int(q,0,5):deny("E_JOURNAL_RESERVE")
    return r,g,t,q

def remaining_successes(db,*,resource=None,tournament=None):
    state=reservation_state(db,resource=resource,tournament=tournament)
    return 0 if state is None else state[3]

def _required_pairs(before,after,event):
    """Use a qualified pre-image in the same writer and exact new event.
    No caller-controlled designation: chain supplies its unique projected
    event only after both projections and prior anchored history match.
    """
    if event is not None and event["kind"]=="E_ASSIGN":
        if before is not None or after is None or after[:2]!=(event["resource"],event["generation"]) or after[3]!=5:
            deny("E_JOURNAL_RESERVE")
        return 7
    if before is not None and event is not None:
        r,g,t,q=before;kind=event["kind"]
        allowed={"E_TRANSFER":(g+1,),"E_RECOVERY":(g+1,),"E_RESUME":(g+2,),
                 "RESULT":(g,g+2),"APPLY":(g,g+2)}
        if (q<1 or after!=(r,g,t,q-1) or event["resource"]!=r or
                event["generation"] not in allowed.get(kind,())):
            deny("E_JOURNAL_RESERVE")
        return q+1
    if before!=after or (event is not None and event["kind"] not in ("ASSIGN","RESULT","APPLY")):
        deny("E_JOURNAL_RESERVE")
    q=0 if after is None else after[3]
    return q+2 if q else 1

def reserve_local(db,r,fd,before,event):
    import os
    after=reservation_state(db,resource=r)
    pairs=_required_pairs(before,after,event)
    if os.fstat(fd).st_size+pairs*2*lr.RECORD_MAX>lr.JOURNAL_LIMIT:
        deny("E_JOURNAL_RESERVE")

def reserve_tournament(db,t,anchor,events,before,event):
    import os
    import training_tournament_chain as tc
    after=reservation_state(db,tournament=t)
    pairs=_required_pairs(before,after,event)
    q=0 if after is None else after[3]
    if len(events)+q>96 or os.fstat(anchor.fd).st_size+pairs*2*tc.RECORD_MAX>tc.CAP:
        deny("E_JOURNAL_RESERVE")
