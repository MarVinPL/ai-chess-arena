"""Package A: executable offline codec parity; only deterministic fake inputs."""
import base64
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from tools import light_anchor_wire as w
from tools import light_anchor_wire_schema as schema
from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d
from tools import light_development_clock_bridge as b
from tools import light_development_recovery_bridge as r
from test_light_development_lifecycle import Fixture, anchor, committed, STORE
from test_light_development_evidence import OWNER, OBSERVER, OTHER, sign_o, NOW, BOOT
from test_light_development_persistence import Transaction, AUTHORITY, EPOCH, NONCE, PROTECTION
from test_light_development_clock_bridge import Bridge, sign
from test_light_development_recovery_bridge import Final, Mount

ROOT = Path(__file__).resolve().parents[1]
SIGNERS = {"owner":OWNER, "observer":OBSERVER, "storage":OTHER, "anchor":AUTHORITY}
KEYS = {k:v_.public_key().public_bytes_raw().hex() for k,v_ in SIGNERS.items()}
GOLDEN = ROOT/"tests"/"fixtures"/"light_anchor_wire_golden.json"


def canonical(value):
    # Independent reference, not the new encoder.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def plain(value):
    return json.loads(v._canonical(value))


def envelope(kind, value, *, key=None, domain=None):
    entry = schema.SCHEMA["signatures"][kind]
    body = value if type(value) is dict else plain(value)
    key = SIGNERS[entry["role"]] if key is None else key
    domain = entry["domain"].encode("ascii")+b"\0" if domain is None else domain
    return {"body":body, "signature_hex":key.sign(domain+canonical(body)).hex()}


def digest(raw):
    return sha256(raw).hexdigest()


def b64(raw):
    return None if raw is None else base64.b64encode(raw).decode("ascii")


def request(method, head, payload, identifier, challenge):
    return dict(protocol=1, method=method, store_id=STORE, request_id=identifier,
                read_challenge=challenge, boot_id=BOOT, writer_epoch=EPOCH,
                expected_serial=head.serial, expected_head_sha256=l.digest(head), payload=payload)


def binding(body):
    return b.Request(**{k:body[k] for k in ("store_id","request_id","read_challenge","boot_id",
        "writer_epoch","method","expected_serial","expected_head_sha256")},
        request_sha256=digest(canonical(body)))


def response(req, head, status, receipt, reason=None):
    return dict(protocol=1, method=req["method"],store_id=STORE,request_id=req["request_id"],
        request_sha256=digest(canonical(req)),read_challenge=req["read_challenge"],
        status=status,head=plain(head),receipt=receipt,reason=reason)


def begin_payload(tx, event=None, final=None):
    f=tx.f
    *_,view,_ = tx.inputs()
    return dict(operation="reserve" if event is None else "advance",plan=plain(f.plan),
        pins=envelope("Pins",f.pins),policy=envelope("Policy",f.policy),
        context_facts=dict(challenge=f.pins.challenge,invocation_id=f.pins.invocation_id,
                           boot_id=BOOT,now_ns=NOW if event is None else event.at_ns),
        event=None if event is None else envelope("Event",event),
        final_observation=None if final is None else envelope("Observation",final),
        old_journal=plain(tx.old),base_archive_b64=b64(tx.base_archive),
        archive_b64=b64(tx.archive),view=envelope("View",view),
        proposed_next_sha256=l.digest(tx.proposal.candidate))


def vector(label, kind, value, *, mode="typed", req=None, accept=True, keys=None):
    body=value if type(value) is dict or type(value) is list or type(value) is int else plain(value)
    if mode in ("signed","request","response"):
        raw=canonical(envelope(kind,body))
    else:
        raw=canonical(body)
    x=dict(label=label,kind=kind,mode=mode,raw=raw,body_sha256=digest(canonical(body)),accept=accept)
    if req is not None:
        x.update(request_raw=canonical(envelope("WireRequest",req)),
                 expected=dict(method=req["method"],store_id=req["store_id"]))
    elif mode=="request":
        x["expected"]=dict(method=body["method"],store_id=body["store_id"])
    if keys is not None:
        x["keys"]=keys
    return x


