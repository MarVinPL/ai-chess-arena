"""3H: additive, pure dual-clock and pending-CAS evidence review.

No legacy Witness is fabricated, no clock sampled, no network/IO, no
signing or execution authority. Trust, qualified clock intervals and
request uniqueness must come from independent protected contexts.
"""
from dataclasses import dataclass

from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d

# Legacy 3A–3D domains are unchanged. These new bodies are versioned
# separately from the design-only 3G envelope, never accepted as v1 bodies.
REMOTE_DOMAIN = b"arena-light-wire-remote-head-v2\x00"
LOCAL_DOMAIN = b"arena-light-wire-local-readback-v2\x00"
PENDING_DOMAIN = b"arena-light-wire-pending-v2\x00"
STAGE_DOMAIN = b"arena-light-wire-stage-v2\x00"
ZERO = d.ZERO
MAX_U64 = 2**64-1
WINDOW_NS = c.POLL_SECONDS*v.NS
WINDOW_MS = c.POLL_SECONDS*1000


@dataclass(frozen=True)
class Request:
    store_id: str
    request_id: str
    request_sha256: str  # exact authenticated 3G request body
    read_challenge: str
    boot_id: str
    writer_epoch: str
    method: str
    expected_serial: int
    expected_head_sha256: str


@dataclass(frozen=True)
class RemoteHead:
    request: Request
    head: d.Head
    clock_epoch: str
    observed_remote_ms: int
    expires_remote_ms: int
    pending_receipt_sha256: str


@dataclass(frozen=True)
class LocalReadback:
    remote_sha256: str
    request: Request
    sent_ns: int
    received_ns: int
    verified_ns: int
    tls_peer_verified: bool
    protected_reader: bool


@dataclass(frozen=True)
class ReadContext:
    trust: d.Trust  # independently qualified latest head, not response-derived
    expected_request: Request
    expected_remote_epoch: str
    remote_floor_ms: int
    challenge_unused: bool
    uninterrupted_reader: bool
    accepted_readback_sha256: str = ZERO  # protected one-use acceptance ledger
    accepted_pending_sha256: str = ZERO  # only after full pending review


@dataclass(frozen=True)
class RemoteClock:
    # Independent REMOTE context at CAS, never supplied by VPS request.
    epoch: str
    lower_ms: int
    upper_ms: int
    monotonic_floor_ms: int
    qualified: bool
    current_serial: int
    current_head_sha256: str


@dataclass(frozen=True)
class PendingReceipt:
    begin_request: Request
    previous_head_sha256: str
    pending_head_sha256: str
    pending_serial: int
    intent_sha256: str
    clock_epoch: str
    committed_remote_ms: int
    deadline_remote_ms: int
    cas_readback_confirmed: bool


@dataclass(frozen=True)
class StageReceipt:
    store_id: str
    boot_id: str
    writer_epoch: str
    pending_receipt_sha256: str
    pending_serial: int
    intent_sha256: str
    accepted_readback_sha256: str
    pending_readback_ns: int
    archive_started_ns: int
    archive_durable_ns: int
    journal_started_ns: int
    journal_durable_ns: int
    staged_archive_sha256: str
    staged_archive_bytes: int
    staged_journal_sha256: str
    staged_journal_bytes: int


@dataclass(frozen=True)
class Review:
    accepted: bool
    reason: str

    @property
    def execution_authorized(self):
        return False

    @property
    def release_authorized(self):
        return False

    @property
    def persisted(self):
        return False


def _u(value, minimum=0):
    return c._uint(value,minimum) and value <= MAX_U64


def _signed(key, sig, domain, body):
    return v._verify(key,sig,domain,v._canonical(body))


def _request_ok(q):
    return (type(q) is Request and all(c._uuid(x) for x in
            (q.store_id,q.request_id,q.boot_id,q.writer_epoch))
            and all(d._hash_ok(x) for x in
            (q.request_sha256,q.read_challenge,q.expected_head_sha256))
            and type(q.method) is str and q.method in ("read","begin","commit")
            and _u(q.expected_serial))


