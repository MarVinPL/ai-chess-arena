"""3C: fabricated signed events and journal readbacks; never execute tools."""
from dataclasses import replace
import pytest

from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from test_light_development_evidence import (
    build, sign_p, sign_o, OWNER, OWNER_KEY, OBSERVER, OTHER, CHALLENGE,
    INVOCATION, BOOT, NOW, NS,
)

STORE = "55555555-5555-5555-5555-555555555555"
STORAGE_KEY = OTHER.public_key().public_bytes_raw().hex()
NEW_BOOT = "66666666-6666-6666-6666-666666666666"
HOST = l.Namespaces(10,11,12,13,14)
TASK = l.Namespaces(20,21,22,13,14)


def anchor(j):
    return l.Anchor(j.store_id,j.revision,l.digest(j))


def verify_commit(proposal, *, delta=None, signed_by=OTHER, readback=None):
    j=proposal.candidate
    a=anchor(j) if readback is None else readback
    r=l.CommitReceipt(j.store_id,proposal.previous.revision,
                      proposal.previous.journal_sha256,j.revision,l.digest(j),
                      True,True,True,True,True,
                      l.digest(j.active) if j.active is not None else j.last_completed_sha256,
                      True)
    if delta:
        r=replace(r,**delta)
    sig=signed_by.sign(l.COMMIT_DOMAIN+v._canonical(r))
    return l.confirm(proposal,r,sig,storage_key_hex=STORAGE_KEY,current_anchor=a)


def committed(proposal):
    assert proposal.candidate is not None, proposal.reasons
    assert not proposal.persisted and not proposal.execution_authorized and not proposal.release_authorized
    assert verify_commit(proposal)
    return proposal.candidate


class Fixture:
    def __init__(self,op=c.Operation.RUST_VERSION):
        self.plan,self.pins,self.o=build(op)
        # 3B reference observation is a synthetic shape; actual-start backup
        # and every checkpoint require a fresh conservative full window.
        self.pin_sig=sign_p(self.pins)
        self.policy=l.Policy(l.digest(self.pins),STORAGE_KEY,STORE,HOST,
                             "/arena-light/"+INVOCATION,100_000,20_000,4096,4096)
        self.policy_sig=OWNER.sign(l.POLICY_DOMAIN+v._canonical(self.policy))
        self.j=l.Journal(STORE,0,l.ZERO,(),None)
        self.bound=l.Boundary(TASK,self.policy.cgroup_path,(0,29),50,800,"cgroup2")
        self.proc=l.Process(1234,3333,"c"*64,self.bound,self.pins.expected.executable,
                            self.pins.expected.executor_uid,self.pins.expected.executor_gid)

    def ctx(self,t=0,**kw):
        base=l.Context(OWNER_KEY,STORAGE_KEY,CHALLENGE,INVOCATION,BOOT,NOW+t*NS)
        return replace(base,**kw)

    def reserve(self,**kw):
        return l.reserve(self.j,anchor(self.j),self.plan,self.pins,self.pin_sig,
                         self.policy,self.policy_sig,kw.get("ctx",self.ctx()))

    def sample(self,t,tasks,output=0,**kw):
        h=self.o.preflight
        if t:
            h=replace(h,observed_ns=NOW+t*NS,backup_observed_ns=NOW+t*NS,
                      backup_clear_until_ns=NOW+(t+300)*NS)
        u=l.Usage(t*100,1024 if tasks else 0,4096,0,tasks,1024,2,
                  t*100,t*10,0,t*10,output)
        members=tuple(l.Member(self.proc.pid+i,self.proc.pid,self.proc.start_ticks+i,
                               l.digest(self.bound),self.proc.uid,self.proc.gid)
                      for i in range(tasks))
        return replace(l.Sample(h,self.o.sandbox,u,members,True,True,True,True),**kw)

    def event(self,kind,t,**kw):
        x=self.j.active
        return l.Event(x.attempt_sha256,x.sequence+1,x.prefix_sha256,kind,NOW+t*NS,
                       self.pins.observer_code_sha256,self.pins.observer_uid,
                       self.pins.observer_gid,True,**kw)

    def proposal(self,event,*,ctx=None,signature=None,final=None,final_sig=None,a=None):
        sig=OBSERVER.sign(l.EVENT_DOMAIN+v._canonical(event)) if signature is None else signature
        ctx=self.ctx(now_ns=event.at_ns) if ctx is None else ctx
        return l.advance(self.j,anchor(self.j) if a is None else a,self.plan,self.pins,
                         self.pin_sig,self.policy,self.policy_sig,ctx,event,sig,
                         final_observation=final,final_signature=final_sig)

    def take(self,event,**kw):
        prop=self.proposal(event,**kw)
        assert not prop.reasons,prop.reasons
        self.j=committed(prop)
        return self.j

    def start(self):
        self.j=committed(self.reserve())
        self.take(self.event(l.Kind.PREFLIGHT,0,sample=self.sample(0,0)))
        self.take(self.event(l.Kind.SANDBOX,1,sample=self.sample(1,0),boundary=self.bound))
        self.take(self.event(l.Kind.START,2,sample=self.sample(2,1),process=self.proc))

    def checkpoint(self):
        return self.event(l.Kind.CHECKPOINT,5,sample=self.sample(5,1),process=self.proc)

    def exit(self):
        return self.event(l.Kind.EXIT,9,sample=self.sample(9,0,len(self.o.stdout)),process=self.proc)

    def stopped(self):
        stop=l.Stop(self.proc,True,True,False,(),True,True,0)
        return self.event(l.Kind.STOPPED,10,sample=self.sample(10,0,len(self.o.stdout)),stop=stop)

    def quiescent(self):
        self.start()
        self.take(self.checkpoint())
        self.take(self.exit())
        self.take(self.stopped())

    def seal(self):
        x=self.j.active
        seal=l.Seal(x.attempt_sha256,x.prefix_sha256,"9"*64,100_000,8,NOW+12*NS,True,90)
        return self.event(l.Kind.SEAL,12,seal=seal,
                          seal_signature_hex=OTHER.sign(l.SEAL_DOMAIN+v._canonical(seal)).hex())

    def cleaned(self):
        return self.event(l.Kind.CLEANED,14,final_observation_sha256=l.digest(self.o))


