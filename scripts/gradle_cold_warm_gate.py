"""Producer-side admission for one explicitly approved Gradle cache proof.

The repository-wide inventory and active-run readers belong to #578.
No fallback quota, write transport, deletion or credential discovery here.
"""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys

BUDGET = 1_000_000_000
TARGET = 7 * 1024**3
FREE = 10_000_000_000  # conservative decimal planning ceiling
BRANCH = "feat/issue-508-ci-toolchain"
WORKFLOW = ".github/workflows/gradle-dependencies-warmup.yml"
REPO = "MarVinPL/ai-chess-arena"
SHA = re.compile(r"[0-9a-f]{40}\Z")
KEY = re.compile(r"arena-gradle-modules-v3-Linux-X64-[0-9a-f]{64}\Z")


class Refused(RuntimeError):
    pass


def identity(env):
    sha = env.get("GITHUB_SHA", "")
    run = env.get("GITHUB_RUN_ID", "")
    if (env.get("GITHUB_REPOSITORY") != REPO or
        env.get("GITHUB_EVENT_NAME") != "workflow_dispatch" or
        env.get("GITHUB_REF") != "refs/heads/" + BRANCH or
        env.get("GITHUB_RUN_ATTEMPT") != "1" or
        not SHA.fullmatch(sha) or env.get("EXPECTED_SHA") != sha or
        not re.fullmatch(r"[1-9][0-9]{0,19}", run)):
        raise Refused("wrong approved run identity")
    return sha, int(run)


def proof_key(canonical, sha, run):
    if not KEY.fullmatch(canonical) or not SHA.fullmatch(sha) or type(run) is not int or run <= 0:
        raise Refused("invalid proof key inputs")
    return f"arena-gradle-proof-v1-{sha}-{run}-{canonical.rsplit('-', 1)[1]}"


