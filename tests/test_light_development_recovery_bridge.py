"""3I: synthetic final receipts, restart classification and E5 preflight."""
from dataclasses import replace
import pytest

from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d
from tools import light_development_clock_bridge as b
from tools import light_development_recovery_bridge as r
from test_light_development_clock_bridge import Bridge, sign, REMOTE_MS, REMOTE_EPOCH
from test_light_development_persistence import (
    Transaction, AUTHORITY, OTHER, STORE, EPOCH, NEW_EPOCH, BOOT, NOW, NS,
    IDENTITY, PROTECTION, durable, partial, ABSENT, commit_fixture, anchor,
)
from test_light_development_evidence import OWNER, OBSERVER, sign_o
from test_light_development_lifecycle import Fixture

NEW_BOOT="15151515-1515-1515-1515-151515151515"
NEW_REMOTE_EPOCH="16161616-1616-1616-1616-161616161616"
FINAL_ID="17171717-1717-1717-1717-171717171717"
COMMIT_ID="18181818-1818-1818-1818-181818181818"
FINAL_NONCE="da"*32
COMMIT_NONCE="db"*32


def check(result,state):
    assert result.state is state,result.reason
    assert result.candidate_head is None
    assert not result.persisted and not result.execution_authorized and not result.release_authorized


