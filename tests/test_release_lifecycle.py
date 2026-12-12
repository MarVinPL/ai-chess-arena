"""Actual bounded file verification and durable lifecycle in isolated fixtures."""
from dataclasses import replace
import errno
import os
from pathlib import Path

import pytest

from tools import release_retention as r
from tools import release_slots as s
from tools import release_lifecycle as l
from test_release_slots import Fixture, request, ample
from test_release_retention import sha, manifest


class Life:
    def __init__(self,tmp_path,monkeypatch):
        self.f=Fixture(tmp_path,monkeypatch)
        self.p=self.f.p
        self.f.log.write_bytes(l.header(self.p))
        self.head=s.digest(self.f.log.read_bytes())
        self.pins={}
        self.order=[]
        self.active=()
        self.rollback=()
        self.pinned=()
        self.cancel=None
        self.q=s.Request("a"*32,sha(101),1024**2,32)

    def add(self,n,*,stage=False,content=b"release code"):
        sha1=sha(n)
        name=l._stage(self.q) if stage else sha1
        path=self.f.releases/name
        path.mkdir(mode=0o700)
        (path/"runtime").write_bytes(content)
        (path/"runtime").chmod(0o644)
        fd=r._open_base(str(path))
        try:
            tree=l.tree_digest(fd,self.p.release_mount.mount_id,self.p.uid)
        finally:
            os.close(fd)
        doc=dict(manifest(n),inventory_sha256=tree)
        raw=s.canonical(doc)
        m=path/r.MANIFEST
        m.write_bytes(raw)
        m.chmod(0o644)
        self.pins[sha1]=l.ReleasePin(sha1,s.digest(raw),doc["tree_sha"],doc["runtime_sha256"],
                                    doc["config_sha256"],doc["db_compat_sha256"],doc["origin_sha256"])
        if not stage:
            self.order.insert(0,sha1)
        return path

    def review(self,inv):
        return l.Review(inv.digest,tuple(self.pins.values()),tuple(self.order),self.active,
                        self.rollback,self.pinned,True,True,True,True,self.cancel)

    def act(self,event=None,request=None,**kw):
        provider=kw.pop("review_provider",self.review)
        head=kw.pop("expected_digest",self.head)
        ans=l.transact(self.p,head,provider,event=event,request=request,**kw)
        assert not ans["materialization_authorized"] and not ans["deletion_authorized"]
        assert not ans["execution_authorized"]
        if ans["persisted"]:
            # Simulated independently retained latest head.
            self.head=ans["ledger_sha256"]
        return ans

    def reserve(self):
        return self.act("reserve",self.q)

    def stage(self):
        return self.add(101,stage=True)

    def publish(self,path):
        # Only simulate the external authorized materializer in a fixture.
        path.rename(self.f.releases/self.q.sha)
        self.order.insert(0,self.q.sha)


@pytest.fixture
def f(tmp_path,monkeypatch):
    return Life(tmp_path,monkeypatch)


def test_lifecycle_and_durable_readback(f):
    assert f.act()["occupied_slots"]==0
    assert f.reserve()["occupied_slots"]==1
    stage=f.stage()
    ans=f.act()
    assert ans["state"]=="RECONCILE" and ans["candidates"]==[]
    assert ans["observed_transitions"]==["stage:"+f.q.token]
    assert f.act("stage",f.q)["persisted"]
    assert f.act()["occupied_slots"]==1
    f.publish(stage)
    ans=f.act()
    assert ans["state"]=="RECONCILE" and ans["occupied_slots"]==1
    assert f.act("publish",f.q)["pending_tokens"]==[]
    assert f.act()["state"]=="STABLE"
    slots,_,events=l._decode(f.f.log.read_bytes(),f.p)
    assert slots[f.q.token].phase=="published" and events==3
    assert f.head==s.digest(f.f.log.read_bytes())


def test_v2_header_blocks_old_reservation_api(f):
    with pytest.raises(s.Refused,match="header"):
        s.reserve(f.p,f.q,f.f.qual())
    assert f.f.log.read_bytes()==l.header(f.p)


def test_old_header_never_migrated(f):
    f.f.log.write_bytes(s.header(f.p))
    before=f.f.log.read_bytes()
    with pytest.raises(s.Refused,match="epoch"):
        f.act(expected_digest=s.digest(before))
    assert f.f.log.read_bytes()==before


