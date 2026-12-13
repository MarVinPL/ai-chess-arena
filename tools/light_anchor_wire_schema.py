"""Offline schema projection of the frozen #586 dataclasses.

Only explicitly listed wire types are admitted. This is structural validation,
not a replacement for the independent transition verifier (package B).
"""
from dataclasses import fields, is_dataclass
from enum import Enum
from types import UnionType
from typing import get_args, get_origin
import json

from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from tools import light_development_persistence as d
from tools import light_development_clock_bridge as b
from tools import light_development_recovery_bridge as r

# A fixed registry, not a caller-supplied domain/key selector.
SIGNED = {
    cls.__name__: (cls, domain, role) for cls, domain, role in (
        (v.Pins, v.PIN_DOMAIN, "owner"),
        (v.Observation, v.OBS_DOMAIN, "observer"),
        (l.Policy, l.POLICY_DOMAIN, "owner"),
        (l.Event, l.EVENT_DOMAIN, "observer"),
        (l.Seal, l.SEAL_DOMAIN, "storage"),
        (l.CommitReceipt, l.COMMIT_DOMAIN, "storage"),
        (d.Intent, d.INTENT_DOMAIN, "anchor"),
        (d.Witness, d.HEAD_DOMAIN, "anchor"),
        (d.View, d.VIEW_DOMAIN, "storage"),
        (b.RemoteHead, b.REMOTE_DOMAIN, "anchor"),
        (b.LocalReadback, b.LOCAL_DOMAIN, "storage"),
        (b.PendingReceipt, b.PENDING_DOMAIN, "anchor"),
        (b.StageReceipt, b.STAGE_DOMAIN, "storage"),
        (r.FinalReceipt, r.FINAL_DOMAIN, "anchor"),
        (r.Rebind, r.REBIND_DOMAIN, "owner"),
        (r.RebindObservation, r.REBIND_OBSERVER_DOMAIN, "observer"),
    )
}
SHARED_POOL_SIGNED = {
    cls.__name__: (cls, domain, role) for cls, domain, role in (
        (v.SharedPoolPins, v.SHARED_POOL_PIN_DOMAIN, "owner"),
        (v.SharedPoolObservation, v.SHARED_POOL_OBS_DOMAIN, "observer"),
        (l.SharedPoolEvent, l.SHARED_POOL_EVENT_DOMAIN, "observer"),
    )
}
INHERITED_LIMITS = {
    "SharedPoolPins": "Pins",
    "SharedPoolObservation": "Observation",
    "SharedPoolEvent": "Event",
    "SharedPoolSample": "Sample",
}
METHOD = {"enum": ["read", "begin", "commit"]}
REASON = {"enum": ["invalid_request", "stale_head", "conflicting_request",
                   "pending", "held", "expired", "budget", "unsupported", "unavailable"]}
LIMITS = {
    "body": 16 * c.MIB, "depth": 32, "keys": 128, "array": 4096,
    "string": 8 * c.MIB,
    # Additional offline allocation guard. Not a claim that every generic
    # shape within the outer byte limit fits the eventual Worker isolate.
    "nodes": 262144,
    "archive": c.EVIDENCE_BYTES,
}
ARRAY_LIMITS = {
    ("Pins", "inputs"): v.MAX_ENTRIES,
    ("Pins", "dependencies"): v.MAX_EDGES,
    ("Observation", "inputs_before"): v.MAX_ENTRIES,
    ("Observation", "inputs_after"): v.MAX_ENTRIES,
    ("Observation", "dependencies_before"): v.MAX_EDGES,
    ("Observation", "dependencies_after"): v.MAX_EDGES,
    ("Observation", "polls_ns"): v.MAX_POLLS,
    ("Attempt", "polls_ns"): l.MAX_EVENTS,
    ("Journal", "used"): l.MAX_USED,
    ("Sample", "members"): 32,
    ("SharedPoolSnapshot", "reservations"): c.MAX_RESERVATIONS,
    ("Stop", "members"): 32,
}
UINT_MAX = {
    ("InputEntry", "size"): v.MAX_INPUT_BYTES,
    ("Event", "sequence"): l.MAX_EVENTS,
    ("Attempt", "sequence"): l.MAX_EVENTS,
    ("Attempt", "signed_bytes"): c.EVIDENCE_BYTES,
    ("Attempt", "seal_prefix_bytes"): c.EVIDENCE_BYTES,
    ("Seal", "bytes"): c.EVIDENCE_BYTES,
    ("Seal", "files"): c.EVIDENCE_FILES,
    ("Policy", "output_bytes_max"): 2*v.MAX_OUTPUT_BYTES,
    ("Head", "archive_bytes"): d.MAX_DELTA_BYTES,
    ("Intent", "archive_bytes"): d.MAX_DELTA_BYTES,
    ("FinalReceipt", "archive_bytes"): d.MAX_DELTA_BYTES,
    ("Rebind", "archive_bytes"): d.MAX_DELTA_BYTES,
    ("StageReceipt", "staged_archive_bytes"): d.MAX_DELTA_BYTES,
    ("StageReceipt", "staged_journal_bytes"): l.MAX_JOURNAL_BYTES,
    ("FileFact", "size"): d.MAX_DELTA_BYTES,
}
BYTE_LIMITS = {"Pins": v.MAX_PIN_BYTES, "Observation": v.MAX_OBSERVATION_BYTES,
               "Journal": l.MAX_JOURNAL_BYTES}


