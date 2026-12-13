"""3D: pure protected-storage protocol review. No disk, network or signing IO.

The independent anchor authority must recompute the 3C transition, persist
its intent with CAS, and supply a fresh independently trusted latest head.
Local files, a backup and signatures alone cannot supply that latest head.
A pending intent survives a rollback of the data disk. Recovery never
commits, clears HOLD, deletes evidence, or authorizes execution/release.
"""
from dataclasses import dataclass, replace
from enum import Enum

from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l

ZERO = l.ZERO
INTENT_DOMAIN = b"arena-light-store-intent-v1\x00"
HEAD_DOMAIN = b"arena-light-store-head-v1\x00"
VIEW_DOMAIN = b"arena-light-store-view-v1\x00"
MAX_DELTA_BYTES = c.EVIDENCE_BYTES
STORE_PATH = "/data/evidence/ai-chess-arena/light-development"
NS = v.NS


class Recovery(str, Enum):
    FREEZE = "freeze"
    PENDING_INCOMPLETE = "pending-incomplete"
    PENDING_VERIFIED = "pending-verified"
    HOLD_REQUIRED = "hold-required"
    HOLD_LATCHED = "hold-latched"
    STABLE_READBACK = "stable-readback"
    COMMITTED_READBACK = "committed-readback"


class State(str, Enum):
    ABSENT = "absent"
    PARTIAL = "partial"
    DURABLE = "durable"


@dataclass(frozen=True)
class StoreIdentity:
    mount: c.MountIdentity
    directory: c.PathIdentity


@dataclass(frozen=True)
class Head:
    store_id: str
    serial: int  # increases on BOTH begin and commit; never reset
    current: l.Anchor
    archive_sha256: str
    archive_bytes: int
    last_intent_sha256: str
    protection_sha256: str
    pending_sha256: str = ZERO


@dataclass(frozen=True)
class Trust:
    # All fields supplied independently of the restored disk and task payload.
    store_id: str
    owner_key_hex: str
    observer_key_hex: str
    storage_key_hex: str
    anchor_key_hex: str
    latest_serial: int
    latest_sha256: str
    read_challenge: str
    boot_id: str
    now_ns: int
    writer_epoch: str  # fresh protected writer identity, rotated on restart
    expected_store: StoreIdentity
    anchor_outside_restore_domain: bool


@dataclass(frozen=True)
class Witness:
    head: Head
    read_challenge: str
    boot_id: str
    observed_ns: int


@dataclass(frozen=True)
class Intent:
    base_head_sha256: str
    proposal_sha256: str
    next_journal: l.Anchor
    archive_sha256: str
    archive_bytes: int
    archive_subject_sha256: str
    boot_id: str
    writer_epoch: str
    issued_ns: int
    deadline_ns: int
    transition_reviewed: bool  # independently recomputed 3C proposal
    budget_qualified: bool  # includes separate journal/staging/archive costs


@dataclass(frozen=True)
class FileFact:
    state: State
    sha256: str
    size: int
    protected_regular: bool
    fsynced_file: bool
    fsynced_directory: bool
    independent_readback: bool


@dataclass(frozen=True)
class View:
    head_sha256: str
    read_challenge: str
    boot_id: str
    observed_ns: int
    store: StoreIdentity
    current_journal: FileFact
    current_archive: FileFact
    staged_journal: FileFact
    staged_archive: FileFact
    exclusive_writer: bool
    complete_visibility: bool
    protected_store: bool
    no_alias_or_fallback: bool
    no_unclassified_objects: bool
    budget_intact: bool
    # Original writer-epoch times, retained in protected staging records.
    # Do not compare these to another boot's monotonic clock.
    archive_durable_ns: int
    journal_started_ns: int
    journal_durable_ns: int


@dataclass(frozen=True)
class Result:
    state: Recovery
    reason: str
    candidate_head: Head | None = None

    @property
    def execution_authorized(self):
        return False

    @property
    def release_authorized(self):
        return False

    @property
    def persisted(self):
        return False


def _hash_ok(h):
    return c._hex(h, 64) and h != ZERO


