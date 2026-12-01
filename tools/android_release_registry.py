#!/usr/bin/env python3
"""Reserve and verify Android release codes using create-only protected Git refs."""

import argparse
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

# Exact inputs authorized in issue #513. The assignment is an audit record,
# separate from the reservations that authorize building and signing.
MIGRATION_KEY = "migration-1004"
MIGRATION_CODE = 1004
MIGRATION_SOURCE = "6ae00e8a4068a9f21ae1f0981d6b76e205239b73"
MIGRATION_BASELINE_SOURCE = "56715a4dfa001c0fdd5b3547f9a5a5b85ee5b752"
MIGRATION_CANCELLED_CODE = 1005


def validate_sign_origin(origin):
    require(isinstance(origin, dict) and origin.keys() ==
            {"repository", "run_id", "run_attempt", "job_id", "artifact_id"}
            and origin["repository"] == REPOSITORY
            and all(positive_integer(origin[k]) for k in ("run_id", "run_attempt", "job_id", "artifact_id")),
            "invalid signing origin")
SHA = r"[0-9a-f]{40}"
SHA256 = r"[0-9a-f]{64}"
NUMBER = r"[1-9][0-9]{0,8}"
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


def release_identity(pr, source, workflow, version, channel, sequence):
    require(re.fullmatch(NUMBER, pr), "invalid source PR")
    require(re.fullmatch(SHA, source) and re.fullmatch(SHA, workflow), "invalid SHA")
    require(re.fullmatch(VERSION, version), "invalid application version")
    require(re.fullmatch(r"[1-9][0-9]{0,5}", sequence), "invalid test number")
    if channel == "Pre-release":
        tag = f"worker-v{version}-test.{sequence}"
    elif channel == "Latest":
        require(source == workflow, "Latest requires the workflow's main commit")
        tag = f"worker-v{version}"
    else:
        raise RegistryError("invalid release channel")
    return {"pr": pr, "source_sha": source, "workflow_sha": workflow, "version": version,
            "channel": channel, "sequence": sequence, "release_tag": tag}


def code_ok(code):
    return type(code) is int and 0 < code <= LIMIT


def apk_name(request):
    suffix = f"-test{request['sequence']}" if request["channel"] == "Pre-release" else ""
    return f"ai-chess-arena-worker-v{request['version']}{suffix}-arm64.apk"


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
    require(claim.keys() == fields, "invalid publication claim")


