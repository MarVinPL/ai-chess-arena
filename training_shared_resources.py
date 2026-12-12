"""Shared resource metadata for the isolated lifecycle fixture.

No live scheduler, filesystem model loader, provider or Worker adapter.
Only the caller's existing SQLite writer can change resource ownership.
"""
import json
import sqlite3
from hashlib import sha256
from training_backend import ContractError, _id, _int, _hex

DDL = """
CREATE TABLE execution_resource_aliases(
 namespace TEXT NOT NULL, worker_id TEXT NOT NULL,
 resource_id TEXT NOT NULL REFERENCES training_resources,
 PRIMARY KEY(namespace,worker_id));
CREATE TABLE execution_local_clock(
 resource_id TEXT PRIMARY KEY NOT NULL REFERENCES training_resources,
 clock_hi INTEGER NOT NULL CHECK(clock_hi BETWEEN 0 AND 9007199254740991));
CREATE TABLE execution_resource_claims(
 resource_id TEXT PRIMARY KEY NOT NULL REFERENCES training_resources,
 kind TEXT NOT NULL CHECK(kind IN ('TRAINING','LOCAL_TRAINING_PROBE','INFERENCE','BENCHMARK','PREPARE_GGUF','UPDATE','MAINTENANCE')),
 owner_id TEXT NOT NULL UNIQUE,
 generation INTEGER NOT NULL CHECK(generation BETWEEN 1 AND 9007199254740991),
 lease_id TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL CHECK(state IN ('RESERVED','DISPATCH_PENDING','UNKNOWN','STOPPING','UPDATE_RECOVERY')),
 state_rev INTEGER NOT NULL CHECK(state_rev>=0),
 receipt_sha256 TEXT NOT NULL);
CREATE TABLE execution_training_history(
 attempt_id INTEGER NOT NULL REFERENCES training_attempts,
 event TEXT NOT NULL CHECK(event IN ('GRANT','CLAIM','RECOVERY','STOP','TERMINAL')),
 payload BLOB NOT NULL, sha256 TEXT NOT NULL,
 journal_sequence INTEGER UNIQUE,
 PRIMARY KEY(attempt_id,event));
CREATE TABLE execution_local_history(
 resource_id TEXT NOT NULL REFERENCES training_resources,
 generation INTEGER NOT NULL,
 revision INTEGER NOT NULL,
 payload BLOB NOT NULL, sha256 TEXT NOT NULL,
 journal_sequence INTEGER,
 PRIMARY KEY(resource_id,generation,revision),
 UNIQUE(resource_id,journal_sequence));
"""
# Fourfold logical envelope, included inside the pre-existing CP base.
# Separate per-attempt worst-case envelope includes ALL later control receipts.
SHARED_FIXED_BYTES = 2 * 1024 * 1024
TRAINING_HISTORY_BYTES = 512 * 1024
MAX_LOCAL_RESOURCES = 8
MAX_LOCAL_ALIASES = 64
MAX_PAYLOAD = 2048
GRANT_OPS = frozenset(("T1","T2","RESUME_T1","RESUME_T2"))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def hashed(raw):
    return sha256(raw).hexdigest()


def deny(code="SHARED_RESOURCE_HISTORY"):
    raise ContractError(code)


def normalize_aliases(mapping, training_map):
    if mapping is None:
        mapping = {}
    if (type(mapping) is not dict or len(mapping)>MAX_LOCAL_ALIASES
            or any(type(a) is not tuple or len(a)!=2 or not all(_id(x) for x in a)
                   or not _id(k) for a,k in mapping.items())):
        deny("SHARED_RESOURCE_CONFIGURATION")
    # Local and cloud namespaces are disjoint, even if an opaque cloud ID
    # already happens to use our chosen prefix.
    resources={"local-"+k for k in mapping.values()}
    if (len(resources)>MAX_LOCAL_RESOURCES or any(not _id(k) for k in resources)
            or resources & set(training_map.values())):
        deny("SHARED_RESOURCE_CONFIGURATION")
    return dict(mapping)


