"""3H: fabricated dual-clock signatures, CAS/order and fault injection."""
from dataclasses import replace
import pytest

from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d
from tools import light_development_clock_bridge as b
from test_light_development_persistence import (
    Transaction, AUTHORITY, OTHER, AUTHORITY_KEY, STORAGE_KEY, STORE, EPOCH,
    NEW_EPOCH, NONCE, BOOT, NOW, NS, durable, ABSENT,
)
from test_light_development_evidence import OWNER, OBSERVER

REMOTE_EPOCH = "12121212-1212-1212-1212-121212121212"
READ_ID = "13131313-1313-1313-1313-131313131313"
BEGIN_ID = "14141414-1414-1414-1414-141414141414"
REMOTE_MS = 1796400000000
# Different origins; no remote/local timestamp subtraction.
def sign(key,domain,x):
    return key.sign(domain+v._canonical(x))


class Bridge:
    def __init__(self):
        self.tx=Transaction()
        tx=self.tx
        self.h=tx.pending()
        self.intent=tx.intent
        self.begin=b.Request(STORE,BEGIN_ID,"b"*64,"a"*64,BOOT,EPOCH,"begin",
                             tx.head.serial,l.digest(tx.head))
        self.read=b.Request(STORE,READ_ID,"c"*64,NONCE,BOOT,EPOCH,"read",
                            self.h.serial,l.digest(self.h))
        self.pending=b.PendingReceipt(self.begin,l.digest(tx.head),l.digest(self.h),
            self.h.serial,l.digest(self.intent),REMOTE_EPOCH,REMOTE_MS,REMOTE_MS+5000,True)
        self.remote=b.RemoteHead(self.read,self.h,REMOTE_EPOCH,REMOTE_MS+100,
                                 REMOTE_MS+5000,l.digest(self.pending))
        self.local=b.LocalReadback(l.digest(self.remote),self.read,NOW+NS//10,
                                   NOW+NS//5,NOW+NS//4,True,True)
        _,_,t,view,_=tx.inputs(self.h,stage_j=durable(v._canonical(tx.proposal.candidate)),
                               stage_a=durable(tx.archive))
        self.view=replace(view,archive_durable_ns=NOW+NS//2,journal_started_ns=NOW+3*NS//5,
                          journal_durable_ns=NOW+4*NS//5)
        self.initial=b.ReadContext(t,self.read,REMOTE_EPOCH,REMOTE_MS,True,True)
        self.ctx=replace(self.initial,challenge_unused=False,accepted_readback_sha256=l.digest(self.local),
                         accepted_pending_sha256=l.digest(self.pending))
        self.clock=b.RemoteClock(REMOTE_EPOCH,REMOTE_MS+900,REMOTE_MS+950,REMOTE_MS+100,True,
                                 self.h.serial,l.digest(self.h))
        self.stage=b.StageReceipt(STORE,BOOT,EPOCH,l.digest(self.pending),self.h.serial,
            l.digest(self.intent),l.digest(self.local),self.local.verified_ns,NOW+NS//3,
            self.view.archive_durable_ns,self.view.journal_started_ns,self.view.journal_durable_ns,
            self.intent.archive_sha256,self.intent.archive_bytes,self.intent.next_journal.journal_sha256,
            len(v._canonical(tx.proposal.candidate)))

    def read_review(self, **kw):
        r=kw.pop("remote",self.remote); a=kw.pop("local",self.local)
        ctx=kw.pop("ctx",self.initial)
        return b.review_read(r,kw.pop("remote_sig",sign(AUTHORITY,b.REMOTE_DOMAIN,r)),
                             a,kw.pop("local_sig",sign(OTHER,b.LOCAL_DOMAIN,a)),ctx)

    def prestage(self, **kw):
        tx=self.tx
        args=dict(remote=self.remote,remote_sig=sign(AUTHORITY,b.REMOTE_DOMAIN,self.remote),
            local=self.local,local_sig=sign(OTHER,b.LOCAL_DOMAIN,self.local),ctx=self.initial,
            pending=self.pending,pending_sig=sign(AUTHORITY,b.PENDING_DOMAIN,self.pending),
            expected_begin=self.begin,old=tx.old,proposal=tx.proposal,archive=tx.archive,
            intent=self.intent,intent_sig=tx.intent_sig())
        args.update(kw)
        return b.review_pending_read(**args)

    def commit_review(self, **kw):
        tx=self.tx
        r=kw.pop("remote",self.remote); a=kw.pop("local",self.local)
        p=kw.pop("pending",self.pending); st=kw.pop("stage",self.stage)
        view=kw.pop("view",self.view); i=kw.pop("intent",self.intent)
        args=dict(remote=r,remote_sig=sign(AUTHORITY,b.REMOTE_DOMAIN,r),
            local=a,local_sig=sign(OTHER,b.LOCAL_DOMAIN,a),ctx=self.ctx,
            pending=p,pending_sig=sign(AUTHORITY,b.PENDING_DOMAIN,p),expected_begin=self.begin,
            stage=st,stage_sig=sign(OTHER,b.STAGE_DOMAIN,st),remote_clock=self.clock,
            view=view,view_sig=sign(OTHER,d.VIEW_DOMAIN,view),old=tx.old,
            proposal=tx.proposal,archive=tx.archive,intent=i,intent_sig=tx.intent_sig(i),
            base_archive=tx.base_archive)
        args.update(kw)
        return b.review_pending_commit(**args)


def deny(r):
    assert not r.accepted and r.reason.startswith("HOLD:")
    assert not r.persisted and not r.release_authorized and not r.execution_authorized


def accept(r):
    assert r.accepted,r.reason
    assert not r.persisted and not r.release_authorized and not r.execution_authorized


def test_read_and_stage_normal_path():
    f=Bridge()
    accept(f.read_review())
    accept(f.prestage())
    accept(f.commit_review())
    # No read acceptance from a consumed nonce; no continuation from an
    # unconsumed nonce. A matching protected acceptance record is necessary.
    deny(f.read_review(ctx=f.ctx))
    deny(f.commit_review(ctx=f.initial))
    # Pure verifier has no consumption side effect.
    accept(f.read_review())


@pytest.mark.parametrize("delta",[
    {"sent_ns":0},{"received_ns":NOW+NS//20},{"verified_ns":NOW+NS//10},
    {"verified_ns":NOW+2*NS},{"sent_ns":True},{"received_ns":2**64},
    {"remote_sha256":"a"*64},{"tls_peer_verified":False},{"tls_peer_verified":1},
    {"protected_reader":False},
])
def test_local_readback_shape(delta):
    f=Bridge()
    deny(f.read_review(local=replace(f.local,**delta)))


@pytest.mark.parametrize("delta",[
    {"request_id":BEGIN_ID},{"read_challenge":"a"*64},{"boot_id":NEW_EPOCH},
    {"writer_epoch":NEW_EPOCH},{"request_sha256":"e"*64},{"method":"begin"},
    {"store_id":NEW_EPOCH},{"expected_serial":True},
    {"expected_head_sha256":"a"*64},
])
def test_request_binding(delta):
    f=Bridge()
    q=replace(f.read,**delta)
    remote=replace(f.remote,request=q)
    local=replace(f.local,request=q,remote_sha256=l.digest(remote))
    deny(f.read_review(remote=remote,local=local))


@pytest.mark.parametrize("delta",[
    {"clock_epoch":NEW_EPOCH},{"observed_remote_ms":REMOTE_MS-1},
    {"expires_remote_ms":REMOTE_MS+6000},{"expires_remote_ms":REMOTE_MS},
    {"observed_remote_ms":True},{"pending_receipt_sha256":b.ZERO},
])
def test_remote_read_shape_even_resigned(delta):
    f=Bridge()
    r=replace(f.remote,**delta)
    deny(f.read_review(remote=r,local=replace(f.local,remote_sha256=l.digest(r))))


@pytest.mark.parametrize("delta",[
    {"challenge_unused":False},{"challenge_unused":1},{"uninterrupted_reader":False},
    {"accepted_readback_sha256":"a"*64},{"remote_floor_ms":REMOTE_MS+101},
    {"expected_remote_epoch":NEW_EPOCH},
])
def test_independent_context(delta):
    f=Bridge()
    deny(f.read_review(ctx=replace(f.initial,**delta)))


@pytest.mark.parametrize("delta",[
    {"latest_serial":2},{"latest_sha256":"e"*64},{"boot_id":NEW_EPOCH},
    {"writer_epoch":NEW_EPOCH},{"read_challenge":"a"*64},
    {"anchor_outside_restore_domain":False},{"now_ns":NOW+6*NS},
    {"now_ns":NOW+NS//8},{"storage_key_hex":AUTHORITY_KEY},
])
def test_independently_current_head_and_local_deadline(delta):
    f=Bridge()
    deny(f.read_review(ctx=replace(f.initial,trust=replace(f.initial.trust,**delta))))


def test_shorter_remote_lifetime_limits_local_elapsed_without_clock_conversion():
    f=Bridge()
    r=replace(f.remote,expires_remote_ms=f.remote.observed_remote_ms+100)
    a=replace(f.local,remote_sha256=l.digest(r))
    deny(f.read_review(remote=r,local=a))


def test_u64_monotonic_ns_not_js_number():
    f=Bridge()
    shift=2**53+1
    a=replace(f.local,sent_ns=f.local.sent_ns+shift,received_ns=f.local.received_ns+shift,
              verified_ns=f.local.verified_ns+shift)
    t=replace(f.initial.trust,now_ns=f.initial.trust.now_ns+shift)
    accept(f.read_review(local=a,ctx=replace(f.initial,trust=t)))
    assert not b._u(2**64) and b._u(2**64-1)


def test_wrong_domains_and_signers():
    f=Bridge()
    for sig in (sign(OTHER,b.REMOTE_DOMAIN,f.remote),
                sign(AUTHORITY,d.HEAD_DOMAIN,f.remote),b"bad"):
        deny(f.read_review(remote_sig=sig))
    deny(f.read_review(local_sig=sign(AUTHORITY,b.LOCAL_DOMAIN,f.local)))
    deny(f.read_review(local_sig=sign(OTHER,d.VIEW_DOMAIN,f.local)))
    deny(f.commit_review(pending_sig=sign(OTHER,b.PENDING_DOMAIN,f.pending)))
    deny(f.commit_review(stage_sig=sign(AUTHORITY,b.STAGE_DOMAIN,f.stage)))
    deny(f.commit_review(stage_sig=sign(OTHER,b"arena-light-wire-stage-v1\x00",f.stage)))


@pytest.mark.parametrize("delta",[
    {"begin_request":replace(Bridge().begin,method="read")},
    {"previous_head_sha256":"e"*64},{"pending_head_sha256":"e"*64},
    {"pending_serial":True},{"pending_serial":2},{"intent_sha256":"a"*64},
    {"clock_epoch":NEW_EPOCH},{"committed_remote_ms":REMOTE_MS+101},
    {"deadline_remote_ms":REMOTE_MS+5001},{"deadline_remote_ms":REMOTE_MS},
    {"cas_readback_confirmed":False},{"cas_readback_confirmed":1},
])
def test_pending_cas_receipt_resigned_and_rebound(delta):
    f=Bridge()
    p=replace(f.pending,**delta)
    r=replace(f.remote,pending_receipt_sha256=l.digest(p))
    a=replace(f.local,remote_sha256=l.digest(r))
    st=replace(f.stage,pending_receipt_sha256=l.digest(p),accepted_readback_sha256=l.digest(a))
    ctx=replace(f.ctx,accepted_readback_sha256=l.digest(a),accepted_pending_sha256=l.digest(p))
    deny(f.commit_review(remote=r,local=a,pending=p,stage=st,ctx=ctx))


@pytest.mark.parametrize("delta",[
    {"epoch":NEW_EPOCH},{"qualified":False},{"qualified":1},
    {"lower_ms":REMOTE_MS+99},{"lower_ms":REMOTE_MS+951},
    {"upper_ms":REMOTE_MS+5001},{"monotonic_floor_ms":REMOTE_MS+901},
    {"upper_ms":True},{"lower_ms":2**64},
])
def test_remote_clock_at_final_cas(delta):
    f=Bridge()
    deny(f.commit_review(remote_clock=replace(f.clock,**delta)))


@pytest.mark.parametrize("delta",[
    {"store_id":NEW_EPOCH},{"boot_id":NEW_EPOCH},{"writer_epoch":NEW_EPOCH},
    {"pending_receipt_sha256":"e"*64},{"pending_serial":True},
    {"pending_serial":2},{"intent_sha256":"e"*64},{"accepted_readback_sha256":"e"*64},
    {"pending_readback_ns":NOW+NS//5},{"archive_started_ns":NOW+NS//4},
    {"archive_started_ns":NOW+NS},{"archive_durable_ns":NOW+NS//4},
    {"journal_started_ns":NOW+NS//2},{"journal_durable_ns":NOW+NS//2},
    {"journal_durable_ns":NOW+2*NS},{"staged_archive_sha256":"e"*64},
    {"staged_archive_bytes":1},{"staged_archive_bytes":True},
    {"staged_journal_sha256":"e"*64},{"staged_journal_bytes":1},
])
def test_storage_signed_order_and_exact_bytes(delta):
    f=Bridge()
    deny(f.commit_review(stage=replace(f.stage,**delta)))


@pytest.mark.parametrize("delta",[
    {"archive_durable_ns":NOW+NS//3},{"journal_started_ns":NOW+NS//2},
    {"journal_durable_ns":NOW+2*NS},{"observed_ns":NOW+NS//8},
    {"head_sha256":"e"*64},{"read_challenge":"e"*64},{"exclusive_writer":False},
    {"staged_archive":ABSENT},{"staged_journal":ABSENT},{"budget_intact":False},
])
def test_original_3d_storage_facts_retained(delta):
    f=Bridge()
    deny(f.commit_review(view=replace(f.view,**delta)))


def test_raw_archive_and_previous_state_not_just_digest():
    f=Bridge()
    deny(f.commit_review(archive=b"tampered"))
    deny(f.commit_review(old=replace(f.tx.old,revision=1)))
    deny(f.commit_review(proposal=replace(f.tx.proposal,candidate=None)))
    deny(f.commit_review(intent=replace(f.intent,deadline_ns=NOW+6*NS)))


def test_restart_or_uncertain_ack_never_continues():
    f=Bridge()
    for ctx in (replace(f.ctx,uninterrupted_reader=False),
                replace(f.ctx,accepted_readback_sha256=b.ZERO),
                replace(f.ctx,trust=replace(f.ctx.trust,writer_epoch=NEW_EPOCH))):
        deny(f.commit_review(ctx=ctx))


def test_same_signed_facts_not_current_after_anchor_changes():
    f=Bridge()
    current=f.tx.committed_head(f.h)
    t=replace(f.ctx.trust,latest_serial=current.serial,latest_sha256=l.digest(current))
    deny(f.commit_review(ctx=replace(f.ctx,trust=t)))


def test_legacy_valid_receipt_does_not_prove_new_order():
    f=Bridge()
    assert f.tx.commit(f.h).candidate_head is not None
    deny(f.commit_review(stage=replace(f.stage,archive_started_ns=f.local.sent_ns)))


def test_no_live_authority_source():
    import ast
    from pathlib import Path
    tree=ast.parse(Path(b.__file__).read_text())
    assert not any(isinstance(n,ast.Name) and n.id in
        {"open","exec","eval","__import__","__name__"} for n in ast.walk(tree))
    assert not any(isinstance(n,ast.Import) and any(a.name in
        {"os","time","subprocess","socket","sqlite3","pathlib","signal"} for a in n.names)
        for n in ast.walk(tree))

def test_stable_head_read_and_pending_receipt_not_reusable():
    f=Bridge()
    h=f.tx.head
    q=replace(f.read,expected_serial=h.serial,expected_head_sha256=l.digest(h))
    r=replace(f.remote,head=h,request=q,pending_receipt_sha256=b.ZERO)
    a=replace(f.local,request=q,remote_sha256=l.digest(r))
    t=replace(f.initial.trust,latest_serial=h.serial,latest_sha256=l.digest(h))
    ctx=replace(f.initial,trust=t,expected_request=q)
    accept(f.read_review(remote=r,local=a,ctx=ctx))
    deny(f.commit_review(remote=r,local=a,ctx=replace(ctx,challenge_unused=False,
                          accepted_readback_sha256=l.digest(a))))


def test_read_can_report_newer_head_but_staging_requires_exact_expected_pending():
    f=Bridge()
    q=replace(f.read,expected_serial=f.tx.head.serial,expected_head_sha256=l.digest(f.tx.head))
    r=replace(f.remote,request=q)
    a=replace(f.local,request=q,remote_sha256=l.digest(r))
    ctx=replace(f.initial,expected_request=q)
    accept(f.read_review(remote=r,local=a,ctx=ctx))
    deny(f.commit_review(remote=r,local=a,ctx=replace(ctx,challenge_unused=False,
                         accepted_readback_sha256=l.digest(a)),
                         stage=replace(f.stage,accepted_readback_sha256=l.digest(a))))


def test_read_rejects_rollback_relative_to_expected_request():
    f=Bridge()
    q=replace(f.read,expected_serial=f.h.serial+1)
    r=replace(f.remote,request=q)
    a=replace(f.local,request=q,remote_sha256=l.digest(r))
    deny(f.read_review(remote=r,local=a,ctx=replace(f.initial,expected_request=q)))


@pytest.mark.parametrize("delta",[
    {"current_serial":2},{"current_serial":True},{"current_head_sha256":"e"*64},
])
def test_remote_cas_context_must_still_match_pending_head(delta):
    f=Bridge()
    deny(f.commit_review(remote_clock=replace(f.clock,**delta)))


def test_remote_and_local_deadlines_independently_enforced():
    f=Bridge()
    # Remote deadline exact endpoint is permitted, 1 ms past is not.
    clock=replace(f.clock,lower_ms=REMOTE_MS+5000,upper_ms=REMOTE_MS+5000)
    accept(f.commit_review(remote_clock=clock))
    deny(f.commit_review(remote_clock=replace(clock,upper_ms=REMOTE_MS+5001)))
    # Local deadline remains independent even with healthy remote clock.
    ctx=replace(f.ctx,trust=replace(f.ctx.trust,now_ns=f.intent.deadline_ns+1))
    deny(f.commit_review(ctx=ctx))


def test_maximum_read_window_exact_boundary_and_one_ns_over():
    f=Bridge()
    r=replace(f.remote,expires_remote_ms=f.remote.observed_remote_ms+5000)
    a=replace(f.local,remote_sha256=l.digest(r))
    t=replace(f.initial.trust,now_ns=a.sent_ns+5*NS)
    accept(f.read_review(remote=r,local=a,ctx=replace(f.initial,trust=t)))
    deny(f.read_review(remote=r,local=a,ctx=replace(f.initial,trust=replace(t,now_ns=t.now_ns+1))))


def test_begin_request_from_protected_context_not_substituted():
    f=Bridge()
    deny(f.commit_review(expected_begin=replace(f.begin,request_sha256="e"*64)))
    deny(f.commit_review(expected_begin=replace(f.begin,expected_serial=True)))


def test_legacy_inner_signatures_still_required():
    f=Bridge()
    deny(f.commit_review(intent_sig=b"x"*64))
    deny(f.commit_review(view_sig=b"x"*64))
    deny(f.commit_review(intent_sig=sign(OTHER,d.INTENT_DOMAIN,f.intent)))


def test_malformed_nested_requests_fail_closed():
    f=Bridge()
    deny(f.read_review(local=replace(f.local,request=None)))
    deny(f.commit_review(pending=replace(f.pending,begin_request=None)))
    deny(f.commit_review(remote_clock=None))
    deny(f.commit_review(ctx=None))

def test_generic_read_cannot_replace_pending_prestage_review():
    f=Bridge()
    accept(f.read_review())
    deny(f.prestage(pending_sig=b"x"*64))
    deny(f.prestage(intent_sig=b"x"*64))
    deny(f.prestage(archive=b"tampered"))
    deny(f.prestage(ctx=f.ctx))
    deny(f.commit_review(ctx=replace(f.ctx,accepted_pending_sha256=b.ZERO)))
    deny(f.commit_review(ctx=replace(f.ctx,accepted_pending_sha256="e"*64)))


def test_pending_read_expiry_cannot_outlive_pending_receipt():
    f=Bridge()
    r=replace(f.remote,expires_remote_ms=REMOTE_MS+5001)
    a=replace(f.local,remote_sha256=l.digest(r))
    # Generic freshness passes, the pending lease imposes a tighter bound.
    accept(f.read_review(remote=r,local=a))
    deny(f.prestage(remote=r,remote_sig=sign(AUTHORITY,b.REMOTE_DOMAIN,r),
                   local=a,local_sig=sign(OTHER,b.LOCAL_DOMAIN,a)))
