"""3D: pure fault injection at every protected transaction boundary."""
from dataclasses import replace
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d
from test_light_development_lifecycle import Fixture, anchor, STORE, STORAGE_KEY, NEW_BOOT
from test_light_development_evidence import OWNER, OWNER_KEY, OBSERVER, OBSERVER_KEY, OTHER, BOOT, NOW, NS, sign_o

AUTHORITY = Ed25519PrivateKey.from_private_bytes(b"\x04"*32)
AUTHORITY_KEY = AUTHORITY.public_key().public_bytes_raw().hex()
EPOCH = "88888888-8888-8888-8888-888888888888"
NEW_EPOCH = "99999999-9999-9999-9999-999999999999"
NONCE = "a9"*32
MOUNT=c.MountIdentity("/data","33333333-3333-3333-3333-333333333333",
                      (8,17),2,"ext4","/",True)
DIRECTORY=c.PathIdentity(d.STORE_PATH,d.STORE_PATH,MOUNT.device,MOUNT.mount_id,
                         555,1903,1903,0o700,"e"*64,None,"directory")
IDENTITY=d.StoreIdentity(MOUNT,DIRECTORY)
PROTECTION=c._digest([1,STORE,OWNER_KEY,OBSERVER_KEY,STORAGE_KEY,
                      AUTHORITY_KEY,l.digest(IDENTITY)])
ABSENT = d.FileFact(d.State.ABSENT,d.ZERO,0,False,False,False,False)


def durable(raw):
    return d.FileFact(d.State.DURABLE,v._hash(raw),len(raw),True,True,True,True)


def partial(raw, *, file_synced=False):
    return d.FileFact(d.State.PARTIAL,v._hash(raw),len(raw),True,file_synced,False,False)


def assert_denied(r, expected=d.Recovery.FREEZE):
    assert r.state is expected and r.candidate_head is None and r.reason
    assert not r.persisted and not r.execution_authorized and not r.release_authorized


