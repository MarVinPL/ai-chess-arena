"""Read-only GitHub Actions cache inventory and conservative cleanup plan."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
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
            endpoint += "?" + urlencode(params)
        try:
            result = subprocess.run(
                ["gh", "api", "--method", "GET", endpoint],
                capture_output=True, text=True, timeout=30, check=True,
            )
            return json.loads(result.stdout)
        except (subprocess.SubprocessError, ValueError, OSError) as exc:
            # Do not echo credentials or untrusted response bodies.
            raise AuditError("GitHub GET failed: " + path) from exc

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
    # Conservative global guard: even an unrelated active run may write cache.
    # This includes the maintenance workflow itself if invoked on Actions.
    active = []
    for status in ("queued", "in_progress", "requested", "waiting", "pending"):
        data = api.get("actions/runs", status=status, per_page=1)
        count = data["total_count"]
        if type(count) is not int or count < 0:
            raise AuditError("Invalid run count")
        if count:
            active.append(status)
    if signature(inventory(api)) != signature(entries):
        raise AuditError("Cache inventory changed; retry audit")
    for number, state in states.items():
        pr = api.get("pulls/" + str(number))
        if pr.get("number") != number or pr.get("state") != state:
            raise AuditError("PR state changed; retry audit")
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
            "active_run_statuses": active,
            "blocked": ["deletion not implemented", "administrative limit unverified"]
                       + (["active workflow runs"] if active else [])
                       + (["usage discrepancy"] if not consistent else [])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--planning-limit-gib", type=float)
    parser.add_argument("--summary")
    args = parser.parse_args()
    try:
        result = report(GitHub(args.repo), args.planning_limit_gib)
        if args.summary:
            with open(args.summary, "a", encoding="utf-8") as file:
                file.write("## Cache inventory (dry-run only)\n\n")
                file.write(f"Entries: {result['count']}; bytes: {result['bytes']}; "
                           f"level: {result['level']} (planning limit only).\n\n")
                file.write(f"Candidates: {len(result['candidates'])}; "
                           f"bytes: {result['candidate_bytes']}; deleted: 0.\n\n")
                file.write("Usage consistent: " + str(result["usage_consistent"]) + "\n\n")
                file.write("Blocked: " + "; ".join(result["blocked"]) + "\n")
        print(json.dumps(result, ensure_ascii=True, indent=2))
    except (AuditError, KeyError, TypeError, ValueError, OSError) as exc:
        print("Audit failed; no deletion performed: " + type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