def _store_ok(store):
    return (type(store) is StoreIdentity and c._mount_valid(store.mount,"/data")
            and c._path_valid(store.directory,STORE_PATH,store.mount,"directory")
            and store.directory.mode == 0o700)


def protection_digest(t):
    return c._digest([1,t.store_id,t.owner_key_hex,t.observer_key_hex,
                      t.storage_key_hex,t.anchor_key_hex,l.digest(t.expected_store)])


def _trust_ok(t):
    if type(t) is not Trust:
        return False
    keys = (t.owner_key_hex, t.observer_key_hex, t.storage_key_hex, t.anchor_key_hex)
    return (c._uuid(t.store_id) and all(_hash_ok(k) for k in keys)
            and len(set(keys)) == 4 and c._uint(t.latest_serial)
            and _hash_ok(t.latest_sha256) and _hash_ok(t.read_challenge)
            and c._uuid(t.boot_id) and c._uuid(t.writer_epoch) and c._uint(t.now_ns, 1)
            and _store_ok(t.expected_store) and t.anchor_outside_restore_domain is True)


def _head_ok(h):
    if (type(h) is not Head or type(h.current) is not l.Anchor
            or not c._uuid(h.store_id) or h.current.store_id != h.store_id
            or not c._uint(h.serial) or not c._uint(h.current.revision)
            or not _hash_ok(h.current.journal_sha256)
            or not _hash_ok(h.protection_sha256)
            or not c._hex(h.pending_sha256, 64)
            or h.serial != 2*h.current.revision + (h.pending_sha256 != ZERO)):
        return False
    if h.current.revision == 0:
        return (h.archive_sha256 == ZERO and h.last_intent_sha256 == ZERO
                and c._uint(h.archive_bytes) and h.archive_bytes == 0)
    return (_hash_ok(h.archive_sha256) and _hash_ok(h.last_intent_sha256)
            and c._uint(h.archive_bytes, 1) and h.archive_bytes <= MAX_DELTA_BYTES)


def _fresh(boot, challenge, observed, t):
    return (boot == t.boot_id and challenge == t.read_challenge
            and c._uint(observed, 1) and 0 <= t.now_ns-observed <= c.POLL_SECONDS*NS)


def _witness_ok(w, sig, t):
    return (_trust_ok(t) and type(w) is Witness and _head_ok(w.head)
            and w.head.store_id == t.store_id and w.head.serial == t.latest_serial
            and w.head.protection_sha256 == protection_digest(t)
            and l.digest(w.head) == t.latest_sha256
            and _fresh(w.boot_id, w.read_challenge, w.observed_ns, t)
            and v._verify(t.anchor_key_hex, sig, HEAD_DOMAIN, v._canonical(w)))


def _fact_ok(f, max_bytes):
    if type(f) is not FileFact or type(f.state) is not State:
        return False
    flags = (f.protected_regular, f.fsynced_file, f.fsynced_directory,
             f.independent_readback)
    if not all(type(x) is bool for x in flags):
        return False
    if f.state is State.ABSENT:
        return f.sha256 == ZERO and c._uint(f.size) and f.size == 0 and not any(flags)
    if f.state is State.PARTIAL:
        return (c._hex(f.sha256, 64) and c._uint(f.size) and f.size <= max_bytes
                and f.protected_regular is True and not all(flags))
    return _hash_ok(f.sha256) and c._uint(f.size, 1) and f.size <= max_bytes and all(flags)


def _matches(f, digest, size):
    return (f.state is State.DURABLE and f.sha256 == digest and f.size == size)


def _view_ok(view, sig, w, t):
    return (type(view) is View and view.head_sha256 == l.digest(w.head)
            and _fresh(view.boot_id, view.read_challenge, view.observed_ns, t)
            and view.observed_ns >= w.observed_ns
            and _store_ok(view.store) and view.store == t.expected_store
            and all(flag is True for flag in (view.exclusive_writer,
                view.complete_visibility, view.protected_store, view.no_alias_or_fallback,
                view.no_unclassified_objects, view.budget_intact))
            and all(_fact_ok(f,limit) for f,limit in
                    ((view.current_journal,l.MAX_JOURNAL_BYTES),
                     (view.staged_journal,l.MAX_JOURNAL_BYTES),
                     (view.current_archive,MAX_DELTA_BYTES),
                     (view.staged_archive,MAX_DELTA_BYTES)))
            and all(c._uint(n) for n in (view.archive_durable_ns,view.journal_started_ns,
                                         view.journal_durable_ns))
            and v._verify(t.storage_key_hex, sig, VIEW_DOMAIN, v._canonical(view)))