class Transaction:
    def __init__(self, f=None, *, head=None, base_archive=None, proposal=None):
        self.f = Fixture() if f is None else f
        self.old = self.f.j
        self.base_archive = base_archive
        self.head = d.Head(STORE,0,anchor(self.old),d.ZERO,0,d.ZERO,PROTECTION) if head is None else head
        self.proposal = self.f.reserve() if proposal is None else proposal
        assert self.proposal.candidate is not None
        # A fabricated opaque archive delta, exact bytes pinned by the independent
        # reviewer. No actual evidence, manifest collector, file or journal writer.
        self.archive = b"synthetic-delta:" + v._canonical(self.proposal)
        self.intent = d.Intent(l.digest(self.head),l.digest(self.proposal),
            anchor(self.proposal.candidate),v._hash(self.archive),len(self.archive),
            d._subject(self.proposal.candidate),BOOT,EPOCH,NOW,NOW+5*NS,True,True)

    def inputs(self, head=None, *, stage_j=ABSENT, stage_a=ABSENT,
               current=None, base=None, trust_delta=None, witness_delta=None,
               view_delta=None, witness_signer=AUTHORITY, view_signer=OTHER):
        head=self.head if head is None else head
        old=self.old if current is None else current
        base=self.base_archive if base is None else base
        t=d.Trust(STORE,OWNER_KEY,OBSERVER_KEY,STORAGE_KEY,AUTHORITY_KEY,
                  head.serial,l.digest(head),NONCE,BOOT,NOW+NS,EPOCH,IDENTITY,True)
        t=replace(t,**(trust_delta or {}))
        w=d.Witness(head,t.read_challenge,t.boot_id,t.now_ns)
        w=replace(w,**(witness_delta or {}))
        view=d.View(l.digest(head),t.read_challenge,t.boot_id,t.now_ns,IDENTITY,
            durable(v._canonical(old)),ABSENT if base is None else durable(base),
            stage_j,stage_a,True,True,True,True,True,True,
            NOW+NS//4 if stage_a.state is d.State.DURABLE else 0,
            NOW+NS//2 if stage_j.state is not d.State.ABSENT else 0,
            NOW+3*NS//4 if stage_j.state is d.State.DURABLE else 0)
        view=replace(view,**(view_delta or {}))
        return (w,witness_signer.sign(d.HEAD_DOMAIN+v._canonical(w)),t,
                view,view_signer.sign(d.VIEW_DOMAIN+v._canonical(view)))

    def intent_sig(self,intent=None,signer=AUTHORITY):
        return signer.sign(d.INTENT_DOMAIN+v._canonical(self.intent if intent is None else intent))

    def begin(self,*,intent=None,sig=None,archive=None,**kwargs):
        i=self.intent if intent is None else intent
        a=self.archive if archive is None else archive
        return d.begin(*self.inputs(**kwargs),self.old,self.proposal,a,i,
                       self.intent_sig(i) if sig is None else sig,base_archive=self.base_archive)

    def pending(self):
        r=self.begin()
        assert r.state is d.Recovery.PENDING_INCOMPLETE and r.candidate_head is not None,r.reason
        assert not r.persisted and not r.execution_authorized and not r.release_authorized
        return r.candidate_head

    def commit(self,pending,*,intent=None,sig=None,archive=None,
               stage_j=None,stage_a=None,**kwargs):
        i=self.intent if intent is None else intent
        a=self.archive if archive is None else archive
        j=durable(v._canonical(self.proposal.candidate)) if stage_j is None else stage_j
        af=durable(self.archive) if stage_a is None else stage_a
        return d.commit(*self.inputs(pending,stage_j=j,stage_a=af,**kwargs),
            self.old,self.proposal,a,i,self.intent_sig(i) if sig is None else sig,
            base_archive=self.base_archive)

    def committed_head(self,pending):
        r=self.commit(pending)
        assert r.state is d.Recovery.PENDING_VERIFIED and r.candidate_head is not None,r.reason
        assert not r.persisted and not r.execution_authorized and not r.release_authorized
        return r.candidate_head

    def recovery(self,head=None,*,include_intent=False,intent=None,archive=None,**kwargs):
        extra={}
        if include_intent:
            i=self.intent if intent is None else intent
            extra=dict(proposal=self.proposal,archive=self.archive if archive is None else archive,
                       intent=i,intent_sig=self.intent_sig(i))
        return d.recover(*self.inputs(head,**kwargs),self.old,
                         base_archive=self.base_archive,**extra)

    def receipt(self):
        p,j=self.proposal,self.proposal.candidate
        return l.CommitReceipt(j.store_id,p.previous.revision,p.previous.journal_sha256,
            j.revision,l.digest(j),True,True,True,True,True,d._subject(j),True)

    def confirm(self,pending,final,*,receipt=None,signer=OTHER,**kwargs):
        rec=self.receipt() if receipt is None else receipt
        return d.confirm_transition(*self.inputs(final,current=self.proposal.candidate,
             base=self.archive,**kwargs),pending,self.old,self.proposal,self.archive,self.intent,
             self.intent_sig(),rec,signer.sign(l.COMMIT_DOMAIN+v._canonical(rec)))


def test_normal_two_cas_protocol_and_lost_ack():
    tx=Transaction()
    assert_denied(tx.recovery(),d.Recovery.STABLE_READBACK)
    p=tx.pending()
    assert p.current==tx.head.current and p.serial==1
    assert p.pending_sha256==l.digest(tx.intent)
    final=tx.committed_head(p)
    assert final.serial==2 and final.current==anchor(tx.proposal.candidate)
    assert final.pending_sha256==d.ZERO and final.last_intent_sha256==l.digest(tx.intent)
    assert_denied(tx.confirm(p,final),d.Recovery.COMMITTED_READBACK)
    # ACK lost after final CAS: read exact committed data under fresh anchor.
    # An active reservation must still be held after restart.
    result=d.recover(*tx.inputs(final,current=tx.proposal.candidate,base=tx.archive,
         trust_delta={"writer_epoch":NEW_EPOCH,"boot_id":NEW_BOOT}),tx.proposal.candidate,
         base_archive=tx.archive)
    assert_denied(result,d.Recovery.HOLD_REQUIRED)


@pytest.mark.parametrize("cut",[
    "after-intent","partial-archive","archive-file-fsync","archive-durable",
    "partial-journal","journal-file-fsync","both-durable","journal-first",
    "journal-durable-before-archive","wrong-archive","wrong-journal",
])
def test_fault_injection_before_final_anchor(cut):
    tx=Transaction()
    p=tx.pending()
    a,j=ABSENT,ABSENT
    raw=v._canonical(tx.proposal.candidate)
    if cut=="partial-archive": a=partial(tx.archive[:12])
    elif cut=="archive-file-fsync": a=partial(tx.archive,file_synced=True)
    elif cut=="archive-durable": a=durable(tx.archive)
    elif cut=="partial-journal": a,j=durable(tx.archive),partial(raw[:12])
    elif cut=="journal-file-fsync": a,j=durable(tx.archive),partial(raw,file_synced=True)
    elif cut=="both-durable": a,j=durable(tx.archive),durable(raw)
    elif cut=="journal-first": j=partial(raw)
    elif cut=="journal-durable-before-archive": a,j=partial(tx.archive),durable(raw)
    elif cut=="wrong-archive": a,j=durable(b"bad"),durable(raw)
    elif cut=="wrong-journal": a,j=durable(tx.archive),durable(b"bad")
    state=(d.Recovery.PENDING_VERIFIED if cut=="both-durable" else
           d.Recovery.FREEZE if cut in ("journal-first","journal-durable-before-archive",
                                      "wrong-archive","wrong-journal") else
           d.Recovery.PENDING_INCOMPLETE)
    assert_denied(tx.recovery(p,include_intent=True,stage_j=j,stage_a=a,
                              trust_delta={"writer_epoch":NEW_EPOCH,"boot_id":NEW_BOOT}),state)
    # Restart cannot use the normal commit function, even with both files durable.
    assert_denied(tx.commit(p,stage_j=j,stage_a=a,trust_delta={"writer_epoch":NEW_EPOCH}))


@pytest.mark.parametrize("delta",[
    {"latest_serial":2},{"latest_sha256":"e"*64},{"latest_serial":True},
    {"store_id":NEW_BOOT},{"anchor_key_hex":STORAGE_KEY},{"observer_key_hex":OWNER_KEY},
    {"read_challenge":d.ZERO},{"boot_id":"invalid"},{"now_ns":True},
])
def test_independent_anchor_and_key_separation(delta):
    tx=Transaction()
    assert_denied(tx.begin(trust_delta=delta))


@pytest.mark.parametrize("delta",[
    {"read_challenge":"e"*64},{"boot_id":NEW_BOOT},{"observed_ns":NOW-6*NS},
    {"observed_ns":NOW+2*NS},{"observed_ns":True},
])
def test_stale_witness_and_replay(delta):
    tx=Transaction()
    assert_denied(tx.begin(witness_delta=delta))


@pytest.mark.parametrize("delta",[
    {"head_sha256":"e"*64},{"read_challenge":"e"*64},{"boot_id":NEW_BOOT},
    {"observed_ns":NOW},{"observed_ns":NOW+2*NS},{"exclusive_writer":False},
    {"complete_visibility":False},{"protected_store":False},{"no_alias_or_fallback":False},
    {"no_unclassified_objects":False},{"budget_intact":False},{"exclusive_writer":1},
    {"current_journal":ABSENT},{"current_archive":durable(b"unexpected")},
])
def test_storage_view_must_be_fresh_complete_and_protected(delta):
    tx=Transaction()
    assert_denied(tx.begin(view_delta=delta))


def test_wrong_signers_and_domain_separation():
    tx=Transaction()
    assert_denied(tx.begin(witness_signer=OTHER))
    assert_denied(tx.begin(view_signer=AUTHORITY))
    assert_denied(tx.begin(sig=tx.intent_sig(signer=OTHER)))
    assert_denied(tx.begin(sig=AUTHORITY.sign(d.HEAD_DOMAIN+v._canonical(tx.intent))))


@pytest.mark.parametrize("delta",[
    {"base_head_sha256":"e"*64},{"proposal_sha256":"e"*64},
    {"archive_sha256":"e"*64},{"archive_bytes":1},{"archive_bytes":True},
    {"archive_subject_sha256":"e"*64},{"transition_reviewed":False},
    {"budget_qualified":False},{"boot_id":NEW_BOOT},{"writer_epoch":NEW_EPOCH},
    {"issued_ns":NOW+2*NS},{"deadline_ns":NOW},{"deadline_ns":NOW+6*NS},
])
def test_even_authority_signed_bad_intent_refused(delta):
    tx=Transaction()
    assert_denied(tx.begin(intent=replace(tx.intent,**delta)))


def test_pending_cannot_be_replaced_or_rebegun():
    tx=Transaction()
    p=tx.pending()
    assert_denied(tx.begin(head=p))
    assert_denied(tx.recovery(p))
    assert_denied(tx.recovery(p,include_intent=True,archive=b"tampered"))
    assert_denied(tx.commit(p,intent=replace(tx.intent,budget_qualified=False)))
    assert_denied(tx.commit(p,archive=b"tampered"))


def test_pending_anchor_rollback_is_detected_even_if_disk_old():
    tx=Transaction()
    p=tx.pending()
    # Restored old journal, valid old signatures, independently current pending
    # head from outside disk's rollback domain: must never accept old head.
    assert_denied(tx.recovery(trust_delta={"latest_serial":p.serial,
                                          "latest_sha256":l.digest(p)}))
    assert_denied(tx.recovery(p,include_intent=True),d.Recovery.PENDING_INCOMPLETE)


def test_unclassified_staging_before_begin_freezes():
    tx=Transaction()
    for field in ("stage_j","stage_a"):
        kw={field:partial(b"orphan")}
        assert_denied(tx.begin(**kw))
        assert_denied(tx.recovery(**kw))


@pytest.mark.parametrize("delta",[
    {"writer_epoch":NEW_EPOCH},{"boot_id":NEW_BOOT},{"now_ns":NOW+6*NS},
])
def test_normal_commit_requires_original_live_epoch_and_deadline(delta):
    tx=Transaction()
    assert_denied(tx.commit(tx.pending(),trust_delta=delta))


@pytest.mark.parametrize("field",[
    "protected_regular","fsynced_file","fsynced_directory","independent_readback"
])
@pytest.mark.parametrize("artifact",["stage_j","stage_a"])
def test_claimed_durable_requires_all_durability_facts(field,artifact):
    tx=Transaction()
    raw=v._canonical(tx.proposal.candidate) if artifact=="stage_j" else tx.archive
    assert_denied(tx.commit(tx.pending(),**{artifact:replace(durable(raw),**{field:False})}))


@pytest.mark.parametrize("delta",[
    {"compare_and_swap":False},{"anchor_advanced":False},{"fsync_file":False},
    {"fsync_directory":False},{"independent_readback":False},
    {"archive_fsynced_and_readback":False},{"archive_subject_sha256":"e"*64},
    {"old_revision":1},{"new_revision":2},{"new_sha256":"e"*64},
])
def test_3c_receipt_not_accepted_without_matching_durable_cas(delta):
    tx=Transaction()
    p=tx.pending()
    final=tx.committed_head(p)
    assert_denied(tx.confirm(p,final,receipt=replace(tx.receipt(),**delta)))


def test_final_receipt_wrong_signer_and_pending_head():
    tx=Transaction()
    p=tx.pending()
    final=tx.committed_head(p)
    assert_denied(tx.confirm(p,final,signer=AUTHORITY))
    assert_denied(tx.confirm(p,p))


@pytest.mark.parametrize("failure",["lost-journal","lost-archive","tampered-archive","staging-orphan"])
def test_after_anchor_advanced_no_fallback_to_old_revision(failure):
    tx=Transaction()
    p=tx.pending()
    final=tx.committed_head(p)
    kw={}
    if failure=="lost-journal": kw={"view_delta":{"current_journal":ABSENT}}
    elif failure=="lost-archive": kw={"view_delta":{"current_archive":ABSENT}}
    elif failure=="tampered-archive": kw={"view_delta":{"current_archive":durable(b"bad")}}
    else: kw={"stage_j":partial(b"orphan")}
    assert_denied(tx.confirm(p,final,**kw))
    assert_denied(d.recover(*tx.inputs(final,current=tx.proposal.candidate,base=tx.archive,**kw),
                            tx.proposal.candidate,base_archive=tx.archive))
    assert_denied(tx.recovery(trust_delta={"latest_serial":final.serial,
                                          "latest_sha256":l.digest(final)}))


def commit_fixture(f,head,base,proposal):
    tx=Transaction(f,head=head,base_archive=base,proposal=proposal)
    p=tx.pending()
    final=tx.committed_head(p)
    assert_denied(tx.confirm(p,final),d.Recovery.COMMITTED_READBACK)
    f.j=proposal.candidate
    return final,tx.archive


@pytest.mark.parametrize("op",list(c.Operation))
def test_all_3c_transitions_through_3d_storage_contract(op):
    f=Fixture(op)
    head=d.Head(STORE,0,anchor(f.j),d.ZERO,0,d.ZERO,PROTECTION)
    base=None
    head,base=commit_fixture(f,head,base,f.reserve())
    for make in (
        lambda:f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0)),
        lambda:f.event(l.Kind.SANDBOX,1,sample=f.sample(1,0),boundary=f.bound),
        lambda:f.event(l.Kind.START,2,sample=f.sample(2,1),process=f.proc),
        f.checkpoint,f.exit,f.stopped,f.seal,
    ):
        head,base=commit_fixture(f,head,base,f.proposal(make()))
    proposal=f.proposal(f.cleaned(),final=f.o,final_sig=sign_o(f.o))
    head,base=commit_fixture(f,head,base,proposal)
    assert head.serial==18 and head.current.revision==9 and f.j.active is None
    assert f.j.used and f.j.last_completed_sha256!=d.ZERO
    # Readback of completion only, no slot authority.
    tx=Transaction.__new__(Transaction)
    tx.old=f.j; tx.head=head; tx.base_archive=base
    assert_denied(tx.recovery(),d.Recovery.STABLE_READBACK)
    assert f.reserve().candidate is None