def held(prop):
    assert prop.reasons and prop.hold_requested
    assert not prop.execution_authorized and not prop.release_authorized and not prop.persisted
    if prop.candidate is not None:
        assert prop.candidate.active.phase is l.Phase.HOLD
        assert prop.candidate.active.hold_reason
        assert committed(prop).active.phase is l.Phase.HOLD


@pytest.mark.parametrize("op",list(c.Operation))
def test_full_lifecycle_offline(op):
    f=Fixture(op)
    f.quiescent()
    f.take(f.seal())
    final=f.proposal(f.cleaned(),final=f.o,final_sig=sign_o(f.o))
    assert not final.reasons,final.reasons
    assert final.candidate.active is None
    assert final.candidate.last_completed_sha256!=l.ZERO
    assert final.candidate.used==(l.Used(CHALLENGE,INVOCATION),)
    assert final.candidate.revision==9
    f.j=committed(final)
    held(f.reserve())


@pytest.mark.parametrize("delta",[
    {"owner_key_hex":STORAGE_KEY},{"storage_key_hex":OWNER_KEY},
    {"challenge":"a"*64},{"invocation_id":STORE},{"boot_id":NEW_BOOT},
    {"now_ns":NOW+301*NS},{"now_ns":True},
])
def test_bad_protected_context(delta):
    f=Fixture()
    held(f.reserve(ctx=f.ctx(**delta)))


@pytest.mark.parametrize("delta",[
    {"read_bytes_max":0},{"write_bytes_max":-1},{"root_log_bytes_max":c.MIB+1},
    {"output_bytes_max":8193},{"cgroup_path":"/"},{"cgroup_path":"/arena-light/../"+INVOCATION},
    {"host_namespaces":l.Namespaces(True,11,12,13,14)},{"store_id":NEW_BOOT},
    {"storage_key_hex":OWNER_KEY},{"pin_sha256":"a"*64},
])
def test_bad_owner_policy(delta):
    f=Fixture()
    f.policy=replace(f.policy,**delta)
    f.policy_sig=OWNER.sign(l.POLICY_DOMAIN+v._canonical(f.policy))
    held(f.reserve())


