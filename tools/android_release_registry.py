#!/usr/bin/env python3
"""Reserve and verify Android release codes using create-only protected Git refs."""

import argparse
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
SHA = r"[0-9a-f]{40}"
NUMBER = r"[1-9][0-9]{0,8}"
VERSION = r"(?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){2}"


class RegistryError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise RegistryError(message)


class GitHub:
    def __init__(self, repo):
        require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo), "invalid repository")
        self.prefix = f"repos/{repo}/"

    def api(self, route, *, body=None, pages=False):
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


def verify_protection(api, ruleset_id, *, writing):
    require(re.fullmatch(NUMBER, ruleset_id), "configure ANDROID_RELEASE_RULESET_ID")
    rule = api(f"rulesets/{ruleset_id}")
    require(rule.get("id") == int(ruleset_id) and rule.get("target") == "tag"
            and rule.get("enforcement") == "active"
            and rule.get("conditions", {}).get("ref_name") ==
            {"include": [PREFIX + "*"], "exclude": []}
            and {"update", "deletion"} <= {item["type"] for item in rule.get("rules", [])},
            "reservation tag protection is missing or incomplete")
    # GitHub omits bypass actors from the response for readers of a ruleset.
    # Require the administrative view when bootstrapping the registry.
    require(rule.get("bypass_actors", None if writing else []) == [],
            "reservation ruleset must have no bypass actors")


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


def read_registry(api):
    records = {}
    baseline = None
    tags = set()
    claims = {}
    refs = api(f"git/matching-refs/tags/{NAMESPACE}/", pages=True)
    for ref in refs:
        name, obj = ref["ref"], ref["object"]
        require(name.startswith(PREFIX) and obj["type"] == "tag"
                and re.fullmatch(SHA, obj["sha"]), "invalid reservation reference")
        key = name.removeprefix(PREFIX)
        tag = api(f"git/tags/{obj['sha']}")
        record = json.loads(tag["message"])
        target = tag["object"]
        require(tag["tag"] == f"{NAMESPACE}/{key}" and target["type"] == "commit"
                and record["schema"] == 1, "invalid reservation tag object")
        code = record["version_code"]
        require(code_ok(code), "invalid registry code")
        if key == "baseline":
            require(baseline is None and set(record) == {"schema", "version_code", "evidence_sha"}
                    and code >= max(HISTORICAL_CODES.values())
                    and re.fullmatch(SHA, record["evidence_sha"])
                    and target["sha"] == record["evidence_sha"], "invalid historical baseline")
            baseline = code
            continue
        if key == f"publish-{code}":
            require(code not in claims
                    and set(record) == {"schema", "version_code", "release_tag", "signed_sha256"}
                    and re.fullmatch(r"[0-9a-f]{64}", record["signed_sha256"]),
                    "invalid publication claim")
            claims[code] = (record["release_tag"], target["sha"])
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
    require(all(code in records and claim == (records[code]["release_tag"], records[code]["source_sha"])
                for code, claim in claims.items()), "publication claim has no matching reservation")
    return baseline, records, claims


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


def initialize(api, baseline_code, evidence):
    baseline, records, _ = read_registry(api)
    require(baseline is None, "registry already initialized")
    check_release_history(api, records)
    require(code_ok(baseline_code) and baseline_code >= max(HISTORICAL_CODES.values())
            and re.fullmatch(SHA, evidence), "invalid reviewed historical baseline")
    create_record(api, "baseline", evidence,
                  {"schema": 1, "version_code": baseline_code, "evidence_sha": evidence})


def process_release(api, request, *, reserve, expected=None):
    baseline, records, claims = read_registry(api)
    require(baseline is not None, "review and initialize historical baseline first")
    published = check_release_history(api, records)
    require(request["release_tag"] not in published, "release tag already exists")
    high = max(records, default=baseline)
    if reserve and request not in records.values():
        require(all(request["release_tag"] != row["release_tag"] for row in records.values()),
                "release tag already reserved for different inputs")
        require(high < LIMIT, "versionCode limit reached")
        high += 1
        create_record(api, str(high), request["source_sha"],
                      {"schema": 1, "version_code": high, **request})
        _, records, claims = read_registry(api)
    require(records.get(high) == request and high == max(records, default=baseline),
            "release inputs do not match the highest reservation")
    require(high not in claims, "publication already claimed; reconcile the existing operation")
    require(reserve or expected == high, "requested versionCode does not match reservation")
    return high


def configure(path, code):
    require(code_ok(code), "invalid Android versionCode")
    config = json.loads(path.read_text())
    android = config.setdefault("bundle", {}).setdefault("android", {})
    android.update(versionCode=code, autoIncrementVersionCode=False)
    path.write_text(json.dumps(config, indent=2) + "\n")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("operation", choices=["initialize", "reserve", "verify", "configure", "claim-publication"])
    cli.add_argument("--historical-max", type=int)
    cli.add_argument("--evidence-sha")
    cli.add_argument("--config", type=Path)
    cli.add_argument("--code", type=int)
    cli.add_argument("--signed-sha256")
    args = cli.parse_args()
    try:
        if args.operation == "configure":
            require(args.config is not None, "--config is required")
            configure(args.config, args.code)
            return
        api = GitHub(os.environ["GITHUB_REPOSITORY"]).api
        verify_protection(api, os.environ["ANDROID_RELEASE_RULESET_ID"],
                          writing=args.operation == "initialize")
        if args.operation == "initialize":
            initialize(api, args.historical_max, args.evidence_sha or "")
            return
        request = release_identity(*(os.environ[key] for key in (
            "PR_NUMBER", "SOURCE_SHA", "GITHUB_SHA", "APP_VERSION", "RELEASE_CHANNEL",
            "TEST_NUMBER",
        )))
        reserve = args.operation == "reserve"
        expected = None if reserve else int(os.environ["VERSION_CODE"])
        code = process_release(api, request, reserve=reserve, expected=expected)
        if args.operation == "claim-publication":
            require(re.fullmatch(r"[0-9a-f]{64}", args.signed_sha256 or ""),
                    "invalid signed APK digest")
            create_record(api, f"publish-{code}", request["source_sha"], {
                "schema": 1, "version_code": code, "release_tag": request["release_tag"],
                "signed_sha256": args.signed_sha256,
            })
        print(code)
    except (RegistryError, OSError, ValueError, KeyError, TypeError) as error:
        cli.exit(1, f"Android release registry: {error}\n")


if __name__ == "__main__":
    main()