def reference_vectors():
    """Frozen reference bytes for all six operations, events/phases and receipts."""
    result=[]
    def add(label, kind, value, **kw):
        result.append(vector(label,kind,value,**kw))
    def sig(label,kind,value):
        assert v._canonical(value)==canonical(plain(value))
        assert w.decode_dataclass(kind,v._canonical(value))==value
        add(label,kind,value,mode="signed")
    for op in c.Operation:
        f=Fixture(op)
        prefix=op.value
        add(prefix+"/plan","Plan",f.plan)
        sig(prefix+"/pins","Pins",f.pins)
        sig(prefix+"/policy","Policy",f.policy)
        sig(prefix+"/observation","Observation",f.o)
        add(prefix+"/genesis","Journal",f.j)
        head=d.Head(STORE,0,anchor(f.j),d.ZERO,0,d.ZERO,PROTECTION)
        archive=None
        def step(name, proposal, event=None, final=None):
            nonlocal head,archive
            tx=Transaction(f,head=head,base_archive=archive,proposal=proposal)
            p=tx.pending()
            h=tx.committed_head(p)
            witness,_,_,view,_=tx.inputs()
            sig(prefix+"/"+name+"/intent","Intent",tx.intent)
            sig(prefix+"/"+name+"/witness","Witness",witness)
            sig(prefix+"/"+name+"/view","View",view)
            sig(prefix+"/"+name+"/commit","CommitReceipt",tx.receipt())
            if event is not None:
                sig(prefix+"/"+name+"/event","Event",event)
                if event.seal is not None:
                    sig(prefix+"/"+name+"/seal","Seal",event.seal)
            req=request("begin",head,begin_payload(tx,event,final),
                        "14141414-1414-1414-1414-141414141414","a"*64)
            add(prefix+"/"+name+"/request","WireRequest",req,mode="request")
            f.j=committed(proposal)
            add(prefix+"/"+name+"/journal","Journal",f.j)
            add(prefix+"/"+name+"/head","Head",h)
            head,archive=h,tx.archive
        step("reserved",f.reserve())
        # A correctly authenticated but negative observation can legitimately
        # lead to HOLD. Codec must transport it without interpreting flags as authority.
        negative=f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0,identity_verified=False))
        negative_proposal=f.proposal(negative)
        assert negative_proposal.candidate.active.phase is l.Phase.HOLD
        negative_tx=Transaction(f,head=head,base_archive=archive,proposal=negative_proposal)
        sig(prefix+"/negative-event","Event",negative)
        add(prefix+"/negative-hold","Journal",negative_proposal.candidate)
        negative_req=request("begin",head,begin_payload(negative_tx,negative),
            "14141414-1414-1414-1414-141414141414","a"*64)
        add(prefix+"/negative-hold-request","WireRequest",negative_req,mode="request")
        assert negative_tx.committed_head(negative_tx.pending()).current.revision==negative_proposal.candidate.revision
        # Preserve a legitimate recovery HOLD as a distinct reference.
        hold=l.recover(f.j,anchor(f.j))
        assert hold.candidate.active.phase is l.Phase.HOLD
        add(prefix+"/hold","Journal",hold.candidate)
        tx=Transaction(f,head=head,base_archive=archive,proposal=hold)
        sig(prefix+"/hold/intent","Intent",tx.intent)
        assert tx.committed_head(tx.pending()).current.revision==hold.candidate.revision
        for name, make in (
            ("preflight",lambda:f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0))),
            ("sandbox",lambda:f.event(l.Kind.SANDBOX,1,sample=f.sample(1,0),boundary=f.bound)),
            ("running",lambda:f.event(l.Kind.START,2,sample=f.sample(2,1),process=f.proc)),
            ("checkpoint",f.checkpoint),("stopping",f.exit),("quiescent",f.stopped),
            ("sealed",f.seal),("complete",f.cleaned),
        ):
            event=make()
            final=f.o if name=="complete" else None
            prop=f.proposal(event,final=final,final_sig=sign_o(final) if final else None)
            assert not prop.reasons,prop.reasons
            step(name,prop,event,final)
        assert f.j.active is None and f.j.revision==9
    final=Final()
    f=final.f
    for name,value in (("RemoteHead",f.remote),("LocalReadback",f.local),
                       ("PendingReceipt",f.pending),("StageReceipt",f.stage),
                       ("FinalReceipt",final.final)):
        sig("v2/"+name,name,value)
    add("v2/pending-proof","PendingProof",final.pending,mode="proof")
    add("v2/stage-proof","StageProof",final.history,mode="proof")
    assert w.decode_dataclass("StageProof",v._canonical(final.history))==final.history
    mount=Mount()
    sig("maintenance/rebind","Rebind",mount.auth)
    sig("maintenance/observer","RebindObservation",mount.obs)
    # Construct exact envelope-bound v2 receipts, not 3G draft v1 bodies.
    tx=f.tx
    begin=request("begin",tx.head,begin_payload(tx),f.begin.request_id,f.begin.read_challenge)
    pending=replace(f.pending,begin_request=binding(begin))
    read=request("read",f.h,{"lookup_request_id":f.begin.request_id},
                 f.read.request_id,f.read.read_challenge)
    remote=replace(f.remote,request=binding(read),pending_receipt_sha256=l.digest(pending))
    local=replace(f.local,request=binding(read),remote_sha256=l.digest(remote))
    initial=replace(f.initial,expected_request=binding(read))
    accepted=replace(f.ctx,expected_request=binding(read),accepted_readback_sha256=l.digest(local),
                     accepted_pending_sha256=l.digest(pending))
    stage=replace(f.stage,pending_receipt_sha256=l.digest(pending),
                  accepted_readback_sha256=l.digest(local))
    proof=r.PendingProof(remote,sign(AUTHORITY,b.REMOTE_DOMAIN,remote).hex(),
        local,sign(OTHER,b.LOCAL_DOMAIN,local).hex(),initial,pending,
        sign(AUTHORITY,b.PENDING_DOMAIN,pending).hex(),binding(begin),f.intent,tx.intent_sig().hex())
    history=r.StageProof(proof,accepted,stage,sign(OTHER,b.STAGE_DOMAIN,stage).hex(),
                         f.clock,f.view,sign(OTHER,d.VIEW_DOMAIN,f.view).hex())
    commit=request("commit",f.h,dict(intent=envelope("Intent",f.intent),
        pending=envelope("PendingReceipt",pending),stage=envelope("StageReceipt",stage),
        view=envelope("View",f.view),old_journal=plain(tx.old),base_archive_b64=b64(tx.base_archive),
        archive_b64=b64(tx.archive),candidate_journal=plain(tx.proposal.candidate)),
        final.final.commit_request.request_id,final.final.commit_request.read_challenge)
    receipt=replace(final.final,commit_request=binding(commit),stage_proof_sha256=l.digest(history),
                    pending_receipt_sha256=l.digest(pending))
    for req in (begin,read,commit):
        add("envelope/"+req["method"],"WireRequest",req,mode="request")
    add("envelope/bound-stage-proof","StageProof",history,mode="proof")
    add("envelope/readback","WireResponse",response(read,f.h,"readback",
        dict(intent=envelope("Intent",f.intent),pending=envelope("PendingReceipt",pending),final=None)),
        mode="response",req=read)
    add("envelope/pending","WireResponse",response(begin,f.h,"pending",
        dict(intent=envelope("Intent",f.intent),pending=envelope("PendingReceipt",pending))),
        mode="response",req=begin)
    add("envelope/committed","WireResponse",response(commit,final.h,"committed",
        dict(final=envelope("FinalReceipt",receipt))),mode="response",req=commit)
    add("envelope/refused","WireResponse",response(commit,f.h,"refused",None,"held"),
        mode="response",req=commit)
    # Independent review verifies the coherent synthetic proof, not just signatures.
    assert b.review_pending_commit(remote,sign(AUTHORITY,b.REMOTE_DOMAIN,remote),
        local,sign(OTHER,b.LOCAL_DOMAIN,local),accepted,pending=pending,
        pending_sig=sign(AUTHORITY,b.PENDING_DOMAIN,pending),expected_begin=binding(begin),
        stage=stage,stage_sig=sign(OTHER,b.STAGE_DOMAIN,stage),remote_clock=f.clock,
        view=f.view,view_sig=sign(OTHER,d.VIEW_DOMAIN,f.view),old=tx.old,
        proposal=tx.proposal,archive=tx.archive,intent=f.intent,intent_sig=tx.intent_sig(),
        base_archive=tx.base_archive).accepted
    return result


