"""Independent synthetic E single-operation completion and terminal evidence."""
from dataclasses import asdict
import json
from training_backend import _int,_id,_hex
import training_e_profile as ep
import training_e_admission as e
import training_local_resources as lr
import training_d_operations as d
import training_inference_fixture as inf
import training_worker_identity as wi
from training_shared_resources import canonical as raw,hashed as digest

MARKER="e_terminal_sha256"
COMMON={"schema","origin","ref","intent_sha256","incarnation","expected_rev",
        "producer_id","observation_id","sequence","observed_at","joined","partial_absent",
        "execution_ended","restart_fenced","signature"}
UPDATE={"target","request_id","release_operation_id","hold_sha256","installation_receipt_sha256","cleanup_receipt_sha256"}
JI={"baseline_sha256","nonce","version_code","pair_marker","coherent_pair"}
def deny(code="E_CLEANUP_HOLD"):e.deny(code)

def proof_ref(c,p):
    if (type(p) is not dict or not COMMON<=set(p) or type(p["ref"]) is not dict
            or set(p["ref"])!=set(lr.LocalRef.__dataclass_fields__)
            or not _int(p["schema"],1,1) or p["origin"]!="SYNTHETIC_FIXTURE"
            or not _hex(p["intent_sha256"],64) or not _hex(p["incarnation"],64)
            or not _int(p["expected_rev"],1,3) or not _int(p["sequence"],1)
            or not _int(p["observed_at"]) or not _id(p["producer_id"]) or not _id(p["observation_id"])
            or any(p[k] is not True for k in ("joined","partial_absent","execution_ended","restart_fenced"))
            or type(p["signature"]) is not str or not 16<=len(p["signature"])<=144
            or len(p["signature"])%2 or not _hex(p["signature"],len(p["signature"]))):deny()
    ref=lr.LocalRef(**p["ref"])
    if not ref.valid(c._store_uuid,c._local_aliases) or ref.kind not in ("UPDATE","MAINTENANCE"):deny()
    if set(p)==COMMON|{"completion_sha256"}:
        if not _hex(p["completion_sha256"],64):deny()
        domain="terminal"
    elif ref.kind=="UPDATE" and set(p)==COMMON|UPDATE:
        e.target(p["target"])
        if (not _hex(p["request_id"],32) or any(not _hex(p[k],64) for k in
                ("release_operation_id","hold_sha256","installation_receipt_sha256","cleanup_receipt_sha256"))):deny()
        domain="recovery"
    elif ref.kind=="MAINTENANCE" and set(p)==COMMON|JI:
        if (not _hex(p["baseline_sha256"],64) or not _hex(p["nonce"],32)
                or not _int(p["version_code"],1) or not _hex(p["pair_marker"],64)
                or p["coherent_pair"] is not True):deny()
        domain="journal-completion"
    else:deny()
    ep._verify_signature(c._e_profile,ref.resource,p["producer_id"],domain,
                         raw({k:v for k,v in p.items() if k!="signature"}),bytes.fromhex(p["signature"]))
    return ref,domain

def bound(c,p,body,ref,at):
    actual,domain=proof_ref(c,p)
    if (actual!=ref or p["intent_sha256"]!=digest(raw(body)) or p["incarnation"]!=body["incarnation"]
            or not _int(at,p["observed_at"]) or p["observed_at"]<body["issued_at"]
            or at-p["observed_at"]>lr.MAX_AGE):deny()
    if domain=="recovery":
        if body["subtype"]!="IDLE_UPDATE" or any(p[k]!=v for k,v in body["parameters"].items()):deny()
    elif domain=="journal-completion":
        if (body["subtype"]!="JOURNAL_INIT" or any(p[k]!=v for k,v in body["parameters"].items())
                or p["pair_marker"]!=body["pair_marker"]):deny()
    return domain

def seal_digest(b):return digest(raw({"kind":"E_COMPLETION","record":b}))
def terminal_digest(b):return digest(raw({"kind":"E_TERMINAL","record":b}))

def terminal_bound(c,p,body,ref,at,seal):
    domain=bound(c,p,body,ref,at)
    if (at<seal["accepted_at"] or p["observed_at"]<seal["proof"]["observed_at"]):deny()
    if raw(p)!=raw(seal["proof"]):
        if (domain!="terminal" or p["completion_sha256"]!=seal_digest(seal)
                or p["sequence"]<=seal["proof"]["sequence"]
                or p["observation_id"]==seal["proof"]["observation_id"]):deny()
    elif domain=="terminal":deny()