def verify_receipt(receipt, claim, request):
    require(receipt.keys() == {"schema", "version_code", "release_tag", "release_id", "assets"}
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


def migration_record():
    return {"schema": 1, "version_code": MIGRATION_CODE, "source_sha": MIGRATION_SOURCE,
            "baseline_evidence_sha": MIGRATION_BASELINE_SOURCE,
            "cancelled_version_code": MIGRATION_CANCELLED_CODE}


def validate_migration_history(baseline, evidence_sha, records, lifecycle, abandoned):
    previous = release_identity("511", MIGRATION_BASELINE_SOURCE, MIGRATION_BASELINE_SOURCE,
                                "0.1.4", "Latest", "1")
    require(baseline == MIGRATION_CODE and evidence_sha == MIGRATION_BASELINE_SOURCE
            and records.get(MIGRATION_CANCELLED_CODE) == previous
            and abandoned.get(MIGRATION_CANCELLED_CODE, (None,))[0]
            == abandonment_record(previous, MIGRATION_CANCELLED_CODE, "operator-cancelled")
            and MIGRATION_CANCELLED_CODE not in lifecycle,
            "versionCode 1004 migration has no matching historical evidence")


def read_registry(api, *, include_lifecycle=False, include_abandoned=False, include_migration=False,
                  check_pending_migration=False):
    records = {}
    baseline = None
    baseline_evidence = None
    migration = None
    tags = set()
    claims = {}
    receipts = {}
    abandoned = {}
    lifecycle = {}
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
                and type(record["schema"]) is int and record["schema"] in (1, 2),
                "invalid reservation tag object")
        code = record["version_code"]
        require(code_ok(code), "invalid registry code")
        if key == "baseline":
            require(baseline is None and record["schema"] == 1
                    and set(record) == {"schema", "version_code", "evidence_sha"}
                    and code >= max(HISTORICAL_CODES.values())
                    and re.fullmatch(SHA, record["evidence_sha"])
                    and target["sha"] == record["evidence_sha"], "invalid historical baseline")
            baseline = code
            baseline_evidence = record["evidence_sha"]
            continue
        if key == MIGRATION_KEY:
            require(migration is None and record == migration_record()
                    and target["sha"] == MIGRATION_SOURCE, "invalid versionCode 1004 migration")
            migration = record
            continue
        stage = next((stage for stage in STAGES if key == f"{stage}-{code}"), None)
        if stage:
            require(stage not in lifecycle.setdefault(code, {}), "duplicate lifecycle stage")
            lifecycle[code][stage] = (record, target["sha"])
            continue
        if key == f"publish-{code}":
            # A single immutable decision ref arbitrates abandonment vs publication.
            require(code not in claims and code not in abandoned, "duplicate terminal decision")
            if record.get("state") == "ABANDONED":
                abandoned[code] = (record, target["sha"])
            else:
                claims[code] = (record, target["sha"])
            continue
        if key == f"published-{code}":
            require(code not in receipts, "duplicate publication receipt")
            receipts[code] = (record, target["sha"])
            continue
        identity = release_identity(record["pr"], record["source_sha"], record["workflow_sha"],
                                    record["version"], record["channel"], record["sequence"])
        release_tag = identity["release_tag"]
        require(key == str(code) and code not in records and release_tag not in tags
                and release_tag not in HISTORICAL_CODES
                and record == {"schema": 1, "version_code": code, **identity}
                and target["sha"] == identity["source_sha"], "invalid or duplicate reservation")
        records[code] = identity
        tags.add(release_tag)
    require(baseline is not None or not records, "registry has reservations without a baseline")
    if baseline is not None:
        require(sorted(records) == list(range(baseline + 1, baseline + 1 + len(records))),
                "registry history is not contiguous")
    for code, stages in lifecycle.items():
        require(code in records, "lifecycle has no matching reservation")
        previous = None
        for stage in STAGES:
            if stage not in stages:
                previous = None
                continue
            record, sha = stages[stage]
            require(sha == records[code]["source_sha"], "lifecycle source differs")
            validate_stage(record, records[code], code, stage, previous)
            previous = record
    for code, (decision, sha) in abandoned.items():
        require(code in records and sha == records[code]["source_sha"]
                and decision == abandonment_record(records[code], code, decision.get("reason")),
                "invalid abandonment evidence")
    for code, (claim, sha) in claims.items():
        require(code in records and sha == records[code]["source_sha"],
                "publication claim has no matching reservation")
        verify_claim(claim, records[code])
        signed = lifecycle.get(code, {}).get("signed")
        require(signed is not None and claim["schema"] == 2
                and claim["signed_sha256"] == signed[0]["signed_sha256"]
                and claim["assets"]["PROVENANCE.txt"]["sha256"] == signed[0]["provenance_sha256"],
                "publication claim differs from signed lifecycle")
    for code, (receipt, sha) in receipts.items():
        require(code in claims and sha == records[code]["source_sha"],
                "publication receipt has no matching claim")
        verify_receipt(receipt, claims[code][0], records[code])
    require(all(code in abandoned or code in receipts for code in sorted(records)[:-1]),
            "older reservation remains unresolved")
    if migration is not None or check_pending_migration:
        validate_migration_history(baseline, baseline_evidence, records, lifecycle, abandoned)
    result = (baseline, records, claims, receipts)
    if include_lifecycle:
        result = (*result, lifecycle)
    if include_abandoned:
        result = (*result, abandoned)
    if include_migration:
        result = (*result, migration)
    return result