def python_value(x):
    keys=x.get("keys",KEYS)
    if x["mode"]=="raw":return w.decode(x["raw"])
    if x["mode"]=="typed":return w.decode_typed(x["kind"],x["raw"])
    if x["mode"]=="signed":return w.verify_signed(x["kind"],x["raw"],keys)
    if x["mode"]=="proof":return w.verify_proof(x["kind"],x["raw"],keys)
    if x["mode"]=="request":return w.verify_request(x["raw"],keys,**x["expected"])
    if x["mode"]=="response":return w.verify_response(x["raw"],x["request_raw"],keys,**x["expected"])
    raise AssertionError("unknown vector mode")


def run_vectors(tmp_path, vectors):
    records=[]
    for i,x in enumerate(vectors):
        meta={k:v_ for k,v_ in x.items() if k not in ("raw","request_raw")}
        if x["accept"]:
            body=python_value(x)
            assert digest(w.encode(body))==x["body_sha256"],x["label"]
            if x["mode"]=="typed":
                assert w.encode_typed(x["kind"],body)==x["raw"]
            assert w.encode(w.decode(x["raw"]))==x["raw"]
        else:
            with pytest.raises(w.WireError):
                python_value(x)
        meta["file"]=f"{i}.wire"
        (tmp_path/meta["file"]).write_bytes(x["raw"])
        if "request_raw" in x:
            meta["request"]=f"{i}.request"
            (tmp_path/meta["request"]).write_bytes(x["request_raw"])
        records.append(meta)
    (tmp_path/"index.json").write_text(json.dumps(dict(vectors=records,keys=KEYS)))
    assert shutil.which("node"), "Node.js is required for package A parity"
    result=subprocess.run(["node","--max-old-space-size=128",
        str(ROOT/"tests/light_anchor_wire_node.mjs"),str(tmp_path)],
        capture_output=True,text=True,timeout=60,check=True)
    stats=json.loads(result.stdout)
    assert stats["accepted"]==sum(x["accept"] for x in vectors)
    assert stats["rejected"]==sum(not x["accept"] for x in vectors)
    print("PARITY",stats)