def projection_row(c,ref,body,grant,history,active,seal_raw,terminal_raw,creds):
    r,g=ref.resource,ref.generation
    records=[v for (rr,gg,_),v in history.items() if (rr,gg)==(r,g)]
    last=records[-1][1];seal=None;terminal=None
    if seal_raw!=e.ZERO4:
        seal=e.unpack(seal_raw,4096)
        if set(seal)!={"proof","accepted_at","journal_sequence","credential_generation"}:deny()
        p=seal["proof"];at=seal["accepted_at"];seq=seal["journal_sequence"]
        domain=bound(c,p,body,ref,at)
        previous=history.get((r,g,p["expected_rev"]))
        if (domain=="terminal" or not previous or previous[1]["state"] not in ("DISPATCH_PENDING","UNKNOWN","STOPPING")
                or not _int(seq,grant["journal_sequence"]+2) or seq%2!=1):deny()
        cg=seal["credential_generation"]
        if body["subtype"]=="JOURNAL_INIT":
            if not _int(cg,body["credential_generation"],body["credential_generation"]):deny()
            if p["observed_at"]<d._credential_at(creds,(ref.namespace,ref.worker_id),cg,seq,at):deny()
        elif cg is not None:deny()
        nxt=history.get((r,g+1,0))
        if nxt and seq>=nxt[1]["journal_sequence"]:deny()
    if terminal_raw!=e.ZERO3:
        terminal=e.unpack(terminal_raw,3072)
        if not seal or set(terminal)!={"proof","accepted_at","seal_sha256"}:deny()
        p=terminal["proof"];at=terminal["accepted_at"]
        terminal_bound(c,p,body,ref,at,seal)
        if (terminal["seal_sha256"]!=seal_digest(seal) or last["event"]!="TERMINAL" or last["state"]!="STOPPED"
                or p["expected_rev"]!=last["revision"]-1
                or last["details"]!={MARKER:terminal_digest(terminal),"accepted_at":at}
                or (r in active and active[r][0]==ref)):deny()
    elif r not in active or active[r][0]!=ref or last["state"] not in ("DISPATCH_PENDING","UNKNOWN","STOPPING"):deny()
    return seal,terminal

def readiness_boundary(db,r,g):
    row=db.execute("SELECT recovery,transfer_out FROM e_history WHERE resource_id=? AND source_generation<? AND subtype!='INTERRUPTED' ORDER BY source_generation DESC LIMIT 1",(r,g)).fetchone()
    boundary=(0,0)
    if row is not None:
        seal,terminal=e.unpack(row[0],4096),e.unpack(row[1],3072)
        boundary=(seal["journal_sequence"],terminal["accepted_at"])
    # Ordinary inference after a completed resumed owner needs a new readiness.
    prior=db.execute("""SELECT source_generation,transfer_out FROM e_history WHERE resource_id=?
        AND subtype='INTERRUPTED' AND source_generation+2<? AND transfer_out!=zeroblob(3072)
        ORDER BY source_generation DESC LIMIT 1""",(r,g)).fetchone()
    if prior:
        tr=e.unpack(prior[1],3072)
        tail=db.execute("SELECT payload FROM execution_local_history WHERE resource_id=? AND generation=? ORDER BY revision DESC LIMIT 1",(r,prior[0]+2)).fetchone()
        if not tail:deny()
        b=json.loads(tail[0])
        if b["state"]!="STOPPED":deny()
        boundary=(max(boundary[0],tr["journal_sequence"]),max(boundary[1],b["details"]["accepted_at"]))
    return boundary

def check_readiness_history(db,c,history):
    rows=None
    for (r,g,rev),(ref,b,rd) in history.items():
        if rev!=0 or ref.kind!="INFERENCE" or not b["details"] or "e_resume_sha256" in b["details"]:continue
        boundary,when=readiness_boundary(db,r,g)
        if not boundary:continue
        if rows is None:rows,_=inf.readiness(db,c)
        row=db.execute("SELECT assigned_at,credential_generation,job_json FROM execution_inference_jobs WHERE resource_id=? AND generation=?",(r,g)).fetchone()
        if not row:deny()
        at,cg,job=row;model=json.loads(job)["model_sha256"]
        cursor,_,slots=rows[(ref.namespace,ref.worker_id)]
        candidates=[(m,t,seq,cred) for m,t,seq,cred in slots[:cursor[0]] if seq<b["journal_sequence"]]
        if not candidates:deny()
        m,t,seq,cred=candidates[-1]
        if not (boundary<seq and when<=t<=at<=t+30 and cred==cg and m.hex()==model):deny()