def test_cancel_requires_exact_approval_and_never_reuses_token(f):
    f.reserve()
    with pytest.raises(s.Refused,match="cancellation"):
        f.act("cancel",f.q)
    f.cancel=(f.q.token,f.head)
    assert f.act("cancel",f.q)["occupied_slots"]==0
    with pytest.raises(s.Refused,match="reservation refused"):
        f.reserve()
    q2=replace(f.q,token="b"*32)
    assert f.act("reserve",q2)["occupied_slots"]==1


def test_cancel_cannot_clear_staged_or_observed_stage(f):
    f.reserve()
    f.stage()
    f.cancel=(f.q.token,f.head)
    with pytest.raises(s.Refused):
        f.act("cancel",f.q)
    f.act("stage",f.q)
    f.cancel=(f.q.token,f.head)
    with pytest.raises(s.Refused):
        f.act("cancel",f.q)


def test_unrecorded_publication_and_missing_stage_freeze(f):
    f.reserve()
    path=f.stage()
    f.publish(path)
    with pytest.raises(s.Refused,match="unrecorded publication"):
        f.act()


def test_staged_identity_substitution_refused(f):
    f.reserve()
    path=f.stage()
    f.act("stage",f.q)
    # Rename verified stage aside and replace with byte-identical fresh tree.
    path.rename(f.f.base/"outside-fixture")
    f.stage()
    with pytest.raises(s.Refused,match="identity changed"):
        f.act()


def test_published_disappearance_not_implicit_retirement(f):
    f.reserve()
    path=f.stage()
    f.act("stage",f.q)
    f.publish(path)
    f.act("publish",f.q)
    (f.f.releases/f.q.sha).rename(f.f.base/"outside-fixture")
    f.order.remove(f.q.sha)
    f.pins.pop(f.q.sha)
    with pytest.raises(s.Refused,match="published identity"):
        f.act()


def test_retention_protects_active_rollback_pinned_and_selectors(f):
    for i in range(1,6):
        f.add(i)
    f.active=(sha(1),)
    f.rollback=(sha(2),)
    f.pinned=(sha(3),)
    (f.f.base/"current").symlink_to("releases/"+sha(4))
    ans=f.act()
    assert ans["candidates"]==[sha(5)] and ans["occupied_slots"]==5
    with pytest.raises(s.Refused,match="reservation refused"):
        f.reserve()


def test_managed_published_release_can_be_retention_candidate_without_deletion(f):
    f.reserve()
    path=f.stage()
    f.act("stage",f.q)
    f.publish(path)
    f.act("publish",f.q)
    for i in range(1,4):
        f.add(i)
    assert f.act()["candidates"]==[f.q.sha]
    assert (f.f.releases/f.q.sha).is_dir()


@pytest.mark.parametrize("flag",["consumers_complete","writers_excluded","provenance_verified","rollback_verified"])
def test_missing_external_protection_refuses(f,flag):
    f.add(1)
    with pytest.raises(s.Refused,match="qualification"):
        f.act(review_provider=lambda inv:replace(f.review(inv),**{flag:False}))


def test_unknown_active_consumer_refuses(f):
    f.add(1)
    f.active=(sha(99),)
    with pytest.raises(s.Refused):
        f.act()


def test_protection_change_under_lock_refuses(f):
    for i in range(1,5):
        f.add(i)
    count=0
    def changed(inv):
        nonlocal count
        count+=1
        return replace(f.review(inv),active=(sha(1),) if count>1 else ())
    with pytest.raises(s.Refused,match="qualification changed"):
        f.act(review_provider=changed)


def test_common_lock_excludes_retention_while_reservation_locked(f):
    with s._locked(f.p):
        with pytest.raises(s.Refused,match="lock busy"):
            f.act()


@pytest.mark.parametrize("fault",["changed-bytes","extra-file","missing-file","mode","symlink",
                                 "hardlink","fifo","special-mode","xattr","manifest-changed"])