def _remote_ok(remote, ctx):
    t=ctx.trust
    return (type(remote) is RemoteHead and _request_ok(remote.request)
            and _request_ok(ctx.expected_request)
            and remote.request == ctx.expected_request
            and remote.request.method == "read"
            and remote.request.store_id == t.store_id
            and remote.request.boot_id == t.boot_id
            and remote.request.writer_epoch == t.writer_epoch
            and remote.request.read_challenge == t.read_challenge
            and d._head_ok(remote.head)
            and remote.head.store_id == t.store_id
            and _u(remote.head.serial)
            and remote.head.serial == t.latest_serial
            and l.digest(remote.head) == t.latest_sha256
            and remote.head.protection_sha256 == d.protection_digest(t)
            and remote.head.serial >= remote.request.expected_serial
            and (remote.head.serial != remote.request.expected_serial
                 or l.digest(remote.head) == remote.request.expected_head_sha256)
            and c._uuid(remote.clock_epoch)
            and remote.clock_epoch == ctx.expected_remote_epoch
            and _u(ctx.remote_floor_ms)
            and _u(remote.observed_remote_ms,1)
            and _u(remote.expires_remote_ms,1)
            and ctx.remote_floor_ms <= remote.observed_remote_ms
            and 0 < remote.expires_remote_ms-remote.observed_remote_ms <= WINDOW_MS
            and c._hex(remote.pending_receipt_sha256,64)
            and ((remote.head.pending_sha256 == ZERO
                  and remote.pending_receipt_sha256 == ZERO)
                 or (remote.head.pending_sha256 != ZERO
                     and d._hash_ok(remote.pending_receipt_sha256))))


def _review_read(remote, remote_sig, local, local_sig, ctx, *, continuation):
    """Common checks; continuation revalidates the already consumed read."""
    try:
        if (type(ctx) is not ReadContext or not d._trust_ok(ctx.trust)
                or not _u(ctx.trust.now_ns,1)
                or ctx.challenge_unused is not (not continuation)
                or (ctx.accepted_readback_sha256 !=
                    (l.digest(local) if continuation else ZERO))
                or (not d._hash_ok(ctx.accepted_pending_sha256) if continuation
                    else ctx.accepted_pending_sha256 != ZERO)
                or ctx.uninterrupted_reader is not True
                or not _remote_ok(remote,ctx)
                or not _signed(ctx.trust.anchor_key_hex,remote_sig,REMOTE_DOMAIN,remote)
                or type(local) is not LocalReadback
                or local.remote_sha256 != l.digest(remote)
                or not _request_ok(local.request) or local.request != remote.request
                or local.tls_peer_verified is not True
                or local.protected_reader is not True
                or not all(_u(x,1) for x in
                           (local.sent_ns,local.received_ns,local.verified_ns))
                or not local.sent_ns < local.received_ns <= local.verified_ns <= ctx.trust.now_ns
                or ctx.trust.now_ns-local.sent_ns > WINDOW_NS
                or ctx.trust.now_ns-local.sent_ns >
                   (remote.expires_remote_ms-remote.observed_remote_ms)*10**6
                or not _signed(ctx.trust.storage_key_hex,local_sig,LOCAL_DOMAIN,local)):
            return Review(False,"HOLD:unqualified-readback")
        return Review(True,"bounded-signed-readback")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Review(False,"HOLD:malformed-readback")


def review_read(remote, remote_sig, local, local_sig, ctx):
    """Fresh initial read; requires unconsumed request/challenge.

    Successful review does not consume it; the protected acceptance ledger
    must atomically consume and pin the exact local digest before staging.
    """
    return _review_read(remote,remote_sig,local,local_sig,ctx,continuation=False)