def golden_manifest(vectors):
    return [dict(label=x["label"],kind=x["kind"],mode=x["mode"],
                 wire_bytes=len(x["raw"]),wire_sha256=digest(x["raw"]),
                 body_sha256=x["body_sha256"]) for x in vectors]


def test_frozen_schema_and_reference_vectors(tmp_path):
    assert (ROOT/"tools/light_anchor_wire_schema.json").read_bytes()==schema.schema_bytes()
    vectors=reference_vectors()
    assert json.loads(GOLDEN.read_text())==golden_manifest(vectors)
    assert {x["kind"] for x in vectors if x["mode"] in ("signed","request","response")}==set(schema.SCHEMA["signatures"])
    run_vectors(tmp_path,vectors)


def malformed(label, raw, kind="", mode="raw", **kw):
    return dict(label=label,raw=raw,kind=kind,mode=mode,accept=False,**kw)


def test_malformed_and_bounds_python_js(tmp_path):
    good=[0,2**53-1,2**53,2**53+1,2**64-1,True,False,None,
          {"\U00010000":"\U0001f600","\ue000":"\x7f","a":"\x00\t\n\\\""}]
    vectors=[dict(label=f"number-unicode-{i}",raw=canonical(x),mode="raw",kind="",
        body_sha256=digest(canonical(x)),accept=True) for i,x in enumerate(good)]
    bad=[b'',b'{} ',b'{"b":0,"a":0}',b'{"a":0,"a":1}',b'{"a":0,"\\u0061":1}',
         b'{"a":01}',b'-0',b'-1',b'1e0',b'1.0',b'18446744073709551616',
         b'NaN',b'Infinity',b'9007199254740993.0',b'"\xed\xa0\x80"',b'"\xff"',
         b'\xef\xbb\xbf{}',b'"\\ud800"',b'"\\udc00"',b'"\\uD83D\\uDE00"',
         b'"\\u0061"',b'"\\/"',b'"\x01"',b'"\x7f"',b'{"a":}',b'[0,]',
         b'['*33+b'0'+b']'*33,canonical([0]*4097),
         canonical({f"k{i:03}":0 for i in range(129)}),b'"'+b'a'*(schema.LIMITS["string"]+1)+b'"',
         b' '* (schema.LIMITS["body"]+1),
         canonical([[0]*4096 for _ in range(65)])]
    vectors.extend(malformed(f"malformed-{i}",x) for i,x in enumerate(bad))
    f=Bridge()
    for field,val in (("observed_remote_ms",True),("clock_epoch","A"*36),
                      ("pending_receipt_sha256","F"*64),("expires_remote_ms","123")):
        body=plain(f.remote);body[field]=val
        vectors.append(malformed("typed-"+field,canonical(envelope("RemoteHead",body)),"RemoteHead","signed"))
    for change in ("missing","unknown"):
        body=plain(f.remote)
        if change=="missing":del body["head"]
        else:body["unknown"]=True
        vectors.append(malformed(change,canonical(envelope("RemoteHead",body)),"RemoteHead","signed"))
    body=plain(f.stage);body["archive_started_ns"]=2**64-1
    vectors.append(vector("max-uint64-typed","StageReceipt",body,mode="signed"))
    for val in ("YR==","YQ","YQ==\n","YQ--","",b64(b"x"*(4*c.MIB+1))):
        req=request("begin",f.tx.head,begin_payload(f.tx),f.begin.request_id,f.begin.read_challenge)
        req["payload"]["archive_b64"]=val
        vectors.append(malformed("archive-"+str(len(val)),canonical(envelope("WireRequest",req)),
            "WireRequest","request",expected=dict(method="begin",store_id=STORE)))
    # Exact generic boundary combinations (fabricated, not operational data).
    for label,value in (("depth32",0),("array4096",[0]*4096),("keys128",{str(i):0 for i in range(128)})):
        raw=canonical(value) if label!="depth32" else b'['*32+b'0'+b']'*32
        vectors.append(dict(label=label,raw=raw,kind="",mode="raw",body_sha256=digest(raw),accept=True))
    run_vectors(tmp_path,vectors)


