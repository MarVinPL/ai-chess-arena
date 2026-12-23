#!/usr/bin/env python3
"""Reserve and verify Android release codes using create-only protected Git refs."""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

NAMESPACE = "android-release-code"
PREFIX = f"refs/tags/{NAMESPACE}/"
HISTORICAL_CODES = {
    "worker-v0.1.0-test.1": 1000,
    "worker-v0.1.0-test.2": 1000,
    "worker-v0.1.1-test.3": 1001,
    "worker-v0.1.2-test.4": 1002,
    "worker-v0.1.3-test.5": 1003,
}
LIMIT = 999_999_999
REPOSITORY = "MarVinPL/ai-chess-arena"
REGISTRY_APP_ID = 5999577
CERTIFICATE = "3f0449ec3a2399ec669cce2dcbd6aa7262671345dfb983c33e2cadf4d1b0da12"
PACKAGE = "pl.marvin.aichessarena.worker"


def validate_sign_origin(origin):
    require(isinstance(origin, dict) and origin.keys() ==
            {"repository", "run_id", "run_attempt", "job_id", "artifact_id"}
            and origin["repository"] == REPOSITORY
            and all(positive_integer(origin[k]) for k in ("run_id", "run_attempt", "job_id", "artifact_id")),
            "invalid signing origin")
SHA = r"[0-9a-f]{40}"
SHA256 = r"[0-9a-f]{64}"
NUMBER = r"[1-9][0-9]{0,8}"
RUN_NUMBER = r"[1-9][0-9]{0,19}"
SIGN_INTENT_KEY = rf"sign-intent-({RUN_NUMBER})-({NUMBER})"
SIGNED_ARTIFACT = "worker-release-original-key-verified"
# Android release tags; ``worker-windows-*`` belongs to the Windows updater.
# Older versions keep the short name for ever: their tags are in the registry.
# Worker 0.1.18 is the first app that accepts the new name (#981).
ANDROID_TAG_PREFIXES = ("worker-v", "worker-android-v")
FIRST_RENAMED_VERSION = (0, 1, 20)
SIGNING_STEP = "Re-sign APK using original debug cert in isolated trusted job"
VERSION = r"(?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){2}"


class RegistryError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise RegistryError(message)


def strict_json(text):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=unique_pairs)


class GitHub:
    def __init__(self, repo, *, app_writer=None):
        require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo), "invalid repository")
        self.prefix = f"repos/{repo}/"
        self.app_writer = app_writer

    def api(self, route, *, body=None, pages=False):
        if body is not None and self.app_writer is not None:
            try:
                return self.app_writer.write(route, body)
            except (OSError, ValueError) as error:
                raise RegistryError(str(error)) from None
        command = ["gh", "api", self.prefix + route]
        if pages:
            command += ["--paginate"]
        if body is not None:
            command += ["--method", "POST", "--input", "-"]
        result = subprocess.run(
            command, input=None if body is None else json.dumps(body),
            capture_output=True, text=True, check=False,
        )
        require(result.returncode == 0, f"GitHub request failed: {route}")
        if not pages:
            return json.loads(result.stdout)
        remaining = result.stdout.strip()
        require(remaining, f"empty GitHub listing: {route}")
        items = []
        decoder = json.JSONDecoder()
        while remaining:
            page, end = decoder.raw_decode(remaining)
            require(isinstance(page, list), f"not a paginated list: {route}")
            items.extend(page)
            remaining = remaining[end:].lstrip()
        return items


def read_registry_ruleset(api, ruleset_id, variable):
    require(re.fullmatch(NUMBER, ruleset_id), f"configure {variable}")
    rule = api(f"rulesets/{ruleset_id}")
    require(rule.get("id") == int(ruleset_id) and rule.get("target") == "tag"
            and rule.get("enforcement") == "active"
            and rule.get("conditions", {}).get("ref_name") ==
            {"include": [PREFIX + "*"], "exclude": []},
            f"{variable} must identify an active tag ruleset for {PREFIX}*")
    return rule


def verify_protection(api, ruleset_id, *, writing, exact=False):
    rule = read_registry_ruleset(api, ruleset_id, "ANDROID_RELEASE_RULESET_ID")
    rules = [item["type"] for item in rule.get("rules", [])]
    require({"update", "deletion"} <= set(rules) and (not exact or len(rules) == 2),
            "reservation tag protection is missing or incomplete")
    # GitHub omits bypass actors from the response for readers of a ruleset.
    # Require the administrative view when bootstrapping the registry.
    require(rule.get("bypass_actors", None if writing else []) == [],
            "reservation ruleset must have no bypass actors")


def verify_registry_rulesets(api, immutable_id, creation_id):
    require(immutable_id != creation_id, "registry rulesets must be distinct")
    verify_protection(api, immutable_id, writing=True, exact=True)
    rule = read_registry_ruleset(api, creation_id, "ANDROID_RELEASE_CREATION_RULESET_ID")
    require(rule.get("rules") == [{"type": "creation"}],
            "creation ruleset must restrict only tag creation")
    require(rule.get("bypass_actors") == [
        {"actor_id": REGISTRY_APP_ID, "actor_type": "Integration", "bypass_mode": "always"},
    ], "creation ruleset must grant bypass only to the registry GitHub App")


def tag_prefix(version):
    renamed = tuple(map(int, version.split("."))) >= FIRST_RENAMED_VERSION
    return ANDROID_TAG_PREFIXES[renamed]


def release_tag(version, channel, sequence):
    require(re.fullmatch(VERSION, version), "invalid application version")
    require(re.fullmatch(r"[1-9][0-9]{0,5}", sequence), "invalid test number")
    require(channel in ("Latest", "Pre-release"), "invalid release channel")
    suffix = f"-test.{sequence}" if channel == "Pre-release" else ""
    return f"{tag_prefix(version)}{version}{suffix}"


def release_identity(pr, source, workflow, version, channel, sequence):
    require(re.fullmatch(NUMBER, pr), "invalid source PR")
    require(re.fullmatch(SHA, source) and re.fullmatch(SHA, workflow), "invalid SHA")
    tag = release_tag(version, channel, sequence)
    require(channel != "Latest" or source == workflow, "Latest requires the workflow's main commit")
    return {"pr": pr, "source_sha": source, "workflow_sha": workflow, "version": version,
            "channel": channel, "sequence": sequence, "release_tag": tag}


def code_ok(code):
    return type(code) is int and 0 < code <= LIMIT


def apk_name(request):
    suffix = f"-test{request['sequence']}" if request["channel"] == "Pre-release" else ""
    return f"ai-chess-arena-{tag_prefix(request['version'])}{request['version']}{suffix}-arm64.apk"


def expected_names(request):
    return {apk_name(request), "SHA256SUMS", "PROVENANCE.txt"}


def positive_integer(value):
    return type(value) is int and value > 0


def verify_asset_evidence(assets, *, include_ids=False):
    fields = {"sha256", "size", "id"} if include_ids else {"sha256", "size"}
    require(isinstance(assets, dict) and len(assets) == 3, "invalid asset evidence")
    for asset in assets.values():
        require(asset.keys() == fields and positive_integer(asset["size"])
                and re.fullmatch(SHA256, asset["sha256"]), "invalid asset evidence")
    if include_ids:
        ids = [asset["id"] for asset in assets.values()]
        require(all(positive_integer(asset_id) for asset_id in ids) and len(set(ids)) == len(ids),
                "invalid release asset IDs")


def verify_claim(claim, request):
    require(claim["release_tag"] == request["release_tag"]
            and re.fullmatch(SHA256, claim["signed_sha256"]), "publication claim identity differs")
    fields = {"schema", "version_code", "release_tag", "signed_sha256"}
    if claim["schema"] == 2:
        fields = fields | {"assets"}
        verify_asset_evidence(claim["assets"])
        require(claim["assets"].keys() == expected_names(request)
                and claim["assets"][apk_name(request)]["sha256"] == claim["signed_sha256"],
                "publication claim assets differ")
    if "recovery" in claim:
        fields |= {"recovery"}
        recovery = claim["recovery"]
        require(claim["schema"] == 2 and isinstance(recovery, dict)
                and recovery.keys() == {"source_sha", "workflow_sha", "tag_sha"}
                and all(isinstance(value, str) and re.fullmatch(SHA, value) for value in recovery.values())
                and recovery["source_sha"] == request["source_sha"]
                and recovery["workflow_sha"] != request["workflow_sha"],
                "recovery claim identity differs")
    require(claim.keys() == fields, "invalid publication claim")


def verify_receipt(receipt, claim, request):
    fields = {"schema", "version_code", "release_tag", "release_id", "assets"}
    if "recovery" in claim:
        fields |= {"recovery_workflow_sha"}
        anchor = receipt.get("recovery_workflow_sha")
        require(isinstance(anchor, str) and re.fullmatch(SHA, anchor)
                and anchor != request["workflow_sha"], "invalid recovery receipt workflow")
    require(receipt.keys() == fields
            and receipt["schema"] == 2 and claim["schema"] == 2
            and receipt["release_tag"] == request["release_tag"]
            and positive_integer(receipt["release_id"]), "invalid publication receipt")
    assets = receipt["assets"]
    verify_asset_evidence(assets, include_ids=True)
    require(claim["assets"] == {
        name: {"size": item["size"], "sha256": item["sha256"]} for name, item in assets.items()
    }, "publication receipt does not match the claim")


STAGES = ("built", "verified", "signed")


def validate_stage(record, request, code, stage, previous):
    fields = {"schema", "version_code", "stage", "release_tag", "fingerprint", "build_fingerprint", "unsigned_sha256"}
    if stage == "signed":
        fields |= {"signed_sha256", "provenance_sha256"}
        if "sign_origin" in record:
            fields.add("sign_origin")
            validate_sign_origin(record["sign_origin"])
    require(record.keys() == fields and record["schema"] == 2
            and record["version_code"] == code and record["stage"] == stage
            and record["release_tag"] == request["release_tag"],
            "invalid lifecycle identity")
    for field in fields & {"fingerprint", "build_fingerprint", "unsigned_sha256", "signed_sha256", "provenance_sha256"}:
        require(isinstance(record[field], str) and re.fullmatch(SHA256, record[field]),
                "invalid lifecycle digest")
    if stage != "built":
        require(previous is not None, "missing preceding lifecycle stage")
        require(all(record[key] == previous[key] for key in ("fingerprint", "build_fingerprint", "unsigned_sha256")),
                "lifecycle evidence changed")
    require(record["fingerprint"] == fingerprint_for(request, code, record["unsigned_sha256"], record["build_fingerprint"]),
            "invalid lifecycle fingerprint")


def sign_intent_record(request, code, run_id, fingerprint):
    require(isinstance(run_id, str) and re.fullmatch(RUN_NUMBER, run_id), "invalid signing run ID")
    require(isinstance(fingerprint, str) and re.fullmatch(SHA256, fingerprint),
            "invalid signing intent fingerprint")
    return {"schema": 2, "version_code": code, "run_id": run_id,
            "operation_id": release_operation_id(request, code), "fingerprint": fingerprint}


class RegistryRecords(dict):
    def __init__(self):
        super().__init__()
        self.operation_keys = {}
        self.source_identities = {}
        self.schema3_seen = False
        self.current_code = None
        self.revision = 0
        self.reusable = set()
        self.release_tags = set(HISTORICAL_CODES)

    def evidence_key(self, name, code):
        operation = self.operation_keys.get(code)
        return f"op-{operation}-{name}-{code}" if operation else f"{name}-{code}"


def reservation_identity(record):
    return release_identity(record["pr"], record["source_sha"], record["workflow_sha"],
                            record["version"], record["channel"], record["sequence"])


SOURCE_AUTH_FIELDS = {"repository", "pr", "source_sha", "workflow_sha",
                      "run_id", "run_attempt", "job_id", "workflow_ref"}
SOURCE_WORKFLOW_REF = (REPOSITORY +
                       "/.github/workflows/worker-android-trusted-release.yml@refs/heads/main")


