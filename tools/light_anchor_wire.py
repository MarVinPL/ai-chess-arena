"""Bounded offline canonical wire codec; no execution or transaction authority.

The caller supplies independently enrolled keys and expected bindings.
Signature validity is evidence, not latestness, freshness or CAS permission.
"""
import base64
from dataclasses import fields
from enum import Enum
from hashlib import sha256
import json
import re
from types import UnionType
from typing import get_args, get_origin

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from tools.light_anchor_wire_schema import SCHEMA, CLASSES, LIMITS, ref, nullable, signed, obj

MAX_U64 = 2**64 - 1
_SPECIAL = re.compile(r'["\\\x00-\x1f\x7f]')
_DIGITS = re.compile(r'[0-9]+')
_SURROGATE = re.compile(r'[\ud800-\udfff]')
_HEX = re.compile(r'[0-9a-f]+')
_UUID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')


class WireError(ValueError):
    """Malformed, unsupported, or unauthenticated wire input."""


def require(condition, reason="invalid wire value"):
    if not condition:
        raise WireError(reason)


def _quote(s):
    require(type(s) is str and len(s) <= LIMITS["string"] and not _SURROGATE.search(s),
            "invalid string")
    # Bound escaped output incrementally, avoiding a huge temporary expansion.
    parts = []
    size = 0
    for i in range(0, len(s), 65536):
        part = json.dumps(s[i:i+65536], ensure_ascii=True)[1:-1]
        size += len(part)
        require(size <= LIMITS["string"], "string bound")
        parts.append(part)
    return '"' + "".join(parts) + '"'


def encode(value):
    """Encode plain JSON data, with exact uint64 and bounded allocation."""
    out = []
    size = nodes = 0

    def add(text):
        nonlocal size
        size += len(text)
        require(size <= LIMITS["body"], "body bound")
        out.append(text)

    def visit(x, depth):
        nonlocal nodes
        nodes += 1
        require(nodes <= LIMITS["nodes"], "node bound")
        if x is None:
            add("null")
        elif type(x) is bool:
            add("true" if x else "false")
        elif type(x) is int:
            require(0 <= x <= MAX_U64, "uint64 bound")
            add(str(x))
        elif type(x) is str:
            add(_quote(x))
        elif type(x) is list:
            require(depth <= LIMITS["depth"] and len(x) <= LIMITS["array"], "array bound")
            add("[")
            for i, item in enumerate(x):
                if i:
                    add(",")
                visit(item, depth+1)
            add("]")
        elif type(x) is dict:
            require(depth <= LIMITS["depth"] and len(x) <= LIMITS["keys"], "object bound")
            require(all(type(k) is str for k in x), "string keys required")
            add("{")
            for i, k in enumerate(sorted(x)):
                if i:
                    add(",")
                add(_quote(k))
                add(":")
                visit(x[k], depth+1)
            add("}")
        else:
            raise WireError("unsupported JSON value")
    visit(value, 1)
    return "".join(out).encode("ascii")


