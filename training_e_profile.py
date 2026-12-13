"""Group-E schema-10 foundation. No E grant, transfer or resume writer."""
from dataclasses import dataclass, field
import json
from training_backend import ContractError, _id, _int
import training_shared_resources as sr

SCHEMA = 10
STATIC_SLOTS = 4
STATIC_LOGICAL = 512 * 1024
SCHEMA_RESERVE = 65536
DOMAIN_ROOTS = 2 * 4096
DOMAIN_LOGICAL = 128 * 1024
SLOT_BYTES = 512 * 1024
INTERRUPTED_SUCCESSORS = 4
DOMAINS = frozenset(("baseline", "stop", "recovery", "resume", "journal-completion", "terminal"))

@dataclass(frozen=True)
class EProfile:
    # Exactly one pinned independent P-256 producer per canonical resource.
    producers: tuple = field(repr=False)

def deny(code="E_PROFILE_HOLD"):
    raise ContractError(code)

def normalize(profile, aliases, identities, d_profile, other_keys=(), other_names=()):
    if profile is None:
        return None
    if type(profile) is not EProfile or d_profile is None or not identities:
        deny("E_PROFILE_CONFIGURATION")
    resources = sorted({r[2] for r in sr.alias_rows(aliases)})
    if type(profile.producers) is not tuple or not resources or len(profile.producers) != len(resources):
        deny("E_PROFILE_CONFIGURATION")
    keys = set(other_keys) | {v[1] for v in identities.values()} | {p[2] for p in d_profile.producers}
    names = set(other_names) | {p[1] for p in d_profile.producers}
    from remote_worker_stop_observer import load_observer_key
    for p in profile.producers:
        if type(p) is not tuple or len(p) != 3:
            deny("E_PROFILE_CONFIGURATION")
        r, name, key = p
        if not _id(r) or not _id(name) or type(key) is not bytes or key in keys or name in names:
            deny("E_PROFILE_CONFIGURATION")
        try:
            load_observer_key(key)
        except (ValueError, TypeError) as exc:
            raise ContractError("E_PROFILE_CONFIGURATION") from exc
        keys.add(key); names.add(name)
    if [p[0] for p in profile.producers] != resources:
        deny("E_PROFILE_CONFIGURATION")
    return EProfile(profile.producers)

def pin(profile):
    return sr.hashed(sr.canonical([(r,p,sr.hashed(k)) for r,p,k in profile.producers]))

def selected(db):
    return db.execute("PRAGMA user_version").fetchone() == (SCHEMA,)

def _verify_signature(profile, resource, producer, domain, body, signature):
    """Bounded cryptographic primitive, NOT a proof/authorization validator."""
    if (type(profile) is not EProfile or type(domain) is not str or domain not in DOMAINS
            or type(body) is not bytes or not 1 <= len(body) <= 4092
            or type(signature) is not bytes or not 8 <= len(signature) <= 72):
        deny("E_PROOF_HOLD")
    try:
        v = json.loads(body)
        if type(v) is not dict or sr.canonical(v) != body:
            deny("E_PROOF_HOLD")
        keys = [k for r,p,k in profile.producers if (r,p) == (resource,producer)]
        if len(keys) != 1:
            deny("E_PROOF_HOLD")
        from remote_worker_stop_observer import verify_observation
        verify_observation(keys[0], b"arena-e-" + domain.encode("ascii") + b"-v1\x00" + body, signature)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ContractError("E_PROOF_HOLD") from exc

def check_inactive(db):
    """This slice cannot accept any E history, baseline or generic UPDATE."""
    if (db.execute("SELECT 1 FROM e_history LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM e_baseline LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM execution_resource_claims WHERE kind='UPDATE' LIMIT 1").fetchone()):
        deny("E_ADAPTER_NOT_QUALIFIED")

def weighted(n, i, d, e=0, reserved=0):
    """Retained charges, including unmaterialized successors; no admission."""
    if (not all(_int(x,0,64) for x in (n,i,d,e,reserved))
            or i+d+e > n or reserved % 2):
        deny("E_STORAGE_HOLD")
    total = n+i+d+e+8+reserved
    if total > 64:
        deny("INFERENCE_STORAGE_HOLD")
    return total