def test_bad_owner_or_policy_signature():
    f=Fixture()
    f.pin_sig=b"x"*64
    held(f.reserve())
    f.pin_sig=sign_p(f.pins)
    f.policy_sig=OBSERVER.sign(l.POLICY_DOMAIN+v._canonical(f.policy))
    held(f.reserve())


@pytest.mark.parametrize("delta",[
    {"compare_and_swap":False},{"fsync_file":False},{"fsync_directory":False},
    {"independent_readback":False},{"anchor_advanced":False},{"new_revision":2},
    {"old_revision":1},{"old_sha256":"e"*64},{"new_sha256":"e"*64},
    {"store_id":NEW_BOOT},{"fsync_file":1},
])
def test_readback_must_match_cas_and_durability(delta):
    f=Fixture()
    p=f.reserve()
    assert not verify_commit(p,delta=delta)


def test_wrong_storage_signature_and_stale_anchor():
    f=Fixture()
    p=f.reserve()
    assert not verify_commit(p,signed_by=OWNER)
    assert not verify_commit(p,readback=anchor(f.j))
    assert not l.confirm(p,None,b"",storage_key_hex=STORAGE_KEY,current_anchor=anchor(f.j))


def test_anchor_rollback_and_invalid_reservation():
    f=Fixture()
    old=f.j
    f.j=committed(f.reserve())
    assert l.recover(old,anchor(f.j)).candidate is None
    held(l.recover(old,anchor(f.j)))
    assert not l._anchor_valid(replace(f.j,used=()),anchor(f.j))


@pytest.mark.parametrize("delta",[
    {"pid":4321},{"pid":1},{"start_ticks":3334},{"pidfd_token_sha256":"e"*64},
    {"uid":1902},{"gid":1902},{"pid":True},
])
def test_pid_reuse_or_identity_change(delta):
    f=Fixture()
    f.start()
    event=f.checkpoint()
    held(f.proposal(replace(event,process=replace(f.proc,**delta))))


@pytest.mark.parametrize("field,value",[
    ("pid",10),("mount",11),("network",12),("user",15),("cgroup",16),
])
def test_namespace_change_after_start(field,value):
    f=Fixture()
    f.start()
    b=replace(f.bound,namespaces=replace(f.bound.namespaces,**{field:value}))
    held(f.proposal(replace(f.checkpoint(),process=replace(f.proc,boundary=b))))


@pytest.mark.parametrize("delta",[
    {"cgroup_inode":801},{"cgroup_mount_id":51},{"cgroup_device":(0,30)},
    {"cgroup_path":"/wrong/"+INVOCATION},
])
def test_cgroup_identity_change(delta):
    f=Fixture()
    f.start()
    held(f.proposal(replace(f.checkpoint(),process=replace(f.proc,boundary=replace(f.bound,**delta)))))


@pytest.mark.parametrize("field",["pid","mount","network"])
def test_sandbox_must_have_private_namespaces(field):
    f=Fixture()
    f.j=committed(f.reserve())
    f.take(f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0)))
    b=replace(f.bound,namespaces=replace(f.bound.namespaces,**{field:getattr(HOST,field)}))
    held(f.proposal(f.event(l.Kind.SANDBOX,1,sample=f.sample(1,0),boundary=b)))


@pytest.mark.parametrize("delta",[
    {"root_free_bytes":0},{"data_free_bytes":0},{"root_free_inodes":0},
    {"data_free_inodes":0},{"available_ram_bytes":0},{"free_swap_bytes":0},
    {"load1_milli":1001},{"psi_cpu_some":1001},{"psi_memory_some":1001},
    {"psi_memory_full":1001},{"psi_io_some":1001},{"psi_io_full":1001},
    {"consumers_clear":False},{"services_healthy":False},{"backup_clear":False},
    {"backup_clear_until_ns":NOW+300*NS},{"observed_ns":NOW+4*NS},
    {"boot_id":NEW_BOOT},{"inputs_requalified":False},
])
def test_every_checkpoint_has_host_gates(delta):
    f=Fixture()
    f.start()
    e=f.checkpoint()
    held(f.proposal(replace(e,sample=replace(e.sample,host=replace(e.sample.host,**delta)))))