class ECompletionFixture:
    def __init__(self,control,clock):
        from training_lifecycle import FixtureStopRecovery
        if type(control) is not FixtureStopRecovery or control._e_profile is None or not callable(clock):deny()
        self.c=control;self.local=lr.LocalResourceFixture(control,clock)
        self.identity=wi.WorkerIdentityFixture(control,clock)

    def _input(self,proof,authority):
        if authority is not self.c._operator:deny("UNAUTHORIZED")
        p=json.loads(inf._bytes(proof,4092))
        ref,domain=proof_ref(self.c,p)
        return p,ref,domain

    @staticmethod
    def _row(db,ref):
        row=db.execute("SELECT intent,recovery,transfer_out FROM e_history WHERE resource_id=? AND source_generation=?",(ref.resource,ref.generation)).fetchone()
        if not row or e.unpack(row[0],4096)["ref"]!=asdict(ref):deny("E_FENCED")
        return row

    def seal_fixture(self,proof,*,authority,token=None,reader_authority=None):
        c=self.c;p,ref,domain=self._input(proof,authority);r=ref.resource
        if domain=="terminal":deny()
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                if authority is not c._operator:deny("UNAUTHORIZED")
                row=self._row(db,ref);body=e.unpack(row[0],4096)
                cg=None
                # New JI completion uses the existing auth writer before
                # any graph/journal projection that can open auxiliary
                # SQLite schema state. Historical receipt grants no rights.
                if row[1]==e.ZERO4:
                    if domain=="journal-completion":
                        obs=self.identity._authenticate_in_snapshot(db,j,(ref.namespace,ref.worker_id),
                            body["worker_origin"],token,authority=reader_authority)
                        cg=obs.credential_generation
                        if cg!=body["credential_generation"]:deny("E_FENCED")
                    elif token is not None or reader_authority is not None:deny("E_REQUEST")
                history,active,_=self.local._graph(db);j.check(db,r)
                if j.pending is not None:deny("LOCAL_COMMIT_HOLD")
                if row[1]!=e.ZERO4:
                    seal=e.unpack(row[1],4096)
                    if raw(seal["proof"])!=raw(p):deny("E_SEAL_IMMUTABLE")
                    return e.EObservation("historical",seal_digest(seal))
                old=active.get(r)
                if not old or old[0]!=ref or old[1]["revision"]!=p["expected_rev"] or row[2]!=e.ZERO3:deny("E_FENCED")
                d._check_conflicts(db,ref,old)
                from contextlib import nullcontext
                timing=(nullcontext(db.execute("SELECT clock_hi FROM execution_local_clock WHERE resource_id=?",(r,)).fetchone()[0])
                        if domain=="journal-completion" else self.local._timed(db,r,history))
                with timing as now:
                    bound(c,p,body,ref,now)
                    seal={"proof":p,"accepted_at":now,"journal_sequence":j.seq+1,"credential_generation":cg}
                    payload=e.pack(seal,4096);rd=seal_digest(seal)
                    if db.execute("""UPDATE e_history SET recovery=? WHERE resource_id=? AND source_generation=?
                            AND intent=? AND recovery=? AND transfer_out=?""",(payload,r,ref.generation,*row)).rowcount!=1:deny("E_FENCED")
                    self.local._graph(db);inf.budget(db);j._qualify_commit(db,r,rd)
                db._finish_auth();j._commit_qualified(db,rd)
                return e.EObservation("sealed",rd)

    def consume_fixture(self,proof,*,authority):
        c=self.c;p,ref,_=self._input(proof,authority);r=ref.resource
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("rw") as db:
                if authority is not c._operator:deny("UNAUTHORIZED")
                history,active,last=self.local._graph(db);j.check(db,r)
                if j.pending is not None:deny("LOCAL_COMMIT_HOLD")
                row=self._row(db,ref)
                if row[1]==e.ZERO4:deny("E_FENCED")
                if row[2]!=e.ZERO3:
                    terminal=e.unpack(row[2],3072)
                    if raw(terminal["proof"])!=raw(p):deny("E_CONSUME_CONFLICT")
                    return e.EObservation("historical",self.local._receipt(history,ref).receipt_sha256)
                old=active.get(r)
                if not old or old[0]!=ref or old[1]["revision"]!=p["expected_rev"]:deny("E_FENCED")
                d._check_conflicts(db,ref,old)
                with self.local._timed(db,r,history) as now:
                    body=e.unpack(row[0],4096);seal=e.unpack(row[1],4096)
                    terminal_bound(c,p,body,ref,now,seal)
                    record={"proof":p,"accepted_at":now,"seal_sha256":seal_digest(seal)}
                    if db.execute("""UPDATE e_history SET transfer_out=? WHERE resource_id=? AND source_generation=?
                            AND intent=? AND recovery=? AND transfer_out=?""",(e.pack(record,3072),r,ref.generation,*row)).rowcount!=1:deny("E_FENCED")
                    rd=lr._append(db,ref,"TERMINAL","STOPPED",p["expected_rev"]+1,last[r],None,
                                  {MARKER:terminal_digest(record),"accepted_at":now},old)
                    self.local._graph(db);inf.budget(db)
                db.commit()
                return e.EObservation("STOPPED",rd)

    def terminal_receipt_fixture(self,proof,*,authority):
        c=self.c;p,ref,_=self._input(proof,authority);r=ref.resource
        with lr._journal(c,r) as j:
            c._prepare_control_db(local=True)
            with c._connection("ro") as db:
                if authority is not c._operator:deny("UNAUTHORIZED")
                history,_,_=self.local._graph(db);j.check(db,r)
                if j.pending is not None:deny("LOCAL_COMMIT_HOLD")
                row=self._row(db,ref)
                if row[2]==e.ZERO3:deny("E_TERMINAL_UNKNOWN")
                if raw(e.unpack(row[2],3072)["proof"])!=raw(p):deny("E_CONSUME_CONFLICT")
                return e.EObservation("historical",self.local._receipt(history,ref).receipt_sha256)
