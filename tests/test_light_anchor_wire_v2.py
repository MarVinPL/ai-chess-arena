"""VP1.1 uses the existing 3C/3D/3H/3I reference fixtures, no new model."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import pytest

from tools import light_anchor_wire as w
from tools import light_anchor_wire_schema as schema
from tools import light_anchor_wire_review as review
from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d
from tools import light_development_clock_bridge as b
from tools import light_development_recovery_bridge as r
from test_light_anchor_wire import (canonical, digest, envelope, KEYS, SIGNERS,
    ROOT, Fixture, Transaction, Bridge, Final, request, response, binding,
    begin_payload, STORE, plain, b64)
from test_light_development_lifecycle import anchor, committed
from test_light_development_persistence import AUTHORITY, OTHER, EPOCH, PROTECTION, NONCE, NOW, NS, BOOT
from test_light_development_clock_bridge import REMOTE_EPOCH, REMOTE_MS, sign
from test_light_development_recovery_bridge import Current

def env(kind, value, *, key=None, domain=None):
    if kind in schema.SCHEMA["signatures"]:
        return envelope(kind,value,key=key,domain=domain)
    entry=schema.SCHEMA["signatures_v2"][kind]
    body=value if type(value) is dict else plain(value)
    key=SIGNERS[entry["role"]] if key is None else key
    domain=entry["domain"].encode("ascii")+b"\0" if domain is None else domain
    return dict(body=body,signature_hex=key.sign(domain+canonical(body)).hex())

def req(method, head, payload, identifier, challenge):
    return dict(request(method,head,payload,identifier,challenge),protocol=2)

def res(req_, head, status, receipt, reason=None):
    return dict(response(req_,head,status,receipt,reason),protocol=2)

def raw_req(q):return canonical(env("WireRequestV2",q))
def raw_res(q):return canonical(env("WireResponseV2",q))
def args(q):return dict(method=q["method"],store_id=STORE)

def stable_read(tx, now):
    q=req("read",tx.head,{"lookup_request_id":None},
          "22222222-2222-2222-2222-222222222222","2"*64)
    remote=b.RemoteHead(binding(q),tx.head,REMOTE_EPOCH,REMOTE_MS-100,REMOTE_MS+4900,d.ZERO)
    local=b.LocalReadback(l.digest(remote),remote.request,now-300,now-200,now-100,True,True)
    _,_,t,view,_=tx.inputs(trust_delta={"read_challenge":q["read_challenge"],"now_ns":now})
    ctx=b.ReadContext(t,remote.request,REMOTE_EPOCH,REMOTE_MS-100,True,True)
    return dict(read_raw=raw_req(q),remote=remote,remote_sig=sign(AUTHORITY,b.REMOTE_DOMAIN,remote),
                local=local,local_sig=sign(OTHER,b.LOCAL_DOMAIN,local),ctx=ctx),view

def ordinary_begin(tx,lc,event=None,final=None):
    trusted,view=stable_read(tx,lc.now_ns)
    payload=begin_payload(tx,event,final)
    del payload["context_facts"]
    payload["view"]=env("View",view)
    q=req("begin",tx.head,payload,
        "14141414-1414-1414-1414-141414141414","a"*64)
    return q,dict(trusted,lifecycle_context=lc)

def active_transaction(f,proposal):
    base=b"prior synthetic evidence"
    head=d.Head(STORE,2*f.j.revision,anchor(f.j),v._hash(base),len(base),"1"*64,PROTECTION)
    return Transaction(f,head=head,base_archive=base,proposal=proposal)

def complete_transport():
    """Exact retained bytes cross three independent reference reviews."""
    f=Bridge();tx=f.tx
    begin,bt=ordinary_begin(tx,tx.f.ctx())
    assert review.review_begin_v2(raw_req(begin),KEYS,store_id=STORE,**bt)==tx.proposal
    pending=replace(f.pending,begin_request=binding(begin))
    read=req("read",f.h,{"lookup_request_id":begin["request_id"]},f.read.request_id,f.read.read_challenge)
    remote=replace(f.remote,request=binding(read),pending_receipt_sha256=l.digest(pending))
    local=replace(f.local,request=binding(read),remote_sha256=l.digest(remote))
    before=NOW+290_000_000;at=NOW+300_000_000
    initial=replace(f.initial,expected_request=binding(read),trust=replace(f.initial.trust,now_ns=before))
    consumed=replace(initial,trust=replace(initial.trust,now_ns=at),challenge_unused=False,
                    accepted_readback_sha256=l.digest(local),accepted_pending_sha256=l.digest(pending))
    accepted=replace(consumed,trust=replace(consumed.trust,now_ns=f.ctx.trust.now_ns))
    _,_,_,old_view,_=tx.inputs(f.h,trust_delta={"now_ns":NOW+280_000_000})
    stage=replace(f.stage,pending_receipt_sha256=l.digest(pending),accepted_readback_sha256=l.digest(local))
    proof=dict(remote=env("RemoteHead",remote),local=env("LocalReadback",local),
        pending=env("PendingReceipt",pending),intent=env("Intent",f.intent),
        old_view=env("View",old_view),stage=env("StageReceipt",stage),view=env("View",f.view))
    proof["acceptance"]=env("AcceptanceEvidence",dict(
        initial_sha256=l.digest(initial),consumed_sha256=l.digest(consumed),
        old_view_sha256=l.digest(old_view),remote_sha256=l.digest(remote),
        local_sha256=l.digest(local),pending_sha256=l.digest(pending),
        intent_sha256=l.digest(f.intent),begin_sha256=l.digest(binding(begin)),accepted_at_ns=at))
    commit=req("commit",f.h,dict(proof=proof,old_journal=plain(tx.old),
        base_archive_b64=b64(tx.base_archive),archive_b64=b64(tx.archive),
        candidate_journal=plain(tx.proposal.candidate)),
        "18181818-1818-1818-1818-181818181818","db"*32)
    protected=dict(begin_raw=raw_req(begin),read_raw=raw_req(read),initial=initial,
                   acceptance_raw=canonical(proof["acceptance"]),
                   accepted=accepted,clock=f.clock,proposal=tx.proposal)
    history=review.review_stage_v2(raw_req(commit),KEYS,store_id=STORE,**protected)
    committed_head=tx.committed_head(f.h)
    final=r.FinalReceipt(binding(commit),l.digest(history),l.digest(pending),l.digest(f.h),
        l.digest(committed_head),committed_head.serial,l.digest(f.intent),
        f.intent.next_journal.journal_sha256,f.intent.archive_sha256,f.intent.archive_bytes,
        f.clock.epoch,REMOTE_MS+925,True)
    bundle=dict(final=env("FinalReceipt",final),stage_proof=plain(history))
    committed_res=res(commit,committed_head,"committed",bundle)
    pending_res=res(begin,f.h,"pending",dict(intent=proof["intent"],pending=proof["pending"]))
    read_res=res(read,f.h,"readback",dict(remote=proof["remote"],intent=proof["intent"],
                                         pending=proof["pending"],history=None))
    current=Current(committed_head,tx.proposal.candidate,tx.archive,f.ctx.trust)
    fresh=req("read",committed_head,{"lookup_request_id":commit["request_id"]},
              current.request.request_id,current.request.read_challenge)
    cr=replace(current.remote,request=binding(fresh))
    cl=replace(current.local,request=binding(fresh),remote_sha256=l.digest(cr))
    cc=replace(current.ctx,expected_request=binding(fresh))
    fresh_res=res(fresh,committed_head,"readback",dict(remote=env("RemoteHead",cr),
                  intent=None,pending=None,history=bundle))
    final_args=dict(commit_raw=raw_req(commit),initial=initial,accepted=accepted,clock=f.clock,
        begin_raw=raw_req(begin),pending_read_raw=raw_req(read),acceptance_raw=canonical(proof["acceptance"]),
        proposal=tx.proposal,current_context=cc,
        current_local=cl,current_local_sig=sign(OTHER,b.LOCAL_DOMAIN,cl),
        current_view=current.view,current_view_sig=sign(OTHER,d.VIEW_DOMAIN,current.view),
        storage_receipt=tx.receipt(),storage_receipt_sig=sign(OTHER,l.COMMIT_DOMAIN,tx.receipt()))
    result=review.review_final_v2(raw_req(fresh),raw_res(fresh_res),KEYS,store_id=STORE,**final_args)
    assert result.state is d.Recovery.COMMITTED_READBACK,result.reason
    assert not result.persisted and not result.execution_authorized and not result.release_authorized
    return dict(begin=begin,read=read,commit=commit,pending_res=pending_res,read_res=read_res,
                committed_res=committed_res,fresh=fresh,fresh_res=fresh_res,
                protected=protected,history=history,final_args=final_args)

def test_complete_v2_transport():
    t=complete_transport()
    for q,r_ in ((t["begin"],t["pending_res"]),(t["read"],t["read_res"]),
                 (t["commit"],t["committed_res"]),(t["fresh"],t["fresh_res"])):
        assert w.verify_request_v2(raw_req(q),KEYS,**args(q))==q
        assert w.verify_response_v2(raw_res(r_),raw_req(q),KEYS,**args(q))==r_

def test_authenticated_cleaned_missing_observation_reaches_reference_hold():
    f=Fixture();f.quiescent();f.take(f.seal())
    event=f.cleaned();proposal=f.proposal(event)
    tx=active_transaction(f,proposal)
    q,t=ordinary_begin(tx,f.ctx(now_ns=event.at_ns),event)
    with pytest.raises(w.WireError):
        old=begin_payload(tx,event)
        w.verify_request(canonical(envelope("WireRequest",request("begin",tx.head,old,q["request_id"],
            q["read_challenge"]))),KEYS,method="begin",store_id=STORE)
    result=review.review_begin_v2(raw_req(q),KEYS,store_id=STORE,**t)
    assert result==proposal and result.reasons==("HOLD:final-evidence-binding",)
    assert result.candidate.active.phase is l.Phase.HOLD and result.candidate.used==f.j.used
    assert tx.committed_head(tx.pending()).current.revision==result.candidate.revision
    assert not result.persisted and not result.execution_authorized and not result.release_authorized

def hold_request(*, reason="deadline", at=NOW+6*NS):
    f=Fixture();f.j=committed(f.reserve())
    lc=f.ctx(now_ns=at)
    p=l.check_deadline(f.j,anchor(f.j),lc) if reason=="deadline" else l.recover(f.j,anchor(f.j))
    # For no-deadline tests the proposed digest is a hypothetical recovery HOLD;
    # the independent verifier must not accept it.
    tx=active_transaction(f,p if p.candidate is not None else l.recover(f.j,anchor(f.j)))
    t,view=stable_read(tx,at)
    q=req("begin",tx.head,dict(operation="hold",old_journal=plain(tx.old),
        base_archive_b64=b64(tx.base_archive),archive_b64=b64(tx.archive),
        view=env("View",view),proposed_next_sha256=l.digest(tx.proposal.candidate)),
        "14141414-1414-1414-1414-141414141414","a"*64)
    evidence=dict(**{k:q[k] for k in ("store_id","boot_id","writer_epoch","request_id","read_challenge")},
        head_sha256=q["expected_head_sha256"],serial=q["expected_serial"],
        attempt_sha256=f.j.active.attempt_sha256,policy_sha256=f.j.active.policy_sha256,
        observed_ns=at,reason=reason)
    q["payload"]["failure"]=env("HoldEvidence",evidence)
    return q,dict(t,lifecycle_context=lc),p

@pytest.mark.parametrize("reason",["deadline","recovery"])
def test_hold_evidence_uses_only_reference_transition(reason):
    q,t,p=hold_request(reason=reason)
    result=review.review_begin_v2(raw_req(q),KEYS,store_id=STORE,recovery_verified=reason=="recovery",**t)
    assert result==p and result.candidate.active.phase is l.Phase.HOLD
    assert result.candidate.used==review._value("Journal",q["payload"]["old_journal"]).used
    assert not result.persisted

def test_hold_cannot_be_requested_without_independent_cause():
    q,t,_=hold_request(at=NOW+NS)
    with pytest.raises(w.WireError,match="no justified HOLD"):
        review.review_begin_v2(raw_req(q),KEYS,store_id=STORE,**t)
    q,t,_=hold_request(reason="recovery")
    with pytest.raises(w.WireError,match="independent recovery"):
        review.review_begin_v2(raw_req(q),KEYS,store_id=STORE,**t)
    q["payload"]["failure"]=env("HoldEvidence",q["payload"]["failure"]["body"],key=OTHER)
    with pytest.raises(w.WireError):
        review.review_begin_v2(raw_req(q),KEYS,store_id=STORE,recovery_verified=True,**t)
    with pytest.raises(w.WireError):
        review.review_begin_v2(b'{"junk":true}',KEYS,store_id=STORE,**t)

@pytest.mark.parametrize("change",["initial","accepted","clock","original_begin","original_read","proposal","acceptance_record"])
def test_independent_stage_inputs_not_caller_context(change):
    t=complete_transport()
    p=dict(t["protected"])
    if change=="initial":p["initial"]=replace(p["initial"],remote_floor_ms=p["initial"].remote_floor_ms-1)
    if change=="accepted":p["accepted"]=replace(p["accepted"],challenge_unused=True)
    if change=="clock":p["clock"]=replace(p["clock"],qualified=False)
    if change=="original_begin":
        q=deepcopy(t["begin"]);q["read_challenge"]="c"*64;p["begin_raw"]=raw_req(q)
    if change=="original_read":
        q=deepcopy(t["read"]);q["read_challenge"]="c"*64;p["read_raw"]=raw_req(q)
    if change=="proposal":p["proposal"]=replace(p["proposal"],reasons=("HOLD:fake",))
    if change=="acceptance_record":p["acceptance_raw"]=b"{}"
    with pytest.raises(w.WireError):
        review.review_stage_v2(raw_req(t["commit"]),KEYS,store_id=STORE,**p)

@pytest.mark.parametrize("change",["old_view","acceptance","at","archive","candidate","stage"])
def test_stage_substitution_refused_even_resigned(change):
    t=complete_transport();q=deepcopy(t["commit"]);p=q["payload"];proof=p["proof"]
    if change=="old_view":
        view=deepcopy(proof["old_view"]["body"]);view["exclusive_writer"]=False
        proof["old_view"]=env("View",view)
    elif change in ("acceptance","at"):
        a=deepcopy(proof["acceptance"]["body"])
        if change=="acceptance":a["initial_sha256"]="f"*64
        else:a["accepted_at_ns"]=proof["stage"]["body"]["archive_started_ns"]
        proof["acceptance"]=env("AcceptanceEvidence",a)
    elif change=="archive":p["archive_b64"]=b64(b"changed")
    elif change=="candidate":p["candidate_journal"]["revision"]+=1
    else:
        stage=deepcopy(proof["stage"]["body"]);stage["archive_started_ns"]=NOW+1
        proof["stage"]=env("StageReceipt",stage)
    with pytest.raises(w.WireError):
        review.review_stage_v2(raw_req(q),KEYS,store_id=STORE,**t["protected"])

def test_historical_readback_is_not_current_authority():
    t=complete_transport();p=dict(t["final_args"])
    p["current_context"]=replace(p["current_context"],challenge_unused=False)
    result=review.review_final_v2(raw_req(t["fresh"]),raw_res(t["fresh_res"]),KEYS,store_id=STORE,**p)
    assert result.state is d.Recovery.FREEZE
    assert not result.persisted

def test_version_and_proof_parity(tmp_path):
    t=complete_transport()
    vectors=[]
    def add(label,q,r_=None,*,raw=None,accept=True):
        i=len(vectors);f=f"{i}.wire";rfile=f"{i}.request"
        mode="request_v2" if r_ is None else "response_v2"
        if raw is None:raw=raw_req(q) if r_ is None else raw_res(r_)
        if r_ is None:call=lambda:w.verify_request_v2(raw,KEYS,**args(q))
        else:call=lambda:w.verify_response_v2(raw,raw_req(q),KEYS,**args(q))
        meta=dict(label=label,mode=mode,kind="",file=f,expected=args(q),accept=accept)
        if accept:meta["body_sha256"]=digest(canonical(call()))
        else:
            with pytest.raises(w.WireError):call()
        (tmp_path/f).write_bytes(raw)
        if r_ is not None:
            (tmp_path/rfile).write_bytes(raw_req(q));meta["request"]=rfile
        vectors.append(meta)
    for name,rname in (("begin","pending_res"),("read","read_res"),
                        ("commit","committed_res"),("fresh","fresh_res")):
        add(name,t[name]);add(rname,t[name],t[rname])
    q,_,_=hold_request();add("hold",q)
    f=Fixture();f.quiescent();f.take(f.seal());event=f.cleaned()
    q,_=ordinary_begin(active_transaction(f,f.proposal(event)),f.ctx(now_ns=event.at_ns),event)
    add("cleaned-hold",q)
    for field in ("remote","local","pending","intent","old_view","acceptance","stage","view"):
        q=deepcopy(t["commit"]);q["payload"]["proof"][field]["signature_hex"]="0"*128
        add("bad-signature-"+field,q,accept=False)
    for field in ("old_view_sha256","remote_sha256","local_sha256","pending_sha256","intent_sha256","begin_sha256"):
        q=deepcopy(t["commit"]);a=q["payload"]["proof"]["acceptance"]["body"]
        a[field]="f"*64;q["payload"]["proof"]["acceptance"]=env("AcceptanceEvidence",a)
        add("acceptance-link-"+field,q,accept=False)
    for field in ("clock","initial","accepted"):
        q=deepcopy(t["commit"]);q["payload"]["proof"][field]={}
        add("caller-authority-"+field,q,accept=False)
    q=deepcopy(t["commit"]);q["protocol"]=1;add("wrong-version",q,accept=False)
    add("v1-domain",t["commit"],raw=canonical(env("WireRequestV2",t["commit"],domain=b"arena-light-wire-request-v1\0")),accept=False)
    add("preview-domain",t["commit"],raw=canonical(env("WireRequestV2",t["commit"],domain=b"arena-preview-wire-request-v2\0")),accept=False)
    q,_,_=hold_request()
    for field,val in (("attempt_sha256","c"*64),("policy_sha256","c"*64),("serial",0),("read_challenge","c"*64)):
        qq=deepcopy(q);body=qq["payload"]["failure"]["body"];body[field]=val
        qq["payload"]["failure"]=env("HoldEvidence",body)
        add("hold-binding-"+field,qq,accept=False)
    rr=deepcopy(t["read_res"]);rr["receipt"]["remote"]=None
    add("remote-missing",t["read"],rr,accept=False)
    rr=deepcopy(t["committed_res"]);rr["receipt"]["stage_proof"]["accepted"]["challenge_unused"]=True
    # Even a new signed final digest cannot override the prior acceptance record.
    final=rr["receipt"]["final"]["body"]
    final["stage_proof_sha256"]=digest(canonical(rr["receipt"]["stage_proof"]))
    rr["receipt"]["final"]=env("FinalReceipt",final)
    add("resigned-context",t["commit"],rr,accept=False)
    rr=deepcopy(t["committed_res"]);rr["receipt"]["stage_proof"]["pending"]["local_sig"]="0"*128
    add("inner-proof-signature",t["commit"],rr,accept=False)
    rr=deepcopy(t["fresh_res"]);rr["receipt"]["history"]["final"]["signature_hex"]="0"*128
    add("historical-signature",t["fresh"],rr,accept=False)
    rr=deepcopy(t["fresh_res"]);q=deepcopy(t["fresh"]);q["payload"]["lookup_request_id"]=None
    rr["request_sha256"]=digest(canonical(q))
    remote=rr["receipt"]["remote"]["body"];remote["request"]=plain(binding(q))
    rr["receipt"]["remote"]=env("RemoteHead",remote)
    add("lookup-substitution",q,rr,accept=False)
    (tmp_path/"index.json").write_text(json.dumps(dict(vectors=vectors,keys=KEYS)))
    result=subprocess.run(["node","--max-old-space-size=128",str(ROOT/"tests/light_anchor_wire_node.mjs"),
                           str(tmp_path)],capture_output=True,text=True,timeout=60,check=True)
    stats=json.loads(result.stdout)
    assert stats["accepted"]==sum(x["accept"] for x in vectors)
    assert stats["rejected"]==sum(not x["accept"] for x in vectors)
    print("V2_PARITY",stats)


def test_unsupported_authenticated_input_does_not_mutate_then_separate_deadline_hold():
    f=Fixture();f.j=committed(f.reserve())
    event=f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0))
    tx=active_transaction(f,f.proposal(event))
    q,t=ordinary_begin(tx,f.ctx(),event)
    bad=deepcopy(q["payload"]["event"]["body"]);bad["unrecognized"]=True
    q["payload"]["event"]=env("Event",bad)
    before=l.digest(f.j)
    with pytest.raises(w.WireError):
        review.review_begin_v2(raw_req(q),KEYS,store_id=STORE,**t)
    assert l.digest(f.j)==before
    hold,t2,p=hold_request(at=NOW+6*NS)
    assert hold["payload"]["old_journal"]==plain(f.j)
    result=review.review_begin_v2(raw_req(hold),KEYS,store_id=STORE,**t2)
    assert result==p and result.candidate.active.phase is l.Phase.HOLD
    assert not result.persisted


def test_v2_cannot_enter_legacy_verifier_and_legacy_cannot_enter_v2():
    t=complete_transport()
    with pytest.raises(w.WireError):
        w.verify_request(raw_req(t["begin"]),KEYS,method="begin",store_id=STORE)
    old=deepcopy(t["read"]);old["protocol"]=1
    with pytest.raises(w.WireError):
        w.verify_request_v2(canonical(envelope("WireRequest",old)),KEYS,method="read",store_id=STORE)


@pytest.mark.parametrize("delta",[
    {"attempt_sha256":"a"*64},{"sequence":2},{"previous_sha256":"f"*64},
    {"observer_uid":999},{"protected_observer":False},{"observer_code_sha256":"f"*64},
])
def test_foreign_or_replayed_event_cannot_force_hold(delta):
    f=Fixture();f.j=committed(f.reserve())
    event=f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0))
    tx=active_transaction(f,f.proposal(event))
    q,t=ordinary_begin(tx,f.ctx(),event)
    bad=replace(event,**delta)
    q["payload"]["event"]=env("Event",bad)
    with pytest.raises(w.WireError,match="active attempt/observer binding"):
        review.review_begin_v2(raw_req(q),KEYS,store_id=STORE,**t)


def test_authenticated_current_negative_event_retains_hold():
    f=Fixture();f.j=committed(f.reserve())
    event=f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0,identity_verified=False))
    tx=active_transaction(f,f.proposal(event))
    q,t=ordinary_begin(tx,f.ctx(),event)
    result=review.review_begin_v2(raw_req(q),KEYS,store_id=STORE,**t)
    assert result==tx.proposal and result.candidate.active.phase is l.Phase.HOLD