def _remote_window(clock, remote, pending):
    """At remote CAS: require qualified interval, same epoch, no regression.

    Never convert VPS boot time into remote milliseconds. A new clock
    epoch/restart or uncertainty cannot make an old pending intent usable.
    """
    return (type(remote) is RemoteHead and type(pending) is PendingReceipt
            and type(clock) is RemoteClock and clock.qualified is True
            and c._uuid(clock.epoch)
            and clock.epoch == remote.clock_epoch == pending.clock_epoch
            and _u(clock.current_serial) and clock.current_serial == remote.head.serial
            and clock.current_head_sha256 == l.digest(remote.head)
            and all(_u(x,1) for x in (clock.lower_ms,clock.upper_ms,
                                     clock.monotonic_floor_ms))
            and clock.lower_ms >= max(clock.monotonic_floor_ms,remote.observed_remote_ms,
                                       pending.committed_remote_ms)
            and clock.lower_ms <= clock.upper_ms
            and clock.upper_ms <= min(remote.expires_remote_ms,pending.deadline_remote_ms))


def _pending_ok(receipt, sig, expected_begin, remote, intent, t):
    h=remote.head
    return (type(receipt) is PendingReceipt and _request_ok(expected_begin)
            and expected_begin.method == "begin"
            and _request_ok(receipt.begin_request) and receipt.begin_request == expected_begin
            and expected_begin.store_id == t.store_id
            and expected_begin.boot_id == t.boot_id
            and expected_begin.writer_epoch == t.writer_epoch
            and expected_begin.request_id != remote.request.request_id
            and expected_begin.read_challenge != remote.request.read_challenge
            and h.pending_sha256 != ZERO
            and remote.request.expected_serial == h.serial
            and remote.request.expected_head_sha256 == l.digest(h)
            and _u(receipt.pending_serial,1)
            and receipt.pending_serial == h.serial == expected_begin.expected_serial+1
            and receipt.previous_head_sha256 == intent.base_head_sha256
            and receipt.previous_head_sha256 == expected_begin.expected_head_sha256
            and receipt.pending_head_sha256 == l.digest(h)
            and receipt.intent_sha256 == h.pending_sha256 == l.digest(intent)
            and remote.pending_receipt_sha256 == l.digest(receipt)
            and receipt.clock_epoch == remote.clock_epoch
            and _u(receipt.committed_remote_ms,1) and _u(receipt.deadline_remote_ms,1)
            and 0 < receipt.deadline_remote_ms-receipt.committed_remote_ms <= WINDOW_MS
            and receipt.committed_remote_ms <= remote.observed_remote_ms
            <= receipt.deadline_remote_ms
            and remote.expires_remote_ms <= receipt.deadline_remote_ms
            and receipt.cas_readback_confirmed is True
            and _signed(t.anchor_key_hex,sig,PENDING_DOMAIN,receipt))


def review_pending_read(remote, remote_sig, local, local_sig, ctx,
                        pending, pending_sig, expected_begin,
                        old, proposal, archive, intent, intent_sig):
    """Pre-staging gate: authenticate pending CAS and exact intent BEFORE IO.

    The caller must atomically consume the challenge and record the exact
    local and pending digests from this successful review in a protected
    acceptance ledger. No acceptance, IO or mutation occurs here.
    """
    try:
        if not review_read(remote,remote_sig,local,local_sig,ctx).accepted:
            return Review(False,"HOLD:unqualified-pending-read")
        t,h=ctx.trust,remote.head
        if (type(intent) is not d.Intent or not _u(intent.issued_ns,1)
                or not _u(intent.deadline_ns,1) or not d._continuation(intent,t)
                or not intent.issued_ns <= local.sent_ns
                or not d._intent_ok(h,old,proposal,archive,intent,intent_sig,t)
                or not _pending_ok(pending,pending_sig,expected_begin,remote,intent,t)):
            return Review(False,"HOLD:unproved-pending-intent")
        return Review(True,"pending-prestage-source-review")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Review(False,"HOLD:malformed-pending-read")