def test_hold_commit_and_sticky_recovery():
    f=Fixture()
    head=d.Head(STORE,0,anchor(f.j),d.ZERO,0,d.ZERO,PROTECTION)
    head,base=commit_fixture(f,head,None,f.reserve())
    prop=l.recover(f.j,anchor(f.j))
    head,base=commit_fixture(f,head,base,prop)
    assert f.j.active.phase is l.Phase.HOLD and f.j.used
    tx=Transaction.__new__(Transaction)
    tx.old=f.j; tx.head=head; tx.base_archive=base
    assert_denied(tx.recovery(),d.Recovery.HOLD_LATCHED)
    assert f.reserve().candidate is None
    # A manually constructed candidate cannot erase HOLD/tombstones.
    forged=l.Journal(STORE,f.j.revision+1,head.current.journal_sha256,
                     f.j.used,None,"f"*64)
    tx.proposal=l.Proposal(head.current,forged,())
    tx.archive=b"forged"
    tx.intent=d.Intent(l.digest(head),l.digest(tx.proposal),anchor(forged),
        v._hash(tx.archive),len(tx.archive),d._subject(forged),BOOT,EPOCH,NOW,NOW+5*NS,True,True)
    assert_denied(tx.begin())


def test_non_genesis_current_archive_must_be_exact_bytes():
    tx=Transaction()
    final=tx.committed_head(tx.pending())
    result=d.recover(*tx.inputs(final,current=tx.proposal.candidate,base=tx.archive),
        tx.proposal.candidate,base_archive=b"tampered")
    assert_denied(result)


