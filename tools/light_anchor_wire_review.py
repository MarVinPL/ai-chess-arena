"""VP1.1 protected-input adapters, not a transaction engine.

Only an independent controller/writer/anchor may supply contexts, current
clock, prior recomputed proposal and original request bytes to these APIs.
The wire itself carries none of those authorities. No IO, signing, replay
consumption, CAS, execution, or release is performed here.
"""
from dataclasses import replace
from tools import light_anchor_wire as w
from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d
from tools import light_development_clock_bridge as b
from tools import light_development_recovery_bridge as r

ZERO = d.ZERO


def _value(kind, value):
    return w.decode_dataclass(kind, w.encode(value))


def _signed(kind, envelope):
    return _value(kind, envelope["body"]), bytes.fromhex(envelope["signature_hex"])


def _trusted(ctx, keys, store_id):
    w.require(type(ctx) is b.ReadContext and d._trust_ok(ctx.trust)
              and ctx.trust.store_id == store_id
              and all(getattr(ctx.trust, role+"_key_hex") == keys[role] for role in keys),
              "independent enrolled context required")


def _request(kind, raw, keys, store_id):
    return w.verify_request_v2(raw, keys, method=kind, store_id=store_id)


def _read_binding(read_raw, keys, store_id, remote, ctx):
    read = _request("read", read_raw, keys, store_id)
    w.require(type(remote) is b.RemoteHead
              and _value("Request", w._binding(read)) == remote.request == ctx.expected_request,
              "original read bytes")
    return read


def _old_pair(view, vs, remote, local, ctx, old, base):
    w.require(b._view_ok(view, vs, remote, local, ctx.trust)
              and d._current_ok(remote.head, old, view, base) and d._no_staging(view),
              "protected old pair before staging")


def _base(payload):
    value = payload["base_archive_b64"]
    return None if value is None else w.archive_bytes(value)