def _view_ok(view,sig,remote,local,t):
    # Equivalent 3D fact checks without constructing a fake v1 Witness.
    return (type(view) is d.View and view.head_sha256 == l.digest(remote.head)
            and d._fresh(view.boot_id,view.read_challenge,view.observed_ns,t)
            and view.observed_ns >= local.verified_ns
            and d._store_ok(view.store) and view.store == t.expected_store
            and all(flag is True for flag in (view.exclusive_writer,
                view.complete_visibility,view.protected_store,view.no_alias_or_fallback,
                view.no_unclassified_objects,view.budget_intact))
            and all(d._fact_ok(f,limit) for f,limit in
                    ((view.current_journal,l.MAX_JOURNAL_BYTES),
                     (view.staged_journal,l.MAX_JOURNAL_BYTES),
                     (view.current_archive,d.MAX_DELTA_BYTES),
                     (view.staged_archive,d.MAX_DELTA_BYTES)))
            and all(_u(x) for x in (view.observed_ns,view.archive_durable_ns,
                                     view.journal_started_ns,view.journal_durable_ns))
            and _signed(t.storage_key_hex,sig,d.VIEW_DOMAIN,view))


def review_pending_commit(remote, remote_sig, local, local_sig, ctx,
                          pending, pending_sig, expected_begin, stage, stage_sig,
                          remote_clock, view, view_sig, old, proposal, archive,
                          intent, intent_sig, *, base_archive=None):
    """Additional E6 gate on exact 3D inputs; no writable head returned.

    Only uninterrupted normal-path review. Never call to reconcile a
    lost acknowledgement or recovered transaction. Independent remote
    reviewer must recompute 3C and recheck pending CAS/time atomically.
    """
    try:
        if not _review_read(remote,remote_sig,local,local_sig,ctx,continuation=True).accepted:
            return Review(False,"HOLD:pending-readback")
        t,h=ctx.trust,remote.head
        if (type(intent) is not d.Intent or not _u(intent.issued_ns,1)
                or not _u(intent.deadline_ns,1) or not d._continuation(intent,t)
                or not d._intent_ok(h,old,proposal,archive,intent,intent_sig,t)
                or not _pending_ok(pending,pending_sig,expected_begin,remote,intent,t)
                or ctx.accepted_pending_sha256 != l.digest(pending)
                or not _remote_window(remote_clock,remote,pending)
                or not _view_ok(view,view_sig,remote,local,t)
                or not d._current_ok(h,old,view,base_archive)
                or not d._staged_exact(view,intent,proposal.candidate)
                or not d._stage_order_ok(view,intent)):
            return Review(False,"HOLD:pending-or-storage-evidence")
        if (type(stage) is not StageReceipt or stage.store_id != t.store_id
                or stage.boot_id != t.boot_id or stage.writer_epoch != t.writer_epoch
                or stage.pending_receipt_sha256 != l.digest(pending)
                or not _u(stage.pending_serial,1) or stage.pending_serial != h.serial
                or stage.intent_sha256 != l.digest(intent)
                or stage.accepted_readback_sha256 != l.digest(local)
                or not all(_u(x,1) for x in
                           (stage.pending_readback_ns,stage.archive_started_ns,
                            stage.archive_durable_ns,stage.journal_started_ns,
                            stage.journal_durable_ns,stage.staged_archive_bytes,
                            stage.staged_journal_bytes))
                or not intent.issued_ns <= local.sent_ns
                or stage.pending_readback_ns != local.verified_ns
                or not stage.pending_readback_ns < stage.archive_started_ns <= stage.archive_durable_ns
                < stage.journal_started_ns <= stage.journal_durable_ns <= view.observed_ns
                <= t.now_ns <= intent.deadline_ns
                or (stage.archive_durable_ns,stage.journal_started_ns,stage.journal_durable_ns)
                != (view.archive_durable_ns,view.journal_started_ns,view.journal_durable_ns)
                or stage.staged_archive_sha256 != intent.archive_sha256
                or stage.staged_archive_bytes != intent.archive_bytes
                or stage.staged_journal_sha256 != intent.next_journal.journal_sha256
                or stage.staged_journal_bytes != len(v._canonical(proposal.candidate))
                or not _signed(t.storage_key_hex,stage_sig,STAGE_DOMAIN,stage)):
            return Review(False,"HOLD:unproved-stage-order")
        return Review(True,"pending-stage-source-review")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Review(False,"HOLD:malformed-stage-evidence")
