"""HostedDiskAdmissionV1 / C6. Read-only until an image profile is approved.

Never infer reclaimable bytes from vendor disk sizes. A qualified profile must
be committed and separately reviewed before any real setup/build is admitted.
No image directories are removed by this version.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

RESERVE = 10_000_000_000
BOOTSTRAP = 16_000_000_000
SNAPSHOT = 1_000_000_000
REPOSITORY = "MarVinPL/ai-chess-arena"
REF = "refs/heads/feat/issue-508-ci-toolchain"
WORKFLOW_REF = REPOSITORY + "/.github/workflows/gradle-dependencies-warmup.yml@" + REF
MODES = ("synthetic", "configure", "cold-warm")
# Exact image version and measured peak bytes/inodes per role are required.
# Do not populate from dispatch inputs, environment overrides or a presumed
# 14 GB image specification.
# #631 owner acceptance 21.12.2026 ("Zatwierdz profil"), evidence: PR #825,
# run 50781316716 attempt 1, ImageVersion 20261129.29.1, report SHA-256
# 06846802556d3ac2ef3cecc733083ef8249f9b1831f789aee2b95e140cc76449.
# Measured staging peak 4797505536 B / 57643 inodes inside the enforced pool;
# the bound is the physically enforced pool A=6000000000 B / J=65000 inodes.
# Only SDK/NDK staging phases are qualified. configure/cold/snapshot/warm have
# no measured bound, so profile_bounds() still refuses those modes as
# incomplete (CAPACITY_HOLD).
QUALIFIED_PROFILES = {
    "20261129.29.1": {
        "setup": {"sdk": (6_000_000_000, 65_000)},
        "bootstrap": {"sdk": (6_000_000_000, 65_000)},
    },
}
CANDIDATES = ("/usr/share/dotnet", "/usr/local/.ghcup", "/usr/share/swift",
              "/usr/local/julia")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def verify_context(env, sha, machine):
    for key, value in {
        "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        "ACTIONS_CACHE_MODE": "none", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_REF": REF, "GITHUB_WORKFLOW_REF": WORKFLOW_REF,
        "ImageOS": "ubuntu24",
    }.items():
        require(env.get(key) == value, "unqualified " + key)
    require(machine == "x86_64", "wrong architecture")
    require(env.get("ARENA_HOSTED_MODE") in MODES, "unqualified hosted mode")
    require(re.fullmatch(r"[0-9a-f]{40}", sha or "") is not None and
            all(env.get(k) == sha for k in ("EXPECTED_SHA", "GITHUB_SHA", "GITHUB_WORKFLOW_SHA")),
            "unqualified checkout/workflow SHA")
    require(re.fullmatch(r"[1-9][0-9]*", env.get("GITHUB_RUN_ID", "")) is not None,
            "missing run identity")
    require(re.fullmatch(r"[A-Za-z0-9._-]{1,100}", env.get("ImageVersion", "")) is not None,
            "missing runner image version")


def safe_directory(value):
    p = Path(value)
    require(p.is_absolute() and p == p.resolve(strict=True) and p.is_dir(),
            "noncanonical or missing resource directory")
    return p


def mounts():
    result = []
    with open("/proc/self/mountinfo", encoding="utf-8") as stream:
        for line in stream:
            fields = line.split()
            require(len(fields) >= 10 and "-" in fields, "unknown mountinfo")
            def decode(value):
                return re.sub(re.escape(chr(92)) + r"([0-7]{3})", lambda m: chr(int(m[1], 8)), value)
            result.append((fields[0], fields[2], decode(fields[3]), Path(decode(fields[4]))))
    require(bool(result), "missing mount identity")
    return result


def measure(path):
    p = safe_directory(path)
    st = p.stat()
    v = os.statvfs(p)
    require(v.f_frsize > 0 and v.f_blocks > 0 and v.f_files > 0,
            "unknown filesystem capacity")
    candidates = [m for m in mounts() if p == m[3] or m[3] in p.parents]
    require(bool(candidates), "missing mountpoint")
    mount_id, dev, root, point = max(candidates, key=lambda m: len(m[3].parts))
    require(dev == f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}", "mount/device mismatch")
    return {"device": st.st_dev, "bytes": v.f_bavail * v.f_frsize,
            "inodes": v.f_favail, "block_bytes": v.f_frsize, "path": str(p), "mount_id": mount_id,
            "mountpoint": str(point), "mount_root": root}


def resource_rows(env):
    return {role: measure(env[key]) for role, key in {
        "workspace": "GITHUB_WORKSPACE", "temp": "RUNNER_TEMP",
        "sdk": "ANDROID_HOME", "toolcache": "RUNNER_TOOL_CACHE",
        "home": "HOME",
    }.items()}


def admit(rows, bounds=None, *, bootstrap=False):
    """Sum concurrent role allocations per device; never count free space twice."""
    bounds = {} if bounds is None else bounds
    require(set(bounds) <= set(rows), "unknown allocation role")
    devices = {}
    for role, row in rows.items():
        b, i = bounds.get(role, (0, 0))
        require(type(b) is int and type(i) is int and b >= 0 and i >= 0,
                "invalid allocation bound")
        group = devices.setdefault(row["device"], {"free": row["bytes"],
            "inodes": row["inodes"], "bytes_needed": 0, "inodes_needed": 0,
            "minimum": RESERVE})
        group["free"] = min(group["free"], row["bytes"])
        group["inodes"] = min(group["inodes"], row["inodes"])
        group["bytes_needed"] += b
        group["inodes_needed"] += i
        if bootstrap and role in ("sdk", "temp"):
            group["minimum"] = BOOTSTRAP
    for group in devices.values():
        require(group["free"] >= max(group["minimum"], RESERVE + group["bytes_needed"]),
                "insufficient bytes for reserve/phase")
        require(group["inodes"] > group["inodes_needed"], "insufficient free inodes")
    return devices


def profile_bounds(env, phase):
    require(env["ARENA_HOSTED_MODE"] != "synthetic", "synthetic cannot allocate toolchain")
    profile = QUALIFIED_PROFILES.get(env["ImageVersion"])
    require(profile is not None, "CAPACITY_HOLD: no approved image/peak profile")
    required = {"setup", "bootstrap", "configure"} if env["ARENA_HOSTED_MODE"] == "configure" else {
        "setup", "bootstrap", "cold", "snapshot", "warm"}
    require(required <= set(profile), "CAPACITY_HOLD: incomplete phase profile")
    bounds = profile.get(phase)
    require(isinstance(bounds, dict) and bounds, "CAPACITY_HOLD: missing phase bound")
    return bounds


def candidate_plan(env, rows):
    """Report only, no estimated reclaim credit or traversal of image trees."""
    protected = [Path(row["path"]) for row in rows.values()]
    report = []
    for value in CANDIDATES:
        p = Path(value)
        item = {"path": value, "decision": "HOLD", "reclaim_credit": 0}
        try:
            actual = safe_directory(p)
            require(not any(actual == q or actual in q.parents or q in actual.parents
                            for q in protected), "overlap with protected resource")
            item["device"] = actual.stat().st_dev
            item["reason"] = "requires exact image, ownership, mount and dependency qualification"
        except (OSError, ValueError):
            item["reason"] = "absent, linked, noncanonical or protected"
        report.append(item)
    return report


def snapshot_bound(cold, warm):
    # Existing logical budget remains authoritative; this adds allocation/inode
    # headroom before transfer. No copies and no remote cache.
    from gradle_local_snapshot import inventory
    before = inventory(cold)
    require(2 * before["bytes"] <= SNAPSHOT, "combined snapshot exceeds budget")
    require(warm.is_dir() and not any(warm.iterdir()), "warm home must be empty")
    v = os.statvfs(warm)
    require(v.f_frsize > 0, "unknown snapshot block size")
    dirs = {parent for name in before["files"] for parent in Path(name).parents}
    # Conservative block rounding for files and directories; not a hard quota.
    allocation = sum(((entry["size"] + v.f_frsize - 1) // v.f_frsize) * v.f_frsize
                     for entry in before["files"].values()) + len(dirs) * v.f_frsize
    require(v.f_bavail * v.f_frsize >= RESERVE + allocation, "snapshot disk headroom")
    require(v.f_favail > len(dirs) + len(before["files"]), "snapshot inode headroom")
    return {"logical_bytes": 2 * before["bytes"], "copy_allocation_bound": allocation}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("inventory", "setup", "bootstrap", "configure",
                                        "cold", "snapshot", "warm", "checkpoint", "final"))
    parser.add_argument("--cold", type=Path)
    parser.add_argument("--warm", type=Path)
    args = parser.parse_args()
    env = os.environ
    sha = subprocess.check_output(["git", "-C", env["GITHUB_WORKSPACE"], "rev-parse", "HEAD"],
                                  text=True, timeout=10).strip()
    verify_context(env, sha, platform.machine())
    rows = resource_rows(env)
    report = {"contract": "HostedDiskAdmissionV1", "phase": args.phase,
              "sha": sha, "image": env["ImageVersion"], "mode": env["ARENA_HOSTED_MODE"],
              "run_id": env["GITHUB_RUN_ID"], "attempt": 1, "resources": rows}
    print(json.dumps(report, sort_keys=True), flush=True)
    if args.phase == "inventory":
        if env["ARENA_HOSTED_MODE"] == "synthetic":
            # Isolated invocation imports only adjacent, reviewed source.
            sys.dont_write_bytecode = True
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import hosted_synthetic_inventory as synthetic
            import native_android_toolchain as native
            result, stable = synthetic.synthetic_report(env, sha, rows, sys.modules[__name__], native)
            for line in synthetic.report_lines(result):
                print(line, flush=True)
            require(stable, "synthetic observation drift or reserve refusal")
        else:
            admit(rows)
            print(json.dumps({"candidates": candidate_plan(env, rows), "reclaim": "HOLD"},
                             sort_keys=True))
    elif args.phase in ("setup", "configure", "cold", "warm"):
        if args.phase in ("cold", "warm"):
            require(env["ARENA_HOSTED_MODE"] == "cold-warm", "build mode required")
        if args.phase == "configure":
            require(env["ARENA_HOSTED_MODE"] == "configure", "configure mode required")
        admit(rows, profile_bounds(env, args.phase))
    elif args.phase == "bootstrap":
        admit(rows, profile_bounds(env, "bootstrap"), bootstrap=True)
    elif args.phase == "snapshot":
        require(env["ARENA_HOSTED_MODE"] == "cold-warm", "build mode required")
        require(args.cold is not None and args.warm is not None, "missing snapshot homes")
        for path in (args.cold, args.warm):
            require(safe_directory(path).is_relative_to(safe_directory(env["RUNNER_TEMP"])),
                    "snapshot home outside runner temp")
        # Isolated invocation: import only adjacent, reviewed source.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        print(json.dumps(snapshot_bound(args.cold, args.warm), sort_keys=True))
        admit(rows, profile_bounds(env, "snapshot"))
    else:
        admit(rows)
    print("HOSTED_DISK_CHECK_PASS", args.phase)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        print("HOSTED_DISK_REFUSED:", exc, file=sys.stderr)
        raise SystemExit(1)