def review_begin_v2(raw, keys, *, store_id, read_raw, remote, remote_sig,
                    local, local_sig, ctx, lifecycle_context,
                    recovery_verified=False):
    """Return only the frozen reference Proposal, from independent inputs.

    recovery_verified must come from the protected controller, never request
    data. A real anchor must still consume replay state and perform CAS.
    """
    body = _request("begin", raw, keys, store_id)
    p = body["payload"]
    _trusted(ctx, keys, store_id)
    read = _read_binding(read_raw, keys, store_id, remote, ctx)
    t = ctx.trust
    w.require(b.review_read(remote, remote_sig, local, local_sig, ctx).accepted
              and remote.head.pending_sha256 == ZERO
              and body["expected_serial"] == remote.head.serial
              and body["expected_head_sha256"] == l.digest(remote.head)
              and body["boot_id"] == t.boot_id and body["writer_epoch"] == t.writer_epoch
              and w._distinct(body, read),
              "independent stable begin head")
    old = _value("Journal", p["old_journal"])
    view, vs = _signed("View", p["view"])
    _old_pair(view, vs, remote, local, ctx, old, _base(p))
    lc = lifecycle_context
    w.require(type(lc) is l.Context and l._context_valid(lc)
              and lc.owner_key_hex == t.owner_key_hex and lc.storage_key_hex == t.storage_key_hex
              and lc.boot_id == t.boot_id and lc.now_ns == t.now_ns, "independent lifecycle context")
    if p["operation"] == "hold":
        f = p["failure"]["body"]
        a = old.active
        w.require(a is not None and a.phase is not l.Phase.HOLD
                  and (lc.challenge,lc.invocation_id)==(a.key.challenge,a.key.invocation_id)
                  and local.verified_ns <= f["observed_ns"] <= t.now_ns
                  and t.now_ns-f["observed_ns"] <= c.POLL_SECONDS*v.NS,
                  "protected failure time/attempt")
        if f["reason"] == "recovery":
            w.require(recovery_verified is True, "independent recovery required")
            proposal = l.recover(old, remote.head.current)
        else:
            w.require(recovery_verified is False and lc.boot_id == a.boot_id
                      and f["observed_ns"] >= max(a.reserved_ns,a.last_ns), "independent deadline context")
            proposal = l.check_deadline(old, remote.head.current, replace(lc,now_ns=f["observed_ns"]))
        w.require(proposal.candidate is not None and proposal.candidate.active is not None
                  and proposal.candidate.active.phase is l.Phase.HOLD, "no justified HOLD")
    else:
        w.require(recovery_verified is False, "ordinary transition cannot recover")
        plan = _value("Plan", p["plan"])
        shared_pool = p["operation"] in ("reserve-shared-pool", "advance-shared-pool")
        pins_kind = "SharedPoolPins" if shared_pool else "Pins"
        pins, ps = _signed(pins_kind, p["pins"])
        policy, pos = _signed("Policy",p["policy"])
        w.require(pins.observer_key_hex == keys["observer"], "enrolled observer")
        args = (old, remote.head.current, plan, pins, ps, policy, pos, lc)
        if p["operation"] in ("reserve", "reserve-shared-pool"):
            proposal = l.reserve(*args)
        else:
            event_kind = "SharedPoolEvent" if shared_pool else "Event"
            event, es = _signed(event_kind, p["event"])
            a = old.active
            # A signed old/foreign event is not a failure authorization for
            # the current attempt. Unsupported evidence goes to independent
            # stop and the separate qualified deadline/recovery route.
            w.require(a is not None and a.phase is not l.Phase.HOLD
                      and a.boot_id == lc.boot_id
                      and (lc.challenge,lc.invocation_id)==(a.key.challenge,a.key.invocation_id)
                      and a.pin_sha256 == l.digest(pins) and a.policy_sha256 == l.digest(policy)
                      and event.attempt_sha256 == a.attempt_sha256
                      and event.sequence == a.sequence+1 and event.previous_sha256 == a.prefix_sha256
                      and event.protected_observer is True
                      and event.observer_code_sha256 == pins.observer_code_sha256
                      and (event.observer_uid,event.observer_gid)==(pins.observer_uid,pins.observer_gid)
                      and max(a.last_ns,a.reserved_ns) <= event.at_ns <= lc.now_ns
                      and lc.now_ns-event.at_ns <= c.POLL_SECONDS*v.NS,
                      "active attempt/observer binding")
            observation_kind = "SharedPoolObservation" if shared_pool else "Observation"
            final, fs = ((None, None) if p["final_observation"] is None
                         else _signed(observation_kind, p["final_observation"]))
            proposal = l.advance(*args,event,es,final_observation=final,final_signature=fs)
    w.require(proposal.candidate is not None and l.digest(proposal.candidate) == p["proposed_next_sha256"],
              "reference proposal mismatch")
    w.decode_typed("Journal", v._canonical(proposal.candidate))
    return proposal