def alias_rows(mapping):
    return sorted((ns,worker,"local-"+resource) for (ns,worker),resource in mapping.items())


def resource_ids(training_map, mapping):
    return sorted(set(training_map.values())|{r[2] for r in alias_rows(mapping)})


def config_digest(mapping):
    return hashed(canonical(alias_rows(mapping)))


def _one(db,sql,args):
    result=db.execute(sql,args).fetchone()
    if result is None:deny()
    return result


def _owner(body,rd):
    return (body["resource"],"TRAINING","train-"+str(body["attempt_id"]),
            body["generation"],body["lease"],body["state"],body["rev"],rd)


def training_projection(db,uuid,proposed=None):
    """Derive exact immutable SR events from the existing domain graph.

    A proposed event is the *only* missing history row permitted, never an
    opportunity to reconstruct lost rows. Independent control calls this
    with no external journal or checkpoint file dependencies.
    """
    actual={(a,e):(raw,rd,seq) for a,e,raw,rd,seq in db.execute(
        "SELECT attempt_id,event,payload,sha256,journal_sequence FROM execution_training_history")}
    expected={}; owners={}; last={}
    try:
        for (aid,resource,generation,lease,account,task,op,ext,request,permit,oid,og,claimed,state,rev,backend,resource_ref) in db.execute(
                """SELECT a.id,a.resource_id,a.generation,a.lease_id,a.account_ref,
                a.task_id,a.operation_id,a.external_attempt_id,a.request_sha256,a.permit_sha256,
                a.observation_id,a.observation_generation,a.dispatch_claim,a.state,a.state_rev,t.backend,t.resource_ref
                FROM training_attempts a JOIN training_tasks t ON t.task_id=a.task_id
                ORDER BY a.resource_id,a.generation,a.id"""):
            if resource in owners:deny()
            if resource in last and generation<=last[resource][0]:deny()
            q=_one(db,"SELECT seconds_reserved,runs_reserved FROM training_quota_claims WHERE attempt_id=?",(aid,))
            events=[("GRANT","RESERVED",0,0,hashed(canonical([permit,oid,og,*q])))]
            if claimed:
                execution=_one(db,"SELECT incarnation,claimed_at,nonce FROM training_execution_claims WHERE attempt_id=?",(aid,))
                events.append(("CLAIM","DISPATCH_PENDING",1,1,hashed(canonical(list(execution)))))
            recovery=db.execute("SELECT sha256 FROM training_recovery_receipts WHERE attempt_id=?",(aid,)).fetchone()
            if recovery:
                events.append(("RECOVERY","UNKNOWN",2,1,recovery[0]))
            stop=db.execute("SELECT sha256 FROM training_stop_intents WHERE attempt_id=?",(aid,)).fetchone()
            if stop:
                events.append(("STOP","STOPPING" if claimed else "STOPPED",events[-1][2]+1,claimed,stop[0]))
            terminal=db.execute("SELECT receipt_sha256 FROM training_terminal_observations WHERE attempt_id=?",(aid,)).fetchone()
            if terminal:
                events.append(("TERMINAL",state,events[-1][2]+1,1,terminal[0]))
            previous=last.get(resource,(0,None))[1]
            body=None
            for event,event_state,event_rev,consumed,proof in events:
                key=(aid,event)
                if proposed is not None and key==proposed[:2]:
                    if key in actual:deny()
                    seq=proposed[2]
                elif key in actual:
                    seq=actual[key][2]
                else:deny()
                if ((event in ("GRANT","CLAIM") and not _int(seq,1))
                        or (event not in ("GRANT","CLAIM") and seq is not None)
                        or not _hex(proof,64)):
                    deny()
                body={"schema":1,"store_uuid":uuid,"domain":"CLOUD_ZEROGPU","kind":"TRAINING",
                      "resource":resource,"mapping_rev":1,"generation":generation,"lease":lease,
                      "account":account,"backend":backend,"resource_ref":resource_ref,
                      "task":task,"operation":op,"external_attempt":ext,"attempt_id":aid,
                      "request_sha256":request,"event":event,"state":event_state,"rev":event_rev,
                      "consumed":consumed,"proof_sha256":proof,"previous_sha256":previous,
                      "journal_sequence":seq,"live_allowed":False}
                raw=canonical(body)
                if len(raw)>MAX_PAYLOAD:deny("SHARED_RESOURCE_LIMIT")
                previous=hashed(raw)
                expected[key]=(raw,previous,seq)
            if (body["state"],body["rev"],body["consumed"])!=(state,rev,claimed):deny()
            last[resource]=(generation,previous)
            if state not in ("STOPPED","COMPLETED"):
                owners[resource]=_owner(body,previous)
        if proposed is not None:
            key=proposed[:2]
            if key not in expected:deny()
            compare={k:v for k,v in expected.items() if k!=key}
        else:compare=expected
        if actual!=compare:deny()
        return expected,owners
    except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
        if isinstance(exc,ContractError):raise
        raise ContractError("SHARED_RESOURCE_HISTORY") from exc