def test_real_tree_verification_rejects(f,fault):
    path=f.add(1)
    code=path/"runtime"
    if fault=="changed-bytes":
        code.write_bytes(b"modified")
    elif fault=="extra-file":
        (path/"extra").touch(mode=0o644)
    elif fault=="missing-file":
        code.unlink()
    elif fault=="mode":
        code.chmod(0o600)
    elif fault=="symlink":
        (path/"alias").symlink_to(code)
    elif fault=="hardlink":
        os.link(code,path/"alias")
    elif fault=="fifo":
        os.mkfifo(path/"fifo")
    elif fault=="special-mode":
        code.chmod(0o4644)
    elif fault=="xattr":
        os.setxattr(code,"user.fixture",b"unexpected")
    else:
        m=path/r.MANIFEST
        m.write_bytes(s.canonical(dict(manifest(1),runtime_sha256="b"*64)))
    with pytest.raises(s.Refused):
        f.act()


def test_manifest_pin_and_external_commitments_checked(f):
    f.add(1)
    pin=f.pins[sha(1)]
    for field in ("runtime_sha256","db_compat_sha256","origin_sha256","config_sha256"):
        f.pins[sha(1)]=replace(pin,**{field:"b"*64})
        with pytest.raises(s.Refused,match="commitment mismatch"):
            f.act()


def test_tree_budget_and_stage_capacity_limit(f,monkeypatch):
    f.reserve()
    f.stage()
    monkeypatch.setattr(l,"MAX_HASH_BYTES",1)
    with pytest.raises(s.Refused,match="tree hash budget"):
        f.act()


def test_stage_budget_actual_allocated_bytes_and_inodes(f):
    f.q=replace(f.q,bytes=1,inodes=1)
    f.reserve()
    f.stage()
    with pytest.raises(s.Refused,match="reservation budget"):
        f.act()


def test_changed_tree_during_revalidation_not_a_candidate(f):
    path=f.add(1)
    count=0
    def changed(inv):
        nonlocal count
        count+=1
        if count==2:
            (path/"runtime").write_bytes(b"changed")
        return f.review(inv)
    with pytest.raises(s.Refused,match="digest mismatch"):
        f.act(review_provider=changed)


def test_lost_ack_and_prefix_rollback_freeze(f,monkeypatch):
    old=f.head
    real=os.fsync
    def fail(fd):
        if os.fstat(fd).st_ino==f.p.ledger_inode:
            raise OSError(errno.EIO,"fixture")
        real(fd)
    with monkeypatch.context() as m:
        m.setattr(os,"fsync",fail)
        with pytest.raises(s.Refused):
            f.reserve()
    observed=l.inspect_recovery(f.p,old)
    assert observed["state"]=="UNACKNOWLEDGED_EVENT" and not observed["head_adopted"]
    with pytest.raises(s.Refused,match="head mismatch"):
        f.act()
    assert l.inspect_recovery(f.p,observed["observed_sha256"])["state"]=="HEAD_MATCH_REQUIRES_INVENTORY"
    # Independent head still points to complete event; reverting whole suffix
    # cannot be accepted by supplying that independently retained head.
    f.f.log.write_bytes(l.header(f.p))
    assert l.inspect_recovery(f.p,observed["observed_sha256"])["state"]=="FREEZE"