@dataclass(frozen=True)
class ReservationPlan:
    weighted_slots: int
    generation_hi_after_cycle: int
    local_bytes: int
    tournament_bytes: int
    committed_events: int
    live_allowed: bool = False

def plan_interrupted(*, n, i, d, e, reserved, generation_hi,
                     local_used, tournament_used, committed_events,
                     local_reserved=0, tournament_reserved=0, events_reserved=0):
    """Prospective sizing only. Caller must independently qualify all inputs.
    Reserve initial pair + five future success pairs + contingency pair.
    No token, durable write, role check, or execution authority.
    """
    import training_local_resources as lr
    import training_tournament_chain as tc
    weighted(n,i,d,e,reserved)
    if not _int(generation_hi,0,lr.MAX_GRANTS-3):
        deny("E_GENERATION_RESERVE")
    if not all(_int(x,0,cap) for x,cap in (
            (local_used,lr.JOURNAL_LIMIT),(local_reserved,lr.JOURNAL_LIMIT),
            (tournament_used,tc.CAP),(tournament_reserved,tc.CAP),
            (committed_events,96),(events_reserved,96))):
        deny("E_JOURNAL_RESERVE")
    w = weighted(n+1,i+1,d,e,reserved+INTERRUPTED_SUCCESSORS)
    local = 7*2*lr.RECORD_MAX
    tournament = 7*2*tc.RECORD_MAX
    if (local_used+local_reserved+local>lr.JOURNAL_LIMIT
            or tournament_used+tournament_reserved+tournament>tc.CAP
            or committed_events+events_reserved+6>96):
        deny("E_JOURNAL_RESERVE")
    return ReservationPlan(w,generation_hi+3,local,tournament,6)

def remaining_pairs(successes, *, local_used, tournament_used,
                    local_reserved=0,tournament_reserved=0):
    """Prospective byte reservation after each qualified event, not an ACK."""
    import training_local_resources as lr
    import training_tournament_chain as tc
    if not _int(successes,0,5) or not all(_int(x,0,cap) for x,cap in (
            (local_used,lr.JOURNAL_LIMIT),(local_reserved,lr.JOURNAL_LIMIT),
            (tournament_used,tc.CAP),(tournament_reserved,tc.CAP))):
        deny("E_JOURNAL_RESERVE")
    pairs=successes+1 if successes else 0
    local=pairs*2*lr.RECORD_MAX; tournament=pairs*2*tc.RECORD_MAX
    if (local_used+local_reserved+local>lr.JOURNAL_LIMIT
            or tournament_used+tournament_reserved+tournament>tc.CAP):
        deny("E_JOURNAL_RESERVE")
    return local,tournament

def _pages(db, table):
    v=db.execute("SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN (SELECT name FROM sqlite_master WHERE tbl_name=?)",(table,)).fetchone()[0]
    if not _int(v) or v%4096:
        deny("E_STORAGE_HOLD")
    return v

def static_budget(db):
    from training_lifecycle import _D_SCHEMA_PAGES
    schema=db.execute("SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name='sqlite_schema'").fetchone()[0]
    if not _int(schema,0,_D_SCHEMA_PAGES+SCHEMA_RESERVE):
        deny("E_STORAGE_HOLD")
    if not _int(db.execute("SELECT count(*) FROM e_baseline").fetchone()[0],0,8):
        deny("E_STORAGE_HOLD")
    used=_pages(db,"e_baseline")+DOMAIN_ROOTS+SCHEMA_RESERVE
    if used>STATIC_LOGICAL:
        deny("E_STORAGE_HOLD")
    return used

def domain_budget(db, funded_rows):
    """Page bounds for fixed side rows; future charge can fund one row.
    The active graph must separately prove every funding relationship.
    """
    n=db.execute("SELECT count(*) FROM e_history").fetchone()[0]
    p=_pages(db,"e_history")
    if not _int(funded_rows,0,28) or not _int(n,0,funded_rows) or not DOMAIN_ROOTS<=p<=DOMAIN_ROOTS+DOMAIN_LOGICAL*funded_rows:
        deny("E_STORAGE_HOLD")
    return p-DOMAIN_ROOTS