def test_source_has_no_live_storage_or_signing_io():
    import ast
    from pathlib import Path
    tree=ast.parse(Path(d.__file__).read_text())
    assert not any(isinstance(n,ast.Name) and n.id in
        {"open","exec","eval","__import__","__name__"} for n in ast.walk(tree))
    assert not any(isinstance(n,ast.Import) and any(a.name in
        {"os","subprocess","socket","sqlite3","pathlib","signal"} for a in n.names)
        for n in ast.walk(tree))

@pytest.mark.parametrize("delta",[
    {"anchor_outside_restore_domain":False},{"anchor_outside_restore_domain":1},
    {"storage_key_hex":AUTHORITY_KEY},{"owner_key_hex":"a"*64},
    {"observer_key_hex":"b"*64},
    {"expected_store":replace(IDENTITY,directory=replace(DIRECTORY,uid=1904))},
])
def test_anchor_pins_keyset_and_independent_restore_boundary(delta):
    tx=Transaction()
    assert_denied(tx.begin(trust_delta=delta))


@pytest.mark.parametrize("delta",[
    {"path":"/tmp/light-development"},{"realpath":"/tmp/alias"},
    {"inode":556},{"uid":1904},{"gid":1904},{"mode":0o775},
    {"acl_sha256":"a"*64},{"mount_id":3},{"device":(8,1)},
])
def test_protected_store_identity_not_just_path(delta):
    tx=Transaction()
    changed=replace(IDENTITY,directory=replace(DIRECTORY,**delta))
    assert_denied(tx.begin(view_delta={"store":changed}))