def _current_ok(h, journal, view, base_archive):
    if not l._anchor_valid(journal, h.current):
        return False
    if not _matches(view.current_journal, h.current.journal_sha256,
                    len(v._canonical(journal))):
        return False
    if h.current.revision == 0:
        return base_archive is None and view.current_archive.state is State.ABSENT
    return (type(base_archive) is bytes and len(base_archive) == h.archive_bytes
            and v._hash(base_archive) == h.archive_sha256
            and _matches(view.current_archive, h.archive_sha256, h.archive_bytes))


def _subject(j):
    return l.digest(j.active) if j.active is not None else j.last_completed_sha256


def _transition_shape(old, p, current):
    """Defense in depth, NOT a replacement for protected 3C recomputation."""
    if type(p) is not l.Proposal or p.previous != current or p.candidate is None:
        return False
    j = p.candidate
    next_anchor = l.Anchor(old.store_id, old.revision+1, l.digest(j))
    if (not l._anchor_valid(j, next_anchor) or j.previous_sha256 != current.journal_sha256
            or type(p.reasons) is not tuple or any(type(r) is not str for r in p.reasons)):
        return False
    x, y = old.active, j.active
    if x is None:
        return (not p.reasons and y is not None and y.phase is l.Phase.RESERVED
                and j.used == old.used+(y.key,)
                and j.last_completed_sha256 == old.last_completed_sha256)
    if x.phase is l.Phase.HOLD or j.used != old.used:
        return False
    if y is None:
        return (not p.reasons and x.phase is l.Phase.SEALED
                and _hash_ok(j.last_completed_sha256)
                and j.last_completed_sha256 != old.last_completed_sha256)
    if (j.last_completed_sha256 != old.last_completed_sha256
            or any(getattr(x,k) != getattr(y,k) for k in
                ("key","boot_id","pin_sha256","policy_sha256","attempt_sha256",
                 "reserved_ns","pin_valid_until_ns"))):
        return False
    if y.phase is l.Phase.HOLD:
        return (bool(p.reasons) and y.held_from is x.phase
                and y == replace(x, phase=l.Phase.HOLD, held_from=x.phase,
                                 hold_reason=y.hold_reason))
    edges = {
        l.Phase.RESERVED: (l.Phase.PREFLIGHT,),
        l.Phase.PREFLIGHT: (l.Phase.SANDBOX,),
        l.Phase.SANDBOX: (l.Phase.RUNNING,),
        l.Phase.RUNNING: (l.Phase.RUNNING,l.Phase.STOPPING),
        l.Phase.STOPPING: (l.Phase.STOPPING,l.Phase.QUIESCENT),
        l.Phase.QUIESCENT: (l.Phase.SEALED,),
    }
    return (not p.reasons and y.phase in edges.get(x.phase, ())
            and y.sequence == x.sequence+1 and y.prefix_sha256 != x.prefix_sha256
            and y.signed_bytes > x.signed_bytes)