DDL="""CREATE TABLE e_history(
resource_id TEXT NOT NULL REFERENCES training_resources,
source_generation INTEGER NOT NULL CHECK(source_generation BETWEEN 1 AND 8),
tournament_id INTEGER,subtype TEXT NOT NULL CHECK(subtype IN ('INTERRUPTED','IDLE_UPDATE','JOURNAL_INIT')),
intent BLOB NOT NULL CHECK(length(intent)=4096),stop_proof BLOB NOT NULL CHECK(length(stop_proof)=4096),
recovery BLOB NOT NULL CHECK(length(recovery)=4096),resume BLOB NOT NULL CHECK(length(resume)=4096),
transfer_in BLOB NOT NULL CHECK(length(transfer_in)=3072),transfer_out BLOB NOT NULL CHECK(length(transfer_out)=3072),
CHECK((subtype='INTERRUPTED')=(tournament_id IS NOT NULL)),PRIMARY KEY(resource_id,source_generation));
CREATE TABLE e_baseline(resource_id TEXT PRIMARY KEY NOT NULL REFERENCES training_resources,approval BLOB NOT NULL CHECK(length(approval)=1536));"""

def fence(expr):
    return f"EXISTS(SELECT 1 FROM e_history h WHERE h.resource_id={expr} AND h.subtype='JOURNAL_INIT' AND h.transfer_out=zeroblob(3072))"

def changed(*cols):return "("+" OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in cols)+")"

def static_rules():
    alias=lambda prefix:f"(SELECT resource_id FROM execution_resource_aliases WHERE namespace={prefix}.namespace AND worker_id={prefix}.worker_id)"
    own_journal="(OLD.subtype='JOURNAL_INIT' AND NEW.subtype=OLD.subtype AND NEW.resource_id=OLD.resource_id AND NEW.source_generation=OLD.source_generation AND NEW.tournament_id IS OLD.tournament_id AND NEW.intent IS OLD.intent AND NEW.stop_proof IS OLD.stop_proof AND NEW.resume IS OLD.resume AND NEW.transfer_in IS OLD.transfer_in AND ((OLD.recovery=zeroblob(4096) AND NEW.recovery!=OLD.recovery AND NEW.transfer_out IS OLD.transfer_out) OR (OLD.transfer_out=zeroblob(3072) AND NEW.transfer_out!=OLD.transfer_out AND NEW.recovery IS OLD.recovery)))"
    oldnew="("+fence("NEW.resource_id")+" OR "+fence("OLD.resource_id")+")"
    # Same E-history table carries three logical projections. Own
    # journal-init's immutable completion/terminal slot updates are separate.
    rules=[]
    safety=f"""NOT(NEW.resource_id=OLD.resource_id AND NEW.kind=OLD.kind AND NEW.owner_id=OLD.owner_id AND NEW.generation=OLD.generation AND NEW.lease_id=OLD.lease_id AND NEW.state_rev=OLD.state_rev+1 AND ((OLD.state='DISPATCH_PENDING' AND NEW.state IN ('UNKNOWN','STOPPING')) OR (OLD.state='UNKNOWN' AND NEW.state='STOPPING')))"""
    rules.append(("safety","execution_resource_claims",fence("NEW.resource_id"),f"{oldnew} AND {safety}"))
    for name,cols in (("update_hold",("intent","recovery","transfer_in")),("pause",("intent","stop_proof")),("resume",("intent","resume","transfer_out"))):
        rules.append((name,"e_history",fence("NEW.resource_id"),f"{oldnew} AND NOT {own_journal} AND {changed('resource_id','source_generation','subtype','tournament_id',*cols)}"))
    for name,table in (("idle_recovery","d_idle"),("inference_assignment","execution_inference_jobs"),("maintenance","d_history")):
        rules.append((name,table,fence("NEW.resource_id"),oldnew))
    rules.append(("capability","execution_inference_readiness",fence(alias("NEW")),f"({fence(alias('NEW'))} OR {fence(alias('OLD'))})"))
    return [(f"e_guard_{name}_{op.lower()}",f"CREATE TRIGGER e_guard_{name}_{op.lower()} BEFORE {op} ON {table} WHEN {pred} BEGIN SELECT RAISE(ABORT,'E_JOURNAL_INIT_FENCED:{name}'); END") for name,table,i,u in rules for op,pred in (("INSERT",i),("UPDATE",u))]

STATIC_TRIGGERS=tuple(static_rules())
TABLE_DDL=DDL
DDL += '\n' + ';\n'.join(sql for _,sql in STATIC_TRIGGERS) + ';\n'