def allocation_source_identity(record, request):
    """Validate the immutable internal source envelope without changing V1."""
    if record["schema"] in (1, 2):
        return {"source_kind": ("merged-main" if request["channel"] == "Latest" else "pr-head"),
                "source_policy_version": 0, "source_authorization": None}
    require(record["schema"] == 3, "unknown allocation schema")
    kind = record.get("source_kind")
    version = record.get("source_policy_version")
    auth = record.get("source_authorization")
    require(kind in ("pr-head", "merged-main") and type(version) is int and version == 1,
            "unknown source policy")
    require((kind == "pr-head" and request["channel"] == "Pre-release") or
            (kind == "merged-main" and request["source_sha"] == request["workflow_sha"]),
            "source kind and release identity differ")
    require(isinstance(auth, dict) and auth.keys() == SOURCE_AUTH_FIELDS,
            "invalid source authorization fields")
    require(auth["repository"] == REPOSITORY and auth["pr"] == request["pr"]
            and auth["source_sha"] == request["source_sha"]
            and auth["workflow_sha"] == request["workflow_sha"]
            and auth["workflow_ref"] == SOURCE_WORKFLOW_REF
            and all(positive_integer(auth[k]) for k in ("run_id", "run_attempt", "job_id")),
            "source authorization does not bind allocation")
    return {"source_kind": kind, "source_policy_version": version,
            "source_authorization": dict(auth)}


def require_legacy_writer(records):
    # Readers-first rollout: no old-policy writes after a schema-3 allocation.
    require(not records.schema3_seen, "schema 3 writer activation is on HOLD")


def read_registry(api, *, include_lifecycle=False, include_abandoned=False,
                  include_sign_intents=False):
    records = RegistryRecords()
    baseline = None
    legacy = {}
    allocations = {}
    evidence = {}
    refs = api(f"git/matching-refs/tags/{NAMESPACE}/", pages=True)
    for ref in refs:
        name, obj = ref["ref"], ref["object"]
        require(name.startswith(PREFIX) and obj["type"] == "tag"
                and re.fullmatch(SHA, obj["sha"]), "invalid reservation reference")
        key = name.removeprefix(PREFIX)
        tag = api(f"git/tags/{obj['sha']}")
        record = strict_json(tag["message"])
        target = tag["object"]
        require(tag["tag"] == f"{NAMESPACE}/{key}" and target["type"] == "commit"
                and type(record["schema"]) is int and record["schema"] in (1, 2, 3),
                "invalid reservation tag object")
        code = record["version_code"]
        sha = target["sha"]
        require(code_ok(code), "invalid registry code")
        if key == "baseline":
            require(baseline is None and record["schema"] == 1
                    and set(record) == {"schema", "version_code", "evidence_sha"}
                    and code >= max(HISTORICAL_CODES.values())
                    and re.fullmatch(SHA, record["evidence_sha"])
                    and sha == record["evidence_sha"], "invalid historical baseline")
            baseline = code
        elif key == str(code):
            identity = reservation_identity(record)
            require(code not in legacy and record == {"schema": 1, "version_code": code, **identity}
                    and sha == identity["source_sha"], "invalid or duplicate reservation")
            legacy[code] = (identity, allocation_source_identity(record, identity))
        elif match := re.fullmatch(rf"allocation-({NUMBER})", key):
            identity = reservation_identity(record)
            revision = int(match[1])
            require(record["schema"] in (2, 3), "invalid allocation schema")
            source_identity = allocation_source_identity(record, identity)
            extension = source_identity if record["schema"] == 3 else {}
            require(revision not in allocations and type(record.get("revision")) is int
                    and record == {"schema": record["schema"], "version_code": code,
                    "revision": revision, **identity, **extension} and sha == identity["source_sha"],
                    "invalid or duplicate allocation")
            allocations[revision] = (code, identity, record["schema"], source_identity)
        else:
            require(record["schema"] in (1, 2), "schema 3 only applies to allocations")
            require(key not in evidence, "duplicate operation evidence")
            evidence[key] = (record, sha)

    require(baseline is not None or not (legacy or allocations), "registry has reservations without a baseline")
    require(not legacy or sorted(legacy) == list(range(baseline + 1, baseline + 1 + len(legacy))),
            "registry history is not contiguous")
    require(sorted(allocations) == list(range(1, len(allocations) + 1)), "allocation history is not contiguous")

    claims, receipts, abandoned, lifecycle, sign_intents = {}, {}, {}, {}, {}
    high = floor = baseline
    ordered = [(code, request, 1, source_identity)
               for code, (request, source_identity) in sorted(legacy.items())]
    ordered += [entry for _, entry in sorted(allocations.items())]
    for code, request, schema, source_identity in ordered:
        routed = schema != 1
        require(not records.schema3_seen or schema == 3, "allocation schema downgrade")
        records.schema3_seen |= schema == 3
        operation_id = release_operation_id(request, code)
        require(operation_id not in records.source_identities, "duplicate allocation operation identity")
        records.source_identities[operation_id] = source_identity
        current = records.current_code
        require(current is None or current in abandoned or current in receipts,
                "older reservation remains unresolved")
        require(request["release_tag"] not in records.release_tags, "invalid or duplicate reservation")
        reuse_floor = max(floor, max(set(abandoned) - records.reusable, default=floor))
        require(code == high + 1 or (routed and code > reuse_floor and code in records.reusable),
                "allocation exceeds next code or reuses an ineligible code")
        records.release_tags.add(request["release_tag"])
        high = max(high, code)
        records.current_code = code
        records[code] = request
        records.reusable.discard(code)
        if routed:
            records.operation_keys[code] = operation_id
        prefix = f"op-{records.operation_keys[code]}-" if routed else ""
        for mapping in (claims, receipts, abandoned, lifecycle):
            mapping.pop(code, None)
        sign_intents = {k: v for k, v in sign_intents.items() if k[0] != code}

        stages = {}
        previous = None
        for stage in STAGES:
            entry = evidence.pop(f"{prefix}{stage}-{code}", None)
            if entry is None:
                previous = None
                continue
            record, sha = entry
            require(sha == request["source_sha"], "lifecycle source differs")
            validate_stage(record, request, code, stage, previous)
            stages[stage] = entry
            previous = record
        if stages:
            lifecycle[code] = stages

        intent_prefix = f"{prefix}sign-intent-"
        for key in [key for key in evidence if key.startswith(intent_prefix) and key.endswith(f"-{code}")]:
            match = re.fullmatch(SIGN_INTENT_KEY, key.removeprefix(prefix))
            entry = evidence.pop(key)
            verified = stages.get("verified")
            require(match is not None and verified is not None and entry[1] == request["source_sha"]
                    and entry[0] == sign_intent_record(request, code, match[1], verified[0]["fingerprint"]),
                    "signing intent differs from verified reservation")
            sign_intents[code, match[1]] = entry

        decision = evidence.pop(f"{prefix}publish-{code}", None)
        receipt = evidence.pop(f"{prefix}published-{code}", None)
        if decision:
            record, sha = decision
            require(record["version_code"] == code, "publication decision code differs")
            if record.get("state") == "ABANDONED":
                require(sha == request["source_sha"]
                        and record == abandonment_record(request, code, record.get("reason")),
                        "invalid abandonment evidence")
                abandoned[code] = decision
            else:
                verify_claim(record, request)
                recovery = record.get("recovery")
                require(not recovery or routed, "recovery claim requires a journal reservation")
                require(sha == (recovery["workflow_sha"] if recovery else request["source_sha"]),
                        "publication decision source differs")
                signed = stages.get("signed")
                require(signed is not None and record["schema"] == 2
                        and record["signed_sha256"] == signed[0]["signed_sha256"]
                        and record["assets"]["PROVENANCE.txt"]["sha256"] == signed[0]["provenance_sha256"],
                        "publication claim differs from signed lifecycle")
                if recovery:
                    validate_sign_origin(signed[0].get("sign_origin"))
                claims[code] = decision
        if receipt:
            require(code in claims and receipt[0]["version_code"] == code,
                    "publication receipt has no matching claim")
            verify_receipt(receipt[0], claims[code][0], request)
            require(receipt[1] == receipt[0].get("recovery_workflow_sha", request["source_sha"]),
                    "publication receipt source differs")
            receipts[code] = receipt
            floor = max(floor, code)
        clearance = evidence.pop(f"{prefix}reusable-{code}", None) if routed else None
        if clearance:
            proof, sha = clearance
            require(code in abandoned and sha == request["source_sha"]
                    and proof == reuse_clearance(request, code, proof.get("evidence_sha")),
                    "invalid reuse clearance")
            records.reusable.add(code)
    require(not evidence, "registry contains unbound operation evidence")
    if floor is not None:
        reuse_floor = max(floor, max(set(abandoned) - records.reusable, default=floor))
        records.reusable = {code for code in records.reusable if code > reuse_floor}
    records.revision = len(allocations)
    result = (baseline, records, claims, receipts)
    if include_lifecycle:
        result = (*result, lifecycle)
    if include_abandoned:
        result = (*result, abandoned)
    if include_sign_intents:
        result = (*result, sign_intents)
    return result


def record_stage(api, request, code, stage, *, fingerprint, unsigned_sha256, build_fingerprint,
                 signed_sha256=None, provenance_sha256=None, sign_origin=None):
    """Append a create-only stage; exact retries are idempotent."""
    require(stage in STAGES, "unknown lifecycle stage")
    baseline, records, claims, _, lifecycle, abandoned = read_registry(api, include_lifecycle=True, include_abandoned=True)
    require_legacy_writer(records)
    require(baseline is not None and records.get(code) == request
            and code == records.current_code, "lifecycle reservation is not current")
    require(code not in abandoned, "release is abandoned")
    require(code not in claims, "publication already claimed")
    record = {"schema": 2, "version_code": code, "stage": stage,
              "release_tag": request["release_tag"], "fingerprint": fingerprint,
              "unsigned_sha256": unsigned_sha256, "build_fingerprint": build_fingerprint}
    if stage == "signed":
        record.update(signed_sha256=signed_sha256, provenance_sha256=provenance_sha256)
        if sign_origin is not None:
            validate_sign_origin(sign_origin)
            record["sign_origin"] = sign_origin
    else:
        require(signed_sha256 is None and provenance_sha256 is None and sign_origin is None, "unexpected signing evidence")
    stages = lifecycle.get(code, {})
    index = STAGES.index(stage)
    previous = stages.get(STAGES[index - 1], (None, None))[0] if index else None
    validate_stage(record, request, code, stage, previous)
    if stage in stages:
        require(stages[stage][0] == record, "immutable lifecycle evidence changed")
    else:
        create_or_confirm(api, records.evidence_key(stage, code), request["source_sha"], record)
    # A concurrent terminal decision must not authorize further work.
    _, current, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require(code == current.current_code and current.get(code) == request and code not in claims and code not in abandoned,
            "lifecycle reservation became inactive")
    return record


def is_android_worker_tag(tag):
    """Android Worker tags are ``worker-v`` or ``worker-android-v<version>[-test.N]``.

    Other Worker platforms publish in their own namespace (for example the
    Windows updater uses ``worker-windows-*``) and are not Android history.
    """
    return isinstance(tag, str) and tag.startswith(ANDROID_TAG_PREFIXES)


def check_release_history(api, records, *, prepared_tag=None, release_list=None):
    allowed = set(HISTORICAL_CODES) | {entry["release_tag"] for entry in records.values()}
    refs = [ref for prefix in ANDROID_TAG_PREFIXES
            for ref in api(f"git/matching-refs/tags/{prefix}", pages=True)]
    tags = {ref["ref"].removeprefix("refs/tags/") for ref in refs}
    require(all(is_android_worker_tag(tag) for tag in tags), "unexpected Worker tag listing")
    if release_list is None:
        release_list = api("releases?per_page=100", pages=True)
    releases = {entry["tag_name"] for entry in release_list}
    worker = tags | {tag for tag in releases if is_android_worker_tag(tag)}
    require(worker <= allowed, "unaccounted Worker tag or release")
    if prepared_tag is not None and prepared_tag not in releases:
        worker.discard(prepared_tag)
    return worker


def create_record(api, key, target, record):
    tag_name = f"{NAMESPACE}/{key}"
    obj = api("git/tags", body={
        "tag": tag_name, "message": json.dumps(record, sort_keys=True),
        "object": target, "type": "commit",
    })
    require(obj["tag"] == tag_name and re.fullmatch(SHA, obj["sha"]),
            "unexpected annotated tag response")
    # Only this create-only request commits a reservation. Concurrent attempts
    # for the same next code contend on one ref. No ref is updated or deleted.
    ref = api("git/refs", body={"ref": PREFIX + key, "sha": obj["sha"]})
    require(ref["ref"] == PREFIX + key and ref["object"]["sha"] == obj["sha"],
            "unexpected reference response")
    return obj, ref


