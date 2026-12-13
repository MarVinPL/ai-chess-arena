"""3I: pure final readback, recovery and narrow mount-rebind review.

Historical signed evidence is not current authority. No IO, signing,
clock sampling, reconciliation, mutation, launch or release.
"""
from dataclasses import dataclass, replace

from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d
from tools import light_development_clock_bridge as b

FINAL_DOMAIN = b"arena-light-wire-final-v2\x00"
REBIND_DOMAIN = b"arena-light-mount-rebind-v1\x00"
REBIND_OBSERVER_DOMAIN = b"arena-light-mount-rebind-observer-v1\x00"
ZERO = d.ZERO


@dataclass(frozen=True)
class PendingProof:
    remote: b.RemoteHead
    remote_sig: str
    local: b.LocalReadback
    local_sig: str
    initial: b.ReadContext
    pending: b.PendingReceipt
    pending_sig: str
    begin: b.Request
    intent: d.Intent
    intent_sig: str


@dataclass(frozen=True)
class StageProof:
    pending: PendingProof
    accepted: b.ReadContext
    stage: b.StageReceipt
    stage_sig: str
    clock: b.RemoteClock
    view: d.View
    view_sig: str


@dataclass(frozen=True)
class FinalReceipt:
    commit_request: b.Request
    stage_proof_sha256: str
    pending_receipt_sha256: str
    pending_head_sha256: str
    committed_head_sha256: str
    committed_serial: int
    intent_sha256: str
    journal_sha256: str
    archive_sha256: str
    archive_bytes: int
    clock_epoch: str
    committed_remote_ms: int
    cas_readback_confirmed: bool


@dataclass(frozen=True)
class Rebind:
    store_id: str
    old_head_sha256: str
    old_serial: int
    old_store_sha256: str
    new_store: d.StoreIdentity
    previous_boot_id: str
    new_boot_id: str
    writer_epoch: str
    readback_sha256: str
    journal_sha256: str
    next_journal_sha256: str
    archive_sha256: str
    archive_bytes: int
    issued_ns: int
    deadline_ns: int


@dataclass(frozen=True)
class RebindObservation:
    authorization_sha256: str
    boot_id: str
    writer_epoch: str
    observed_ns: int
    no_active_tasks: bool
    no_writers: bool
    complete_visibility: bool
    ancestry_verified: bool
    history_verified: bool


def _sig(x):
    if not c._hex(x,128):
        raise ValueError("invalid signature encoding")
    return bytes.fromhex(x)


def _freeze(reason):
    return d.Result(d.Recovery.FREEZE,reason)


def _disposition(j):
    if j.active is None:
        return d.Result(d.Recovery.STABLE_READBACK,"exact-current-readback")
    if j.active.phase is l.Phase.HOLD:
        return d.Result(d.Recovery.HOLD_LATCHED,"durable-hold-readback")
    return d.Result(d.Recovery.HOLD_REQUIRED,"active-attempt-needs-reconciliation")


def _same_protection(a,t):
    return (d._trust_ok(a) and d.protection_digest(a)==d.protection_digest(t))


def _pending_history(p,t,old,proposal,archive):
    """Retrospective check only; current read has its own nonce and clock."""
    return (type(p) is PendingProof and type(p.initial) is b.ReadContext
            and _same_protection(p.initial.trust,t)
            and b.review_pending_read(p.remote,_sig(p.remote_sig),p.local,_sig(p.local_sig),
                p.initial,p.pending,_sig(p.pending_sig),p.begin,old,proposal,archive,
                p.intent,_sig(p.intent_sig)).accepted)


def _stage_history(s,t,old,proposal,archive,base_archive):
    if (type(s) is not StageProof or not _pending_history(s.pending,t,old,proposal,archive)
            or type(s.accepted) is not b.ReadContext
            or not _same_protection(s.accepted.trust,t)):
        return False
    p=s.pending
    # Acceptance must describe the same historical read, not a replacement
    # context with changed boot, request, epoch or floor.
    expected=replace(p.initial,trust=replace(p.initial.trust,
                       now_ns=s.accepted.trust.now_ns),challenge_unused=False,
                       accepted_readback_sha256=l.digest(p.local),
                       accepted_pending_sha256=l.digest(p.pending))
    return (s.accepted==expected
            and s.accepted.trust.now_ns>=p.initial.trust.now_ns
            and b.review_pending_commit(p.remote,_sig(p.remote_sig),p.local,_sig(p.local_sig),
                s.accepted,p.pending,_sig(p.pending_sig),p.begin,s.stage,_sig(s.stage_sig),
                s.clock,s.view,_sig(s.view_sig),old,proposal,archive,p.intent,
                _sig(p.intent_sig),base_archive=base_archive).accepted)


def _fresh_distinct(request,*historical):
    return all(request.request_id!=q.request_id and request.read_challenge!=q.read_challenge
               for q in historical)