class Current:
    def __init__(self,head,journal,archive,trust,*,pending_digest=b.ZERO,
                 restart=False,stage_j=ABSENT,stage_a=ABSENT,stage_times=(0,0,0)):
        # Fresh current state, distinct from the original transaction.
        boot=NEW_BOOT if restart else BOOT
        epoch=NEW_EPOCH if restart else EPOCH
        now=10*NS if restart else NOW+2*NS
        remote_epoch=NEW_REMOTE_EPOCH if restart else REMOTE_EPOCH
        rm=100 if restart else REMOTE_MS+1200
        self.request=b.Request(STORE,FINAL_ID,"d"*64,FINAL_NONCE,boot,epoch,"read",
                               head.serial,l.digest(head))
        self.remote=b.RemoteHead(self.request,head,remote_epoch,rm,rm+1000,pending_digest)
        self.local=b.LocalReadback(l.digest(self.remote),self.request,now-NS//2,
                                  now-NS//3,now-NS//4,True,True)
        t=replace(trust,latest_serial=head.serial,latest_sha256=l.digest(head),
                  read_challenge=FINAL_NONCE,boot_id=boot,writer_epoch=epoch,now_ns=now)
        self.ctx=b.ReadContext(t,self.request,remote_epoch,rm,True,True)
        self.view=d.View(l.digest(head),FINAL_NONCE,boot,now,t.expected_store,
            durable(v._canonical(journal)),ABSENT if archive is None else durable(archive),
            stage_j,stage_a,True,True,True,True,True,True,*stage_times)

    def inputs(self,**kw):
        remote=kw.pop("remote",self.remote); local=kw.pop("local",self.local)
        view=kw.pop("view",self.view)
        args=dict(remote=remote,rs=sign(AUTHORITY,b.REMOTE_DOMAIN,remote),local=local,
                  ls=sign(OTHER,b.LOCAL_DOMAIN,local),ctx=self.ctx,view=view,
                  vs=sign(OTHER,d.VIEW_DOMAIN,view))
        args.update(kw)
        return args


class Final:
    def __init__(self,restart=False):
        self.f=Bridge()
        f=self.f
        self.tx=f.tx
        self.pending=r.PendingProof(f.remote,sign(AUTHORITY,b.REMOTE_DOMAIN,f.remote).hex(),
            f.local,sign(OTHER,b.LOCAL_DOMAIN,f.local).hex(),f.initial,f.pending,
            sign(AUTHORITY,b.PENDING_DOMAIN,f.pending).hex(),f.begin,
            f.intent,f.tx.intent_sig().hex())
        self.history=r.StageProof(self.pending,f.ctx,f.stage,
            sign(OTHER,b.STAGE_DOMAIN,f.stage).hex(),f.clock,f.view,
            sign(OTHER,d.VIEW_DOMAIN,f.view).hex())
        self.h=f.tx.committed_head(f.h)
        q=b.Request(STORE,COMMIT_ID,"e"*64,COMMIT_NONCE,BOOT,EPOCH,"commit",
                    f.h.serial,l.digest(f.h))
        self.final=r.FinalReceipt(q,l.digest(self.history),l.digest(f.pending),
            l.digest(f.h),l.digest(self.h),self.h.serial,l.digest(f.intent),
            f.intent.next_journal.journal_sha256,f.intent.archive_sha256,
            f.intent.archive_bytes,REMOTE_EPOCH,REMOTE_MS+925,True)
        self.current=Current(self.h,self.tx.proposal.candidate,self.tx.archive,
                             f.ctx.trust,restart=restart)

    def review(self,**kw):
        final=kw.pop("final",self.final)
        rec=self.tx.receipt()
        args=dict(**self.current.inputs(),history=self.history,final=final,
            fs=sign(AUTHORITY,r.FINAL_DOMAIN,final),old=self.tx.old,
            proposal=self.tx.proposal,archive=self.tx.archive,receipt=rec,
            receipt_sig=sign(OTHER,l.COMMIT_DOMAIN,rec),base_archive=self.tx.base_archive)
        args.update(kw)
        return r.review_final(**args)


@pytest.mark.parametrize("restart",[False,True])
def test_final_readback_and_restart_disposition_separate(restart):
    f=Final(restart)
    check(f.review(),d.Recovery.COMMITTED_READBACK)
    check(r.recover(**f.current.inputs(),journal=f.tx.proposal.candidate,
                    base_archive=f.tx.archive),d.Recovery.HOLD_REQUIRED)


@pytest.mark.parametrize("delta",[
    {"stage_proof_sha256":"e"*64},{"pending_receipt_sha256":"e"*64},
    {"pending_head_sha256":"e"*64},{"committed_head_sha256":"e"*64},
    {"committed_serial":True},{"committed_serial":1},{"intent_sha256":"e"*64},
    {"journal_sha256":"e"*64},{"archive_sha256":"e"*64},{"archive_bytes":1},
    {"archive_bytes":True},{"clock_epoch":NEW_REMOTE_EPOCH},
    {"committed_remote_ms":REMOTE_MS+899},{"committed_remote_ms":REMOTE_MS+951},
    {"cas_readback_confirmed":False},{"cas_readback_confirmed":1},
])
def test_final_receipt_exact_even_resigned(delta):
    f=Final()
    check(f.review(final=replace(f.final,**delta)),d.Recovery.FREEZE)


@pytest.mark.parametrize("delta",[
    {"request_id":FINAL_ID},{"read_challenge":FINAL_NONCE},
    {"method":"read"},{"writer_epoch":NEW_EPOCH},{"boot_id":NEW_BOOT},
    {"expected_serial":0},{"expected_serial":True},{"expected_head_sha256":"e"*64},
    {"store_id":NEW_BOOT},
])
def test_final_commit_request_binding(delta):
    f=Final()
    check(f.review(final=replace(f.final,commit_request=replace(f.final.commit_request,**delta))),
          d.Recovery.FREEZE)


def test_wrong_final_and_legacy_receipt_signatures():
    f=Final()
    for sig in (sign(OTHER,r.FINAL_DOMAIN,f.final),
                sign(AUTHORITY,b.PENDING_DOMAIN,f.final),b"x"*64):
        check(f.review(fs=sig),d.Recovery.FREEZE)
    check(f.review(receipt_sig=b"x"*64),d.Recovery.FREEZE)


def test_final_history_recompute_not_only_final_signature():
    f=Final()
    bad=replace(f.history,stage=replace(f.history.stage,
                                      archive_started_ns=f.history.pending.local.sent_ns))
    bad=replace(bad,stage_sig=sign(OTHER,b.STAGE_DOMAIN,bad.stage).hex())
    final=replace(f.final,stage_proof_sha256=l.digest(bad))
    check(f.review(history=bad,final=final),d.Recovery.FREEZE)
    bad=replace(f.history,accepted=replace(f.history.accepted,challenge_unused=True))
    check(f.review(history=bad,final=replace(f.final,stage_proof_sha256=l.digest(bad))),
          d.Recovery.FREEZE)


@pytest.mark.parametrize("delta",[
    {"current_archive":ABSENT},{"current_journal":ABSENT},
    {"current_archive":durable(b"wrong")},{"staged_archive":partial(b"orphan")},
    {"exclusive_writer":False},{"complete_visibility":False},{"budget_intact":False},
])
def test_final_current_storage_must_be_exact(delta):
    f=Final()
    check(f.review(**f.current.inputs(view=replace(f.current.view,**delta))),d.Recovery.FREEZE)


def test_final_old_receipt_not_current_if_anchor_advanced():
    f=Final()
    t=replace(f.current.ctx.trust,latest_serial=f.h.serial+2,latest_sha256="e"*64)
    check(f.review(ctx=replace(f.current.ctx,trust=t)),d.Recovery.FREEZE)
    check(f.review(archive=b"tampered"),d.Recovery.FREEZE)


def test_final_remote_clock_regression_same_epoch():
    f=Final()
    remote=replace(f.current.remote,observed_remote_ms=REMOTE_MS+800,
                   expires_remote_ms=REMOTE_MS+1500)
    local=replace(f.current.local,remote_sha256=l.digest(remote))
    ctx=replace(f.current.ctx,remote_floor_ms=REMOTE_MS)
    check(f.review(**f.current.inputs(remote=remote,local=local,ctx=ctx)),d.Recovery.FREEZE)


@pytest.mark.parametrize("cut",["none","partial-archive","archive","partial-journal","both",
                                "journal-first","wrong-archive","wrong-journal","no-stage-proof"])
def test_pending_recovery_crash_cuts(cut):
    f=Final(True)
    tx=f.tx; st=f.history.stage
    a,j=ABSENT,ABSENT
    ad,js,jd=0,0,0
    proof=None
    raw=v._canonical(tx.proposal.candidate)
    if cut=="partial-archive": a=partial(tx.archive[:10])
    elif cut in ("archive","partial-journal","both","wrong-journal","no-stage-proof"):
        a=durable(tx.archive); ad=st.archive_durable_ns
        if cut=="partial-journal": j=partial(raw[:10]); js=st.journal_started_ns
        elif cut!="archive":
            j=durable(raw if cut!="wrong-journal" else b"wrong")
            js,jd=st.journal_started_ns,st.journal_durable_ns
            if cut=="both": proof=f.history
    elif cut=="journal-first": j=partial(raw); js=st.journal_started_ns
    elif cut=="wrong-archive": a=durable(b"wrong"); ad=st.archive_durable_ns
    cur=Current(f.f.h,tx.old,tx.base_archive,f.f.ctx.trust,restart=True,
                pending_digest=l.digest(f.f.pending),stage_a=a,stage_j=j,stage_times=(ad,js,jd))
    expected=(d.Recovery.PENDING_VERIFIED if cut=="both" else
              d.Recovery.FREEZE if cut in ("journal-first","wrong-archive","wrong-journal","no-stage-proof")
              else d.Recovery.PENDING_INCOMPLETE)
    check(r.recover(**cur.inputs(),journal=tx.old,base_archive=tx.base_archive,
                    pending=f.pending,stage=proof,proposal=tx.proposal,archive=tx.archive),expected)


def test_pending_without_original_readback_never_assumes_no_cas():
    f=Final(True)
    cur=Current(f.f.h,f.tx.old,None,f.f.ctx.trust,restart=True,pending_digest=l.digest(f.f.pending))
    check(r.recover(**cur.inputs(),journal=f.tx.old),d.Recovery.FREEZE)


def completed():
    f=Fixture()
    h=d.Head(STORE,0,anchor(f.j),d.ZERO,0,d.ZERO,PROTECTION); a=None
    h,a=commit_fixture(f,h,a,f.reserve())
    for make in (lambda:f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0)),
                 lambda:f.event(l.Kind.SANDBOX,1,sample=f.sample(1,0),boundary=f.bound),
                 lambda:f.event(l.Kind.START,2,sample=f.sample(2,1),process=f.proc),
                 f.checkpoint,f.exit,f.stopped,f.seal):
        h,a=commit_fixture(f,h,a,f.proposal(make()))
    h,a=commit_fixture(f,h,a,f.proposal(f.cleaned(),final=f.o,final_sig=sign_o(f.o)))
    return h,f.j,a