def create_or_confirm(api, key, target, record):
    """Recover a lost create response only by exact readback, never overwrite."""
    try:
        create_record(api, key, target, record)
    except RegistryError as original:
        try:
            refs = api(f"git/matching-refs/tags/{NAMESPACE}/", pages=True)
            matches = [ref for ref in refs if ref["ref"] == PREFIX + key]
            require(len(matches) == 1 and matches[0]["object"]["type"] == "tag",
                    "missing exact recovery reference")
            tag = api(f"git/tags/{matches[0]['object']['sha']}")
            require(tag["tag"] == f"{NAMESPACE}/{key}"
                    and tag["object"] == {"type": "commit", "sha": target}
                    and strict_json(tag["message"]) == record, "conflicting recovery record")
        except (RegistryError, KeyError, TypeError, ValueError):
            raise original


ABANDON_REASONS = {"artifact-unrecoverable", "evidence-conflict", "operator-cancelled"}


def abandonment_record(request, code, reason):
    require(isinstance(reason, str) and reason in ABANDON_REASONS, "invalid abandonment reason")
    return {"schema": 2, "version_code": code, "release_tag": request["release_tag"],
            "state": "ABANDONED", "reason": reason}


def abandon_release(api, request, code, reason):
    baseline, records, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require_legacy_writer(records)
    require(records.get(code) == request and baseline is not None, "abandonment reservation differs")
    decision = abandonment_record(request, code, reason)
    require(code not in claims, "publication already claimed; reconcile instead")
    require(request["release_tag"] not in check_release_history(api, records),
            "release tag already exists; reconcile instead")
    if code in abandoned:
        require(abandoned[code][0] == decision, "immutable abandonment evidence changed")
        return decision
    create_or_confirm(api, records.evidence_key("publish", code), request["source_sha"], decision)
    _, _, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require(code not in claims and abandoned.get(code, (None,))[0] == decision,
            "abandonment decision not confirmed")
    return decision


def manual_ci_scope(api, request):
    """Conservative scope from the immutable main commit, including renames.

    The compare endpoint caps its file list at 300. Reject that boundary
    and incomplete commit listings instead of treating a partial diff as safe.
    """
    source = request["source_sha"]
    require(isinstance(source, str) and re.fullmatch(SHA, source), "invalid CI source SHA")
    pr = api("pulls/" + request["pr"])
    require(type(pr.get("number")) is int and str(pr["number"]) == request["pr"]
            and pr.get("merged") is True and pr.get("state") == "closed"
            and pr.get("merge_commit_sha") == source
            and pr.get("base", {}).get("ref") == "main"
            and pr.get("base", {}).get("repo", {}).get("full_name") == REPOSITORY
            and pr.get("head", {}).get("repo", {}).get("full_name") == REPOSITORY,
            "invalid merged PR for scope evidence")
    commit = api(f"commits/{source}")
    parents = commit.get("parents")
    require(commit.get("sha") == source and isinstance(parents, list)
            and len(parents) in (1, 2)
            and all(isinstance(item.get("sha"), str) and re.fullmatch(SHA, item["sha"])
                    and item["sha"] != source for item in parents)
            and len({item["sha"] for item in parents}) == len(parents),
            "missing exact source parent")
    parent = parents[0]["sha"]
    require(isinstance(parent, str) and re.fullmatch(SHA, parent) and parent != source,
            "invalid source parent")
    comparison = api(f"compare/{parent}...{source}")
    commits = comparison.get("commits")
    files = comparison.get("files")
    require(comparison.get("base_commit", {}).get("sha") == parent
            and comparison.get("merge_base_commit", {}).get("sha") == parent
            and comparison.get("status") == "ahead"
            and comparison.get("behind_by") == 0
            and isinstance(commits, list) and 0 < len(commits) <= 250
            and comparison.get("ahead_by") == comparison.get("total_commits") == len(commits)
            and commits[-1].get("sha") == source
            and isinstance(files, list) and 0 < len(files) < 300,
            "incomplete exact-main scope evidence")
    paths = set()
    for entry in files:
        status = entry.get("status")
        require(status in ("added", "removed", "modified", "renamed", "copied", "changed"),
                "unknown scope file status")
        names = [entry.get("filename")]
        if status in ("renamed", "copied"):
            names.append(entry.get("previous_filename"))
        for name in names:
            require(isinstance(name, str) and name and not name.startswith("/")
                    and all(part not in ("", ".", "..") for part in name.split("/"))
                    and not any(ord(ch) < 32 for ch in name), "invalid scope path")
            paths.add(name)
    # Match the conservative Browser E2E routing: only documentation Markdown
    # can skip browser tests. Documentation build is always required here;
    # exact-main docs evidence does not replace the earlier PR impact gate.
    # For single-parent merges with multiple (or unknown) PR commits we
    # cannot distinguish squash from rebase. The last diff alone may not
    # represent the whole PR; require Browser E2E even for Markdown paths.
    whole_pr_scope = len(parents) == 2 or (type(pr.get("commits")) is int and pr["commits"] == 1)
    browser = not whole_pr_scope or any(not (path.endswith(".md") and
                       (path.startswith("docs/") or path in ("README.md", "CONTRIBUTING.md")))
                  for path in paths)
    return {"parent_sha": parent, "source_sha": source, "paths": sorted(paths),
            "docs": True, "browser": browser}