def _intent_ok(h, old, p, archive, intent, signature, t):
    if (type(intent) is not Intent or type(archive) is not bytes
            or not 1 <= len(archive) <= MAX_DELTA_BYTES
            or not _transition_shape(old,p,h.current)):
        return False
    # The pending head is the exact stable head with serial +1 and intent set.
    # No local evidence can invent a different base or replace the intent.
    base = replace(h,serial=h.serial-1,pending_sha256=ZERO) if h.pending_sha256 != ZERO else h
    return (intent.base_head_sha256 == l.digest(base)
            and intent.proposal_sha256 == l.digest(p)
            and type(intent.next_journal) is l.Anchor
            and c._uint(intent.next_journal.revision,1)
            and intent.next_journal == l.Anchor(h.store_id,old.revision+1,l.digest(p.candidate))
            and intent.archive_sha256 == v._hash(archive)
            and c._uint(intent.archive_bytes,1) and intent.archive_bytes == len(archive)
            and intent.archive_subject_sha256 == _subject(p.candidate)
            and c._uuid(intent.boot_id) and c._uuid(intent.writer_epoch)
            and c._uint(intent.issued_ns,1) and c._uint(intent.deadline_ns,1)
            and 0 < intent.deadline_ns-intent.issued_ns <= c.POLL_SECONDS*NS
            and intent.transition_reviewed is True and intent.budget_qualified is True
            and (h.pending_sha256 == ZERO or h.pending_sha256 == l.digest(intent))
            and v._verify(t.anchor_key_hex,signature,INTENT_DOMAIN,v._canonical(intent)))


def _stage_order_ok(view,intent):
    a,j=view.staged_archive,view.staged_journal
    ad,js,jd=view.archive_durable_ns,view.journal_started_ns,view.journal_durable_ns
    if a.state is State.DURABLE:
        if not intent.issued_ns <= ad <= intent.deadline_ns:
            return False
    elif ad != 0:
        return False
    if j.state is State.ABSENT:
        return js == jd == 0
    if (a.state is not State.DURABLE or not ad < js <= intent.deadline_ns):
        return False
    if j.state is State.DURABLE:
        return js <= jd <= intent.deadline_ns
    return jd == 0


def _no_staging(view):
    return (view.staged_archive.state is State.ABSENT
            and view.staged_journal.state is State.ABSENT
            and view.archive_durable_ns == view.journal_started_ns == view.journal_durable_ns == 0)


def _staged_exact(view, intent, candidate):
    return (_matches(view.staged_journal,intent.next_journal.journal_sha256,
                     len(v._canonical(candidate)))
            and _matches(view.staged_archive,intent.archive_sha256,intent.archive_bytes))


def _continuation(intent,t):
    # External epoch must rotate on restart or uncertainty. This is a
    # declared trusted context, NOT proof of a real live lease.
    return (intent.boot_id == t.boot_id and intent.writer_epoch == t.writer_epoch
            and intent.issued_ns <= t.now_ns <= intent.deadline_ns)


def _read_ok(w, ws, t, view, vs, old, base_archive):
    return (_witness_ok(w,ws,t) and _view_ok(view,vs,w,t)
            and _current_ok(w.head,old,view,base_archive))


def begin(w, ws, t, view, vs, old, proposal, archive, intent, intent_sig, *, base_archive=None):
    """Propose independent pending-anchor CAS BEFORE local writes."""
    try:
        if (not _read_ok(w,ws,t,view,vs,old,base_archive) or w.head.pending_sha256 != ZERO
                or not _no_staging(view)
                or not _intent_ok(w.head,old,proposal,archive,intent,intent_sig,t)
                or not _continuation(intent,t)):
            return Result(Recovery.FREEZE,"invalid-begin")
        return Result(Recovery.PENDING_INCOMPLETE,"propose-pending-cas",
                      replace(w.head,serial=w.head.serial+1,pending_sha256=l.digest(intent)))
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Result(Recovery.FREEZE,"malformed-begin")


def commit(w, ws, t, view, vs, old, proposal, archive, intent, intent_sig, *, base_archive=None):
    """Normal uninterrupted transaction only; never use as a recovery action.

    Protected caller must separately establish live exclusive ownership of the
    transaction (no restart/uncertain CAS), then CAS the independently current
    pending anchor. This pure function cannot establish that runtime fact.
    """
    try:
        if (not _read_ok(w,ws,t,view,vs,old,base_archive) or w.head.pending_sha256 == ZERO
                or not _intent_ok(w.head,old,proposal,archive,intent,intent_sig,t)
                or not _staged_exact(view,intent,proposal.candidate)
                or not _stage_order_ok(view,intent)
                or view.journal_durable_ns > view.observed_ns
                or not _continuation(intent,t)):
            return Result(Recovery.FREEZE,"invalid-commit")
        return Result(Recovery.PENDING_VERIFIED,"propose-final-cas",
                      Head(w.head.store_id,w.head.serial+1,intent.next_journal,
                           intent.archive_sha256,intent.archive_bytes,l.digest(intent),w.head.protection_sha256))
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Result(Recovery.FREEZE,"malformed-commit")