class _Parser:
    def __init__(self, raw):
        require(type(raw) is bytes and 0 < len(raw) <= LIMITS["body"], "body bound")
        try:
            self.s = raw.decode("ascii")
        except UnicodeDecodeError as exc:
            raise WireError("ASCII wire required") from exc
        self.i = self.nodes = 0

    def take(self, token):
        if self.s.startswith(token, self.i):
            self.i += len(token)
            return True
        return False

    def string(self):
        require(self.take('"'), "expected string")
        start = self.i
        end = start
        escaped = False
        while True:
            m = _SPECIAL.search(self.s, end)
            require(m is not None, "unterminated string")
            end = m.start()
            require(end-start <= LIMITS["string"], "string bound")
            if m.group() == '"':
                break
            require(m.group() == '\\', "raw control in string")
            escaped = True
            end += 2  # scanstring below validates the actual escape sequence
        if not escaped:
            self.i = end+1
            return self.s[start:end]
        try:
            value, stop = json.decoder.scanstring(self.s, start, True)
        except ValueError as exc:
            raise WireError("invalid string escape") from exc
        require(stop == end+1 and not _SURROGATE.search(value), "invalid Unicode")
        require(_quote(value) == self.s[start-1:stop], "noncanonical string")
        self.i = stop
        return value

    def value(self, depth):
        self.nodes += 1
        require(self.nodes <= LIMITS["nodes"], "node bound")
        if self.take("{"):
            require(depth <= LIMITS["depth"], "depth bound")
            x = {}
            previous = None
            if not self.take("}"):
                while True:
                    require(len(x) < LIMITS["keys"], "object key bound")
                    k = self.string()
                    require((previous is None or previous < k) and self.take(":"),
                            "duplicate/unsorted key or missing colon")
                    previous = k
                    x[k] = self.value(depth+1)
                    if self.take("}"):
                        break
                    require(self.take(","), "object separator")
            return x
        if self.take("["):
            require(depth <= LIMITS["depth"], "depth bound")
            x = []
            if not self.take("]"):
                while True:
                    require(len(x) < LIMITS["array"], "array bound")
                    x.append(self.value(depth+1))
                    if self.take("]"):
                        break
                    require(self.take(","), "array separator")
            return x
        if self.s.startswith('"', self.i):
            return self.string()
        for token, value in (("true", True), ("false", False), ("null", None)):
            if self.take(token):
                return value
        m = _DIGITS.match(self.s, self.i)
        require(m is not None and m.end()-self.i <= 20, "invalid integer")
        token = m.group()
        require(len(token) == 1 or token[0] != "0", "leading zero")
        self.i = m.end()
        number = int(token)
        require(number <= MAX_U64, "uint64 bound")
        return number


def decode(raw):
    parser = _Parser(raw)
    value = parser.value(1)
    require(parser.i == len(parser.s), "trailing wire data")
    return value


def _hex(x, size):
    return type(x) is str and len(x) == size and _HEX.fullmatch(x) is not None