@pytest.mark.parametrize("delta",[
    {"uuid":"77777777-7777-7777-7777-777777777777"},
    {"mount_id":3},{"host_rw":False},{"fs_type":"tmpfs"},
])
def test_store_mount_must_match_protected_pin(delta):
    tx=Transaction()
    assert_denied(tx.begin(view_delta={"store":replace(IDENTITY,mount=replace(MOUNT,**delta))}))


def test_partial_file_must_remain_protected_and_bounded():
    tx=Transaction()
    p=tx.pending()
    for af in (replace(partial(b"x"),protected_regular=False),
               replace(partial(b"x"),size=d.MAX_DELTA_BYTES+1)):
        assert_denied(tx.recovery(p,include_intent=True,stage_a=af))


def test_boolean_revision_not_a_valid_anchor():
    tx=Transaction()
    assert_denied(tx.begin(intent=replace(tx.intent,next_journal=replace(
        tx.intent.next_journal,revision=True))))


def test_old_pending_writer_does_not_inherit_new_keyset():
    tx=Transaction()
    p=tx.pending()
    # Even a new independently shaped context cannot silently rotate keys.
    assert_denied(tx.commit(p,trust_delta={"owner_key_hex":"f"*64}))


def test_no_early_completion_and_no_replay_tombstone_loss():
    f=Fixture()
    head=d.Head(STORE,0,anchor(f.j),d.ZERO,0,d.ZERO,PROTECTION)
    head,base=commit_fixture(f,head,None,f.reserve())
    for bad in (l.Journal(STORE,2,head.current.journal_sha256,f.j.used,None,"f"*64),
                replace(f.j,revision=2,previous_sha256=head.current.journal_sha256,used=())):
        prop=l.Proposal(head.current,bad,())
        tx=Transaction(f,head=head,base_archive=base,proposal=prop)
        assert_denied(tx.begin())

@pytest.mark.parametrize("delta",[
    {"archive_durable_ns":0},{"journal_started_ns":0},
    {"journal_started_ns":NOW+NS//8},{"journal_durable_ns":NOW+NS//8},
    {"journal_durable_ns":NOW+6*NS},{"archive_durable_ns":True},
])
def test_both_durable_without_ordered_stage_receipt_freezes(delta):
    tx=Transaction()
    p=tx.pending()
    assert_denied(tx.commit(p,view_delta=delta))
    assert_denied(tx.recovery(p,include_intent=True,stage_j=durable(v._canonical(tx.proposal.candidate)),
                              stage_a=durable(tx.archive),view_delta=delta))


def test_normal_commit_cannot_use_future_stage_receipt():
    tx=Transaction()
    assert_denied(tx.commit(tx.pending(),view_delta={"journal_durable_ns":NOW+2*NS}))


def test_stable_head_with_orphan_stage_timestamp_freezes():
    tx=Transaction()
    assert_denied(tx.begin(view_delta={"archive_durable_ns":NOW}))
    assert_denied(tx.recovery(view_delta={"archive_durable_ns":NOW}))