@pytest.mark.parametrize("delta",[
    {"memory_peak":256*c.MIB+1},{"memory_current":8192},{"swap_current":1},
    {"tasks_current":33},{"tasks_current":0},{"scratch_bytes":64*c.MIB+1},
    {"scratch_inodes":4097},{"read_bytes":100001},{"write_bytes":20001},
    {"root_log_bytes":4097},{"output_bytes":4097},{"cpu_usec":1},
    {"memory_peak":1},{"read_bytes":1},{"write_bytes":1},{"root_log_bytes":1},
    {"output_bytes":True},
])
def test_checkpoint_resource_bounds_and_monotonic_counters(delta):
    f=Fixture()
    f.start()
    e=f.checkpoint()
    held(f.proposal(replace(e,sample=replace(e.sample,usage=replace(e.sample.usage,**delta)))))


@pytest.mark.parametrize("delta",[
    {"identity_verified":False},{"complete_visibility":False},{"inputs_intact":False},
    {"no_foreign_or_escaped_tasks":False},{"complete_visibility":1},
])
def test_observer_must_report_complete_visibility(delta):
    f=Fixture()
    f.start()
    e=f.checkpoint()
    held(f.proposal(replace(e,sample=replace(e.sample,**delta))))


@pytest.mark.parametrize("delta",[
    {"network_isolated":False},{"toolchain_ro":False},{"memory_max_bytes":128*c.MIB},
    {"cpu_quota_percent":20},{"swap_max_bytes":1},{"no_delegation_or_restart":False},
])
def test_effective_controls_cannot_change_mid_session(delta):
    f=Fixture()
    f.start()
    e=f.checkpoint()
    held(f.proposal(replace(e,sample=replace(e.sample,sandbox=replace(e.sample.sandbox,**delta)))))


@pytest.mark.parametrize("delta",[
    {"attempt_sha256":"f"*64},{"sequence":1},{"sequence":True},{"previous_sha256":"f"*64},
    {"at_ns":NOW+8*NS},{"at_ns":NOW+2*NS},{"kind":l.Kind.SEAL},
    {"boundary":None,"final_observation_sha256":"e"*64},
])
def test_event_replay_order_and_unexpected_fields(delta):
    f=Fixture()
    f.start()
    held(f.proposal(replace(f.checkpoint(),**delta)))


def test_event_signature_domain_and_key():
    f=Fixture()
    f.start()
    e=f.checkpoint()
    for sig in (OWNER.sign(l.EVENT_DOMAIN+v._canonical(e)),
                OBSERVER.sign(v.OBS_DOMAIN+v._canonical(e)),b"short"):
        held(f.proposal(e,signature=sig))


@pytest.mark.parametrize("delta",[
    {"pidfd_exit_confirmed":False},{"same_cgroup":False},{"cgroup_populated":True},
    {"members":(1234,)},{"no_writers":False},{"complete_visibility":False},
    {"exit_code":1},{"exit_code":True},{"cgroup_populated":0},
])
def test_stop_requires_original_handle_empty_cgroup_and_quiescence(delta):
    f=Fixture()
    f.start()
    f.take(f.checkpoint())
    f.take(f.exit())
    e=f.stopped()
    held(f.proposal(replace(e,stop=replace(e.stop,**delta))))


@pytest.mark.parametrize("delta",[
    {"attempt_sha256":"f"*64},{"prefix_sha256":"e"*64},{"manifest_sha256":l.ZERO},
    {"bytes":1},{"bytes":4*c.MIB+1},{"files":17},{"retention_days":89},
    {"fsynced_and_readback":False},{"verified_at_ns":NOW+11*NS},
])
def test_seal_signed_by_storage_and_bound_to_prefix(delta):
    f=Fixture()
    f.quiescent()
    e=f.seal()
    seal=replace(e.seal,**delta)
    sig=OTHER.sign(l.SEAL_DOMAIN+v._canonical(seal)).hex()
    held(f.proposal(replace(e,seal=seal,seal_signature_hex=sig)))


def test_wrong_seal_signer_and_cleanup_before_seal():
    f=Fixture()
    f.quiescent()
    held(f.proposal(f.cleaned(),final=f.o,final_sig=sign_o(f.o)))
    e=f.seal()
    held(f.proposal(replace(e,seal_signature_hex=OBSERVER.sign(l.SEAL_DOMAIN+v._canonical(e.seal)).hex())))