def archive_bytes(text):
    require(type(text) is str and 0 < len(text) <= 4*((LIMITS["archive"]+2)//3),
            "archive encoded bound")
    try:
        raw = base64.b64decode(text, validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise WireError("invalid archive base64") from exc
    require(0 < len(raw) <= LIMITS["archive"] and base64.b64encode(raw).decode() == text,
            "noncanonical archive or archive bound")
    return raw


def _payload_spec(spec, parent):
    mapping = spec["request_payload"]
    if mapping is True:
        mapping = {"read":"ReadPayload", "begin":"BeginPayload", "commit":"CommitPayload"}
    return ref(mapping[parent["method"]])


def _receipt_spec(parent, v2=False):
    status, method = parent["status"], parent["method"]
    if status == "refused":
        require(parent["reason"] is not None, "invalid refusal")
        return {"null": True}
    require(parent["reason"] is None and
            (method, status) in (("read","readback"),("begin","pending"),("commit","committed")),
            "response status/method")
    if v2:
        return {
            "readback": obj(remote=signed("RemoteHead"), intent=nullable(signed("Intent")),
                            pending=nullable(signed("PendingReceipt")),
                            history=nullable(ref("FinalBundleV2"))),
            "pending": obj(intent=signed("Intent"), pending=signed("PendingReceipt")),
            "committed": ref("FinalBundleV2"),
        }[status]
    return {
        "readback": obj(intent=nullable(signed("Intent")), pending=nullable(signed("PendingReceipt")),
                        final=nullable(signed("FinalReceipt"))),
        "pending": obj(intent=signed("Intent"), pending=signed("PendingReceipt")),
        "committed": obj(final=signed("FinalReceipt")),
    }[status]


def _choice(value, spec):
    require(type(value) is dict and type(value.get(spec["tag"])) is str
            and value[spec["tag"]] in spec["choices"], "invalid discriminator")
    return spec["choices"][value[spec["tag"]]]


def _deferred(spec):
    return any(k in spec for k in ("request_payload","response_receipt","response_receipt_v2"))


def _schema(value, spec, parent=None):
    if type(spec) is str:
        if spec == "string":
            require(type(value) is str)
        elif spec == "uint":
            require(type(value) is int and 0 <= value <= MAX_U64)
        elif spec == "bool":
            require(type(value) is bool)
        elif spec == "uuid":
            require(type(value) is str and _UUID.fullmatch(value) is not None
                    and value != "00000000-0000-0000-0000-000000000000", "invalid UUID")
        elif spec == "nonzero_hex64":
            require(_hex(value, 64) and value != "0"*64)
        elif spec in ("hex40", "hex64", "hex128"):
            require(_hex(value, int(spec[3:])), "invalid hex")
        elif spec == "archive":
            archive_bytes(value)
        else:
            raise WireError("unknown scalar schema")
    elif "ref" in spec:
        require(spec["ref"] in SCHEMA["types"], "unknown type")
        _schema(value, SCHEMA["types"][spec["ref"]])
    elif "nullable" in spec:
        if value is not None:
            _schema(value, spec["nullable"])
    elif "enum" in spec:
        require(type(value) is str and value in spec["enum"], "invalid enum")
    elif "uint_max" in spec:
        require(type(value) is int and 0 <= value <= spec["uint_max"], "typed integer bound")
    elif "ascii_bytes" in spec:
        require(type(value) is str and value.isascii(), "ASCII output required")
        require(len(value) <= spec["ascii_bytes"], "output bound")
    elif "literal" in spec:
        require(type(value) is int and value == spec["literal"], "invalid protocol")
    elif "array" in spec:
        require(type(value) is list and len(value) <= spec["max"], "typed array bound")
        for item in value:
            _schema(item, spec["array"])
    elif "tuple" in spec:
        require(type(value) is list and len(value) == len(spec["tuple"]), "tuple shape")
        for item, child in zip(value, spec["tuple"], strict=True):
            _schema(item, child)
    elif "signed" in spec:
        _schema(value, obj(body=ref(spec["signed"]), signature_hex="hex128"))
    elif "request_payload" in spec:
        _schema(value, _payload_spec(spec, parent))
    elif "response_receipt" in spec or "response_receipt_v2" in spec:
        _schema(value, _receipt_spec(parent, "response_receipt_v2" in spec))
    elif "tag" in spec:
        _schema(value, _choice(value, spec))
    elif "proof" in spec:
        _schema(value, ref(spec["proof"]))
    elif "null" in spec:
        require(value is None, "invalid refusal")
    elif "fields" in spec:
        require(type(value) is dict and value.keys() == spec["fields"].keys(), "exact fields required")
        # Dispatch only after its discriminators have passed validation.
        for key, child in spec["fields"].items():
            if not _deferred(child):
                _schema(value[key], child, value)
        for key, child in spec["fields"].items():
            if _deferred(child):
                _schema(value[key], child, value)
        if "max_bytes" in spec:
            require(len(encode(value)) <= spec["max_bytes"], "typed byte bound")
    else:
        raise WireError("unknown schema")


def encode_typed(kind, value):
    """Bounded canonical encoding plus exact structural schema validation."""
    raw = encode(value)
    _schema(value, ref(kind))
    return raw


def decode_typed(kind, raw):
    value = decode(raw)
    _schema(value, ref(kind))
    return value


def _construct(t, value):
    if t in (str, int, bool):
        return value
    if isinstance(t, type) and issubclass(t, Enum):
        return t(value)
    origin, args = get_origin(t), get_args(t)
    if origin is UnionType:
        return None if value is None else _construct(next(a for a in args if a is not type(None)), value)
    if origin is tuple:
        return tuple(_construct(args[0], x) for x in value) if args[-1] is Ellipsis else tuple(
            _construct(a, x) for a, x in zip(args, value, strict=True))
    return t(**{f.name:_construct(f.type, value[f.name]) for f in fields(t)})


def decode_dataclass(kind, raw):
    require(kind in CLASSES, "not a frozen dataclass")
    return _construct(CLASSES[kind], decode_typed(kind, raw))


def _keys(keys):
    require(type(keys) is dict and set(keys) == {"owner","observer","storage","anchor"}
            and all(_hex(k, 64) and k != "0"*64 for k in keys.values()) and len(set(keys.values())) == 4,
            "independent distinct enrolled keys required")


def _body_bytes(raw, signature_hex):
    suffix = b',"signature_hex":"' + signature_hex.encode("ascii") + b'"}'
    require(raw.startswith(b'{"body":') and raw.endswith(suffix), "envelope bytes")
    return raw[len(b'{"body":'):-len(suffix)]


def _verify(kind, envelope, keys, raw=None):
    registry = SCHEMA["signatures"] | SCHEMA["signatures_v2"]
    require(kind in registry, "unsupported signature domain")
    _schema(envelope, signed(kind))
    entry = registry[kind]
    body = envelope["body"]
    payload = encode(body) if raw is None else _body_bytes(raw, envelope["signature_hex"])
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(keys[entry["role"]])).verify(
            bytes.fromhex(envelope["signature_hex"]), entry["domain"].encode("ascii")+b"\0"+payload)
    except (InvalidSignature, ValueError) as exc:
        raise WireError("signature verification failed") from exc
    # Recursively verify typed signed children, not just outer envelope.
    _nested(body, ref(kind), keys)
    return body


def _nested(value, spec, keys, parent=None):
    if type(spec) is str:
        return
    if "signed" in spec:
        _verify(spec["signed"], value, keys)
    elif "ref" in spec:
        _nested(value, SCHEMA["types"][spec["ref"]], keys)
    elif "nullable" in spec and value is not None:
        _nested(value, spec["nullable"], keys)
    elif "array" in spec:
        for x in value:
            _nested(x, spec["array"], keys)
    elif "tuple" in spec:
        for x, child in zip(value, spec["tuple"], strict=True):
            _nested(x, child, keys)
    elif "request_payload" in spec:
        _nested(value, _payload_spec(spec, parent), keys)
    elif "response_receipt" in spec or "response_receipt_v2" in spec:
        _nested(value, _receipt_spec(parent, "response_receipt_v2" in spec), keys)
    elif "tag" in spec:
        _nested(value, _choice(value, spec), keys)
    elif "proof" in spec:
        _verify_proof_value(spec["proof"], value, keys)
    elif "fields" in spec:
        for k, child in spec["fields"].items():
            _nested(value[k], child, keys, value)
        # Seal's signature is a legacy embedded field, not a nested envelope.
        if any(spec is SCHEMA["types"][kind] for kind in ("Event", "SharedPoolEvent")):
            require((value["seal"] is None) == (value["seal_signature_hex"] is None), "seal/signature mismatch")
            if value["seal"] is not None:
                _verify("Seal", {"body":value["seal"],"signature_hex":value["seal_signature_hex"]}, keys)


def verify_proof(kind, raw, keys):
    """Authenticate embedded historical signatures, never trust submitted contexts."""
    require(kind in ("PendingProof", "StageProof"), "unsupported proof")
    _keys(keys)
    value = decode_typed(kind, raw)
    return _verify_proof_value(kind, value, keys)


def _verify_proof_value(kind, value, keys):
    pending = value if kind == "PendingProof" else value["pending"]
    for field, sig, typ in (("remote","remote_sig","RemoteHead"),
                            ("local","local_sig","LocalReadback"),
                            ("pending","pending_sig","PendingReceipt"),
                            ("intent","intent_sig","Intent")):
        _verify(typ, {"body":pending[field], "signature_hex":pending[sig]}, keys)
    if kind == "StageProof":
        for field, typ in (("stage","StageReceipt"), ("view","View")):
            _verify(typ, {"body":value[field], "signature_hex":value[field+"_sig"]}, keys)
    return value


def verify_signed(kind, raw, keys):
    """Authenticate typed bytes using a trusted light-development keyset only.

    No dynamic domains, signer keys from payload, or preview profiles.
    """
    _keys(keys)
    return _verify(kind, decode(raw), keys, raw)


def verify_request(raw, keys, *, method, store_id):
    body = verify_signed("WireRequest", raw, keys)
    require(body["method"] == method and body["store_id"] == store_id, "request binding")
    if method in ("begin", "commit"):
        payload = body["payload"]
        old = payload["old_journal"]
        require(old["store_id"] == store_id and
                (payload["base_archive_b64"] is None) == (old["revision"] == 0),
                "archive genesis/store binding")
        if method == "begin":
            require((payload["operation"] == "reserve") == (payload["event"] is None),
                    "operation/event binding")
            require((payload["final_observation"] is not None) ==
                    (payload["event"] is not None and payload["event"]["body"]["kind"] == "cleaned"),
                    "final observation binding")
    return body


def verify_response(raw, request_raw, keys, *, method, store_id):
    request = verify_request(request_raw, keys, method=method, store_id=store_id)
    body = verify_signed("WireResponse", raw, keys)
    require(all(body[k] == request[k] for k in ("method","store_id","request_id","read_challenge"))
            and body["request_sha256"] == sha256(encode(request)).hexdigest()
            and body["head"]["store_id"] == store_id
            and body["head"]["current"]["store_id"] == store_id, "response binding")
    # Bind mutation receipts to the exact authenticated request bytes. A
    # readback may contain historical receipts and does not imply currentness.
    digest = lambda x: sha256(encode(x)).hexdigest()
    binding = {k: request[k] for k in ("store_id","request_id","read_challenge","boot_id",
                                        "writer_epoch","method","expected_serial","expected_head_sha256")}
    binding["request_sha256"] = body["request_sha256"]
    if body["status"] == "pending":
        pending = body["receipt"]["pending"]["body"]
        intent = body["receipt"]["intent"]["body"]
        require(pending["begin_request"] == binding and
                pending["previous_head_sha256"] == request["expected_head_sha256"] and
                pending["pending_head_sha256"] == digest(body["head"]) and
                pending["pending_serial"] == body["head"]["serial"] and
                pending["intent_sha256"] == body["head"]["pending_sha256"] == digest(intent),
                "pending response binding")
    elif body["status"] == "committed":
        final = body["receipt"]["final"]["body"]
        require(final["commit_request"] == binding and
                final["pending_head_sha256"] == request["expected_head_sha256"] and
                final["committed_head_sha256"] == digest(body["head"]) and
                final["committed_serial"] == body["head"]["serial"] and
                body["head"]["pending_sha256"] == "0"*64,
                "final response binding")
    return body


def _digest(value):
    return sha256(encode(value)).hexdigest()


def _binding(request):
    result = {k: request[k] for k in ("store_id", "request_id", "read_challenge",
              "boot_id", "writer_epoch", "method", "expected_serial", "expected_head_sha256")}
    result["request_sha256"] = _digest(request)
    return result


def _distinct(a, b):
    return a["request_id"] != b["request_id"] and a["read_challenge"] != b["read_challenge"]


def _acceptance_links(proof):
    evidence = proof["acceptance"]["body"]
    fields = {
        "old_view_sha256": _digest(proof["old_view"]["body"]),
        **{name+"_sha256": _digest(proof[name]["body"])
           for name in ("remote", "local", "pending", "intent")},
        "begin_sha256": _digest(proof["pending"]["body"]["begin_request"]),
    }
    require(all(evidence[k] == value for k, value in fields.items()), "acceptance binding")
    require(0 < proof["local"]["body"]["verified_ns"]
            <= proof["old_view"]["body"]["observed_ns"]
            <= evidence["accepted_at_ns"] < proof["stage"]["body"]["archive_started_ns"],
            "pre-staging acceptance chronology")


def _acceptance_matches(proof, initial, consumed):
    _acceptance_links(proof)
    evidence = proof["acceptance"]["body"]
    require(evidence["initial_sha256"] == _digest(initial)
            and evidence["consumed_sha256"] == _digest(consumed),
            "independent acceptance context binding")


def _stage_transport(proof, history):
    """Bind the final historical proof to the original signed commit input.

    The response's historical contexts are evidence, not current trust.
    """
    p = history["pending"]
    for field in ("remote", "local", "pending", "intent"):
        require(proof[field] == {"body":p[field], "signature_hex":p[field+"_sig"]},
                "historical pending proof substitution")
    for field in ("stage", "view"):
        require(proof[field] == {"body":history[field], "signature_hex":history[field+"_sig"]},
                "historical stage proof substitution")
    initial = p["initial"]
    accepted = history["accepted"]
    at = proof["acceptance"]["body"]["accepted_at_ns"]
    consumed = dict(initial, trust=dict(initial["trust"], now_ns=at), challenge_unused=False,
                    accepted_readback_sha256=_digest(p["local"]),
                    accepted_pending_sha256=_digest(p["pending"]))
    expected = dict(consumed, trust=dict(consumed["trust"], now_ns=accepted["trust"]["now_ns"]))
    require(initial["challenge_unused"] is True and initial["uninterrupted_reader"] is True
            and initial["accepted_readback_sha256"] == initial["accepted_pending_sha256"] == "0"*64
            and initial["trust"]["now_ns"] <= at < history["stage"]["archive_started_ns"]
            and accepted == expected and at <= accepted["trust"]["now_ns"]
            and p["local"]["verified_ns"] <= proof["old_view"]["body"]["observed_ns"]
                <= initial["trust"]["now_ns"]
            and p["begin"] == p["pending"]["begin_request"]
            and p["remote"]["request"] == p["local"]["request"] == initial["expected_request"],
            "historical acceptance context binding")
    _acceptance_matches(proof, initial, consumed)


def verify_request_v2(raw, keys, *, method, store_id):
    """Authenticate explicit v2 transport. Never authorize a state transition."""
    body = verify_signed("WireRequestV2", raw, keys)
    require(body["method"] == method and body["store_id"] == store_id, "request binding")
    if method == "read":
        return body
    p = body["payload"]
    old = p["old_journal"]
    require(old["store_id"] == store_id and
            (p["base_archive_b64"] is None) == (old["revision"] == 0),
            "archive genesis/store binding")
    if method == "begin":
        if p["operation"] == "hold":
            f = p["failure"]["body"]
            a = old["active"]
            require(a is not None and a["phase"] != "hold"
                    and all(f[k] == body[k] for k in
                            ("store_id","boot_id","writer_epoch","request_id","read_challenge"))
                    and f["head_sha256"] == body["expected_head_sha256"]
                    and f["serial"] == body["expected_serial"]
                    and f["attempt_sha256"] == a["attempt_sha256"]
                    and f["policy_sha256"] == a["policy_sha256"], "HOLD binding")
        else:
            reserve = p["operation"] in ("reserve", "reserve-shared-pool")
            require(reserve == (p["event"] is None),
                    "operation/event binding")
            # In v2, missing or unexpected final observation is a semantic
            # failure for the authenticated reference transition to evaluate.
            require(not reserve or p["final_observation"] is None,
                    "reserve final observation")
    else:
        proof = p["proof"]
        remote, local, pending, intent, stage = (proof[k]["body"] for k in
                                                ("remote","local","pending","intent","stage"))
        begin = pending["begin_request"]
        read = remote["request"]
        require(remote["head"]["store_id"] == store_id
                and remote["head"]["serial"] == body["expected_serial"]
                and _digest(remote["head"]) == body["expected_head_sha256"]
                and all(q["store_id"] == store_id and q["boot_id"] == body["boot_id"]
                        and q["writer_epoch"] == body["writer_epoch"] for q in (begin,read))
                and begin["method"] == "begin" and read["method"] == "read"
                and _distinct(begin,read) and _distinct(begin,body) and _distinct(read,body)
                and local["request"] == read and local["remote_sha256"] == _digest(remote)
                and pending["pending_head_sha256"] == _digest(remote["head"])
                and pending["pending_serial"] == remote["head"]["serial"]
                and pending["previous_head_sha256"] == begin["expected_head_sha256"]
                and pending["intent_sha256"] == remote["head"]["pending_sha256"] == _digest(intent)
                and remote["pending_receipt_sha256"] == _digest(pending)
                and stage["accepted_readback_sha256"] == _digest(local)
                and stage["pending_receipt_sha256"] == _digest(pending)
                and stage["intent_sha256"] == _digest(intent)
                and stage["pending_readback_ns"] == local["verified_ns"]
                and p["candidate_journal"]["store_id"] == store_id,
                "commit evidence binding")
        _acceptance_links(proof)
    return body


def _final_bundle(bundle):
    final = bundle["final"]["body"]
    history = bundle["stage_proof"]
    p = history["pending"]
    require(final["stage_proof_sha256"] == _digest(history)
            and final["pending_receipt_sha256"] == _digest(p["pending"])
            and final["pending_head_sha256"] == _digest(p["remote"]["head"])
            and final["intent_sha256"] == _digest(p["intent"])
            and final["journal_sha256"] == p["intent"]["next_journal"]["journal_sha256"]
            and final["archive_sha256"] == p["intent"]["archive_sha256"]
            and final["archive_bytes"] == p["intent"]["archive_bytes"]
            and final["commit_request"]["method"] == "commit"
            and final["commit_request"]["store_id"] == p["remote"]["head"]["store_id"]
            and final["committed_serial"] == p["remote"]["head"]["serial"]+1
            and final["clock_epoch"] == history["clock"]["epoch"],
            "final historical proof binding")
    return final


def verify_response_v2(raw, request_raw, keys, *, method, store_id):
    request = verify_request_v2(request_raw, keys, method=method, store_id=store_id)
    body = verify_signed("WireResponseV2", raw, keys)
    head = body["head"]
    binding = _binding(request)
    require(all(body[k] == binding[k] for k in
                ("method","store_id","request_id","read_challenge","request_sha256"))
            and head["store_id"] == head["current"]["store_id"] == store_id,
            "response binding")
    receipt = body["receipt"]
    if body["status"] == "readback":
        remote = receipt["remote"]["body"]
        require(remote["request"] == binding and remote["head"] == head,
                "signed remote readback binding")
        if head["pending_sha256"] == "0"*64:
            require(receipt["pending"] is None and receipt["intent"] is None
                    and remote["pending_receipt_sha256"] == "0"*64, "unexpected pending")
        else:
            require(receipt["pending"] is not None and receipt["intent"] is not None,
                    "missing pending evidence")
            pending = receipt["pending"]["body"]
            require(remote["pending_receipt_sha256"] == _digest(pending)
                    and pending["pending_head_sha256"] == _digest(head)
                    and pending["pending_serial"] == head["serial"]
                    and pending["intent_sha256"] == head["pending_sha256"]
                        == _digest(receipt["intent"]["body"]), "pending readback binding")
        if receipt["history"] is not None:
            final = _final_bundle(receipt["history"])
            require(request["payload"]["lookup_request_id"] == final["commit_request"]["request_id"]
                    and final["commit_request"]["store_id"] == store_id,
                    "historical lookup binding")
    elif body["status"] == "pending":
        p = receipt["pending"]["body"]
        require(p["begin_request"] == binding
                and p["previous_head_sha256"] == binding["expected_head_sha256"]
                and p["pending_head_sha256"] == _digest(head)
                and p["pending_serial"] == head["serial"] == binding["expected_serial"]+1
                and p["intent_sha256"] == head["pending_sha256"] == _digest(receipt["intent"]["body"]),
                "pending response binding")
    elif body["status"] == "committed":
        final = _final_bundle(receipt)
        _stage_transport(request["payload"]["proof"], receipt["stage_proof"])
        require(final["commit_request"] == binding
                and final["pending_head_sha256"] == binding["expected_head_sha256"]
                and final["committed_head_sha256"] == _digest(head)
                and final["committed_serial"] == head["serial"] == binding["expected_serial"]+1
                and head["pending_sha256"] == "0"*64
                and head["current"]["journal_sha256"] == final["journal_sha256"]
                and head["archive_sha256"] == final["archive_sha256"]
                and head["archive_bytes"] == final["archive_bytes"], "final response binding")
    return body