def recover(w, ws, t, view, vs, old, *, proposal=None, archive=None,
            intent=None,intent_sig=None,base_archive=None):
    """Classify a crash cut, never return a writable head or clear a slot."""
    try:
        if not _read_ok(w,ws,t,view,vs,old,base_archive):
            return Result(Recovery.FREEZE,"unknown-or-rolled-back-readback")
        h=w.head
        if h.pending_sha256 != ZERO:
            if not _intent_ok(h,old,proposal,archive,intent,intent_sig,t):
                return Result(Recovery.FREEZE,"pending-intent-missing-or-changed")
            # Archive must be durable first. Even a complete prepared pair
            # remains pending after a crash, never automatically committed.
            a,j=view.staged_archive,view.staged_journal
            if (j.state is not State.ABSENT
                    and not _matches(a,intent.archive_sha256,intent.archive_bytes)):
                return Result(Recovery.FREEZE,"journal-before-durable-archive")
            if (a.state is State.DURABLE and not _matches(a,intent.archive_sha256,intent.archive_bytes)):
                return Result(Recovery.FREEZE,"staged-archive-mismatch")
            if (j.state is State.DURABLE and not _matches(j,intent.next_journal.journal_sha256,
                                                            len(v._canonical(proposal.candidate)))):
                return Result(Recovery.FREEZE,"staged-journal-mismatch")
            if not _stage_order_ok(view,intent):
                return Result(Recovery.FREEZE,"unproved-stage-order")
            if _staged_exact(view,intent,proposal.candidate):
                return Result(Recovery.PENDING_VERIFIED,"manual-reconciliation-required")
            return Result(Recovery.PENDING_INCOMPLETE,"pending-preserved-no-retry")
        if (not _no_staging(view)
                or any(x is not None for x in (proposal,archive,intent,intent_sig))):
            return Result(Recovery.FREEZE,"unclassified-staging")
        if old.active is not None:
            if old.active.phase is l.Phase.HOLD:
                return Result(Recovery.HOLD_LATCHED,"durable-hold-readback")
            return Result(Recovery.HOLD_REQUIRED,"restart-active-attempt")
        return Result(Recovery.STABLE_READBACK,"exact-committed-head-readback")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Result(Recovery.FREEZE,"malformed-recovery")

def confirm_transition(w,ws,t,view,vs,pending,old,proposal,archive,intent,intent_sig,
                       receipt,receipt_sig):
    """Review final independently anchored readback and original 3C receipt.

    A lost acknowledgement can be inspected later, not re-issued as a new
    operation. For restart disposition separately call recover; even this
    successful review conveys no launch or release authority.
    """
    try:
        if (not _head_ok(pending) or pending.pending_sha256 == ZERO
                or not _witness_ok(w,ws,t) or not _view_ok(view,vs,w,t)
                or not l._anchor_valid(old,pending.current)
                or not _intent_ok(pending,old,proposal,archive,intent,intent_sig,t)):
            return Result(Recovery.FREEZE,"invalid-confirmation")
        expected=Head(pending.store_id,pending.serial+1,intent.next_journal,
                      intent.archive_sha256,intent.archive_bytes,l.digest(intent),pending.protection_sha256)
        if (w.head != expected or not _current_ok(w.head,proposal.candidate,view,archive)
                or not _no_staging(view)
                or not l.confirm(proposal,receipt,receipt_sig,storage_key_hex=t.storage_key_hex,
                                 current_anchor=w.head.current)):
            return Result(Recovery.FREEZE,"receipt-or-final-readback-mismatch")
        return Result(Recovery.COMMITTED_READBACK,"exact-anchored-receipt")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Result(Recovery.FREEZE,"malformed-confirmation")