@pytest.mark.parametrize("delta",[
    {"started_ns":NOW+3*NS},{"sandbox_ns":NOW+2*NS},{"finished_ns":NOW+8*NS},
    {"stopped_ns":NOW+11*NS},{"evidence_ns":NOW+13*NS},
    {"cleanup_ns":NOW+13*NS},{"polls_ns":(NOW,NOW+4*NS,NOW+9*NS,NOW+10*NS)},
    {"stdout":"bad\n"},
])
def test_final_observation_matches_exact_lifecycle(delta):
    f=Fixture()
    f.quiescent()
    f.take(f.seal())
    o=replace(f.o,**delta)
    e=replace(f.cleaned(),final_observation_sha256=l.digest(o))
    held(f.proposal(e,final=o,final_sig=sign_o(o)))


def test_combined_evidence_budget_not_just_3b_payload():
    f=Fixture()
    f.quiescent()
    f.take(f.seal())
    o=replace(f.o,completion=replace(f.o.completion,evidence_bytes=100_000))
    e=replace(f.cleaned(),final_observation_sha256=l.digest(o))
    held(f.proposal(e,final=o,final_sig=sign_o(o)))


def test_hold_persists_in_model_and_no_resume_or_new_attempt():
    f=Fixture()
    f.start()
    p=f.proposal(replace(f.checkpoint(),sequence=1))
    held(p)
    f.j=committed(p)
    old=f.j
    held(f.reserve())
    held(f.proposal(f.checkpoint()))
    assert l.recover(f.j,anchor(f.j)).candidate is None
    assert f.j==old and f.j.active.phase is l.Phase.HOLD


def test_recovery_active_even_same_boot_and_across_boot():
    f=Fixture()
    f.start()
    held(l.recover(f.j,anchor(f.j)))
    held(l.check_deadline(f.j,anchor(f.j),f.ctx(3,boot_id=NEW_BOOT)))


def test_missing_checkpoint_even_without_observer_event():
    f=Fixture()
    f.start()
    ok=l.check_deadline(f.j,anchor(f.j),f.ctx(5))
    assert ok.candidate is None and not ok.reasons
    held(l.check_deadline(f.j,anchor(f.j),f.ctx(8)))
    held(l.check_deadline(f.j,anchor(f.j),f.ctx(1)))


def test_replay_one_dimension_and_capacity():
    f=Fixture()
    # Synthetic trusted prior journal: completed, tombstones preserved.
    for used in (l.Used(CHALLENGE,STORE),l.Used("b"*64,INVOCATION)):
        f.j=l.Journal(STORE,10,"e"*64,(used,),None,"f"*64)
        held(f.reserve())
    # Capacity exhaustion is deliberately fail-closed, not tombstone eviction.
    used=tuple(l.Used(f"{i:064x}",f"77777777-7777-7777-7777-{i:012x}")
               for i in range(l.MAX_USED))
    f.j=l.Journal(STORE,l.MAX_USED,"e"*64,used,None,"f"*64)
    held(f.reserve())


def test_no_live_authority_source():
    import ast
    from pathlib import Path
    tree=ast.parse(Path(l.__file__).read_text())
    assert not any(isinstance(n,ast.Name) and n.id in
                   {"open","exec","eval","__import__","__name__"} for n in ast.walk(tree))
    assert not any(isinstance(n,ast.Import) and any(a.name in
                   {"os","subprocess","socket","signal","pathlib","sqlite3"} for a in n.names)
                   for n in ast.walk(tree))

@pytest.mark.parametrize("delta",[
    {"archive_fsynced_and_readback":False},{"archive_subject_sha256":"e"*64},
])
def test_journal_requires_archive_readback(delta):
    f=Fixture()
    assert not verify_commit(f.reserve(),delta=delta)


@pytest.mark.parametrize("delta",[
    {"observer_code_sha256":"a"*64},{"observer_uid":1901},
    {"observer_gid":1901},{"protected_observer":False},{"observer_uid":True},
])
def test_every_event_binds_protected_observer_claim(delta):
    f=Fixture()
    f.start()
    held(f.proposal(replace(f.checkpoint(),**delta)))


@pytest.mark.parametrize("delta",[
    {"tid":1},{"tgid":4321},{"start_ticks":3334},{"boundary_sha256":"a"*64},
    {"uid":1902},{"gid":1902},{"tid":True},
])
def test_membership_identity(delta):
    f=Fixture()
    f.start()
    e=f.checkpoint()
    members=(replace(e.sample.members[0],**delta),)
    held(f.proposal(replace(e,sample=replace(e.sample,members=members))))