class Mount:
    def __init__(self,kind="complete"):
        f=Final()
        if kind=="complete":
            self.h,self.j,self.archive=completed()
        elif kind=="hold":
            self.j=f.tx.proposal.candidate
            f.tx.f.j=self.j
            hold=l.recover(self.j,anchor(self.j))
            self.h,self.archive=commit_fixture(f.tx.f,f.h,f.tx.archive,hold)
            self.j=hold.candidate
        elif kind=="active":
            self.h,self.j,self.archive=f.h,f.tx.proposal.candidate,f.tx.archive
        elif kind=="pending":
            self.h,self.j,self.archive=f.f.h,f.tx.old,f.tx.base_archive
        else:
            self.h,self.j,self.archive=f.tx.head,f.tx.old,None
        pending_digest=l.digest(f.f.pending) if kind=="pending" else b.ZERO
        self.cur=Current(self.h,self.j,self.archive,f.f.ctx.trust,restart=True,
                         pending_digest=pending_digest)
        self.new=d.StoreIdentity(replace(IDENTITY.mount,mount_id=77),
                                 replace(IDENTITY.directory,mount_id=77))
        now=self.cur.ctx.trust.now_ns
        nj=replace(self.j,revision=self.j.revision+1,previous_sha256=self.h.current.journal_sha256)
        self.auth=r.Rebind(STORE,l.digest(self.h),self.h.serial,l.digest(IDENTITY),
             self.new,BOOT,NEW_BOOT,NEW_EPOCH,l.digest(self.cur.local),
             self.h.current.journal_sha256,l.digest(nj),self.h.archive_sha256,
             self.h.archive_bytes,now-NS//5,now+NS//2)
        self.obs=r.RebindObservation(l.digest(self.auth),NEW_BOOT,NEW_EPOCH,now-NS//10,
                                     True,True,True,True,True)
        self.view=replace(self.cur.view,store=self.new)

    def review(self,**kw):
        auth=kw.pop("auth",self.auth)
        obs=kw.pop("observation",replace(self.obs,authorization_sha256=l.digest(auth)))
        view=kw.pop("new_view",self.view)
        args=self.cur.inputs(view=view)
        args["new_view"]=args.pop("view")
        args.update(journal=self.j,base_archive=self.archive,auth=auth,
                    auth_sig=sign(OWNER,r.REBIND_DOMAIN,auth),observation=obs,
                    observer_sig=sign(OBSERVER,r.REBIND_OBSERVER_DOMAIN,obs),previous_boot_id=BOOT)
        args.update(kw)
        return r.review_rebind(**args)


def check_rebind(result,accepted):
    assert type(result) is b.Review
    assert result.accepted is accepted,result.reason
    assert not result.persisted and not result.execution_authorized and not result.release_authorized
    assert not hasattr(result,"candidate_head")


def test_mount_id_only_rebind_expected_commitments_preserve_history():
    m=Mount()
    check_rebind(m.review(), True)
    p,h,j=r.rebind_expected(m.h,m.j,m.auth,m.cur.ctx.trust)
    assert p.current==m.h.current and p.serial==m.h.serial+1
    assert p.pending_sha256==l.digest(m.auth)
    assert h.serial==m.h.serial+2 and h.pending_sha256==b.ZERO
    assert j.revision==m.j.revision+1 and j.previous_sha256==m.h.current.journal_sha256
    assert j.used==m.j.used and j.last_completed_sha256==m.j.last_completed_sha256
    assert h.archive_sha256==m.h.archive_sha256 and h.archive_bytes==m.h.archive_bytes
    assert h.protection_sha256!=m.h.protection_sha256
    assert l._anchor_valid(j,h.current)
    # Rebinding does not consume, erase or create an invocation/challenge.
    assert j.active is None and j.used
    # Recovery of an unimplemented maintenance pending transaction is frozen.
    cur=Current(p,m.j,m.archive,m.cur.ctx.trust,restart=True,pending_digest=l.digest(m.auth))
    check(r.recover(**cur.inputs(),journal=m.j,base_archive=m.archive),d.Recovery.FREEZE)


@pytest.mark.parametrize("kind",["hold","active","pending","genesis"])
def test_rebind_never_clears_active_hold_pending_or_genesis(kind):
    m=Mount(kind)
    check_rebind(m.review(), False)


@pytest.mark.parametrize("delta",[
    {"old_head_sha256":"e"*64},{"old_serial":True},{"old_serial":0},
    {"old_store_sha256":"e"*64},{"previous_boot_id":NEW_BOOT},
    {"new_boot_id":BOOT},{"writer_epoch":EPOCH},{"store_id":NEW_BOOT},
    {"readback_sha256":"e"*64},{"journal_sha256":"e"*64},
    {"next_journal_sha256":"e"*64},{"archive_sha256":"e"*64},
    {"archive_bytes":True},{"archive_bytes":1},{"issued_ns":1},
    {"deadline_ns":1},{"deadline_ns":100*NS},
])
def test_owner_signed_rebind_still_must_match_exact_current_state(delta):
    m=Mount()
    check_rebind(m.review(auth=replace(m.auth,**delta)), False)


@pytest.mark.parametrize("delta",[
    {"uuid":NEW_BOOT},{"device":(8,18)},{"fs_type":"tmpfs"},{"host_rw":False},
    {"mount_id":IDENTITY.mount.mount_id},
])
def test_rebind_not_disk_replacement(delta):
    m=Mount()
    changed=replace(m.new,mount=replace(m.new.mount,**delta))
    check_rebind(m.review(auth=replace(m.auth,new_store=changed),new_view=replace(m.view,store=changed)), False)


@pytest.mark.parametrize("delta",[
    {"inode":999},{"uid":1904},{"gid":1904},{"mode":0o775},
    {"acl_sha256":"f"*64},{"realpath":"/tmp/alias"},
])
def test_rebind_not_directory_or_acl_change(delta):
    m=Mount()
    changed=replace(m.new,directory=replace(m.new.directory,**delta))
    check_rebind(m.review(auth=replace(m.auth,new_store=changed),new_view=replace(m.view,store=changed)), False)


@pytest.mark.parametrize("delta",[
    {"no_active_tasks":False},{"no_writers":False},{"complete_visibility":False},
    {"ancestry_verified":False},{"history_verified":False},{"observed_ns":1},
    {"authorization_sha256":"e"*64},{"boot_id":BOOT},{"writer_epoch":EPOCH},
])
def test_rebind_observer_evidence(delta):
    m=Mount()
    check_rebind(m.review(observation=replace(m.obs,**delta)), False)


def test_rebind_signature_and_data_integrity():
    m=Mount()
    check_rebind(m.review(auth_sig=sign(OTHER,r.REBIND_DOMAIN,m.auth)), False)
    check_rebind(m.review(observer_sig=sign(OWNER,r.REBIND_OBSERVER_DOMAIN,m.obs)), False)
    check_rebind(m.review(base_archive=b"tampered"), False)
    check_rebind(m.review(new_view=replace(m.view,staged_archive=partial(b"orphan"))), False)
    check_rebind(m.review(journal=replace(m.j,used=())), False)
    check_rebind(m.review(previous_boot_id=NEW_BOOT), False)


def test_rebind_consumed_or_stale_read_rejected():
    m=Mount()
    check_rebind(m.review(ctx=replace(m.cur.ctx,challenge_unused=False)), False)
    t=replace(m.cur.ctx.trust,latest_serial=m.h.serial+2,latest_sha256="e"*64)
    check_rebind(m.review(ctx=replace(m.cur.ctx,trust=t)), False)


def test_no_live_authority_source():
    import ast
    from pathlib import Path
    tree=ast.parse(Path(r.__file__).read_text())
    assert not any(isinstance(n,ast.Name) and n.id in
        {"open","exec","eval","__import__","__name__"} for n in ast.walk(tree))
    assert not any(isinstance(n,ast.Import) and any(a.name in
        {"os","time","subprocess","socket","sqlite3","pathlib","signal"} for a in n.names)
        for n in ast.walk(tree))

def test_incomplete_recovery_durable_archive_predates_pending_acceptance():
    f=Final(True)
    cur=Current(f.f.h,f.tx.old,None,f.f.ctx.trust,restart=True,
                pending_digest=l.digest(f.f.pending),stage_a=durable(f.tx.archive),
                stage_times=(f.f.local.sent_ns,0,0))
    check(r.recover(**cur.inputs(),journal=f.tx.old,pending=f.pending,
                    proposal=f.tx.proposal,archive=f.tx.archive),d.Recovery.FREEZE)


def test_current_final_readback_same_boot_must_follow_historical_stage():
    f=Final()
    local=replace(f.current.local,sent_ns=NOW+NS//2,received_ns=NOW+NS)
    check(f.review(**f.current.inputs(local=local)),d.Recovery.FREEZE)


def test_latched_hold_recovery_remains_latched():
    m=Mount("hold")
    check(r.recover(**m.cur.inputs(),journal=m.j,base_archive=m.archive),d.Recovery.HOLD_LATCHED)


def test_completed_stable_recovery_does_not_authorize_release():
    m=Mount()
    check(r.recover(**m.cur.inputs(),journal=m.j,base_archive=m.archive),d.Recovery.STABLE_READBACK)


def test_historical_pending_proof_cannot_be_substituted_after_restart():
    f=Final(True)
    cur=Current(f.f.h,f.tx.old,None,f.f.ctx.trust,restart=True,pending_digest="f"*64)
    check(r.recover(**cur.inputs(),journal=f.tx.old,pending=f.pending,
                    proposal=f.tx.proposal,archive=f.tx.archive),d.Recovery.FREEZE)


def test_post_restart_final_readback_does_not_compare_old_ns_to_new_ns():
    f=Final(True)
    assert f.current.ctx.trust.boot_id!=f.history.pending.intent.boot_id
    assert f.current.remote.clock_epoch!=f.final.clock_epoch
    check(f.review(),d.Recovery.COMMITTED_READBACK)