def record_stage(api, request, code, stage, *, fingerprint, unsigned_sha256, build_fingerprint,
                 signed_sha256=None, provenance_sha256=None, sign_origin=None):
    """Append a create-only stage; exact retries are idempotent."""
    require(stage in STAGES, "unknown lifecycle stage")
    baseline, records, claims, _, lifecycle, abandoned = read_registry(api, include_lifecycle=True, include_abandoned=True)
    require(baseline is not None and records.get(code) == request
            and code == max(records, default=baseline), "lifecycle reservation is not current")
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
        create_or_confirm(api, f"{stage}-{code}", request["source_sha"], record)
    # A concurrent terminal decision must not authorize further work.
    _, current, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require(code == max(current) and code not in claims and code not in abandoned,
            "lifecycle reservation became inactive")
    return record


def check_release_history(api, records):
    allowed = set(HISTORICAL_CODES) | {entry["release_tag"] for entry in records.values()}
    refs = api("git/matching-refs/tags/worker-", pages=True)
    tags = {ref["ref"].removeprefix("refs/tags/") for ref in refs}
    releases = {entry["tag_name"] for entry in api("releases?per_page=100", pages=True)}
    worker = tags | {tag for tag in releases if tag.startswith("worker-")}
    require(worker <= allowed, "unaccounted Worker tag or release")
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
    require(records.get(code) == request and baseline is not None, "abandonment reservation differs")
    decision = abandonment_record(request, code, reason)
    require(code not in claims, "publication already claimed; reconcile instead")
    require(request["release_tag"] not in check_release_history(api, records),
            "release tag already exists; reconcile instead")
    if code in abandoned:
        require(abandoned[code][0] == decision, "immutable abandonment evidence changed")
        return decision
    create_or_confirm(api, f"publish-{code}", request["source_sha"], decision)
    _, _, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require(code not in claims and abandoned.get(code, (None,))[0] == decision,
            "abandonment decision not confirmed")
    return decision


def verify_test_ci(api, request):
    """Require successful runs and actual jobs for the exact authorized source."""
    source = request["source_sha"]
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


def initialize(api, baseline_code, evidence):
    baseline, records, _, _ = read_registry(api)
    require(baseline is None, "registry already initialized")
    check_release_history(api, records)
    require(code_ok(baseline_code) and baseline_code >= max(HISTORICAL_CODES.values())
            and re.fullmatch(SHA, evidence), "invalid reviewed historical baseline")
    create_record(api, "baseline", evidence,
                  {"schema": 1, "version_code": baseline_code, "evidence_sha": evidence})


def assign_migration_1004(api):
    """Record the exact administrative assignment without granting release authority."""
    _, records, _, _, existing = read_registry(api, include_migration=True, check_pending_migration=True)
    if existing is not None:
        return existing
    require(set(records) == {MIGRATION_CANCELLED_CODE},
            "newer reservation prevents versionCode 1004 migration")
    previous = records[MIGRATION_CANCELLED_CODE]
    require(previous["release_tag"] not in check_release_history(api, records),
            "existing release prevents versionCode 1004 migration")
    record = migration_record()
    create_or_confirm(api, MIGRATION_KEY, MIGRATION_SOURCE, record)
    require(read_registry(api, include_migration=True)[-1] == record,
            "versionCode 1004 migration not confirmed")
    return record


