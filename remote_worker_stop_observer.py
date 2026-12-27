"""Signed lifecycle observations from an independently provisioned Android supervisor."""
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

_DOMAIN = b"arena-native-stop-observer-v1\x00"
_RESUME_DOMAIN = b"arena-native-resume-observer-v1\x00"
_IDENT = re.compile(r"[A-Za-z0-9_-]{8,96}\Z")
_HEX_128 = re.compile(r"[a-f0-9]{32}\Z")
_HEX_256 = re.compile(r"[a-f0-9]{64}\Z")
_FIELDS = {
    "worker_id": _IDENT, "job_id": _IDENT,
    "lease_sha256": _HEX_256, "instance_id": _HEX_128,
}


class StopObserverAuthenticationError(ValueError):
    """The observation was not authenticated by the pinned supervisor."""


def load_observer_key(public_key_der):
    if type(public_key_der) is not bytes or not 1 <= len(public_key_der) <= 128:
        raise ValueError("Invalid STOP supervisor public key")
    key = serialization.load_der_public_key(public_key_der)
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("STOP supervisor requires a P-256 public key")
    if key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != public_key_der:
        raise ValueError("Noncanonical STOP supervisor public key")
    return key


def observation_bytes(event, evidence):
    fields = {**_FIELDS, "request_id": _HEX_128} if event == "terminated" else _FIELDS
    if event == "assignment":
        fields = {"worker_id": _IDENT, "instance_id": _HEX_128}
    elif event == "completed":
        fields = {**_FIELDS, "uci": re.compile(r"(?:[a-h][1-8]){2}[qrbn]?\Z")}
    if event not in ("assignment", "started", "stop_claim", "poll", "terminated", "completed") or not isinstance(evidence, dict) or set(evidence) != set(fields):
        raise ValueError("Invalid STOP supervisor observation fields")
    if any(not isinstance(evidence[name], str) or not pattern.fullmatch(evidence[name])
           for name, pattern in fields.items()):
        raise ValueError("Invalid STOP supervisor observation identity")
    return _DOMAIN + json.dumps(
        {**evidence, "event": event}, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")


def resume_observation_bytes(evidence):
    """#309: one isolated executor verified this GGUF and accepted this checkpoint.

    A separate domain: no STOP lifecycle signature can stand in for it or back.
    """
    fields = {"worker_id": _IDENT, "job_id": _IDENT, "request_id": _HEX_128, "instance_id": _HEX_128,
              "checkpoint_sha256": _HEX_256, "model_sha256": _HEX_256, "resume_generation_id": _HEX_256}
    if not isinstance(evidence, dict) or set(evidence) != set(fields) or any(
            not isinstance(evidence[name], str) or not pattern.fullmatch(evidence[name])
            for name, pattern in fields.items()):
        raise ValueError("Invalid resume observation")
    return _RESUME_DOMAIN + json.dumps(
        evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")


def verify_observation(public_key_der, message, signature):
    if type(signature) is not bytes or not 8 <= len(signature) <= 72:
        raise ValueError("Invalid STOP supervisor signature")
    try:
        load_observer_key(public_key_der).verify(signature, message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise StopObserverAuthenticationError("STOP supervisor signature mismatch") from exc