def test_partial_log_freeze_and_no_repair(f,monkeypatch):
    real=os.write
    with monkeypatch.context() as m:
        m.setattr(os,"write",lambda fd,raw:real(fd,raw[:len(raw)//2]))
        with pytest.raises(s.Refused,match="partial event"):
            f.reserve()
    raw=f.f.log.read_bytes()
    assert l.inspect_recovery(f.p,f.head)["state"]=="FREEZE"
    assert f.f.log.read_bytes()==raw


def test_reboot_freezes_even_if_new_pins_supplied(f,monkeypatch):
    f.reserve()
    monkeypatch.setattr(s,"_boot",lambda:"12345678-1234-1234-1234-123456789abc")
    assert l.inspect_recovery(f.p,f.head)["state"]=="FREEZE"
    p=replace(f.p,boot_id=s._boot())
    assert l.inspect_recovery(p,f.head)["state"]=="FREEZE"


def test_reservations_aggregate_and_hard_limit(f):
    for i in range(1,5):
        f.add(i)
    f.reserve()
    with pytest.raises(s.Refused,match="reservation refused"):
        f.act("reserve",request(2))
    assert f.act()["occupied_slots"]==5


def test_preflight_preserves_root_reserve(f,monkeypatch):
    monkeypatch.setattr(s,"_capacity",lambda *a:replace(ample(),root_free=s.ROOT_RESERVE-1))
    with pytest.raises(s.Refused,match="root reserve"):
        f.reserve()
    assert f.head==s.digest(f.f.log.read_bytes())


def test_event_bound_no_automatic_rotation(f,monkeypatch):
    f.reserve()
    monkeypatch.setattr(l,"MAX_EVENTS",1)
    f.cancel=(f.q.token,f.head)
    with pytest.raises(s.Refused,match="event budget"):
        f.act("cancel",f.q)
    assert l.inspect_recovery(f.p,f.head)["state"]=="HEAD_MATCH_REQUIRES_INVENTORY"


def test_no_mutating_release_api():
    import ast
    tree=ast.parse(Path(l.__file__).read_text())
    forbidden={"unlink","rmdir","mkdir","makedirs","remove","rename","replace","rmtree",
               "chmod","chown","symlink","link","truncate","ftruncate","system","exec","Popen"}
    assert not any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
                   and isinstance(n.func.value,ast.Name)
                   and n.func.value.id in {"os","shutil","subprocess"}
                   and n.func.attr in forbidden for n in ast.walk(tree))


def managed_candidate(f):
    f.reserve()
    stage=f.stage()
    f.act("stage",f.q)
    f.publish(stage)
    f.act("publish",f.q)
    for i in range(1,5):
        f.add(i)
    assert f.act()["candidates"]==[f.q.sha,sha(1)]


def retire_provider(f,event,head,*,retain=r.DEFAULT_RETAIN,plan=None,req=None):
    # Capture an independent prior dry-run, not a plan recomputed by the
    # callback during retirement. Observe remains separately approved.
    req=f.q if req is None else req
    approval=(event,req.token,head)
    if event=="retire_prepare":
        if plan is None:
            plan=f.act(retain=retain)["plan_sha256"]
        approval+=(plan,)
    return lambda inv:replace(f.review(inv),retirement=approval)


def test_retirement_requires_explicit_intent_then_observation(f):
    managed_candidate(f)
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",f.q)
    f.act("retire_prepare",f.q,review_provider=retire_provider(f,"retire_prepare",f.head))
    assert f.act()["state"]=="RECONCILE" and f.act()["candidates"]==[]
    with pytest.raises(s.Refused):
        f.act("reserve",request(2))
    # Simulate externally removed release only by rename in a fixture.
    (f.f.releases/f.q.sha).rename(f.f.base/"retired-fixture")
    f.order.remove(f.q.sha)
    f.pins.pop(f.q.sha)
    ans=f.act()
    assert ans["occupied_slots"]==5 and ans["observed_transitions"]==["retire_observed:"+f.q.token]
    with pytest.raises(s.Refused,match="not approved"):
        f.act("retire_observed",f.q)
    ans=f.act("retire_observed",f.q,review_provider=retire_provider(f,"retire_observed",f.head))
    assert ans["occupied_slots"]==4
    slots,_,_=l._decode(f.f.log.read_bytes(),f.p)
    assert slots[f.q.token].phase=="retired"
    assert (f.f.base/"retired-fixture").is_dir()
    assert f.act("reserve",replace(f.q,token="d"*32))["occupied_slots"]==5


def test_retirement_refuses_active_or_stale_approval(f):
    managed_candidate(f)
    provider=retire_provider(f,"retire_prepare",f.head)
    f.active=(f.q.sha,)
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",f.q,review_provider=provider)
    f.active=()
    with pytest.raises(s.Refused):
        f.act("retire_prepare",f.q,review_provider=retire_provider(f,"retire_prepare","e"*64))
    f.act("retire_prepare",f.q,review_provider=provider)
    f.active=(f.q.sha,)
    with pytest.raises(s.Refused,match="now protected"):
        f.act()


def test_retirement_refuses_current_selector_after_intent(f):
    managed_candidate(f)
    f.act("retire_prepare",f.q,review_provider=retire_provider(f,"retire_prepare",f.head))
    (f.f.base/"current").symlink_to("releases/"+f.q.sha)
    with pytest.raises(s.Refused,match="selected"):
        f.act()


def test_no_retire_observation_while_tree_present(f):
    managed_candidate(f)
    f.act("retire_prepare",f.q,review_provider=retire_provider(f,"retire_prepare",f.head))
    with pytest.raises(s.Refused,match="not uniquely observed"):
        f.act("retire_observed",f.q,review_provider=retire_provider(f,"retire_observed",f.head))


def test_retention_revalidation_checks_capacity(f,monkeypatch):
    f.add(1)
    monkeypatch.setattr(s,"_capacity",lambda *a:replace(ample(),root_free=s.ROOT_RESERVE-1))
    with pytest.raises(s.Refused,match="root reserve"):
        f.act()


def test_retired_tree_cannot_reappear_without_new_lifecycle(f):
    managed_candidate(f)
    f.act("retire_prepare",f.q,review_provider=retire_provider(f,"retire_prepare",f.head))
    backup=f.f.base/"retired-fixture"
    (f.f.releases/f.q.sha).rename(backup)
    f.order.remove(f.q.sha)
    pin=f.pins.pop(f.q.sha)
    f.act("retire_observed",f.q,review_provider=retire_provider(f,"retire_observed",f.head))
    backup.rename(f.f.releases/f.q.sha)
    f.order.append(f.q.sha)
    f.pins[f.q.sha]=pin
    with pytest.raises(s.Refused,match="retired release reappeared"):
        f.act()


def test_event_commits_exact_review_digest(f):
    inv=r.scan(str(f.f.base))
    review=f.review(inv)
    f.reserve()
    import json
    event=json.loads(f.f.log.read_bytes().splitlines()[-1])
    from dataclasses import asdict
    assert event["qualification"]==s.digest(s.canonical(asdict(review)))
    assert event["inventory"]==inv.digest


def test_last_consumer_recheck_fails_closed(f):
    for i in range(1,5):
        f.add(i)
    count=0
    def changed(inv):
        nonlocal count
        count+=1
        return replace(f.review(inv),active=(sha(1),) if count>=3 else ())
    with pytest.raises(s.Refused,match="final retention qualification changed"):
        f.act(review_provider=changed)


def test_exact_dry_run_plan_revalidation_under_lock(f):
    for i in range(1,5):
        f.add(i)
    plan=f.act()
    assert plan["candidates"]==[sha(1)]
    assert f.act(expected_plan_sha256=plan["plan_sha256"])==plan
    f.active=(sha(1),)
    with pytest.raises(s.Refused,match="retention plan changed"):
        f.act(expected_plan_sha256=plan["plan_sha256"])


def test_dry_run_revalidation_rejects_inventory_and_policy_change(f):
    for i in range(1,5):
        f.add(i)
    plan=f.act()
    with pytest.raises(s.Refused,match="plan changed"):
        f.act(retain=4,expected_plan_sha256=plan["plan_sha256"])
    f.add(5)
    with pytest.raises(s.Refused,match="plan changed"):
        f.act(expected_plan_sha256=plan["plan_sha256"])


def test_dry_run_revalidation_cannot_be_event_authorization(f):
    plan=f.act()
    with pytest.raises(s.Refused,match="invalid revalidation"):
        f.act("reserve",f.q,expected_plan_sha256=plan["plan_sha256"])
    assert f.f.log.read_bytes()==l.header(f.p)


def test_new_ledger_head_invalidates_old_plan_even_without_physical_change(f):
    plan=f.act()
    result=f.reserve()
    assert result["plan_sha256"] is None
    with pytest.raises(s.Refused,match="plan changed"):
        f.act(expected_plan_sha256=plan["plan_sha256"])


def test_f1_second_retirement_blocked_even_with_fresh_plan(f):
    first=f.q
    f.reserve()
    stage=f.stage()
    f.act("stage",first)
    f.publish(stage)
    f.act("publish",first)
    second=replace(first,token="b"*32,sha=sha(102))
    f.q=second
    f.reserve()
    stage=f.add(102,stage=True)
    f.act("stage",second)
    f.publish(stage)
    f.act("publish",second)
    for i in range(1,4):
        f.add(i)
    assert f.act()["candidates"]==[first.sha,second.sha]
    f.act("retire_prepare",first,review_provider=retire_provider(f,"retire_prepare",f.head,req=first))
    plan=f.act()
    assert plan["state"]=="RECONCILE" and plan["candidates"]==[]
    before=f.f.log.read_bytes()
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",second,review_provider=retire_provider(f,"retire_prepare",f.head,req=second))
    assert f.f.log.read_bytes()==before
    assert (f.f.releases/first.sha).is_dir() and (f.f.releases/second.sha).is_dir()


def test_f1_decoder_rejects_second_retirement_even_if_chain_valid(f):
    first=f.q
    f.reserve()
    stage=f.stage()
    f.act("stage",first)
    f.publish(stage)
    f.act("publish",first)
    second=replace(first,token="b"*32,sha=sha(102))
    f.q=second
    f.reserve()
    stage=f.add(102,stage=True)
    f.act("stage",second)
    f.publish(stage)
    f.act("publish",second)
    for i in range(1,4):
        f.add(i)
    f.act("retire_prepare",first,review_provider=retire_provider(f,"retire_prepare",f.head,req=first))
    raw=f.f.log.read_bytes()
    slots,prior,_=l._decode(raw,f.p)
    old=slots[second.token]
    from dataclasses import asdict
    row=s.canonical({"previous":prior,"event":"retire_prepare","request":asdict(second),
                     "identity":old.stage_identity,"manifest":old.manifest_sha256,
                     "inventory":"a"*64,"qualification":"b"*64})+b"\n"
    with pytest.raises(s.Refused,match="invalid retirement intent"):
        l._decode(raw+row,f.p)


@pytest.mark.parametrize("old_retain,new_retain",[(5,3),(4,3),(3,4)])
def test_f2_approval_cannot_change_retention_policy(f,old_retain,new_retain):
    managed_candidate(f)
    approved=retire_provider(f,"retire_prepare",f.head,retain=old_retain)
    before=f.f.log.read_bytes()
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",f.q,retain=new_retain,review_provider=approved)
    assert f.f.log.read_bytes()==before


def test_f2_old_three_field_prepare_approval_refused(f):
    managed_candidate(f)
    before=f.f.log.read_bytes()
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",f.q,review_provider=lambda inv:replace(
            f.review(inv),retirement=("retire_prepare",f.q.token,f.head)))
    assert f.f.log.read_bytes()==before