def check_training(db,uuid):
    _,owners=training_projection(db,uuid)
    rows={r[0]:r for r in db.execute("SELECT * FROM execution_resource_claims WHERE kind='TRAINING'")}
    if rows!=owners:deny("RESERVATION_INCONSISTENT")


def apply_training(db,uuid,aid,event,seq=None):
    expected,owners=training_projection(db,uuid,(aid,event,seq))
    raw,rd,seq=expected[(aid,event)]
    body=json.loads(raw);resource=body["resource"]
    current=db.execute("SELECT * FROM execution_resource_claims WHERE resource_id=?",(resource,)).fetchone()
    if event=="GRANT":
        if current is not None:deny("RESOURCE_BUSY")
    else:
        prior=db.execute("SELECT payload,sha256 FROM execution_training_history WHERE attempt_id=? AND sha256=?",
                         (aid,body["previous_sha256"])).fetchone()
        if prior is None or current!=_owner(json.loads(prior[0]),prior[1]):
            deny("RESERVATION_INCONSISTENT")
        if db.execute("""DELETE FROM execution_resource_claims WHERE resource_id=? AND kind=? AND owner_id=?
                AND generation=? AND lease_id=? AND state=? AND state_rev=? AND receipt_sha256=?""",current).rowcount!=1:
            deny("RESERVATION_INCONSISTENT")
    db.execute("INSERT INTO execution_training_history VALUES (?,?,?,?,?)",(aid,event,raw,rd,seq))
    if resource in owners:
        db.execute("INSERT INTO execution_resource_claims VALUES (?,?,?,?,?,?,?,?)",owners[resource])
    check_training(db,uuid)
    return rd


def check_training_commitments(db,guard,proposed=None):
    """Journal->SQLite AND SQLite->journal, including historical deletion.
    Pending with exact receipt or absence remains a fence, not ACK.
    """
    expected={};pending=None
    for seq,(account,op,rd,outcome,original) in guard.shared_transactions.items():
        key=(seq,account,op,rd,original)
        if outcome=="COMMITTED":expected[seq]=key
        elif outcome is None:
            if pending is not None or guard.tx_pending!=(seq,account):deny()
            pending=key
        elif outcome!="ROLLED_BACK":deny()
    if proposed is not None:
        if pending is not None or proposed[0] in expected:deny()
        expected[proposed[0]]=proposed
    actual={}
    for seq,account,event,raw,rd,resumed,request,bind_sha,claim_sha in db.execute("""SELECT h.journal_sequence,a.account_ref,h.event,h.payload,h.sha256,
             b.attempt_id,a.request_sha256,b.sha256,c.sha256 FROM execution_training_history h
             JOIN training_attempts a ON a.id=h.attempt_id
             LEFT JOIN training_resume_bindings b ON b.attempt_id=a.id
             LEFT JOIN training_resume_claim_receipts c ON c.attempt_id=a.id WHERE h.event IN ('GRANT','CLAIM')"""):
        if not _int(seq,1) or type(raw) is not bytes or hashed(raw)!=rd or seq in actual:deny()
        op=("RESUME_" if resumed is not None else "")+("T1" if event=="GRANT" else "T2")
        original=(bind_sha if event=="GRANT" else claim_sha) if resumed is not None else request
        if not _hex(original,64):deny()
        actual[seq]=(seq,account,op,rd,original)
    if any(actual.get(seq)!=v for seq,v in expected.items()):deny()
    extras={s:v for s,v in actual.items() if s not in expected}
    if extras and (pending is None or extras!={pending[0]:pending}):deny()