def review_stage_v2(raw, keys, *, store_id, begin_raw, read_raw,
                    acceptance_raw, initial, accepted, clock, proposal):
    """Reconstruct exact existing StageProof; remote clock is never on input wire.

    proposal must be the independently recomputed begin proposal retained by
    the authority; the original request bytes and contexts must come from
    protected independent records. No currentness or one-use state is
    established by supplying an arbitrary matching Python object.
    """
    body = _request("commit", raw, keys, store_id)
    p = body["payload"]
    proof = p["proof"]
    _trusted(initial, keys, store_id)
    _trusted(accepted, keys, store_id)
    # Exact independently retained record, not a record copied from a
    # caller's commit payload. Its durable provenance is package C's gate.
    w.require(w.encode(proof["acceptance"]) == acceptance_raw,
              "protected acceptance record mismatch")
    w.require(type(clock) is b.RemoteClock, "independent remote clock required")
    w.decode_typed("RemoteClock",v._canonical(clock))
    remote, rs = _signed("RemoteHead",proof["remote"])
    local, ls = _signed("LocalReadback",proof["local"])
    pending, ps = _signed("PendingReceipt",proof["pending"])
    intent, ins = _signed("Intent",proof["intent"])
    old_view, ovs = _signed("View",proof["old_view"])
    stage, ss = _signed("StageReceipt",proof["stage"])
    view, vs = _signed("View",proof["view"])
    begin = _request("begin", begin_raw, keys, store_id)
    _read_binding(read_raw, keys, store_id, remote, initial)
    expected_begin = _value("Request", w._binding(begin))
    w.require(expected_begin == pending.begin_request, "original begin bytes")
    bp = begin["payload"]
    w.require(all(bp[k] == p[k] for k in ("old_journal","base_archive_b64","archive_b64")),
              "begin/commit bytes mismatch")
    old = _value("Journal",p["old_journal"])
    candidate = _value("Journal",p["candidate_journal"])
    archive = w.archive_bytes(p["archive_b64"])
    base = _base(p)
    w.require(type(proposal) is l.Proposal and proposal.candidate == candidate
              and l.digest(candidate) == bp["proposed_next_sha256"]
              and l.digest(proposal) == intent.proposal_sha256, "retained reference proposal")
    _old_pair(old_view,ovs,remote,local,initial,old,base)
    initial_value = w.decode(v._canonical(initial))
    at = proof["acceptance"]["body"]["accepted_at_ns"]
    consumed = replace(initial, trust=replace(initial.trust,now_ns=at),challenge_unused=False,
                        accepted_readback_sha256=l.digest(local),accepted_pending_sha256=l.digest(pending))
    w.require(initial.trust.now_ns <= at < stage.archive_started_ns
              and old_view.observed_ns <= initial.trust.now_ns
              and at <= accepted.trust.now_ns
              and accepted == replace(consumed,trust=replace(consumed.trust,now_ns=accepted.trust.now_ns)),
              "independent acceptance chronology")
    w._acceptance_matches(proof,initial_value,w.decode(v._canonical(consumed)))
    # Source semantics also verify historical pending and ordered staged bytes.
    history = r.StageProof(r.PendingProof(remote,rs.hex(),local,ls.hex(),initial,
                  pending,ps.hex(),expected_begin,intent,ins.hex()),
                  accepted,stage,ss.hex(),clock,view,vs.hex())
    w.require(r._stage_history(history,accepted.trust,old,proposal,archive,base),
              "independent StageProof review")
    return history


def review_final_v2(read_raw, response_raw, keys, *, store_id, commit_raw,
                    initial, accepted, clock, begin_raw, pending_read_raw,
                    acceptance_raw, proposal, current_context, current_local, current_local_sig,
                    current_view, current_view_sig, storage_receipt, storage_receipt_sig):
    """Review historical proof against retained bytes and a distinct current read.

    The original commit need not have returned an ACK. No retry or release
    authority follows from this historical readback.
    """
    body = w.verify_response_v2(response_raw,read_raw,keys,method="read",store_id=store_id)
    w.require(body["status"]=="readback" and body["receipt"]["history"] is not None,
              "final history missing")
    bundle = body["receipt"]["history"]
    commit = _request("commit",commit_raw,keys,store_id)
    history = review_stage_v2(commit_raw,keys,store_id=store_id,begin_raw=begin_raw,
                              read_raw=pending_read_raw,acceptance_raw=acceptance_raw,
                              initial=initial,accepted=accepted,clock=clock,proposal=proposal)
    w.require(w.encode(bundle["stage_proof"])==v._canonical(history),
              "independently reconstructed history mismatch")
    final, fs = _signed("FinalReceipt",bundle["final"])
    w.require(final.commit_request==_value("Request",w._binding(commit)),
              "original commit bytes")
    remote, rs = _signed("RemoteHead",body["receipt"]["remote"])
    _trusted(current_context,keys,store_id)
    _read_binding(read_raw,keys,store_id,remote,current_context)
    p = commit["payload"]
    return r.review_final(remote,rs,current_local,current_local_sig,current_context,
                          current_view,current_view_sig,history,final,fs,
                          _value("Journal",p["old_journal"]),proposal,
                          w.archive_bytes(p["archive_b64"]),storage_receipt,
                          storage_receipt_sig,base_archive=_base(p))
