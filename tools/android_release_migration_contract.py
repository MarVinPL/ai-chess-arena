"""Read-only, offline migration contract. No writer activation or deployment API.

All observations must be independently attested before an operational migration.
These pure decisions are used by isolated tests, not by the production writer.
"""
from hashlib import sha256
import json
import re

from tools import android_release_registry as registry


READERS = frozenset({
    "metadata-cli", "candidate-feed", "visual-preview", "native-selector",
    "trusted-release", "release-recovery", "administrative-app", "remote-writer",
})
WRITERS = frozenset({"trusted-release", "release-recovery", "administrative-app", "remote-writer"})


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def journal_snapshot(api):
    """Capture immutable journal evidence and consumer projection without writes."""
    def refs():
        result = {}
        for ref in api(f"git/matching-refs/tags/{registry.NAMESPACE}/", pages=True):
            name = ref["ref"]
            registry.require(name.startswith(registry.PREFIX) and name not in result,
                             "invalid or duplicate journal reference")
            tag = api("git/tags/" + ref["object"]["sha"])
            result[name] = digest({"ref": ref, "tag": tag})
        return result

    before = refs()
    baseline, records, claims, receipts, abandoned = registry.read_registry(api, include_abandoned=True)
    registry.require(baseline is not None, "registry baseline required")
    candidates = registry.release_candidates(api)
    registry.require(before == refs(), "journal changed during observation")
    return {"refs": before, "schema3_seen": records.schema3_seen,
            "revision": records.revision,
            "high_code": max(records, default=baseline),
            "baseline": baseline, "projection": digest(candidates),
            "operations": sorted(records.source_identities),
            "unresolved": sorted(set(records) - set(receipts) - set(abandoned)),
            "unreconciled": sorted(set(claims) - set(receipts))}


def preserve_history(previous, current):
    registry.require(previous["baseline"] == current["baseline"]
                     and previous["revision"] <= current["revision"]
                     and previous["high_code"] <= current["high_code"]
                     and set(previous["operations"]) <= set(current["operations"])
                     and all(current["refs"].get(k) == v for k, v in previous["refs"].items())
                     and (not previous["schema3_seen"] or current["schema3_seen"]),
                     "history changed or counter regressed")


def require_quiescent(snapshot, observation):
    registry.require(observation.get("admission_closed") is True
                     and observation.get("inflight") == []
                     and observation.get("unknown_attempts") == []
                     and not snapshot["unresolved"] and not snapshot["unreconciled"],
                     "admission is not quiescent; reconcile first")


def require_inventory(snapshot, observation, reader_sha, generation):
    readers = observation.get("readers", {})
    writers = observation.get("writers", {})
    registry.require(set(readers) == READERS and set(writers) == WRITERS,
                     "incomplete reader or writer inventory")
    for item in readers.values():
        registry.require(item == {"sha": reader_sha, "schemas": [1, 2, 3],
                                  "projection": snapshot["projection"],
                                  "journal": digest(snapshot), "generation": generation},
                         "reader incompatible or stale")
        registry.require(type(item["generation"]) is int, "invalid reader generation")
    for item in writers.values():
        registry.require(item == {"fenced": True, "inflight": 0, "generation": generation}
                         and item["fenced"] is True and type(item["inflight"]) is int
                         and type(item["generation"]) is int,
                         "writer fence not confirmed")


def migration_decision(previous, current, observation, *, old_sha, candidate_sha,
                       generation, action):
    """Return a diagnostic plan only, never a permission to migrate."""
    registry.require(all(isinstance(sha, str) and re.fullmatch(registry.SHA, sha)
                         for sha in (old_sha, candidate_sha)) and old_sha != candidate_sha,
                     "invalid writer/reader pin")
    registry.require(type(generation) is int and generation > 0, "invalid fence generation")
    registry.require(action in ("prepare", "rollback"), "unknown migration action")
    preserve_history(previous, current)
    registry.require(observation.get("admission_closed") is True
                     and observation.get("inflight") == [],
                     "admission must be closed and writer drained")
    if action != "rollback" or not current["schema3_seen"]:
        require_quiescent(current, observation)
    require_inventory(current, observation, candidate_sha, generation)
    unknown = observation.get("unknown_attempts")
    registry.require(isinstance(unknown, list)
                     and all(isinstance(item, str) and item for item in unknown)
                     and len(set(unknown)) == len(unknown), "invalid uncertain attempts")
    if action == "prepare":
        registry.require(not current["schema3_seen"], "schema 3 already durable")
        mode = "SCHEMA3_CANDIDATE"
        reader_pin = candidate_sha
    elif current["schema3_seen"]:
        mode = "SCHEMA3_READ_ONLY"
        reader_pin = candidate_sha
    else:
        registry.require(observation.get("legacy_projection") == current["projection"],
                         "legacy reader projection not confirmed")
        mode = "LEGACY_ROLLBACK"
        reader_pin = old_sha
    return {"mode": mode, "reader_sha": reader_pin, "writer_sha": None,
            "candidate_writer_sha": candidate_sha if mode == "SCHEMA3_CANDIDATE" else None,
            "reconcile_only": sorted(set(current["unresolved"]) | set(current["unreconciled"])),
            "unknown_attempts": sorted(unknown),
            "generation": generation + 1, "journal": digest(current),
            "admission_closed": True, "writer_activation": "HOLD",
            "release_authorized": False}