def metadata_reserve(db):
    """Reserve future control receipts, not only pages already written.
    The existing CP envelope charges all freelist pages separately.
    """
    try:
        fixed=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
            (SELECT name FROM sqlite_master WHERE tbl_name IN
            ('execution_resource_aliases','execution_local_clock','execution_resource_claims','training_resources','training_resource_map'))""").fetchone()[0]
        used=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
            (SELECT name FROM sqlite_master WHERE tbl_name='execution_training_history')""").fetchone()[0]
        attempts=db.execute("SELECT count(*) FROM training_attempts").fetchone()[0]
        # One empty table + indexes even before first grant.
        reserve=TRAINING_HISTORY_BYTES*(attempts+1)
        if (not _int(fixed) or not _int(used) or not _int(attempts)
                or 4*fixed>SHARED_FIXED_BYTES or 4*used>reserve):
            deny("STORAGE_HOLD")
        return SHARED_FIXED_BYTES+reserve
    except Exception as exc:
        if isinstance(exc,ContractError):raise
        raise ContractError("STORAGE_HOLD") from exc


# Keep the checkpoint metadata accounting in a single pure SQL helper.
CP_BASE_BYTES=8*1024*1024
CP_ROOT_BYTES=1024*1024
CP_METADATA_BYTES=4*1024*1024
CP_STATE_MAX=65536
CP_ALLOCATION_BYTES=65536

# Disjoint subdivisions of the unchanged CP base charge. Neither a new
# ticket nor a deleted ticket can finance a new training history receipt.
SR_BASE_BYTES=4*1024*1024
CP_ONLY_BASE_BYTES=CP_BASE_BYTES-SR_BASE_BYTES
MAX_TRAINING_ATTEMPTS=(SR_BASE_BYTES-SHARED_FIXED_BYTES)//TRAINING_HISTORY_BYTES-1
# Root pages of the eight CP tables and their automatic indexes:
# store=1, checkpoints=4, charges=2, receipts=2, heads=3, pins=1,
# resume binding=2, resume claim=1.
CP_ROOT_PAGES=16
# One canonical identity row <=2048 B, at most two non-root resume
# attempts, each with a binding (2 B-trees), claim and pin (1 each).
# Two non-overflow B-tree pages per row per tree, plus the roots.
CP_BASE_ROW_MAX=2048
CP_STATIC_PAGES=CP_ROOT_PAGES+2+8*(MAX_TRAINING_ATTEMPTS-1)
# Per immutable ticket: manifest <=256 KiB + <=1024 B row overhead,
# <=65 overflow pages, 8 B-tree pages (four trees); four receipts
# <=64 KiB + <=1024 B each: <=17 overflow + 4 B-tree pages each;
# charge 4 pages, head 6 pages. Total <=167; 192 is conservative.
CP_TICKET_PAGES=192
# The 256-KiB parser ceiling is not the reachable manifest width. The
# closed fixture has <=10 fixed roles, each entry <=512 canonical bytes
# (including eight bounded decimal tensor dimensions); non-files body
# <=STATE_MAX, and array/key/outer wrapper overhead <=512 bytes.
CP_BOUND_MANIFEST_BYTES=CP_STATE_MAX+10*512+512
# Including <=1024 bytes of SQLite row overhead: 18 overflow pages
# for a manifest and 17 per receipt. At most two B-tree pages per row
# per tree, excluding the already charged roots: 18+8 + 4*(17+4)
# +4 (charge) +6 (head) = 120. Round to 128, and reserve another
# 128 pages for rewrite/rebalance/free-page growth. The wider 192-page
# live check remains a separate conservative sizing guard.
CP_TICKET_FUTURE_PAGES=128
CP_TICKET_REWRITE_PAGES=128
CP_TICKET_ROOT_PAGES=11