def manual_ci_jobs(api, request):
    """Exact-main evidence only; this read grants no release or allocation authority."""
    source = request["source_sha"]
    require(isinstance(source, str) and re.fullmatch(SHA, source), "invalid CI source SHA")
    evidence = []
    final_checks = []
    scope = manual_ci_scope(api, request)
    specs = [
        ("python-tests.yml", "tests", "ubuntu-latest", ("Checkout", "Run complete test suite")),
        ("worker-rust-tests.yml", "rust-unit-tests", "ubuntu-24.04",
         ("Run Rust library tests (no desktop packaging)",)),
        ("worker-multiplatform.yml", "android_main / apk", "ubuntu-24.04",
         ("Recheck manual exact-main admission after queue",
          "Recheck manual exact main immediately before compilation",
          "Compile Android Worker", "Verify signature and SHA-256")),
        ("docs-check.yml", "docs", "ubuntu-24.04",
         ("Run documentation-only regressions", "Validate public source scope before generating proposals",
          "Check generated fragments", "Build HTML and native print view")),
    ]
    if scope["browser"]:
        specs.append(("browser-e2e-v2.yml", "Browser E2E", "ubuntu-24.04",
                      ("Verify live sandbox", "Existing desktop and mobile smoke",
                       "Existing 11 headless regressions (including synthetic Android UI)",
                       "Native browser zoom 200% under Xvfb", "axe-core WCAG A/AA and negative regression")))
    for workflow, name, runner, steps in specs:
        path = ".github/workflows/" + workflow
        meta = api("actions/workflows/" + workflow)
        require(meta.get("path") == path and positive_integer(meta.get("id")),
                "unexpected CI workflow identity")
        route = f"actions/workflows/{workflow}/runs?head_sha={source}&event=workflow_dispatch&per_page=100"

        def latest(route=route, path=path, workflow_id=meta["id"]):
            page = api(route)
            runs = page["workflow_runs"]
            require(isinstance(runs, list) and page.get("total_count") == len(runs)
                    and 0 < len(runs) <= 100, "missing or incomplete manual CI runs")
            for run in runs:
                require(run.get("head_sha") == source and run.get("event") == "workflow_dispatch"
                        and run.get("head_branch") == "main" and run.get("path") == path
                        and run.get("workflow_id") == workflow_id
                        and run.get("repository", {}).get("full_name") == REPOSITORY
                        and run.get("head_repository", {}).get("full_name") == REPOSITORY
                        and all(positive_integer(run.get(k)) for k in ("id", "run_number", "run_attempt")),
                        "manual CI run identity mismatch")
            require(len({r["run_number"] for r in runs}) == len(runs)
                    and len({r["id"] for r in runs}) == len(runs), "ambiguous manual CI runs")
            run = max(runs, key=lambda row: row["run_number"])
            require(run.get("status") == "completed" and run.get("conclusion") == "success",
                    "latest manual CI did not pass")
            return run

        run = latest()
        jobs_page = api(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
        jobs = jobs_page["jobs"]
        require(isinstance(jobs, list) and jobs_page.get("total_count") == len(jobs)
                and 0 < len(jobs) <= 100, "missing or incomplete manual CI jobs")
        require(len({j.get("id") for j in jobs}) == len(jobs), "duplicate manual CI job ID")
        for job in jobs:
            require(positive_integer(job.get("id")) and job.get("run_id") == run["id"]
                    and job.get("run_attempt") == run["run_attempt"] and job.get("head_sha") == source
                    and job.get("head_branch") == "main", "manual CI job identity mismatch")

        def unique_job(job_name):
            selected = [j for j in jobs if j.get("name") == job_name]
            require(len(selected) == 1, "missing or ambiguous manual CI job")
            return selected[0]

        def successful(job, required_steps, label):
            require(job.get("status") == "completed" and job.get("conclusion") == "success"
                    and job.get("labels") == [label]
                    and isinstance(job.get("runner_name"), str)
                    and job["runner_name"].startswith("GitHub Actions "), "required manual CI job did not pass")
            for step_name in required_steps:
                matches = [s for s in job.get("steps", []) if s.get("name") == step_name]
                require(len(matches) == 1 and matches[0].get("status") == "completed"
                        and matches[0].get("conclusion") == "success", "required manual CI step did not pass")

        job = unique_job(name)
        successful(job, steps, runner)
        if workflow == "worker-multiplatform.yml":
            successful(unique_job("detect"), ("Admit exact-main manual compile-only",), runner)
            for skipped in ("linux", "windows", "android", "prune"):
                unused = unique_job(skipped)
                require(unused.get("status") == "completed" and unused.get("conclusion") == "skipped",
                        "manual CI selected unexpected platform or prune")
        fresh = latest()
        require((fresh["id"], fresh["run_attempt"]) == (run["id"], run["run_attempt"]),
                "manual CI changed during verification")
        evidence.append({"repository": REPOSITORY, "workflow": path, "workflow_id": meta["id"],
                         "event": "workflow_dispatch", "source_sha": source, "run_id": run["id"],
                         "run_attempt": run["run_attempt"], "job_id": job["id"]})
        final_checks.append((latest, run["id"], run["run_attempt"]))
    # Reject a newer failure/retry in an earlier workflow while a later
    # workflow was being qualified. These observations are not atomic.
    for latest, run_id, attempt in final_checks:
        fresh = latest()
        require((fresh["id"], fresh["run_attempt"]) == (run_id, attempt),
                "manual CI changed during combined verification")
    return evidence


def verify_test_ci(api, request, *, source_kind=None):
    """Shared read gate; historical source policy remains unchanged until D3."""
    source = request["source_sha"]
    if source_kind == "merged-main" and request["channel"] == "Pre-release":
        require(source == request["workflow_sha"], "merged-main CI requires exact workflow SHA")
        return manual_ci_jobs(api, request)
    require(source_kind is None or
            (source_kind == "pr-head" and request["channel"] == "Pre-release") or
            (source_kind == "merged-main" and request["channel"] == "Latest"), "invalid CI source kind")
    expected = [("python-tests.yml", "push", "tests"),
                ("python-tests.yml", "pull_request", "tests"),
                ("worker-multiplatform.yml", "pull_request", "android / apk")]
    if request["channel"] == "Latest":
        expected = [("python-tests.yml", "workflow_dispatch", "tests"),
                    ("worker-multiplatform.yml", "push", "android_main / apk")]
    for workflow, event, job in expected:
        data = api(f"actions/workflows/{workflow}/runs?head_sha={source}&event={event}&per_page=100")
        matches = [run for run in data["workflow_runs"]
                   if run.get("head_sha") == source and run.get("event") == event]
        require(bool(matches), "missing test CI run")
        run = matches[0]
        require(run.get("status") == "completed" and run.get("conclusion") == "success"
                and positive_integer(run.get("id")), "test CI did not pass")
        jobs = api(f"actions/runs/{run['id']}/jobs?per_page=100")
        require(any(item.get("name") == job and item.get("conclusion") == "success"
                    for item in jobs["jobs"]), "required test CI job did not pass")


def observe_main(api):
    ref = api("git/ref/heads/main")
    require(ref.get("ref") == "refs/heads/main", "main reference identity differs")
    target = ref.get("object", {})
    sha = target.get("sha")
    require(target.get("type") == "commit" and isinstance(sha, str)
            and re.fullmatch(SHA, sha), "invalid main commit")
    return sha


def qualify_release_source(api, request, source_kind):
    """Read-only D3 source qualification; not permission to allocate or publish."""
    require(reservation_identity(request) == request, "invalid source request")
    require(source_kind in ("pr-head", "merged-main"), "unknown source kind")
    pr = api("pulls/" + request["pr"])
    require(type(pr.get("number")) is int and str(pr["number"]) == request["pr"],
            "source PR identity differs")
    base, head = pr.get("base", {}), pr.get("head", {})
    require(base.get("ref") == "main" and base.get("repo", {}).get("full_name") == REPOSITORY
            and head.get("repo", {}).get("full_name") == REPOSITORY, "foreign source PR")
    if source_kind == "pr-head":
        require(request["channel"] == "Pre-release" and pr.get("state") == "open"
                and pr.get("merged") is False and head.get("sha") == request["source_sha"],
                "PR head not qualified")
    else:
        require(pr.get("state") == "closed" and pr.get("merged") is True
                and pr.get("merge_commit_sha") == request["source_sha"] == request["workflow_sha"],
                "merged source not qualified")
        if request["channel"] == "Pre-release":
            require(observe_main(api) == request["source_sha"], "main changed before qualification")
    return {"repository": REPOSITORY, "pr": request["pr"], "source_kind": source_kind,
            "source_sha": request["source_sha"], "workflow_sha": request["workflow_sha"]}


def qualify_manual_release(api, request):
    """Combine source and CI qualification, bracketed by live source observations."""
    require(request["channel"] == "Pre-release", "manual qualification is Pre-release only")
    source = qualify_release_source(api, request, "merged-main")
    evidence = verify_test_ci(api, request, source_kind="merged-main")
    require(qualify_release_source(api, request, "merged-main") == source,
            "source changed during CI qualification")
    return {"source": source, "ci": evidence, "release_authorized": False}


def qualify_release_ci_gate(api, request, *, phase, source_kind=None, code=None):
    """Common read-only CI admission for reservation and build.

    The new source route remains diagnostic. Legacy release callers keep
    their existing policy; the gate does not activate a writer.
    """
    require(phase in ("reserve", "build"), "invalid CI gate phase")
    if source_kind != "merged-main" or request["channel"] != "Pre-release":
        require(code is None, "explicit code is only for manual merged-main build")
        return verify_test_ci(api, request, source_kind=source_kind)
    require((phase == "reserve" and code is None)
            or (phase == "build" and code_ok(code)), "invalid manual CI gate code")
    if phase == "build":
        manual_write_plan_context(api, request, code)
    result = qualify_manual_release(api, request)
    if phase == "build":
        manual_write_plan_context(api, request, code)
        require(observe_main(api) == request["source_sha"], "main changed after build gate")
    return {**result, "gate": phase, "writer_activation": "HOLD"}


def plan_manual_build_admission(api, request, code):
    """Read-only pre-build checkpoint, not permission to execute a build.

    Bind the original reservation and exact CI evidence before a caller
    seeks independent approval. Never reuse an already-built operation.
    """
    records, stages, intents = manual_write_plan_context(api, request, code)
    require(not stages and not any(k[0] == code for k in intents),
            "build already started; review existing evidence")
    operation = records.operation_keys[code]
    identity = records.source_identities[operation]
    origin = verify_trusted_job_origin(
        api, request, identity["source_authorization"], "reserve",
        "Reserve an Android versionCode for the exact source", completed_run=True)
    qualification = qualify_release_ci_gate(api, request, phase="build",
                                             source_kind="merged-main", code=code)
    current, current_stages, current_intents = manual_write_plan_context(api, request, code)
    require(current.operation_keys[code] == operation
            and current.source_identities[operation] == identity
            and not current_stages and not any(k[0] == code for k in current_intents)
            and observe_main(api) == request["source_sha"], "build admission changed")
    return {"key": "diagnostic-build-admission-" + operation, "target": request["source_sha"],
            "record": {"operation_id": operation, "version_code": code, "request": request,
                       "reservation_origin": origin, "qualification": qualification}, "existing": False}


def tr08_snapshot_decision(api, request, code, *, claim_outcome, authorization_valid,
                           confirmed_claim=None):
    """Read-only decision model for the new source policy, not a publication grant.

    Unknown claim outcomes must never become another publication attempt.
    A confirmed claim is accepted only from matching durable journal evidence.
    The future caller must independently verify current authorization.
    """
    require(request["channel"] == "Pre-release"
            and request["source_sha"] == request["workflow_sha"], "TR08-B source policy differs")
    require(claim_outcome in ("not-attempted", "unknown", "confirmed"), "unknown claim outcome")
    if claim_outcome == "unknown":
        return {"decision": "RECONCILE", "main_changed": None}
    _, records, claims, receipts, abandoned = read_registry(api, include_abandoned=True)
    require(records.get(code) == request and code not in abandoned, "snapshot reservation differs")
    op_id = records.operation_keys.get(code)
    identity = records.source_identities.get(op_id, {})
    require(identity.get("source_kind") == "merged-main"
            and identity.get("source_policy_version") == 1, "TR08-B requires schema 3 identity")
    if code in receipts or (code in claims and claim_outcome != "confirmed"):
        return {"decision": "RECONCILE", "main_changed": None}
    if authorization_valid is not True:
        return {"decision": "STOP", "main_changed": None}
    if claim_outcome == "confirmed":
        require(code in claims and code == records.current_code
                and claims[code][0].get("schema") == 2
                and confirmed_claim == claims[code][0],
                "confirmed claim lacks matching durable evidence")
        require("recovery" not in claims[code][0], "recovery requires separate authorization")
    else:
        require(code == records.current_code, "snapshot reservation is not current")
    try:
        changed = observe_main(api) != request["source_sha"]
    except (RegistryError, OSError, KeyError, TypeError, ValueError):
        return {"decision": "STOP" if claim_outcome == "not-attempted" else "RECONCILE",
                "main_changed": None}
    if claim_outcome == "confirmed":
        return {"decision": "PINNED SNAPSHOT", "main_changed": changed}
    return {"decision": "STOP" if changed else "ELIGIBLE", "main_changed": changed}


def verify_trusted_job_origin(api, request, origin, name, step, *, completed_run):
    """Corroborate an immutable journal origin against GitHub Actions metadata.

    Historical evidence is not a current authorization or an OIDC token.
    """
    require(origin.get("repository") == REPOSITORY
            and all(positive_integer(origin.get(k)) for k in ("run_id", "run_attempt", "job_id")),
            "invalid trusted job origin")
    run_id, attempt, job_id = (origin[k] for k in ("run_id", "run_attempt", "job_id"))
    path = ".github/workflows/worker-android-trusted-release.yml"
    workflow = api("actions/workflows/worker-android-trusted-release.yml")
    require(workflow.get("path") == path and positive_integer(workflow.get("id")),
            "trusted workflow identity differs")
    run = api(f"actions/runs/{run_id}/attempts/{attempt}")
    require(all(positive_integer(run.get(k)) for k in ("id", "run_attempt", "workflow_id"))
            and run["id"] == run_id and run["run_attempt"] == attempt
            and run["workflow_id"] == workflow["id"] and run.get("path") == path
            and run.get("event") == "workflow_dispatch" and run.get("head_branch") == "main"
            and run.get("head_sha") == request["workflow_sha"]
            and run.get("repository", {}).get("full_name") == REPOSITORY
            and run.get("head_repository", {}).get("full_name") == REPOSITORY,
            "trusted origin run identity differs")
    if completed_run:
        require(run.get("status") == "completed" and run.get("conclusion") == "success",
                "reservation origin run did not pass")
    else:
        require(run.get("status") in ("in_progress", "completed"),
                "signing origin run is unavailable")
    page = api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = page["jobs"]
    require(isinstance(jobs, list) and page.get("total_count") == len(jobs)
            and 0 < len(jobs) <= 100, "incomplete trusted job listing")
    require(all(positive_integer(j.get("id")) for j in jobs)
            and len({j["id"] for j in jobs}) == len(jobs), "duplicate or invalid trusted job ID")

    def verify_job(job_name, required_steps, expected_id=None):
        matches = [job for job in jobs if job.get("name") == job_name]
        require(len(matches) == 1, "ambiguous trusted origin job")
        job = matches[0]
        require((expected_id is None or job["id"] == expected_id)
                and positive_integer(job.get("run_id")) and job["run_id"] == run_id
                and positive_integer(job.get("run_attempt")) and job["run_attempt"] == attempt
                and job.get("head_sha") == request["workflow_sha"] and job.get("head_branch") == "main"
                and job.get("status") == "completed" and job.get("conclusion") == "success"
                and job.get("labels") == ["ubuntu-24.04"]
                and isinstance(job.get("runner_name"), str)
                and job["runner_name"].startswith("GitHub Actions "), "trusted origin job did not pass")
        for required_step in required_steps:
            steps = [item for item in job.get("steps", []) if item.get("name") == required_step]
            require(len(steps) == 1 and steps[0].get("status") == "completed"
                    and steps[0].get("conclusion") == "success", "trusted origin step did not pass")

    if name == "sign":
        verify_job("build", ("Compile Android Worker in an untrusted job WITHOUT secrets",
                             "Verify unsigned-by-original APK identity and make content-addressed artifact"))
        verify_job("attest", ("Independently verify build APK before attestation",
                              "Record independently verified build evidence"))
        verify_job(name, ("Verify immutable attestation before accessing signing secrets", step,
                          "Independently verify original signature, version and provenance"), job_id)
    else:
        verify_job(name, (step,), job_id)
    return {"run_id": run_id, "run_attempt": attempt, "job_id": job_id}


def verify_manual_signed_origin(api, request, signed):
    """Corroborate original signing metadata, not a fresh grant."""
    origin = signed.get("sign_origin")
    validate_sign_origin(origin)
    verify_trusted_job_origin(api, request, origin, "sign",
                              SIGNING_STEP, completed_run=False)
    artifact = api(f"actions/artifacts/{origin['artifact_id']}")
    require(artifact.get("id") == origin["artifact_id"]
            and artifact.get("name") == SIGNED_ARTIFACT and artifact.get("expired") is False
            and artifact.get("workflow_run", {}).get("id") == origin["run_id"]
            and artifact.get("workflow_run", {}).get("head_sha") == request["workflow_sha"]
            and positive_integer(artifact.get("size_in_bytes")),
            "signed origin artifact differs")
    return origin


def inspect_manual_lifecycle(api, request, code):
    """Review schema-3 evidence without granting, renewing or exercising write authority."""
    require(reservation_identity(request) == request and request["channel"] == "Pre-release"
            and request["source_sha"] == request["workflow_sha"] and code_ok(code),
            "invalid manual lifecycle request")
    _, records, claims, receipts, stages, abandoned, intents = read_registry(
        api, include_lifecycle=True, include_abandoned=True, include_sign_intents=True)
    require(records.get(code) == request, "manual lifecycle reservation differs")
    operation = records.operation_keys.get(code)
    identity = records.source_identities.get(operation, {})
    require(identity.get("source_kind") == "merged-main"
            and identity.get("source_policy_version") == 1, "manual lifecycle requires schema 3")
    result = {"operation_id": operation, "version_code": code, "release_authorized": False,
              "writer_activation": "HOLD"}
    if code in abandoned:
        return {**result, "decision": "STOP", "state": "ABANDONED"}
    if code in receipts or code in claims:
        # Durable history alone does not establish that THIS caller received
        # a successful claim response. Recovery is deliberately read-only.
        return {**result, "decision": "RECONCILE",
                "state": "PUBLISHED" if code in receipts else "PUBLICATION_CLAIMED"}
    require(code == records.current_code, "manual lifecycle reservation is not current")
    qualification = qualify_manual_release(api, request)
    origin = verify_trusted_job_origin(
        api, request, identity["source_authorization"], "reserve",
        "Reserve an Android versionCode for the exact source", completed_run=True)
    lifecycle = stages.get(code, {})
    stage = next((name for name in reversed(STAGES) if name in lifecycle), None)
    if stage == "signed":
        signed = lifecycle["signed"][0]
        sign_origin = signed.get("sign_origin")
        validate_sign_origin(sign_origin)
        require((code, str(sign_origin["run_id"])) in intents,
                "signed lifecycle has no matching signing intent")
        verify_manual_signed_origin(api, request, signed)
    # Repeat the registry observation; a concurrent claim, supersession,
    # withdrawal or new lifecycle record invalidates this review.
    _, current, current_claims, current_receipts, current_stages, current_abandoned, current_intents = read_registry(
        api, include_lifecycle=True, include_abandoned=True, include_sign_intents=True)
    require(current.current_code == code and current.get(code) == request
            and current.operation_keys.get(code) == operation
            and current.source_identities.get(operation) == identity
            and current_stages.get(code, {}) == lifecycle
            and {k: v for k, v in current_intents.items() if k[0] == code}
            == {k: v for k, v in intents.items() if k[0] == code}
            and code not in current_abandoned, "manual lifecycle changed during review")
    if code in current_claims or code in current_receipts:
        return {**result, "decision": "RECONCILE",
                "state": "PUBLISHED" if code in current_receipts else "PUBLICATION_CLAIMED"}
    require(observe_main(api) == request["source_sha"], "main changed during lifecycle review")
    return {**result, "decision": "HOLD", "state": stage.upper() if stage else "RESERVED",
            "source": qualification["source"], "ci": qualification["ci"],
            "reservation_origin": origin, "lifecycle_evidence": lifecycle[stage][0] if stage else None}


def manual_write_plan_context(api, request, code):
    """Read-only preconditions for isolated D3 write-side qualification.

    Plans are not authorizations. No production writer consumes these plans.
    """
    require(reservation_identity(request) == request and code_ok(code)
            and request["channel"] == "Pre-release"
            and request["source_sha"] == request["workflow_sha"], "invalid manual write request")
    _, records, claims, receipts, stages, abandoned, intents = read_registry(
        api, include_lifecycle=True, include_abandoned=True, include_sign_intents=True)
    require(records.current_code == code and records.get(code) == request
            and code not in abandoned, "inactive manual reservation")
    operation = records.operation_keys.get(code)
    identity = records.source_identities.get(operation, {})
    require(identity.get("source_kind") == "merged-main"
            and identity.get("source_policy_version") == 1, "manual plan requires schema 3")
    require(code not in claims and code not in receipts, "existing claim; reconcile only")
    return records, stages.get(code, {}), intents


def plan_manual_stage(api, request, code, stage, record):
    """Plan a create-only stage using existing schema-2 lifecycle envelopes."""
    records, stages, intents = manual_write_plan_context(api, request, code)
    require(stage in STAGES, "unknown lifecycle stage")
    require(isinstance(record, dict) and type(record.get("schema")) is int
            and type(record.get("version_code")) is int, "invalid manual stage envelope")
    index = STAGES.index(stage)
    previous = stages.get(STAGES[index - 1], (None, None))[0] if index else None
    validate_stage(record, request, code, stage, previous)
    if stage == "signed":
        origin = record.get("sign_origin")
        validate_sign_origin(origin)
        require((code, str(origin["run_id"])) in intents,
                "signed lifecycle has no matching signing intent")
    if stage in stages:
        require(stages[stage][0] == record, "immutable lifecycle evidence changed")
    else:
        require(not any(name in stages for name in STAGES[index+1:]),
                "later lifecycle stage already exists")
    require(observe_main(api) == request["source_sha"], "main changed before stage plan")
    return {"key": records.evidence_key(stage, code), "target": request["source_sha"],
            "record": strict_json(json.dumps(record)), "existing": stage in stages}


def plan_manual_sign_intent(api, request, code, run_id):
    """Plan a signing intent for the independently verified build only."""
    records, stages, intents = manual_write_plan_context(api, request, code)
    require("verified" in stages and "signed" not in stages, "signing requires verified unsigned build")
    record = sign_intent_record(request, code, run_id, stages["verified"][0]["fingerprint"])
    previous = intents.get((code, run_id))
    require(previous is None or previous == (record, request["source_sha"]),
            "immutable signing intent changed")
    require(observe_main(api) == request["source_sha"], "main changed before intent plan")
    return {"key": records.evidence_key(f"sign-intent-{run_id}", code),
            "target": request["source_sha"], "record": record, "existing": previous is not None}


def plan_manual_claim(api, request, code, claim):
    """Validate a proposed claim; never submit it or grant publication rights."""
    records, stages, intents = manual_write_plan_context(api, request, code)
    require(isinstance(claim, dict) and type(claim.get("schema")) is int
            and claim["schema"] == 2 and type(claim.get("version_code")) is int
            and claim["version_code"] == code and "recovery" not in claim,
            "manual claim identity differs")
    verify_claim(claim, request)
    signed = stages.get("signed", (None, None))[0]
    require(signed is not None and signed["signed_sha256"] == claim["signed_sha256"]
            and signed["provenance_sha256"] == claim["assets"]["PROVENANCE.txt"]["sha256"],
            "manual claim differs from signed lifecycle")
    origin = signed.get("sign_origin")
    validate_sign_origin(origin)
    require((code, str(origin["run_id"])) in intents,
            "signed lifecycle has no matching signing intent")
    verify_unpublished_release(api, records, request)
    require(observe_main(api) == request["source_sha"], "main changed before claim plan")
    return {"key": records.evidence_key("publish", code), "target": request["source_sha"],
            "record": strict_json(json.dumps(claim)), "existing": False}


def plan_manual_allocation(api, request, authorization, *, reuse_code=None):
    """Read-only schema-3 allocation plan; no real code is reserved."""
    require(reservation_identity(request) == request and request["channel"] == "Pre-release"
            and request["source_sha"] == request["workflow_sha"], "invalid manual allocation")
    baseline, records, claims, receipts, abandoned = read_registry(api, include_abandoned=True)
    require(baseline is not None, "registry baseline required")
    published = check_release_history(api, records)
    current = records.current_code
    require(request["release_tag"] not in published, "release already exists")
    envelope = {"schema": 3, "source_kind": "merged-main", "source_policy_version": 1,
                "source_authorization": authorization}
    identity = allocation_source_identity(envelope, request)
    if current is not None and records.get(current) == request:
        require(current not in abandoned and current not in claims
                and (reuse_code is None or reuse_code == current), "allocation is no longer active")
        operation = records.operation_keys.get(current)
        require(records.source_identities.get(operation) == identity,
                "allocation authorization differs")
        code, revision, existing = current, records.revision, True
    else:
        require(not (set(claims) - set(receipts)), "unreconciled claim blocks allocation")
        require(current is None or current in abandoned or current in receipts,
                "active allocation blocks new allocation")
        require(request["release_tag"] not in records.release_tags, "release tag already reserved")
        if reuse_code is None:
            code = max(records, default=baseline) + 1
        else:
            require(code_ok(reuse_code) and reuse_code in records.reusable
                    and records[reuse_code]["release_tag"] not in published,
                    "code is not eligible for reviewed reuse")
            code = reuse_code
        revision, existing = records.revision + 1, False
        require(code_ok(code) and code_ok(revision), "allocation limit reached")
        require(release_operation_id(request, code) not in records.source_identities,
                "historical operation identity collision")
    require(observe_main(api) == request["source_sha"], "main changed before allocation plan")
    record = {**envelope, "version_code": code, "revision": revision, **request}
    return {"key": f"allocation-{revision}", "target": request["source_sha"],
            "record": strict_json(json.dumps(record)), "existing": existing}


def plan_manual_receipt(api, request, code):
    """Read-only receipt projection; permits reconciliation after main moves."""
    require(reservation_identity(request) == request and code_ok(code)
            and request["channel"] == "Pre-release"
            and request["source_sha"] == request["workflow_sha"], "invalid manual receipt request")
    _, records, claims, receipts, abandoned = read_registry(api, include_abandoned=True)
    require(records.get(code) == request and code not in abandoned, "receipt reservation differs")
    operation = records.operation_keys.get(code)
    identity = records.source_identities.get(operation, {})
    require(identity.get("source_kind") == "merged-main"
            and identity.get("source_policy_version") == 1, "manual receipt requires schema 3")
    claim = claims.get(code, (None,))[0]
    require(claim is not None and claim["schema"] == 2 and "recovery" not in claim,
            "normal durable claim required")
    release_tag_sha(api, request)
    release = api(f"releases/tags/{request['release_tag']}")
    receipt = publication_receipt(api, request, code, claim, release)
    if code in receipts:
        require(receipts[code][0] == receipt, "published release or asset IDs changed")
    return {"key": records.evidence_key("published", code), "target": request["source_sha"],
            "record": receipt, "existing": code in receipts}


def initialize(api, baseline_code, evidence):
    baseline, records, _, _ = read_registry(api)
    require(baseline is None, "registry already initialized")
    check_release_history(api, records)
    require(code_ok(baseline_code) and baseline_code >= max(HISTORICAL_CODES.values())
            and re.fullmatch(SHA, evidence), "invalid reviewed historical baseline")
    create_record(api, "baseline", evidence,
                  {"schema": 1, "version_code": baseline_code, "evidence_sha": evidence})


def process_release(api, request, *, reserve, expected=None, journal=False, reuse_code=None):
    baseline, records, claims, receipts, abandoned = read_registry(api, include_abandoned=True)
    require_legacy_writer(records)
    require(baseline is not None, "review and initialize historical baseline first")
    published = check_release_history(api, records)
    require(request["release_tag"] not in published, "release tag already exists")
    current = records.current_code
    require(reuse_code is None or (reserve and journal and code_ok(reuse_code)),
            "explicit reuse requires journal reservation and a valid code")
    if reserve:
        qualify_release_ci_gate(api, request, phase="reserve")
    if reserve and request not in records.values():
        require(not (set(claims) - set(receipts)),
                "unreconciled publication blocks new reservation")
        require(request["release_tag"] not in records.release_tags,
                "release tag already reserved for different inputs")
        require(current is None or current in abandoned or current in receipts,
                "active reservation must be recovered or abandoned first")
        require(journal or not records.revision, "allocation journal writer required")
        if reuse_code is None:
            current = max(records, default=baseline) + 1
            require(code_ok(current), "versionCode limit reached")
        else:
            require(reuse_code in records.reusable and records[reuse_code]["release_tag"] not in published,
                    "versionCode is not eligible for reuse")
            current = reuse_code
        record = {"schema": 1, "version_code": current, **request}
        key = str(current)
        if journal:
            revision = records.revision + 1
            require(code_ok(revision), "allocation journal limit reached")
            key = f"allocation-{revision}"
            record.update(schema=2, revision=revision)
        create_or_confirm(api, key, request["source_sha"], record)
        _, records, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require(records.get(current) == request and current == records.current_code,
            "release inputs do not match the highest reservation")
    require(current not in abandoned, "release is abandoned")
    require(current not in claims, "publication already claimed; reconcile the existing operation")
    require((reserve and reuse_code is None) or (reuse_code if reserve else expected) == current,
            "requested versionCode does not match reservation")
    return current


def reuse_clearance(request, code, evidence_sha):
    require(isinstance(evidence_sha, str) and re.fullmatch(SHA, evidence_sha),
            "reviewed withdrawal evidence SHA required")
    return {"schema": 2, "version_code": code, "operation_id": release_operation_id(request, code),
            "evidence_sha": evidence_sha}


def clear_abandoned_code(api, request, code, evidence_sha):
    """Record an administrator's reviewed evidence after reconciling signing runs."""
    baseline, records, _, receipts, lifecycle, abandoned, intents = read_registry(
        api, include_lifecycle=True, include_abandoned=True, include_sign_intents=True,
    )
    require_legacy_writer(records)
    require(code in records.operation_keys and records.get(code) == request and code in abandoned
            and code > max(receipts, default=baseline), "reservation is not eligible for reuse clearance")
    require(request["release_tag"] not in check_release_history(api, records),
            "Worker release exists; reconcile instead")
    evidence = reuse_clearance(request, code, evidence_sha)
    proof = api(f"contents/docs/release-withdrawals/{evidence['operation_id']}.json?ref={evidence_sha}")
    require(proof.get("encoding") == "base64", "withdrawal evidence must be a committed JSON file")
    review = strict_json(base64.b64decode(proof["content"]).decode("utf-8"))
    require(isinstance(review, dict) and type(review.get("schema")) is int
            and review == {"schema": 1, "operation_id": evidence["operation_id"], "version_code": code,
                       "distribution": "none", "signing": review.get("signing")}
            and review["signing"] in ("not-signed", "artifact-withdrawn"),
            "withdrawal evidence does not describe this operation")
    runs = {run_id for recorded_code, run_id in intents if recorded_code == code}
    signed = lifecycle.get(code, {}).get("signed")
    if signed is not None:
        origin = signed[0].get("sign_origin")
        validate_sign_origin(origin)
        require(str(origin["run_id"]) in runs and review["signing"] == "artifact-withdrawn",
                "signed artifact lacks matching withdrawal evidence")
    for run_id in sorted(runs):
        run = api(f"actions/runs/{run_id}")
        require(run.get("status") == "completed" and run.get("head_sha") == request["workflow_sha"]
                and run.get("id") == int(run_id), "signing run is not reconciled")
        artifacts = api(f"actions/runs/{run_id}/artifacts?per_page=100")
        require(artifacts["total_count"] == len(artifacts["artifacts"]),
                "signing artifact listing is incomplete")
        require(not any(artifact["name"] == SIGNED_ARTIFACT for artifact in artifacts["artifacts"]),
                "signed workflow artifact has not been retired")
        if review["signing"] == "not-signed":
            jobs = api(f"actions/runs/{run_id}/jobs?filter=all&per_page=100")
            signers = [job for job in jobs["jobs"] if job["name"] == "sign"]
            require(jobs["total_count"] == len(jobs["jobs"]) and signers
                    and all(job["status"] == "completed" and
                            (job["conclusion"] == "skipped" or any(
                                step["name"] == SIGNING_STEP and step["conclusion"] == "skipped"
                                for step in job["steps"])) for job in signers),
                    "signing outcome requires artifact withdrawal evidence")
    create_or_confirm(api, records.evidence_key("reusable", code), request["source_sha"], evidence)
    return evidence


def release_tag_sha(api, request):
    tag = request["release_tag"]
    ref = api(f"git/ref/tags/{tag}")
    require(ref["ref"] == f"refs/tags/{tag}", "release tag identity differs")
    target = ref["object"]
    tag_sha = target["sha"]
    require(isinstance(tag_sha, str) and re.fullmatch(SHA, tag_sha), "invalid release tag object")
    if target["type"] == "tag":
        tag_object = api(f"git/tags/{tag_sha}")
        require(tag_object["tag"] == tag, "annotated release tag identity differs")
        target = tag_object["object"]
    require(target["type"] == "commit" and target["sha"] == request["source_sha"],
            "release tag does not point to the reserved source")
    return tag_sha


def verify_unpublished_release(api, records, request, *, prepared=False):
    tag = request["release_tag"]
    tag_sha = release_tag_sha(api, request) if prepared else None
    require(tag not in check_release_history(api, records, prepared_tag=tag if prepared else None),
            "release tag already exists" if not prepared else "prepared release tag already has a release")
    return tag_sha


def claim_publication(api, request, code, signed_sha256, directory, *, recovery_workflow_sha=None):
    assets = {}
    for name in expected_names(request):
        path = directory / name
        require(path.is_file() and not path.is_symlink(), "missing or unsafe release file")
        with path.open("rb") as stream:
            assets[name] = {"size": path.stat().st_size,
                            "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    claim = {"schema": 2, "version_code": code, "release_tag": request["release_tag"],
             "signed_sha256": signed_sha256, "assets": assets}
    baseline, records, claims, _, lifecycle, abandoned = read_registry(api, include_lifecycle=True, include_abandoned=True)
    require_legacy_writer(records)
    require(records.get(code) == request and code == records.current_code,
            "publication reservation differs or is not current")
    require(code not in abandoned, "release is abandoned")
    require(code not in claims, "publication already claimed; reconcile instead")
    target = request["source_sha"]
    if recovery_workflow_sha is not None:
        require(code in records.operation_keys, "prepared recovery requires a journal reservation")
        tag_sha = verify_unpublished_release(api, records, request, prepared=True)
        claim["recovery"] = {"source_sha": target, "workflow_sha": recovery_workflow_sha, "tag_sha": tag_sha}
        target = recovery_workflow_sha
    else:
        verify_unpublished_release(api, records, request)
    verify_claim(claim, request)
    signed = lifecycle.get(code, {}).get("signed")
    require(signed is not None and signed[0]["signed_sha256"] == signed_sha256
            and signed[0]["provenance_sha256"] == assets["PROVENANCE.txt"]["sha256"],
            "publication claim differs from signed lifecycle")
    if recovery_workflow_sha is not None:
        validate_sign_origin(signed[0].get("sign_origin"))
    # Do NOT treat a lost/duplicate claim response as authority to publish again.
    create_record(api, records.evidence_key("publish", code), target, claim)
    _, current, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require(code == current.current_code and code not in abandoned and claims.get(code, (None,))[0] == claim,
            "publication decision not confirmed")
    if recovery_workflow_sha is not None:
        require(verify_unpublished_release(api, current, request, prepared=True) == tag_sha,
                "prepared release tag changed after claim")


def reconcile_publication(api, request, code, *, read_only=False, recovery_workflow_sha=None,
                          verify_draft=False):
    _, records, claims, receipts = read_registry(api)
    require(records.get(code) == request, "release inputs do not match reservation")
    require(code in claims and claims[code][0]["schema"] == 2,
            "publication claim with complete asset evidence is required")
    claim = claims[code][0]
    tag = request["release_tag"]
    tag_sha = release_tag_sha(api, request)
    recovery = claim.get("recovery")
    if recovery:
        require(tag_sha == recovery["tag_sha"], "prepared release tag changed after claim")
    if verify_draft:
        require(recovery and code not in receipts, "a pending recovery claim is required")
        matches = [release for release in api("releases?per_page=100", pages=True)
                   if release["tag_name"] == tag]
        require(len(matches) == 1, "expected exactly one recovery draft")
        release = matches[0]
    else:
        release = api(f"releases/tags/{tag}")
    receipt = publication_receipt(api, request, code, claim, release,
                                  recovery_workflow_sha=(receipts[code][0]["recovery_workflow_sha"]
                                                         if recovery and code in receipts
                                                         else recovery_workflow_sha),
                                  verify_draft=verify_draft)
    if verify_draft:
        return receipt
    if code in receipts:
        require(receipts[code][0] == receipt, "published release or asset IDs changed")
    else:
        require(not read_only, "published receipt required")
        require_legacy_writer(records)
        create_record(api, records.evidence_key("published", code),
                      receipt.get("recovery_workflow_sha", request["source_sha"]), receipt)
    return receipt


def publication_receipt(api, request, code, claim, release, *, recovery_workflow_sha=None,
                        verify_draft=False):
    tag = request["release_tag"]
    release_id = release["id"]
    require(positive_integer(release_id) and release["tag_name"] == tag
            and release["draft"] is verify_draft
            and release["prerelease"] is (request["channel"] == "Pre-release"),
            "published release identity differs")
    assets = {}
    for asset in api(f"releases/{release_id}/assets?per_page=100", pages=True):
        name = asset["name"]
        require(name in claim["assets"] and name not in assets
                and asset["state"] == "uploaded", "unexpected or incomplete release asset")
        pinned = claim["assets"][name]
        require(asset.get("digest") == f"sha256:{pinned['sha256']}"
                and positive_integer(asset.get("size")) and asset["size"] == pinned["size"],
                "release asset does not match pinned size and SHA-256")
        assets[name] = {**pinned, "id": asset["id"]}
    receipt = {"schema": 2, "version_code": code, "release_tag": tag,
               "release_id": release_id, "assets": assets}
    if verify_draft:
        require(assets.keys() == claim["assets"].keys(), "draft release assets do not match the claim")
        return receipt
    if claim.get("recovery"):
        receipt["recovery_workflow_sha"] = recovery_workflow_sha
    verify_receipt(receipt, claim, request)
    return receipt


def release_operation_id(request, code):
    return hashlib.sha256(json.dumps(
        {"repository": REPOSITORY, "version_code": code, "request": request},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def release_metadata(api, code):
    """Read-only projection of an immutable receipt plus live GitHub release."""
    _, records, claims, receipts, lifecycle = read_registry(api, include_lifecycle=True)
    require(code_ok(code) and code in records and code in receipts, "published receipt required")
    check_release_history(api, records)
    request = records[code]
    receipt = reconcile_publication(api, request, code, read_only=True)
    return project_release_metadata(request, code, lifecycle[code]["signed"][0], receipt)


# Cleanup keeps these newest releases; see scripts/worker_release_retention.py.
RETAINED_RELEASES = 2


def retained_codes(records, codes):
    """Newest releases overall plus the newest one in each channel."""
    ordered = sorted(codes)
    newest = {records[code]["channel"]: code for code in ordered}
    return set(ordered[-RETAINED_RELEASES:]) | set(newest.values())


def release_candidates(api):
    """Project current V1 publications from one validated registry snapshot.

    A release deleted on GitHub is simply no candidate. An unknown release, or
    a present one whose evidence or tag changed, still fails closed.
    """
    baseline, records, claims, receipts, lifecycle = read_registry(api, include_lifecycle=True)
    require(baseline is not None, "release registry is not initialized")
    releases = api("releases?per_page=100", pages=True)
    check_release_history(api, records, release_list=releases)
    published = {}
    for release in releases:
        tag = release["tag_name"]
        if not is_android_worker_tag(tag) or tag in HISTORICAL_CODES:
            continue
        require(type(release["draft"]) is bool, "invalid draft flag")
        if release["draft"]:
            continue
        require(tag not in published, "duplicate Worker publication")
        published[tag] = release
    expected = {records[code]["release_tag"] for code in receipts}
    require(published.keys() <= expected, "Worker publication without a receipt")

    candidates = []
    for code in sorted(receipts):
        request = records[code]
        if request["release_tag"] not in published:
            continue
        claim = claims[code][0]
        require(claim["schema"] == 2, "complete publication claim required")
        tag_sha = release_tag_sha(api, request)
        recovery = claim.get("recovery")
        if recovery:
            require(tag_sha == recovery["tag_sha"], "prepared release tag changed after claim")
        pinned = receipts[code][0]
        receipt = publication_receipt(api, request, code, claim, published[request["release_tag"]],
                                      recovery_workflow_sha=pinned.get("recovery_workflow_sha"))
        require(pinned == receipt, "published release or asset IDs changed")
        candidates.append(project_release_metadata(request, code, lifecycle[code]["signed"][0], receipt))
    return candidates


def project_release_metadata(request, code, signed, receipt):
    origin = signed.get("sign_origin")
    validate_sign_origin(origin)
    asset = receipt["assets"][apk_name(request)]
    operation_id = release_operation_id(request, code)
    result = {"schema_version": 1, "state": "PUBLISHED", "release_operation_id": operation_id,
              "repository": REPOSITORY, "version_code": code, "version_name": request["version"],
              "source_pr": int(request["pr"]), "sequence": int(request["sequence"]),
              "channel": request["channel"], "release_tag": request["release_tag"],
              "release_id": receipt["release_id"], "asset_id": asset["id"],
              "asset_name": apk_name(request), "asset_size": asset["size"],
              "signed_apk_sha256": asset["sha256"], "unsigned_apk_sha256": signed["unsigned_sha256"],
              "certificate_sha256": CERTIFICATE, "package_id": PACKAGE, "abi": "arm64-v8a",
              "source_sha": request["source_sha"], "workflow_sha": request["workflow_sha"],
              "build_fingerprint": signed["build_fingerprint"],
              "provenance_sha256": signed["provenance_sha256"],
              "provenance_asset_id": receipt["assets"]["PROVENANCE.txt"]["id"],
              "checksum_asset_id": receipt["assets"]["SHA256SUMS"]["id"],
              "checksum_sha256": receipt["assets"]["SHA256SUMS"]["sha256"],
              "checksum_size": receipt["assets"]["SHA256SUMS"]["size"],
              "provenance_size": receipt["assets"]["PROVENANCE.txt"]["size"],
              "run_id": origin["run_id"], "run_attempt": origin["run_attempt"],
              "job_id": origin["job_id"], "artifact_id": origin["artifact_id"]}
    validate_release_metadata(result)
    return result


def validate_release_metadata(row):
    strings = {"release_operation_id": SHA256, "signed_apk_sha256": SHA256,
               "unsigned_apk_sha256": SHA256, "build_fingerprint": SHA256,
               "provenance_sha256": SHA256, "checksum_sha256": SHA256,
               "source_sha": SHA, "workflow_sha": SHA,
               "version_name": VERSION}
    ints = {"release_id", "asset_id", "asset_size", "provenance_asset_id", "checksum_asset_id",
            "run_id", "run_attempt", "job_id", "artifact_id", "source_pr", "sequence",
            "checksum_size", "provenance_size"}
    constants = {"schema_version": 1, "state": "PUBLISHED", "repository": REPOSITORY,
                 "certificate_sha256": CERTIFICATE, "package_id": PACKAGE, "abi": "arm64-v8a"}
    require(isinstance(row, dict) and row.keys() == set(strings) | ints | set(constants) |
            {"version_code", "channel", "release_tag", "asset_name"}, "invalid metadata fields")
    require(all(type(row[k]) is type(v) and row[k] == v for k, v in constants.items())
            and all(isinstance(row[k], str) and re.fullmatch(pattern, row[k]) for k, pattern in strings.items())
            and all(positive_integer(row[k]) for k in ints) and code_ok(row["version_code"]),
            "invalid metadata value")
    require(row["asset_size"] < 209715200, "APK size exceeds trusted release limit")
    require(row["source_pr"] <= LIMIT and row["sequence"] <= 999999, "invalid source identity")
    require(len({row["asset_id"], row["provenance_asset_id"], row["checksum_asset_id"]}) == 3,
            "duplicate release asset IDs")
    version = row["version_name"]
    require(isinstance(row["release_tag"], str) and isinstance(row["asset_name"], str), "invalid asset identity")
    prefix = tag_prefix(version)
    if row["channel"] == "Pre-release":
        match = re.fullmatch(re.escape(prefix + version) + r"-test\.([1-9][0-9]{0,5})", row["release_tag"])
        require(match is not None, "invalid pre-release tag")
        expected = f"ai-chess-arena-{prefix}{version}-test{match[1]}-arm64.apk"
    else:
        require(row["channel"] == "Latest" and row["release_tag"] == f"{prefix}{version}"
                and row["source_sha"] == row["workflow_sha"], "invalid latest identity")
        expected = f"ai-chess-arena-{prefix}{version}-arm64.apk"
    require(row["asset_name"] == expected, "invalid APK asset name")
    request = release_identity(str(row["source_pr"]), row["source_sha"], row["workflow_sha"],
                               version, row["channel"], str(row["sequence"]))
    require(row["release_tag"] == request["release_tag"] and
            row["release_operation_id"] == release_operation_id(request, row["version_code"]),
            "release operation identity differs")
    return row


def recovery_status(api, request, code, *, prepared=False):
    baseline, records, claims, receipts, lifecycle, abandoned = read_registry(
        api, include_lifecycle=True, include_abandoned=True)
    require(records.get(code) == request, "recovery reservation differs")
    if code in abandoned:
        require(request["release_tag"] not in check_release_history(api, records),
                "abandoned release unexpectedly exists")
        status = {"state": "ABANDONED", "action": "none"}
        if code in records.operation_keys:
            status.update(operation_id=records.operation_keys[code], reusable=code in records.reusable)
        return status
    if code in receipts:
        return {"state": "PUBLISHED", "action": "reconcile-only"}
    if code in claims:
        return {"state": "PUBLICATION_CLAIMED", "action": "reconcile-only"}
    if prepared:
        require(code in records.operation_keys and "signed" in lifecycle.get(code, {}),
                "prepared recovery requires a signed journal reservation")
        verify_unpublished_release(api, records, request, prepared=True)
    else:
        require(request["release_tag"] not in check_release_history(api, records),
                "unclaimed release exists")
    require(code == records.current_code, "recovery reservation is not current")
    stages = lifecycle.get(code, {})
    last = next((stage for stage in reversed(STAGES) if stage in stages), None)
    return {"state": last.upper() if last else "RESERVED",
            "action": "recover-original-signed-artifact" if last == "signed" else "exact-retry",
            "evidence": stages[last][0] if last else None}


def verify_recovered_signed(api, request, code, directory, *, prepared=False):
    """Only original pinned bytes may resume a SIGNED operation."""
    status = recovery_status(api, request, code, prepared=prepared)
    require(status["state"] == "SIGNED", "recovery requires active SIGNED operation")
    evidence = status["evidence"]
    require(directory.is_dir() and not directory.is_symlink(), "unsafe recovery directory")
    require({p.name for p in directory.iterdir()} ==
            {"worker-arm64.apk", "PROVENANCE.txt", "SHA256SUMS"}, "unexpected recovery files")
    for name, field in (("worker-arm64.apk", "signed_sha256"),
                        ("PROVENANCE.txt", "provenance_sha256")):
        path = directory / name
        require(path.is_file() and not path.is_symlink(), "missing or unsafe recovery file")
        with path.open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == evidence[field],
                    "recovered artifact digest differs")
    sums = directory / "SHA256SUMS"
    require(sums.is_file() and not sums.is_symlink() and sums.stat().st_size <= 256,
            "unsafe recovery checksum file")
    require(sums.read_text() == evidence["signed_sha256"] + "  worker-arm64.apk\n",
            "recovered checksum differs")
    return evidence


def configure(path, code):
    require(code_ok(code), "invalid Android versionCode")
    config = json.loads(path.read_text())
    android = config.setdefault("bundle", {}).setdefault("android", {})
    android.update(versionCode=code, autoIncrementVersionCode=False)
    path.write_text(json.dumps(config, indent=2) + "\n")


def plan_manual_recovery(api, request, code, directory, recovery_workflow_sha, *, prepared=False):
    """Read-only plan for separately authorized original-byte recovery.

    Historical signing evidence and an observed current recovery workflow
    are necessary but never grant new publication or signing authority.
    """
    require(isinstance(recovery_workflow_sha, str)
            and re.fullmatch(SHA, recovery_workflow_sha), "invalid recovery workflow SHA")
    records, stages, intents = manual_write_plan_context(api, request, code)
    operation = records.operation_keys[code]
    identity = records.source_identities[operation]
    require("signed" in stages, "recovery requires active SIGNED operation")
    signed = verify_recovered_signed(api, request, code, directory, prepared=prepared)
    require(signed == stages["signed"][0], "recovery evidence changed")
    origin = verify_manual_signed_origin(api, request, signed)
    require((code, str(origin["run_id"])) in intents, "missing original signing intent")
    require(0 < (directory / "worker-arm64.apk").stat().st_size < 209715200,
            "recovered APK size differs from policy")
    require(observe_main(api) == recovery_workflow_sha, "recovery workflow is not current main")
    current, current_stages, current_intents = manual_write_plan_context(api, request, code)
    require(current.operation_keys[code] == operation
            and current.source_identities[operation] == identity
            and current_stages == stages
            and {k: v for k, v in current_intents.items() if k[0] == code}
            == {k: v for k, v in intents.items() if k[0] == code},
            "recovery reservation changed")
    require(verify_recovered_signed(api, request, code, directory, prepared=prepared) == signed,
            "recovered bytes changed")
    require(observe_main(api) == recovery_workflow_sha, "recovery workflow changed")
    return {"key": "diagnostic-recovery-" + operation, "target": recovery_workflow_sha,
            "record": {"operation_id": operation, "version_code": code, "request": request,
                       "source_identity": identity, "signed_evidence": signed,
                       "recovery_workflow_sha": recovery_workflow_sha,
                       "release_authorized": False, "writer_activation": "HOLD"}, "existing": False}


def manual_recovery_assets(request, directory):
    """Observe exactly the original recovery bundle, without renaming or writing."""
    require(directory.is_dir() and not directory.is_symlink()
            and {p.name for p in directory.iterdir()} ==
            {"worker-arm64.apk", "PROVENANCE.txt", "SHA256SUMS"}, "unsafe recovery bundle")
    assets = {}
    for name in expected_names(request):
        path = directory / ("worker-arm64.apk" if name == apk_name(request) else name)
        require(path.is_file() and not path.is_symlink(), "unsafe recovered asset")
        with path.open("rb") as stream:
            size = path.stat().st_size
            require(0 < size < 209715200, "recovered asset size differs from policy")
            assets[name] = {"size": size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    return assets


def plan_manual_recovery_claim(api, request, code, directory, recovery_workflow_sha):
    """Read-only anchored recovery claim using the original signed artifact."""
    require(recovery_workflow_sha != request["workflow_sha"], "recovery requires a new workflow")
    recovery = plan_manual_recovery(api, request, code, directory, recovery_workflow_sha,
                                    prepared=True)
    records, _, _ = manual_write_plan_context(api, request, code)
    signed = recovery["record"]["signed_evidence"]
    tag_sha = verify_unpublished_release(api, records, request, prepared=True)
    assets = manual_recovery_assets(request, directory)
    claim = {"schema": 2, "version_code": code, "release_tag": request["release_tag"],
             "signed_sha256": signed["signed_sha256"], "assets": assets,
             "recovery": {"source_sha": request["source_sha"],
                          "workflow_sha": recovery_workflow_sha, "tag_sha": tag_sha}}
    verify_claim(claim, request)
    require(assets["PROVENANCE.txt"]["sha256"] == signed["provenance_sha256"],
            "recovered provenance differs")
    require(plan_manual_recovery(api, request, code, directory, recovery_workflow_sha,
                                 prepared=True) == recovery,
            "recovery changed during claim planning")
    require(manual_recovery_assets(request, directory) == assets,
            "recovered asset evidence changed")
    require(verify_unpublished_release(api, records, request, prepared=True) == tag_sha
            and observe_main(api) == recovery_workflow_sha, "recovery claim anchor changed")
    return {"key": records.evidence_key("publish", code), "target": recovery_workflow_sha,
            "record": claim, "existing": False}


def plan_manual_recovery_receipt(api, request, code, workflow_sha):
    """Read-only receipt for an observed publication of an anchored recovery."""
    require(reservation_identity(request) == request and code_ok(code)
            and request["channel"] == "Pre-release"
            and request["source_sha"] == request["workflow_sha"],
            "invalid recovery receipt identity")
    require(isinstance(workflow_sha, str) and re.fullmatch(SHA, workflow_sha)
            and workflow_sha != request["workflow_sha"], "invalid receipt workflow")
    _, records, claims, receipts, abandoned = read_registry(api, include_abandoned=True)
    require(records.get(code) == request and code not in abandoned,
            "recovery receipt reservation differs")
    operation = records.operation_keys.get(code)
    identity = records.source_identities.get(operation, {})
    require(identity.get("source_kind") == "merged-main"
            and identity.get("source_policy_version") == 1, "recovery receipt requires schema 3")
    claim = claims.get(code, (None,))[0]
    require(claim is not None and claim["schema"] == 2 and "recovery" in claim,
            "durable recovery claim required")
    require(release_tag_sha(api, request) == claim["recovery"]["tag_sha"],
            "prepared release tag changed after claim")
    target = receipts[code][0]["recovery_workflow_sha"] if code in receipts else workflow_sha
    release = api(f"releases/tags/{request['release_tag']}")
    receipt = publication_receipt(api, request, code, claim, release,
                                  recovery_workflow_sha=target)
    if code in receipts:
        require(receipts[code] == (receipt, target), "published release or asset IDs changed")
    require(observe_main(api) == workflow_sha, "receipt workflow is not current main")
    require(release_tag_sha(api, request) == claim["recovery"]["tag_sha"],
            "prepared release tag changed after claim")
    return {"key": records.evidence_key("published", code), "target": target,
            "record": receipt, "existing": code in receipts}


def fingerprint_for(request, code, unsigned_sha256, build_fingerprint):
    require(re.fullmatch(SHA256, unsigned_sha256 or ""), "invalid unsigned digest")
    require(isinstance(build_fingerprint, str) and re.fullmatch(SHA256, build_fingerprint),
            "invalid build fingerprint")
    return hashlib.sha256(json.dumps(
        {"request": request, "version_code": code, "unsigned_sha256": unsigned_sha256,
         "build_fingerprint": build_fingerprint},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_stage(api, request, code, stage, unsigned_sha256, build_fingerprint, *, before_sign=False,
                 signing_run_id=None):
    baseline, records, claims, _, lifecycle, abandoned, intents = read_registry(
        api, include_lifecycle=True, include_abandoned=True, include_sign_intents=True,
    )
    require_legacy_writer(records)
    require(records.get(code) == request and code == records.current_code
            and code not in claims and code not in abandoned, "invalid lifecycle reservation")
    require(not before_sign or "signed" not in lifecycle.get(code, {}),
            "already signed; recover original artifact without signing")
    record = lifecycle.get(code, {}).get(stage)
    require(record is not None and record[0]["unsigned_sha256"] == unsigned_sha256
            and record[0]["build_fingerprint"] == build_fingerprint
            and record[0]["fingerprint"] == fingerprint_for(request, code, unsigned_sha256, build_fingerprint),
            "missing or mismatched lifecycle evidence")
    if signing_run_id is not None:
        require((code, signing_run_id) in intents, "missing signing intent for this workflow run")
    return record[0]


def authorize_signing(api, request, code, unsigned_sha256, build_fingerprint, run_id):
    verified = verify_stage(api, request, code, "verified", unsigned_sha256, build_fingerprint,
                            before_sign=True)
    intent = sign_intent_record(request, code, run_id, verified["fingerprint"])
    _, records, _, _ = read_registry(api)
    require_legacy_writer(records)
    require(records.get(code) == request and code == records.current_code, "signing reservation changed")
    create_or_confirm(api, records.evidence_key(f"sign-intent-{run_id}", code), request["source_sha"], intent)
    verify_stage(api, request, code, "verified", unsigned_sha256, build_fingerprint,
                 before_sign=True, signing_run_id=run_id)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("operation", choices=[
        "initialize", "reserve", "verify", "verify-rulesets", "configure", "claim-publication", "reconcile-publication", "attest", "verify-attestation", "record-signed", "abandon", "clear-abandoned-code", "recovery-status", "verify-recovered-signed", "verify-recovered-draft", "claim-recovered-publication", "metadata", "verify-ci", "inspect-manual-lifecycle", "release-names",
    ])
    writers = cli.add_mutually_exclusive_group()
    writers.add_argument("--app-writes", action="store_true",
                         help="use the local VPS registry App for tag writes")
    writers.add_argument("--remote-writes", action="store_true",
                         help="authenticate tag writes to the VPS registry with GitHub Actions OIDC")
    cli.add_argument("--ci-source-kind", choices=("pr-head", "merged-main"))
    cli.add_argument("--ci-phase", choices=("reserve", "build"),
                     help="read-only merged-main Pre-release admission checkpoint")
    cli.add_argument("--sign-origin")
    cli.add_argument("--prepared-recovery", action="store_true")
    cli.add_argument("--record-signing-intent", action="store_true")
    cli.add_argument("--require-signing-intent", action="store_true")
    cli.add_argument("--reason", choices=sorted(ABANDON_REASONS))
    cli.add_argument("--historical-max", type=int)
    cli.add_argument("--evidence-sha")
    cli.add_argument("--config", type=Path)
    cli.add_argument("--code", type=int)
    cli.add_argument("--allocation-journal", action="store_true")
    cli.add_argument("--reuse-code", type=int)
    cli.add_argument("--signed-sha256")
    cli.add_argument("--assets-dir", type=Path)
    cli.add_argument("--unsigned-sha256")
    cli.add_argument("--build-fingerprint")
    cli.add_argument("--provenance-sha256")
    args = cli.parse_args()
    try:
        require(not args.prepared_recovery or args.operation in (
            "recovery-status", "verify-recovered-signed", "claim-recovered-publication",
        ), "prepared tag is only accepted for signed recovery")
        require(not args.record_signing_intent or (args.operation == "attest" and args.remote_writes),
                "signing intent requires remote attestation")
        require(not args.require_signing_intent or args.operation == "verify-attestation",
                "signing intent check requires verification")
        require(args.operation != "clear-abandoned-code" or args.app_writes,
                "reuse clearance requires the local registry App writer")
        require(args.allocation_journal == (args.operation == "reserve") and
                (not args.allocation_journal or args.remote_writes),
                "allocation journal requires the remote reservation writer")
        if args.operation == "configure":
            require(args.config is not None, "--config is required")
            configure(args.config, args.code)
            return
        if args.operation == "release-names":
            # One source of the tag and APK name for the trusted workflow; no network.
            version, channel, sequence = (os.environ[k] for k in ("APP_VERSION", "RELEASE_CHANNEL", "TEST_NUMBER"))
            print(release_tag(version, channel, sequence),
                  apk_name({"version": version, "channel": channel, "sequence": sequence}))
            return
        repository = os.environ["GITHUB_REPOSITORY"]
        require(args.ci_source_kind is None or args.operation == "verify-ci", "CI source kind is read-only")
        require(args.ci_phase is None or (args.operation == "verify-ci"
                and args.ci_source_kind == "merged-main"), "CI phase is read-only")
        if args.operation == "inspect-manual-lifecycle":
            require(repository == REPOSITORY and not (args.app_writes or args.remote_writes)
                    and code_ok(args.code), "manual lifecycle inspection requires read-only access and code")
            request = release_identity(*(os.environ[k] for k in (
                "PR_NUMBER", "SOURCE_SHA", "RESERVATION_WORKFLOW_SHA", "APP_VERSION",
                "RELEASE_CHANNEL", "TEST_NUMBER",
            )))
            print(json.dumps(inspect_manual_lifecycle(GitHub(repository).api, request, args.code),
                             sort_keys=True))
            return
        if args.operation == "verify-ci":
            require(repository == REPOSITORY and not (args.app_writes or args.remote_writes),
                    "CI qualification requires read-only repository access")
            request = release_identity(*(os.environ[k] for k in (
                "PR_NUMBER", "SOURCE_SHA", "GITHUB_SHA", "APP_VERSION", "RELEASE_CHANNEL", "TEST_NUMBER",
            )))
            api = GitHub(repository).api
            if args.ci_phase is not None:
                require(request["channel"] == "Pre-release", "manual CI phase requires Pre-release")
                evidence = qualify_release_ci_gate(api, request, phase=args.ci_phase,
                                                   source_kind=args.ci_source_kind, code=args.code)
            elif args.ci_source_kind == "merged-main" and request["channel"] == "Pre-release":
                evidence = qualify_manual_release(api, request)
            else:
                evidence = qualify_release_ci_gate(api, request, phase="build",
                                                   source_kind=args.ci_source_kind)
            print(json.dumps(evidence if evidence is not None else {"verified": True}, sort_keys=True))
            return
        if args.app_writes:
            require(repository == REPOSITORY, "unexpected registry repository")
            from android_release_registry_app import RegistryAppWriter

            api = GitHub(repository, app_writer=RegistryAppWriter(REGISTRY_APP_ID)).api
        elif args.remote_writes:
            require(repository == REPOSITORY, "unexpected registry repository")
            from android_release_registry_remote import RemoteRegistryWriter

            remote_writer = RemoteRegistryWriter(os.environ["ANDROID_RELEASE_REGISTRY_WRITER_URL"])
            api = GitHub(repository, app_writer=remote_writer).api
        else:
            api = GitHub(repository).api
        if args.app_writes or args.operation == "verify-rulesets":
            require(repository == REPOSITORY, "unexpected registry repository")
            verify_registry_rulesets(api, os.environ["ANDROID_RELEASE_RULESET_ID"],
                                     os.environ["ANDROID_RELEASE_CREATION_RULESET_ID"])
            if args.operation == "verify-rulesets":
                print("Registry rulesets verified.")
                return
        else:
            verify_protection(api, os.environ["ANDROID_RELEASE_RULESET_ID"],
                              writing=args.operation == "initialize")
        if args.operation == "initialize":
            initialize(api, args.historical_max, args.evidence_sha or "")
            return
        if args.operation == "metadata":
            require(os.environ["GITHUB_REPOSITORY"] == REPOSITORY, "unexpected metadata repository")
            print(json.dumps(release_metadata(api, args.code), sort_keys=True))
            return
        workflow_key = ("RESERVATION_WORKFLOW_SHA" if args.operation in ("reconcile-publication", "abandon", "clear-abandoned-code", "recovery-status", "verify-recovered-signed", "verify-recovered-draft", "claim-recovered-publication")
                        else "GITHUB_SHA")
        request = release_identity(*(os.environ[key] for key in (
            "PR_NUMBER", "SOURCE_SHA", workflow_key, "APP_VERSION", "RELEASE_CHANNEL", "TEST_NUMBER",
        )))
        reserve = args.operation == "reserve"
        expected = None if reserve else int(os.environ["VERSION_CODE"])
        if args.operation == "reconcile-publication":
            anchor = os.environ.get("GITHUB_SHA") if args.remote_writes else None
            print(json.dumps(reconcile_publication(api, request, expected, recovery_workflow_sha=anchor),
                             sort_keys=True))
            return
        if args.operation == "verify-recovered-draft":
            require(not (args.app_writes or args.remote_writes), "draft verification is read-only")
            print(json.dumps(reconcile_publication(api, request, expected, verify_draft=True), sort_keys=True))
            return
        if args.operation == "abandon":
            print(json.dumps(abandon_release(api, request, expected, args.reason), sort_keys=True))
            return
        if args.operation == "clear-abandoned-code":
            print(json.dumps(clear_abandoned_code(api, request, expected, args.evidence_sha), sort_keys=True))
            return
        if args.operation == "recovery-status":
            print(json.dumps(recovery_status(api, request, expected, prepared=args.prepared_recovery),
                             sort_keys=True))
            return
        if args.operation == "verify-recovered-signed":
            require(args.assets_dir is not None, "recovery directory required")
            print(json.dumps(verify_recovered_signed(api, request, expected, args.assets_dir,
                                                    prepared=args.prepared_recovery), sort_keys=True))
            return
        if args.operation == "claim-recovered-publication" and args.prepared_recovery:
            require(args.remote_writes and args.assets_dir is not None
                    and re.fullmatch(SHA256, args.signed_sha256 or ""), "prepared claim requires remote recovery")
            claim_publication(api, request, expected, args.signed_sha256, args.assets_dir,
                              recovery_workflow_sha=os.environ["GITHUB_SHA"])
            print(expected)
            return
        code = process_release(api, request, reserve=reserve, expected=expected,
                               journal=args.allocation_journal, reuse_code=args.reuse_code)
        if args.operation in ("attest", "verify-attestation", "record-signed"):
            digest = args.unsigned_sha256
            fingerprint = fingerprint_for(request, code, digest, args.build_fingerprint)
            if args.operation == "attest":
                for stage in ("built", "verified"):
                    record_stage(api, request, code, stage, fingerprint=fingerprint,
                                 unsigned_sha256=digest, build_fingerprint=args.build_fingerprint)
                if args.record_signing_intent:
                    authorize_signing(api, request, code, digest, args.build_fingerprint,
                                      os.environ["GITHUB_RUN_ID"])
            else:
                verify_stage(api, request, code, "verified", digest, args.build_fingerprint,
                             before_sign=args.operation == "verify-attestation",
                             signing_run_id=os.environ["GITHUB_RUN_ID"] if args.require_signing_intent else None)
                if args.operation == "record-signed":
                    require(args.sign_origin is not None, "signing origin required")
                    record_stage(api, request, code, "signed", fingerprint=fingerprint,
                                 unsigned_sha256=digest, build_fingerprint=args.build_fingerprint, signed_sha256=args.signed_sha256,
                                 provenance_sha256=args.provenance_sha256,
                                 sign_origin=strict_json(args.sign_origin) if args.sign_origin else None)
            print(fingerprint)
            return
        if args.operation in ("claim-publication", "claim-recovered-publication"):
            require(args.assets_dir is not None and re.fullmatch(SHA256, args.signed_sha256 or ""),
                    "assets directory and valid signed APK digest are required")
            claim_publication(api, request, code, args.signed_sha256, args.assets_dir)
        print(code)
    except (RegistryError, OSError, ValueError, KeyError, TypeError) as error:
        cli.exit(1, f"Android release registry: {error}\n")


if __name__ == "__main__":
    main()