def ref(name):
    return {"ref": name}


def nullable(spec):
    return {"nullable": spec}


def signed(name):
    return {"signed": name}


def obj(**fields_):
    return {"fields": fields_}


def scalar_string(name):
    if name.endswith("_sha256") or name.endswith("_key_hex") or name in (
            "challenge", "read_challenge"):
        return "hex64"
    if name.endswith("_sig") or name.endswith("_signature_hex"):
        return "hex128"
    if name == "source_sha":
        return "hex40"
    if name in ("uuid", "store_id", "request_id", "invocation_id", "boot_id",
                "writer_epoch", "clock_epoch", "expected_remote_epoch", "epoch",
                "previous_boot_id", "new_boot_id"):
        return "uuid"
    if name == "method":
        return METHOD
    return "string"


def build():
    types = {}
    classes = {}

    def shape(t, field, parent):
        parent = INHERITED_LIMITS.get(parent, parent)
        if t is str:
            if parent == "Request" and field in ("request_sha256","read_challenge","expected_head_sha256"):
                return "nonzero_hex64"
            if parent == "Observation" and field in ("stdout", "stderr"):
                return {"ascii_bytes": v.MAX_OUTPUT_BYTES}
            if parent == "InputEntry" and field == "role":
                return {"enum": ["directory","executable","loader","library","target"]}
            return scalar_string(field)
        if t is int:
            return {"uint_max": UINT_MAX[(parent, field)]} if (parent,field) in UINT_MAX else "uint"
        if t is bool:
            return "bool"
        if isinstance(t, type) and issubclass(t, Enum):
            return {"enum": [x.value for x in t]}
        origin = get_origin(t)
        args = get_args(t)
        if origin is UnionType and len(args) == 2 and type(None) in args:
            return nullable(shape(next(a for a in args if a is not type(None)), field, parent))
        if origin is tuple:
            if len(args) == 2 and args[1] is Ellipsis:
                return {"array": shape(args[0], "", parent),
                        "max": ARRAY_LIMITS.get((parent, field), LIMITS["array"])}
            return {"tuple": [shape(a, "", parent) for a in args]}
        if is_dataclass(t):
            name = t.__name__
            if name in classes:
                if classes[name] is not t:
                    raise ValueError("ambiguous dataclass name")
            else:
                classes[name] = t
                types[name] = None
                types[name] = obj(**{f.name: shape(f.type, f.name, name) for f in fields(t)})
                limit_name = INHERITED_LIMITS.get(name, name)
                if limit_name in BYTE_LIMITS:
                    types[name]["max_bytes"] = BYTE_LIMITS[limit_name]
            return ref(name)
        raise ValueError("unsupported frozen field type")

    for cls in [*(entry[0] for entry in (SIGNED | SHARED_POOL_SIGNED).values()),
                c.Plan, l.Journal, d.Head, b.Request, r.PendingProof, r.StageProof]:
        shape(cls, "", "")
    types["ReadPayload"] = obj(lookup_request_id=nullable("uuid"))
    types["BeginPayload"] = obj(
        operation={"enum": ["reserve", "advance"]}, plan=ref("Plan"),
        pins=signed("Pins"), policy=signed("Policy"),
        context_facts=obj(challenge="hex64", invocation_id="uuid", boot_id="uuid", now_ns="uint"),
        event=nullable(signed("Event")), final_observation=nullable(signed("Observation")),
        old_journal=ref("Journal"), base_archive_b64=nullable("archive"),
        archive_b64="archive", view=signed("View"), proposed_next_sha256="hex64")
    types["CommitPayload"] = obj(
        intent=signed("Intent"), pending=signed("PendingReceipt"), stage=signed("StageReceipt"),
        view=signed("View"), old_journal=ref("Journal"), base_archive_b64=nullable("archive"),
        archive_b64="archive", candidate_journal=ref("Journal"))
    types["WireRequest"] = obj(
        protocol={"literal": 1}, method=METHOD, store_id="uuid", request_id="uuid",
        read_challenge="nonzero_hex64", boot_id="uuid", writer_epoch="uuid",
        expected_serial="uint", expected_head_sha256="nonzero_hex64", payload={"request_payload": True})
    types["WireResponse"] = obj(
        protocol={"literal": 1}, method=METHOD, store_id="uuid", request_id="uuid",
        request_sha256="nonzero_hex64", read_challenge="nonzero_hex64",
        status={"enum": ["readback", "pending", "committed", "refused"]},
        head=ref("Head"), receipt={"response_receipt": True}, reason=nullable(REASON))
    signatures = {n: {"domain": domain[:-1].decode("ascii"), "role": role}
                  for n, (_, domain, role) in SIGNED.items()}
    signatures.update(WireRequest={"domain": "arena-light-wire-request-v1", "role": "storage"},
                      WireResponse={"domain": "arena-light-wire-response-v1", "role": "anchor"})
    # VP1.1: retain the exact v1 registry and its original domains. A
    # separately selected v2 profile has a closed, versioned wire surface.
    types["HoldEvidence"] = obj(
        store_id="uuid", head_sha256="nonzero_hex64", serial="uint",
        attempt_sha256="nonzero_hex64", policy_sha256="nonzero_hex64",
        boot_id="uuid", writer_epoch="uuid", request_id="uuid",
        read_challenge="nonzero_hex64", observed_ns="uint",
        reason={"enum": ["deadline", "recovery"]})
    types["AcceptanceEvidence"] = obj(
        initial_sha256="nonzero_hex64", consumed_sha256="nonzero_hex64",
        old_view_sha256="nonzero_hex64", remote_sha256="nonzero_hex64",
        local_sha256="nonzero_hex64", pending_sha256="nonzero_hex64",
        intent_sha256="nonzero_hex64", begin_sha256="nonzero_hex64",
        accepted_at_ns="uint")
    types["StageInputV2"] = obj(
        remote=signed("RemoteHead"), local=signed("LocalReadback"),
        pending=signed("PendingReceipt"), intent=signed("Intent"),
        old_view=signed("View"), acceptance=signed("AcceptanceEvidence"),
        stage=signed("StageReceipt"), view=signed("View"))
    ordinary = {k: v for k, v in types["BeginPayload"]["fields"].items()
                if k not in ("operation", "context_facts")}
    types["BeginOrdinaryV2"] = obj(operation={"enum": ["reserve", "advance"]},
                                  **ordinary)
    types["BeginSharedPoolV2"] = obj(**{
        **ordinary,
        "operation": {"enum": ["reserve-shared-pool", "advance-shared-pool"]},
        "pins": signed("SharedPoolPins"),
        "event": nullable(signed("SharedPoolEvent")),
        "final_observation": nullable(signed("SharedPoolObservation")),
    })
    types["BeginHoldV2"] = obj(
        operation={"enum": ["hold"]}, failure=signed("HoldEvidence"),
        **{k: ordinary[k] for k in ("old_journal", "base_archive_b64",
                                    "archive_b64", "view", "proposed_next_sha256")})
    types["BeginPayloadV2"] = {"tag": "operation",
        "choices": {"reserve": ref("BeginOrdinaryV2"), "advance": ref("BeginOrdinaryV2"),
                    "reserve-shared-pool": ref("BeginSharedPoolV2"),
                    "advance-shared-pool": ref("BeginSharedPoolV2"),
                    "hold": ref("BeginHoldV2")}}
    types["CommitPayloadV2"] = obj(proof=ref("StageInputV2"),
        **{k: types["CommitPayload"]["fields"][k] for k in
           ("old_journal", "base_archive_b64", "archive_b64", "candidate_journal")})
    types["FinalBundleV2"] = obj(final=signed("FinalReceipt"),
                                stage_proof={"proof": "StageProof"})
    types["WireRequestV2"] = obj(**{
        **types["WireRequest"]["fields"], "protocol": {"literal": 2},
        "payload": {"request_payload": {"read": "ReadPayload", "begin": "BeginPayloadV2",
                                        "commit": "CommitPayloadV2"}}})
    types["WireResponseV2"] = obj(**{
        **types["WireResponse"]["fields"], "protocol": {"literal": 2},
        "receipt": {"response_receipt_v2": True}})
    signatures_v2 = {
        "WireRequestV2": {"domain": "arena-light-wire-request-v2", "role": "storage"},
        "WireResponseV2": {"domain": "arena-light-wire-response-v2", "role": "anchor"},
        "HoldEvidence": {"domain": "arena-light-wire-hold-evidence-v1", "role": "observer"},
        "AcceptanceEvidence": {"domain": "arena-light-wire-acceptance-v1", "role": "storage"},
    }
    signatures_v2.update({
        n: {"domain": domain[:-1].decode("ascii"), "role": role}
        for n, (_, domain, role) in SHARED_POOL_SIGNED.items()
    })
    return {"profile": "arena-light", "limits": LIMITS, "types": types,
            "signatures": signatures, "signatures_v2": signatures_v2}, classes


SCHEMA, CLASSES = build()


def schema_bytes():
    return (json.dumps(SCHEMA, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")