def cache_bound(root):
    """Conservative upper estimate for GNU tar/zstd of only modules-2.

    Count logical bytes (not disk blocks), headers, pathname metadata and
    generous compression overhead. Reject links, specials and oversized paths.
    This is not a server-enforced quota or an atomic storage reservation.
    """
    if root.is_symlink() or not root.is_dir() or any(p.is_symlink() for p in root.parents):
        raise Refused("missing or linked modules-2")
    size = 10240
    count = 0
    stack = [root]
    while stack:
        p = stack.pop()
        info = p.lstat()
        if len(os.fsencode(str(p))) > 4096:
            raise Refused("oversized cache path")
        count += 1
        size += 16384
        if stat.S_ISDIR(info.st_mode):
            stack.extend(p.iterdir())
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            size += ((info.st_size + 511) // 512) * 512
        else:
            raise Refused("linked or special cache entry")
        if size * 2 > BUDGET:
            raise Refused("cache archive estimate exceeds 1 GB")
    return size * 2, count


def admit(controller, api, env, requested=BUDGET):
    """Double-sample shared inventory/usage and possible writers, fail closed."""
    sha, own = identity(env)
    if type(requested) is not int or not 0 <= requested <= BUDGET:
        raise Refused("invalid producer budget")
    def sample():
        quota = api.get("actions/cache/storage-limit").get("max_cache_size_gb")
        if type(quota) is not int or quota <= 0:
            raise Refused("administrative limit unavailable")
        current = api.get(f"actions/runs/{own}")
        if (current.get("id"), current.get("path"), current.get("event"),
            current.get("head_branch"), current.get("head_sha"), current.get("status"),
            current.get("run_attempt")) != (
                own, WORKFLOW, "workflow_dispatch", BRANCH, sha, "in_progress", 1):
            raise Refused("API run identity not verified")
        active = controller.active_runs(api)
        if own not in active or set(active) - {own}:
            raise Refused("other possible cache writers or missing own run")
        entries = controller.inventory(api)
        usage = api.get("actions/cache/usage")
        total = sum(e["size_in_bytes"] for e in entries)
        n, used = usage.get("active_caches_count"), usage.get("active_caches_size_in_bytes")
        if type(n) is not int or type(used) is not int or n != len(entries) or used != total:
            raise Refused("inventory/usage disagreement")
        ceiling = min(quota * 1_000_000_000, FREE, TARGET)
        if total + requested > ceiling:
            raise Refused("insufficient free budget")
        return (quota, controller.signature(entries), total, ceiling)
    a, b = sample(), sample()
    if a != b:
        raise Refused("cache inventory or quota changed")
    return {"used_bytes": a[2], "ceiling_bytes": a[3], "reserved_estimate_bytes": requested,
            "inventory": [list(row) for row in a[1]]}


def checked_proof(snapshot, key, bound):
    """Require one exact branch-scoped cache, not a prefix or main match."""
    if type(bound) is not int or not 0 < bound <= BUDGET:
        raise Refused("invalid recorded archive bound")
    rows = [r for r in snapshot["inventory"] if r[2] == key]
    if (len(rows) != 1 or rows[0][1] != "refs/heads/" + BRANCH or
        type(rows[0][4]) is not int or not 0 < rows[0][4] <= bound):
        raise Refused("exact saved proof missing, ambiguous or exceeds budget")
    return rows[0]


def verify_saved(before, after, key, bound):
    added = checked_proof(after, key, bound)
    if any(row[2] == key for row in before["inventory"]):
        raise Refused("proof key already existed before save")
    if [r for r in after["inventory"] if r[0] != added[0]] != before["inventory"]:
        raise Refused("unexpected concurrent inventory change during save")
    if after["used_bytes"] - before["used_bytes"] != added[4]:
        raise Refused("unexpected usage delta")
    return added[4]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("preflight", "presave", "postsave", "restore", "key"))
    parser.add_argument("--canonical")
    parser.add_argument("--bound", type=int)
    args = parser.parse_args()
    try:
        sha, run = identity(os.environ)
        if args.phase == "key":
            key = proof_key(args.canonical or "", sha, run)
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                print("key=" + key, file=f)
            return 0
        # #578 is deliberately not copied into this PR. Missing shared
        # controller or insufficient existing read permissions => no work.
        import github_cache_maintenance as controller
        api = controller.GitHub(REPO)
        if args.phase == "preflight":
            snapshot = admit(controller, api, os.environ)
        else:
            key = proof_key(args.canonical or "", sha, run)
            receipt = Path(os.environ["RUNNER_TEMP"]) / "arena-gradle-proof-presave.json"
            if args.phase == "presave":
                root = Path.home() / ".gradle/caches/modules-2"
                requested, count = cache_bound(root)
                # Recheck full proposed budget, even if the estimate is smaller.
                snapshot = admit(controller, api, os.environ)
                if any(row[2] == key for row in snapshot["inventory"]):
                    raise Refused("proof key already exists")
                with receipt.open("x", encoding="utf-8") as f:
                    json.dump({"key": key, "bound": requested, "snapshot": snapshot}, f)
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                    print("bound=" + str(requested), file=f)
                print(json.dumps({"archive_estimate_bytes": requested, "entries": count}))
            elif args.phase == "postsave":
                previous = json.loads(receipt.read_text(encoding="utf-8"))
                if previous["key"] != key:
                    raise Refused("pre-save receipt mismatch")
                snapshot = admit(controller, api, os.environ, 0)
                actual = verify_saved(previous["snapshot"], snapshot, key, previous["bound"])
                print(json.dumps({"proof_saved_bytes": actual}))
            else:
                snapshot = admit(controller, api, os.environ, 0)
                print(json.dumps({"proof_restore_bytes": checked_proof(snapshot, key, args.bound)[4]}))
        # Do not publish arbitrary inventory metadata into workflow commands.
        print(json.dumps({k: v for k, v in snapshot.items() if k != "inventory"}, sort_keys=True))
    except Exception as exc:
        # Never echo API response bodies, tokens, filesystem names or commands.
        print("Gradle proof refused: " + type(exc).__name__ +
              (": " + str(exc) if isinstance(exc, Refused) else ""), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
