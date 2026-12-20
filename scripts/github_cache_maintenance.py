"""GitHub Actions cache inventory, conservative cleanup plan and opt-in deletion.

Deletion removes only planned candidates (caches of closed pull requests) and
only when no other workflow run could be writing caches.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
from urllib.parse import urlencode

GIB = 1024 ** 3
PR_REF = re.compile(r"refs/pull/([1-9][0-9]*)/merge\Z")


class AuditError(RuntimeError):
    pass


class GitHub:
    def __init__(self, repo):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise AuditError("Invalid repository")
        self.base = "repos/" + repo

    def get(self, path, **params):
        endpoint = self.base + "/" + path
        if params:
            endpoint += ("&" if "?" in endpoint else "?") + urlencode(params)
        try:
            result = subprocess.run(
                ["gh", "api", "--method", "GET", "--hostname", "github.com", endpoint],
                capture_output=True, text=True, timeout=30, check=True,
            )
            return json.loads(result.stdout)
        except (subprocess.SubprocessError, ValueError, OSError) as exc:
            # Do not echo credentials or untrusted response bodies.
            raise AuditError("GitHub GET failed: " + path) from exc

    def delete(self, path):
        if not re.fullmatch(r"actions/caches/[1-9][0-9]*", path):
            raise AuditError("Refusing unexpected DELETE path")
        try:
            subprocess.run(
                ["gh", "api", "--method", "DELETE", "--hostname", "github.com",
                 self.base + "/" + path],
                capture_output=True, text=True, timeout=30, check=True,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise AuditError("GitHub DELETE failed: " + path) from exc

    def pages(self, path, field):
        rows = []
        expected = None
        for page in range(1, 1001):
            data = self.get(path, per_page=100, page=page)
            total = data["total_count"]
            batch = data[field]
            if type(total) is not int or total < 0 or not isinstance(batch, list):
                raise AuditError("Invalid pagination")
            if expected is None:
                expected = total
            if total != expected or len(batch) > 100:
                raise AuditError("Inventory changed during pagination")
            rows.extend(batch)
            if len(rows) == expected:
                if len({x["id"] for x in rows}) != len(rows):
                    raise AuditError("Duplicate IDs during pagination")
                return rows
            if not batch or len(rows) > expected:
                raise AuditError("Incomplete pagination")
        raise AuditError("Pagination bound exceeded")


def inventory(api):
    entries = api.pages("actions/caches", "actions_caches")
    for x in entries:
        if (type(x["id"]) is not int or x["id"] <= 0
                or type(x["size_in_bytes"]) is not int or x["size_in_bytes"] < 0
                or any(not isinstance(x[k], str) or not x[k]
                       for k in ("ref", "key", "version", "last_accessed_at"))):
            raise AuditError("Invalid cache metadata")
        stamp = datetime.fromisoformat(x["last_accessed_at"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise AuditError("Missing timestamp timezone")
    return sorted(entries, key=lambda x: x["id"])


def signature(entries):
    return [(x["id"], x["ref"], x["key"], x["version"], x["size_in_bytes"])
            for x in entries]


def family(key):
    for prefix, name in (
        ("v0-rust", "rust"), ("rust-host-debs", "apt"),
        ("setup-python", "pip"), ("node-cache", "npm"),
        ("setup-java", "gradle-wrapper"), ("arena-gradle", "gradle-modules"),
        ("action-source", "action-source"),
    ):
        if key.startswith(prefix):
            return name
    return "other"


def active_runs(api):
    runs = {}
    for status in ("queued", "in_progress", "requested", "waiting", "pending"):
        for run in api.pages("actions/runs?status=" + status, "workflow_runs"):
            if type(run["id"]) is not int or run["id"] <= 0:
                raise AuditError("Invalid run ID")
            runs[run["id"]] = run
    return runs


def report(api, limit_gib=None):
    if limit_gib is not None and not 0 < limit_gib <= 10:
        raise AuditError("Planning limit must be within free budget")
    entries = inventory(api)
    total = sum(x["size_in_bytes"] for x in entries)
    usage = api.get("actions/cache/usage")
    if any(type(usage[k]) is not int or usage[k] < 0 for k in
           ("active_caches_count", "active_caches_size_in_bytes")):
        raise AuditError("Invalid usage metadata")
    families = defaultdict(lambda: {"count": 0, "bytes": 0})
    duplicates = defaultdict(list)
    refs = defaultdict(lambda: {"count": 0, "bytes": 0})
    states = {}
    candidates = []
    protected = []
    now = datetime.now(timezone.utc)
    for x in entries:
        for bucket in (families[family(x["key"])], refs[x["ref"]]):
            bucket["count"] += 1
            bucket["bytes"] += x["size_in_bytes"]
        duplicates[(x["key"], x["version"])].append(x["id"])
        m = PR_REF.fullmatch(x["ref"])
        item = {k: x[k] for k in ("id", "ref", "key", "version", "size_in_bytes",
                                   "last_accessed_at")}
        item["age_days"] = max(0, (now - datetime.fromisoformat(
            x["last_accessed_at"].replace("Z", "+00:00"))).days)
        if m:
            number = int(m[1])
            if number not in states:
                pr = api.get("pulls/" + str(number))
                if pr.get("number") != number or pr.get("state") not in ("open", "closed"):
                    raise AuditError("Unverified PR state")
                states[number] = pr["state"]
            if states[number] == "closed":
                item["reason"] = "closed PR; dry-run only"
                candidates.append(item)
                continue
        item["reason"] = "protected reference"
        protected.append(item)
    # Treat every other active run as a possible writer, regardless of workflow name.
    # Exclude only the current, verified manual maintenance run.
    def writers():
        runs = active_runs(api)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            own = os.environ.get("GITHUB_RUN_ID", "")
            if not own.isdecimal():
                raise AuditError("Missing current run identity")
            own_id = int(own)
            current = api.get("actions/runs/" + own)
            if (current.get("id") != own_id
                    or current.get("path") != ".github/workflows/github-cache-maintenance.yml"
                    or current.get("event") != "workflow_dispatch"
                    or current.get("head_branch") != "main"
                    or current.get("head_sha") != os.environ.get("GITHUB_SHA")
                    or current.get("status") != "in_progress"):
                raise AuditError("Unverified maintenance run identity")
            runs.pop(own_id, None)
        return sorted(runs)

    active_before = writers()
    if signature(inventory(api)) != signature(entries):
        raise AuditError("Cache inventory changed; retry audit")
    for number, state in states.items():
        pr = api.get("pulls/" + str(number))
        if pr.get("number") != number or pr.get("state") != state:
            raise AuditError("PR state changed; retry audit")
    active = sorted(set(active_before) | set(writers()))
    # No deletion path exists in this revision.
    consistent = (usage["active_caches_count"] == len(entries)
                  and usage["active_caches_size_in_bytes"] == total)
    budget = min(limit_gib or 10, 10)
    fraction = total / (budget * GIB)
    level = ("critical" if fraction >= .9 else "high" if fraction >= .8
             else "warning" if fraction >= .7 else "normal")
    return {"mode": "dry-run", "deletion_enabled": False,
            "count": len(entries), "bytes": total, "usage": usage,
            "usage_consistent": consistent, "planning_limit_gib": budget,
            "administrative_limit_verified": False, "level": level,
            "families": dict(families), "refs": dict(refs),
            "potential_duplicate_ids": [v for v in duplicates.values() if len(v) > 1],
            "candidates": candidates, "protected": protected,
            "candidate_bytes": sum(x["size_in_bytes"] for x in candidates),
            "possible_writer_run_ids": active,
            "blocked": ["deletion not implemented", "administrative limit unverified"]
                       + (["active workflow runs"] if active else [])
                       + (["usage discrepancy"] if not consistent else [])}


def delete_candidates(api, result):
    """Delete planned candidates; refuse when any safety signal is open."""
    blockers = [b for b in result["blocked"]
                if b not in ("deletion not implemented", "administrative limit unverified")]
    if blockers:
        raise AuditError("Deletion blocked: " + "; ".join(blockers))
    deleted = freed = 0
    for item in result["candidates"]:
        if not PR_REF.fullmatch(item["ref"]):
            raise AuditError("Refusing non-PR candidate")
        api.delete("actions/caches/" + str(item["id"]))
        deleted += 1
        freed += item["size_in_bytes"]
    return {"deleted": deleted, "freed_bytes": freed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--planning-limit-gib", type=float)
    parser.add_argument("--summary")
    parser.add_argument("--delete", action="store_true",
                        help="delete caches of closed pull requests after the audit")
    args = parser.parse_args()
    try:
        api = GitHub(args.repo)
        result = report(api, args.planning_limit_gib)
        if args.delete:
            result["deletion"] = delete_candidates(api, result)
        if args.summary:
            with open(args.summary, "a", encoding="utf-8") as file:
                file.write("## Cache inventory (dry-run only)\n\n")
                file.write(f"Entries: {result['count']}; bytes: {result['bytes']}; "
                           f"level: {result['level']} (planning limit only).\n\n")
                file.write(f"Candidates: {len(result['candidates'])}; "
                           f"bytes: {result['candidate_bytes']}; deleted: 0.\n\n")
                file.write("Usage consistent: " + str(result["usage_consistent"]) + "\n\n")
                file.write("Blocked: " + "; ".join(result["blocked"]) + "\n")
                if "deletion" in result:
                    d = result["deletion"]
                    file.write(f"\n## Deletion\n\nDeleted: {d['deleted']}; "
                               f"freed bytes: {d['freed_bytes']} "
                               f"({d['freed_bytes'] / 1024 ** 2:.1f} MiB).\n")
        print(json.dumps(result, ensure_ascii=True))
    except (AuditError, KeyError, TypeError, ValueError, OSError) as exc:
        print("Audit or deletion failed; stopped: " + type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