def test_wrong_domains_keys_and_binding(tmp_path):
    f=Bridge();body=plain(f.remote)
    vectors=[]
    for domain,key in ((b"arena-preview-wire-remote-head-v2\0",AUTHORITY),
                       (b.REMOTE_DOMAIN,OTHER),(b"arena-light-wire-pending-v2\0",AUTHORITY)):
        vectors.append(malformed("wrong-domain-key",canonical(envelope("RemoteHead",body,key=key,domain=domain)),
                                 "RemoteHead","signed"))
    vectors.append(malformed("preview-kind",canonical(envelope("RemoteHead",body)),
                             "VisualPreviewRemoteHead","signed"))
    vectors.append(malformed("same-enrolled-key",canonical(envelope("RemoteHead",body)),
                             "RemoteHead","signed",keys={**KEYS,"owner":KEYS["anchor"]}))
    req=request("read",f.h,{"lookup_request_id":None},f.read.request_id,f.read.read_challenge)
    expected=dict(method="read",store_id=STORE)
    for field,val in (("request_sha256","a"*64),("request_id",f.begin.request_id),
                      ("status","pending"),("read_challenge","b"*64)):
        res=response(req,f.h,"readback",dict(intent=None,pending=None,final=None))
        res[field]=val
        vectors.append(malformed("response-"+field,canonical(envelope("WireResponse",res)),
            "WireResponse","response",request_raw=canonical(envelope("WireRequest",req)),expected=expected))
    for field in ("pins","policy","view"):
        begin=request("begin",f.tx.head,begin_payload(f.tx),f.begin.request_id,f.begin.read_challenge)
        begin["payload"][field]["signature_hex"]="0"*128
        vectors.append(malformed("inner-signature-"+field,canonical(envelope("WireRequest",begin)),
            "WireRequest","request",expected=dict(method="begin",store_id=STORE)))
    begin=request("begin",f.tx.head,begin_payload(f.tx),f.begin.request_id,f.begin.read_challenge)
    # Outer request binding is correct; inner v2 begin request digest is deliberately unrelated.
    res=response(begin,f.h,"pending",dict(intent=envelope("Intent",f.intent),
                                          pending=envelope("PendingReceipt",f.pending)))
    vectors.append(malformed("receipt-request-binding",canonical(envelope("WireResponse",res)),
        "WireResponse","response",request_raw=canonical(envelope("WireRequest",begin)),
        expected=dict(method="begin",store_id=STORE)))
    for field,val in (("protocol",True),("read_challenge","0"*64),("expected_head_sha256","0"*64)):
        changed=dict(begin,**{field:val})
        vectors.append(malformed("request-"+field,canonical(envelope("WireRequest",changed)),
            "WireRequest","request",expected=dict(method="begin",store_id=STORE)))
    changed=dict(begin,payload=dict(begin["payload"],trust={"qualified":True}))
    vectors.append(malformed("caller-trust",canonical(envelope("WireRequest",changed)),
        "WireRequest","request",expected=dict(method="begin",store_id=STORE)))
    # Design-only 3G pending-v1 is never reinterpreted as the signed v2 body.
    legacy=dict(store_id=STORE,request_id=begin["request_id"],request_sha256=digest(canonical(begin)),
        previous_head_sha256=begin["expected_head_sha256"],pending_head_sha256=l.digest(f.h),
        pending_serial=f.h.serial,intent_sha256=l.digest(f.intent),boot_id=BOOT,writer_epoch=EPOCH,
        issued_remote_ms=f.pending.committed_remote_ms,deadline_remote_ms=f.pending.deadline_remote_ms)
    legacy_signed=envelope("PendingReceipt",legacy,domain=b"arena-light-wire-pending-v1\0")
    res=response(begin,f.h,"pending",dict(intent=envelope("Intent",f.intent),pending=legacy_signed))
    vectors.append(malformed("draft-v1-receipt",canonical(envelope("WireResponse",res)),
        "WireResponse","response",request_raw=canonical(envelope("WireRequest",begin)),
        expected=dict(method="begin",store_id=STORE)))
    final=Final()
    proof=plain(final.history);proof["pending"]["remote_sig"]="0"*128
    vectors.append(malformed("proof-inner-signature",canonical(proof),"StageProof","proof"))
    run_vectors(tmp_path,vectors)