def process_release(api, request, *, reserve, expected=None):
    baseline, records, claims, receipts, abandoned = read_registry(api, include_abandoned=True)
    require(baseline is not None, "review and initialize historical baseline first")
    published = check_release_history(api, records)
    require(request["release_tag"] not in published, "release tag already exists")
    high = max(records, default=baseline)
    if reserve:
        verify_test_ci(api, request)
    if reserve and request not in records.values():
        require(not (set(claims) - set(receipts)),
                "unreconciled publication blocks new reservation")
        require(all(request["release_tag"] != row["release_tag"] for row in records.values()),
                "release tag already reserved for different inputs")
        require(high == baseline or high in abandoned or high in receipts,
                "active reservation must be recovered or abandoned first")
        require(high < LIMIT, "versionCode limit reached")
        high += 1
        create_or_confirm(api, str(high), request["source_sha"],
                      {"schema": 1, "version_code": high, **request})
        _, records, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require(records.get(high) == request and high == max(records, default=baseline),
            "release inputs do not match the highest reservation")
    require(high not in abandoned, "release is abandoned")
    require(high not in claims, "publication already claimed; reconcile the existing operation")
    require(reserve or expected == high, "requested versionCode does not match reservation")
    return high


def claim_publication(api, request, code, signed_sha256, directory):
    assets = {}
    for name in expected_names(request):
        path = directory / name
        require(path.is_file() and not path.is_symlink(), "missing or unsafe release file")
        with path.open("rb") as stream:
            assets[name] = {"size": path.stat().st_size,
                            "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    claim = {"schema": 2, "version_code": code, "release_tag": request["release_tag"],
             "signed_sha256": signed_sha256, "assets": assets}
    verify_claim(claim, request)
    baseline, records, claims, _, lifecycle, abandoned = read_registry(api, include_lifecycle=True, include_abandoned=True)
    require(records.get(code) == request and code == max(records, default=baseline),
            "publication reservation differs or is not current")
    require(code not in abandoned, "release is abandoned")
    require(code not in claims, "publication already claimed; reconcile instead")
    require(request["release_tag"] not in check_release_history(api, records), "release tag already exists")
    signed = lifecycle.get(code, {}).get("signed")
    require(signed is not None and signed[0]["signed_sha256"] == signed_sha256
            and signed[0]["provenance_sha256"] == assets["PROVENANCE.txt"]["sha256"],
            "publication claim differs from signed lifecycle")
    # Do NOT treat a lost/duplicate claim response as authority to publish again.
    create_record(api, f"publish-{code}", request["source_sha"], claim)
    _, current, claims, _, abandoned = read_registry(api, include_abandoned=True)
    require(code == max(current) and code not in abandoned and claims.get(code, (None,))[0] == claim,
            "publication decision not confirmed")