def check_metadata_budget(db,count):
    try:
        if (db.execute("PRAGMA page_size").fetchone()!=(4096,)
                or not _int(count)
                or db.execute("SELECT count(*) FROM training_checkpoints").fetchone()!=(count,)):
            deny("STORAGE_HOLD")
        reserve=metadata_reserve(db)
        if reserve>SR_BASE_BYTES:deny("STORAGE_HOLD")
        # These closed payloads are bounded separately from ticket metadata.
        # Check actual lengths; no optimistic estimate from current usage.
        for table,col in (("training_checkpoint_store","identity"),
                          ("training_resume_bindings","payload"),
                          ("training_resume_claim_receipts","payload")):
            if db.execute("SELECT 1 FROM "+table+" WHERE length("+col+")>? LIMIT 1",(CP_BASE_ROW_MAX,)).fetchone():
                deny("STORAGE_HOLD")
        static=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
            (SELECT name FROM sqlite_master WHERE tbl_name IN
            ('training_checkpoint_store','training_checkpoint_pins','training_resume_bindings','training_resume_claim_receipts'))""").fetchone()[0]
        tickets=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
            (SELECT name FROM sqlite_master WHERE tbl_name IN
            ('training_checkpoints','training_storage_charges','training_checkpoint_receipts','training_checkpoint_heads'))""").fetchone()[0]
        free=db.execute("PRAGMA freelist_count").fetchone()[0]*4096
        if (not _int(static) or not _int(tickets) or not _int(free)
                or static>(CP_STATIC_PAGES-CP_TICKET_ROOT_PAGES)*4096
                or not CP_TICKET_ROOT_PAGES*4096<=tickets<=(CP_TICKET_ROOT_PAGES+count*CP_TICKET_PAGES)*4096
                or 4*(CP_TICKET_FUTURE_PAGES+CP_TICKET_REWRITE_PAGES)*4096>CP_METADATA_BYTES
                or 4*CP_TICKET_PAGES*4096>CP_METADATA_BYTES):
            deny("STORAGE_HOLD")
        base_fixed=4*CP_STATIC_PAGES*4096+CP_ROOT_BYTES+2*1024*1024+CP_STATE_MAX+CP_ALLOCATION_BYTES
        if base_fixed>CP_ONLY_BASE_BYTES:deny("STORAGE_HOLD")
        # All actual freelist pages are charged once: CP base slack first,
        # then the precharged retained CP-ticket arena. No SR borrowing.
        # Reserve ALL future live metadata even when few receipts exist;
        # use the larger actual footprint if wider than the proof bound.
        free_charge=4*free
        ticket_free=max(0,free_charge-(CP_ONLY_BASE_BYTES-base_fixed))
        ticket_live=4*max(tickets-CP_TICKET_ROOT_PAGES*4096,
                          count*CP_TICKET_FUTURE_PAGES*4096)
        if ticket_live+ticket_free>count*CP_METADATA_BYTES:
            deny("STORAGE_HOLD")
    except sqlite3.Error as exc:
        raise ContractError("STORAGE_HOLD") from exc