def test_f2_changed_review_even_if_candidate_remains_refused(f):
    managed_candidate(f)
    approved=retire_provider(f,"retire_prepare",f.head)
    before=f.f.log.read_bytes()
    # Protect a different, already retained tree: the candidate itself remains.
    f.active=(sha(4),)
    assert f.q.sha in f.act()["candidates"]
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",f.q,review_provider=approved)
    assert f.f.log.read_bytes()==before


def test_f2_changed_inventory_even_if_candidate_remains_refused(f):
    managed_candidate(f)
    approved=retire_provider(f,"retire_prepare",f.head)
    before=f.f.log.read_bytes()
    (f.f.base/"current").symlink_to("releases/"+sha(4))
    assert f.q.sha in f.act()["candidates"]
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",f.q,review_provider=approved)
    assert f.f.log.read_bytes()==before


def test_f2_exact_plan_approval_non_circular_and_not_reusable(f):
    managed_candidate(f)
    plan=f.act()
    approval=retire_provider(f,"retire_prepare",f.head,plan=plan["plan_sha256"])
    assert f.act(review_provider=approval)["plan_sha256"]==plan["plan_sha256"]
    out=f.act("retire_prepare",f.q,review_provider=approval)
    assert out["persisted"] and out["plan_sha256"] is None
    before=f.f.log.read_bytes()
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",f.q,review_provider=approval)
    assert f.f.log.read_bytes()==before
    # The prepare approval is not an approval to observe absence.
    with pytest.raises(s.Refused,match="not approved"):
        f.act("retire_observed",f.q,review_provider=approval)


def test_f2_retire_approval_bound_to_exact_token(f):
    managed_candidate(f)
    plan=f.act()
    approval=retire_provider(f,"retire_prepare",f.head,plan=plan["plan_sha256"],
                             req=replace(f.q,token="e"*32))
    with pytest.raises(s.Refused,match="not qualified"):
        f.act("retire_prepare",f.q,review_provider=approval)


def test_f3_controller_callback_runs_under_pinned_common_lock(f):
    f.add(1)
    calls=0
    def qualified(inv):
        nonlocal calls
        calls+=1
        # A cooperating writer cannot acquire this same lock even inside
        # the last callback; this is not protection against rogue writers.
        with pytest.raises(s.Refused,match="lock busy"):
            with s._locked(f.p):
                pytest.fail("common lock was not held")
        return f.review(inv)
    assert f.act(review_provider=qualified)["state"]=="STABLE"
    assert calls>=3