def reconcile_publication(api, request, code, *, read_only=False):
    _, records, claims, receipts = read_registry(api)
    require(records.get(code) == request, "release inputs do not match reservation")
    require(code in claims and claims[code][0]["schema"] == 2,
            "publication claim with complete asset evidence is required")
    claim = claims[code][0]
    tag = request["release_tag"]
    ref = api(f"git/ref/tags/{tag}")
    require(ref["ref"] == f"refs/tags/{tag}", "release tag identity differs")
    target = ref["object"]
    if target["type"] == "tag":
        tag_object = api(f"git/tags/{target['sha']}")
        require(tag_object["tag"] == tag, "annotated release tag identity differs")
        target = tag_object["object"]
    require(target["type"] == "commit" and target["sha"] == request["source_sha"],
            "release tag does not point to the reserved source")
    release = api(f"releases/tags/{tag}")
    release_id = release["id"]
    require(positive_integer(release_id) and release["tag_name"] == tag
            and release["draft"] is False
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
    verify_receipt(receipt, claim, request)
    if code in receipts:
        require(receipts[code][0] == receipt, "published release or asset IDs changed")
    else:
        require(not read_only, "published receipt required")
        create_record(api, f"published-{code}", request["source_sha"], receipt)
    return receipt


def release_operation_id(request, code):
    return hashlib.sha256(json.dumps(
        {"repository": REPOSITORY, "version_code": code, "request": request},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def release_metadata(api, code):
    """Read-only projection of an immutable receipt plus live GitHub release."""
    baseline, records, claims, receipts, lifecycle = read_registry(api, include_lifecycle=True)
    require(code_ok(code) and code in records and code in receipts, "published receipt required")
    check_release_history(api, records)
    request = records[code]
    signed = lifecycle[code]["signed"][0]
    origin = signed.get("sign_origin")
    validate_sign_origin(origin)
    receipt = reconcile_publication(api, request, code, read_only=True)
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
    if row["channel"] == "Pre-release":
        match = re.fullmatch(r"worker-v" + re.escape(version) + r"-test\.([1-9][0-9]{0,5})", row["release_tag"])
        require(match is not None, "invalid pre-release tag")
        expected = f"ai-chess-arena-worker-v{version}-test{match[1]}-arm64.apk"
    else:
        require(row["channel"] == "Latest" and row["release_tag"] == f"worker-v{version}"
                and row["source_sha"] == row["workflow_sha"], "invalid latest identity")
        expected = f"ai-chess-arena-worker-v{version}-arm64.apk"
    require(row["asset_name"] == expected, "invalid APK asset name")
    request = release_identity(str(row["source_pr"]), row["source_sha"], row["workflow_sha"],
                               version, row["channel"], str(row["sequence"]))
    require(row["release_tag"] == request["release_tag"] and
            row["release_operation_id"] == release_operation_id(request, row["version_code"]),
            "release operation identity differs")
    return row


def recovery_status(api, request, code):
    baseline, records, claims, receipts, lifecycle, abandoned = read_registry(
        api, include_lifecycle=True, include_abandoned=True)
    require(records.get(code) == request, "recovery reservation differs")
    if code in abandoned:
        require(request["release_tag"] not in check_release_history(api, records),
                "abandoned release unexpectedly exists")
        return {"state": "ABANDONED", "action": "none"}
    if code in receipts:
        return {"state": "PUBLISHED", "action": "reconcile-only"}
    if code in claims:
        return {"state": "PUBLICATION_CLAIMED", "action": "reconcile-only"}
    require(request["release_tag"] not in check_release_history(api, records),
            "unclaimed release exists")
    require(code == max(records, default=baseline), "recovery reservation is not current")
    stages = lifecycle.get(code, {})
    last = next((stage for stage in reversed(STAGES) if stage in stages), None)
    return {"state": last.upper() if last else "RESERVED",
            "action": "recover-original-signed-artifact" if last == "signed" else "exact-retry",
            "evidence": stages[last][0] if last else None}


def verify_recovered_signed(api, request, code, directory):
    """Only original pinned bytes may resume a SIGNED operation."""
    status = recovery_status(api, request, code)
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


def fingerprint_for(request, code, unsigned_sha256, build_fingerprint):
    require(re.fullmatch(SHA256, unsigned_sha256 or ""), "invalid unsigned digest")
    require(isinstance(build_fingerprint, str) and re.fullmatch(SHA256, build_fingerprint),
            "invalid build fingerprint")
    return hashlib.sha256(json.dumps(
        {"request": request, "version_code": code, "unsigned_sha256": unsigned_sha256,
         "build_fingerprint": build_fingerprint},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_stage(api, request, code, stage, unsigned_sha256, build_fingerprint, *, before_sign=False):
    baseline, records, claims, _, lifecycle, abandoned = read_registry(api, include_lifecycle=True, include_abandoned=True)
    require(records.get(code) == request and code == max(records, default=baseline)
            and code not in claims and code not in abandoned, "invalid lifecycle reservation")
    require(not before_sign or "signed" not in lifecycle.get(code, {}),
            "already signed; recover original artifact without signing")
    record = lifecycle.get(code, {}).get(stage)
    require(record is not None and record[0]["unsigned_sha256"] == unsigned_sha256
            and record[0]["build_fingerprint"] == build_fingerprint
            and record[0]["fingerprint"] == fingerprint_for(request, code, unsigned_sha256, build_fingerprint),
            "missing or mismatched lifecycle evidence")
    return record[0]


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("operation", choices=[
        "initialize", "assign-migration-1004", "migration-status", "reserve", "verify", "verify-rulesets", "configure", "claim-publication", "reconcile-publication", "attest", "verify-attestation", "record-signed", "abandon", "recovery-status", "verify-recovered-signed", "claim-recovered-publication", "metadata",
    ])
    writers = cli.add_mutually_exclusive_group()
    writers.add_argument("--app-writes", action="store_true",
                         help="use the local VPS registry App for tag writes")
    writers.add_argument("--remote-writes", action="store_true",
                         help="authenticate tag writes to the VPS registry with GitHub Actions OIDC")
    cli.add_argument("--sign-origin")
    cli.add_argument("--reason", choices=sorted(ABANDON_REASONS))
    cli.add_argument("--historical-max", type=int)
    cli.add_argument("--evidence-sha")
    cli.add_argument("--config", type=Path)
    cli.add_argument("--code", type=int)
    cli.add_argument("--signed-sha256")
    cli.add_argument("--assets-dir", type=Path)
    cli.add_argument("--unsigned-sha256")
    cli.add_argument("--build-fingerprint")
    cli.add_argument("--provenance-sha256")
    args = cli.parse_args()
    try:
        if args.operation == "configure":
            require(args.config is not None, "--config is required")
            configure(args.config, args.code)
            return
        repository = os.environ["GITHUB_REPOSITORY"]
        if args.operation == "assign-migration-1004":
            require(args.app_writes, "migration requires the local registry App writer")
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
        if args.operation in ("assign-migration-1004", "migration-status"):
            require(repository == REPOSITORY, "unexpected registry repository")
            if args.operation == "assign-migration-1004":
                result = assign_migration_1004(api)
            else:
                result = read_registry(api, include_migration=True)[-1]
            print(json.dumps(result, sort_keys=True))
            return
        if args.operation == "metadata":
            require(os.environ["GITHUB_REPOSITORY"] == REPOSITORY, "unexpected metadata repository")
            print(json.dumps(release_metadata(api, args.code), sort_keys=True))
            return
        workflow_key = ("RESERVATION_WORKFLOW_SHA" if args.operation in ("reconcile-publication", "abandon", "recovery-status", "verify-recovered-signed", "claim-recovered-publication")
                        else "GITHUB_SHA")
        request = release_identity(*(os.environ[key] for key in (
            "PR_NUMBER", "SOURCE_SHA", workflow_key, "APP_VERSION", "RELEASE_CHANNEL", "TEST_NUMBER",
        )))
        reserve = args.operation == "reserve"
        expected = None if reserve else int(os.environ["VERSION_CODE"])
        if args.operation == "reconcile-publication":
            print(json.dumps(reconcile_publication(api, request, expected), sort_keys=True))
            return
        if args.operation == "abandon":
            print(json.dumps(abandon_release(api, request, expected, args.reason), sort_keys=True))
            return
        if args.operation == "recovery-status":
            print(json.dumps(recovery_status(api, request, expected), sort_keys=True))
            return
        if args.operation == "verify-recovered-signed":
            require(args.assets_dir is not None, "recovery directory required")
            print(json.dumps(verify_recovered_signed(api, request, expected, args.assets_dir), sort_keys=True))
            return
        code = process_release(api, request, reserve=reserve, expected=expected)
        if args.operation in ("attest", "verify-attestation", "record-signed"):
            digest = args.unsigned_sha256
            fingerprint = fingerprint_for(request, code, digest, args.build_fingerprint)
            if args.operation == "attest":
                for stage in ("built", "verified"):
                    record_stage(api, request, code, stage, fingerprint=fingerprint,
                                 unsigned_sha256=digest, build_fingerprint=args.build_fingerprint)
            else:
                verify_stage(api, request, code, "verified", digest, args.build_fingerprint,
                             before_sign=args.operation == "verify-attestation")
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