def review_final(remote,rs,local,ls,ctx,view,vs,history,final,fs,old,proposal,
                 archive,receipt,receipt_sig,*,base_archive=None):
    """Exact latest committed readback, not a replayed success envelope.

    Historical epochs and times are checked within their original domains.
    An expired historical lease does not invalidate a committed transaction,
    and a successful readback never permits continuing an old attempt.
    """
    try:
        if not b.review_read(remote,rs,local,ls,ctx).accepted:
            return _freeze("unqualified-final-read")
        t,h=ctx.trust,remote.head
        if not _stage_history(history,t,old,proposal,archive,base_archive):
            return _freeze("invalid-historical-stage")
        p=history.pending
        i=p.intent
        expected=d.Head(t.store_id,p.remote.head.serial+1,i.next_journal,
                        i.archive_sha256,i.archive_bytes,l.digest(i),
                        p.remote.head.protection_sha256)
        if (type(final) is not FinalReceipt or not b._request_ok(final.commit_request)
                or final.commit_request.method!="commit"
                or final.commit_request.store_id!=t.store_id
                or final.commit_request.boot_id!=i.boot_id
                or final.commit_request.writer_epoch!=i.writer_epoch
                or final.commit_request.expected_serial!=p.remote.head.serial
                or final.commit_request.expected_head_sha256!=l.digest(p.remote.head)
                or not _fresh_distinct(final.commit_request,p.begin,p.remote.request)
                or not _fresh_distinct(remote.request,p.begin,p.remote.request,final.commit_request)
                or final.stage_proof_sha256!=l.digest(history)
                or final.pending_receipt_sha256!=l.digest(p.pending)
                or final.pending_head_sha256!=l.digest(p.remote.head)
                or final.committed_head_sha256!=l.digest(expected)
                or not b._u(final.committed_serial,1) or final.committed_serial!=expected.serial
                or final.intent_sha256!=l.digest(i)
                or final.journal_sha256!=i.next_journal.journal_sha256
                or final.archive_sha256!=i.archive_sha256
                or not b._u(final.archive_bytes,1) or final.archive_bytes!=i.archive_bytes
                or final.clock_epoch!=history.clock.epoch
                or not b._u(final.committed_remote_ms,1)
                or not history.clock.lower_ms<=final.committed_remote_ms<=history.clock.upper_ms
                or (remote.request.boot_id==i.boot_id and
                    local.sent_ns < history.view.observed_ns)
                or (remote.clock_epoch==final.clock_epoch and
                    remote.observed_remote_ms<final.committed_remote_ms)
                or final.cas_readback_confirmed is not True
                or not b._signed(t.anchor_key_hex,fs,FINAL_DOMAIN,final)):
            return _freeze("invalid-final-receipt")
        if (h!=expected or not b._view_ok(view,vs,remote,local,t)
                or not d._current_ok(h,proposal.candidate,view,archive)
                or not d._no_staging(view)
                or not l.confirm(proposal,receipt,receipt_sig,storage_key_hex=t.storage_key_hex,
                                 current_anchor=h.current)):
            return _freeze("final-current-state-mismatch")
        return d.Result(d.Recovery.COMMITTED_READBACK,"exact-v2-committed-readback")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return _freeze("malformed-final")


def recover(remote,rs,local,ls,ctx,view,vs,journal,*,base_archive=None,
            pending=None,stage=None,proposal=None,archive=None):
    """Classify only. No pending completion, even if both files durable."""
    try:
        if not b.review_read(remote,rs,local,ls,ctx).accepted:
            return _freeze("unqualified-recovery-read")
        h,t=remote.head,ctx.trust
        if not b._view_ok(view,vs,remote,local,t) or not d._current_ok(h,journal,view,base_archive):
            return _freeze("unqualified-recovery-store")
        if h.pending_sha256==ZERO:
            if not d._no_staging(view) or any(x is not None for x in
                                              (pending,stage,proposal,archive)):
                return _freeze("unclassified-staging")
            return _disposition(journal)
        if (not _pending_history(pending,t,journal,proposal,archive)
                or h!=pending.remote.head
                or remote.pending_receipt_sha256!=l.digest(pending.pending)
                or not _fresh_distinct(remote.request,pending.begin,pending.remote.request)):
            return _freeze("pending-proof-missing-or-changed")
        i=pending.intent
        a,j=view.staged_archive,view.staged_journal
        if (j.state is not d.State.ABSENT and not d._matches(a,i.archive_sha256,i.archive_bytes)
                or a.state is d.State.DURABLE and not d._matches(a,i.archive_sha256,i.archive_bytes)
                or j.state is d.State.DURABLE and not d._matches(j,i.next_journal.journal_sha256,
                                                              len(v._canonical(proposal.candidate)))
                or not d._stage_order_ok(view,i)
                or (a.state is d.State.DURABLE and
                    view.archive_durable_ns <= pending.local.verified_ns)):
            return _freeze("pending-storage-mismatch")
        if d._staged_exact(view,i,proposal.candidate):
            if (not _stage_history(stage,t,journal,proposal,archive,base_archive)
                    or stage.pending!=pending
                    or (view.archive_durable_ns,view.journal_started_ns,view.journal_durable_ns)
                    != (stage.stage.archive_durable_ns,stage.stage.journal_started_ns,
                        stage.stage.journal_durable_ns)):
                return _freeze("complete-staging-without-ordered-proof")
            return d.Result(d.Recovery.PENDING_VERIFIED,"manual-reconciliation-only")
        if stage is not None:
            return _freeze("incomplete-staging-contradicts-stage-proof")
        return d.Result(d.Recovery.PENDING_INCOMPLETE,"pending-preserved-no-retry")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return _freeze("malformed-recovery")