def test_exact_membership_count_and_leader_presence():
    f=Fixture()
    f.start()
    e=f.checkpoint()
    member=e.sample.members[0]
    for members in ((),(member,member),(replace(member,tid=member.tid+1),)):
        held(f.proposal(replace(e,sample=replace(e.sample,members=members))))


def test_two_threads_same_process_allowed_in_model():
    f=Fixture()
    f.start()
    e=replace(f.checkpoint(),sample=f.sample(5,2))
    f.take(e)
    assert f.j.active.usage.tasks_current==2


def test_checkpoint_while_stopping():
    f=Fixture()
    f.start()
    f.take(f.checkpoint())
    f.take(f.event(l.Kind.CHECKPOINT,8,sample=f.sample(8,1),process=f.proc))
    f.take(f.exit())
    e=f.event(l.Kind.CHECKPOINT,12,sample=f.sample(12,0,len(f.o.stdout)),process=f.proc)
    f.take(e)
    assert f.j.active.phase is l.Phase.STOPPING
    assert f.j.active.polls_ns[-1]==NOW+12*NS
    stop=l.Stop(f.proc,True,True,False,(),True,True,0)
    f.take(f.event(l.Kind.STOPPED,14,sample=f.sample(14,0,len(f.o.stdout)),stop=stop))
    assert f.j.active.phase is l.Phase.QUIESCENT


def test_expired_pins_without_new_event():
    f=Fixture()
    f.start()
    held(l.check_deadline(f.j,anchor(f.j),f.ctx(301)))


def test_failed_hold_commit_is_not_persistence_or_release():
    f=Fixture()
    f.start()
    p=l.check_deadline(f.j,anchor(f.j),f.ctx(8))
    assert p.candidate.active.phase is l.Phase.HOLD
    assert not p.persisted and not p.release_authorized
    assert not verify_commit(p,delta={"independent_readback":False})
    # Trusted head has not advanced in this synthetic failure.
    assert f.j.active.phase is l.Phase.RUNNING
    # Recovery never assumes the previous active attempt has stopped.
    held(l.recover(f.j,anchor(f.j)))

def test_stage_markers_do_not_replace_poll():
    f=Fixture()
    f.start()
    # START was only four seconds ago, but the explicit poll is six seconds old.
    held(f.proposal(f.event(l.Kind.CHECKPOINT,6,sample=f.sample(6,1),process=f.proc)))
    held(l.check_deadline(f.j,anchor(f.j),f.ctx(6)))


def test_physical_block_writes_disallowed():
    f=Fixture()
    f.start()
    e=f.checkpoint()
    held(f.proposal(replace(e,sample=replace(e.sample,usage=replace(e.sample.usage,
                                                                    block_write_bytes=1)))))


@pytest.mark.parametrize("delta",[{"fs_type":"cgroup"},{"fs_type":"ext4"},{"cgroup_device":(0,0)}])
def test_cgroup2_boundary_required(delta):
    f=Fixture()
    f.j=committed(f.reserve())
    f.take(f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0)))
    held(f.proposal(f.event(l.Kind.SANDBOX,1,sample=f.sample(1,0),
                            boundary=replace(f.bound,**delta))))


def test_hold_keeps_previous_phase_and_process_identity():
    f=Fixture()
    f.start()
    x=f.j.active
    p=l.check_deadline(f.j,anchor(f.j),f.ctx(8))
    f.j=committed(p)
    assert f.j.active.held_from is l.Phase.RUNNING
    assert f.j.active.process==x.process and f.j.active.prefix_sha256==x.prefix_sha256
    assert f.j.used==(l.Used(CHALLENGE,INVOCATION),)

@pytest.mark.parametrize("delta",[
    {"polls_ns":()}, {"first_ns":0}, {"boundary":None},
    {"process":None}, {"total_seconds":1}, {"sequence":0},
])
def test_malformed_current_journal_even_with_matching_digest_freezes(delta):
    f=Fixture()
    f.start()
    j=replace(f.j,active=replace(f.j.active,**delta))
    a=anchor(j)
    for result in (l.recover(j,a),l.check_deadline(j,a,f.ctx(3))):
        assert result.candidate is None and result.hold_requested