def test_large_legal_archive_shape_parity(tmp_path):
    f=Fixture()
    first=Transaction(f)
    first.archive=b"a"*(4*c.MIB)
    first.intent=replace(first.intent,archive_sha256=digest(first.archive),archive_bytes=len(first.archive))
    head=first.committed_head(first.pending())
    f.j=committed(first.proposal)
    event=f.event(l.Kind.PREFLIGHT,0,sample=f.sample(0,0))
    next_tx=Transaction(f,head=head,base_archive=first.archive,proposal=f.proposal(event))
    next_tx.archive=b"b"*(4*c.MIB)
    next_tx.intent=replace(next_tx.intent,archive_sha256=digest(next_tx.archive),archive_bytes=len(next_tx.archive))
    # Legal reference transaction with both maximum archives, actual exact bytes.
    assert next_tx.committed_head(next_tx.pending()).current.revision==2
    req=request("begin",head,begin_payload(next_tx,event),
                "14141414-1414-1414-1414-141414141414","a"*64)
    x=vector("two-max-archives","WireRequest",req,mode="request")
    assert 11*c.MIB-1_000_000 < len(x["raw"]) < schema.LIMITS["body"]
    run_vectors(tmp_path,[x])


@pytest.mark.parametrize("value",[-1,2**64,1.0,{"x":object()}, "\ud800", {1:"x"}])
def test_encoder_refuses_invalid_python_values(value):
    with pytest.raises(w.WireError):
        w.encode(value)