def rebind_expected(head,journal,authorization,t):
    """Pure expected commitments for a future *separate* maintenance CAS.

    Caller must first pass review_rebind. Never write these to an anchor
    via 3D begin/commit: the maintenance protocol is not implemented.
    """
    next_journal=replace(journal,revision=journal.revision+1,
                         previous_sha256=head.current.journal_sha256)
    pending=replace(head,serial=head.serial+1,pending_sha256=l.digest(authorization))
    final=replace(head,serial=head.serial+2,current=l.Anchor(head.store_id,
                  next_journal.revision,l.digest(next_journal)),
                  last_intent_sha256=l.digest(authorization),
                  protection_sha256=d.protection_digest(replace(t,expected_store=authorization.new_store)))
    return pending,final,next_journal


def review_rebind(remote,rs,local,ls,ctx,new_view,vs,journal,base_archive,
                  auth,auth_sig,observation,observer_sig,*,previous_boot_id):
    """Review owner-authorized, inactive, same-filesystem mount-ID-only rebind.

    No writable candidate is returned. A future special maintenance
    pending/final CAS, durable write, independent post-CAS readback and
    replay ledger are still required. No rebind of active/HOLD/pending.
    """
    try:
        if not b.review_read(remote,rs,local,ls,ctx).accepted:
            return b.Review(False,"HOLD:unqualified-rebind-anchor")
        t,h=ctx.trust,remote.head
        if (type(auth) is not Rebind or h.pending_sha256!=ZERO or h.current.revision==0
                or not l._anchor_valid(journal,h.current) or journal.active is not None
                or not journal.used or not d._hash_ok(journal.last_completed_sha256)
                or h.serial> b.MAX_U64-2
                or not c._uuid(previous_boot_id) or previous_boot_id==t.boot_id
                or auth.previous_boot_id!=previous_boot_id or auth.new_boot_id!=t.boot_id
                or auth.writer_epoch!=t.writer_epoch or auth.store_id!=t.store_id
                or not b._u(auth.old_serial) or auth.old_serial!=h.serial
                or auth.old_head_sha256!=l.digest(h)
                or remote.request.expected_serial!=h.serial
                or remote.request.expected_head_sha256!=l.digest(h)
                or auth.old_store_sha256!=l.digest(t.expected_store)
                or not d._store_ok(auth.new_store)
                or auth.new_store.mount.mount_id==t.expected_store.mount.mount_id
                or auth.new_store!=d.StoreIdentity(
                    replace(t.expected_store.mount,mount_id=auth.new_store.mount.mount_id),
                    replace(t.expected_store.directory,mount_id=auth.new_store.mount.mount_id))
                or auth.readback_sha256!=l.digest(local)
                or auth.journal_sha256!=h.current.journal_sha256
                or auth.archive_sha256!=h.archive_sha256
                or not b._u(auth.archive_bytes,1) or auth.archive_bytes!=h.archive_bytes
                or not all(b._u(x,1) for x in (auth.issued_ns,auth.deadline_ns))
                or not local.verified_ns<=auth.issued_ns<=t.now_ns<=auth.deadline_ns
                or not 0<auth.deadline_ns-auth.issued_ns<=b.WINDOW_NS
                or not b._signed(t.owner_key_hex,auth_sig,REBIND_DOMAIN,auth)):
            return b.Review(False,"HOLD:invalid-rebind-authorization")
        nt=replace(t,expected_store=auth.new_store)
        if (not b._view_ok(new_view,vs,remote,local,nt)
                or not d._current_ok(h,journal,new_view,base_archive)
                or not d._no_staging(new_view)
                or type(observation) is not RebindObservation
                or observation.authorization_sha256!=l.digest(auth)
                or observation.boot_id!=t.boot_id or observation.writer_epoch!=t.writer_epoch
                or not b._u(observation.observed_ns,1)
                or not auth.issued_ns<=observation.observed_ns<=new_view.observed_ns<=t.now_ns
                or any(x is not True for x in (observation.no_active_tasks,observation.no_writers,
                    observation.complete_visibility,observation.ancestry_verified,observation.history_verified))
                or not b._signed(t.observer_key_hex,observer_sig,REBIND_OBSERVER_DOMAIN,observation)):
            return b.Review(False,"HOLD:unqualified-rebind-store-or-observer")
        pending,final,j=rebind_expected(h,journal,auth,t)
        if (auth.next_journal_sha256!=l.digest(j) or not d._head_ok(pending)
                or not d._head_ok(final) or not l._anchor_valid(j,final.current)
                or j.used!=journal.used or j.last_completed_sha256!=journal.last_completed_sha256):
            return b.Review(False,"HOLD:rebind-history-mismatch")
        return b.Review(True,"rebind-preflight-reviewed-not-authorized")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return b.Review(False,"HOLD:malformed-rebind")
