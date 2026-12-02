"""Bounded host dependency preparation for the disposable Rust CI runner."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time

PACKAGES = (
    "libwebkit2gtk-4.1-dev", "libxdo-dev", "libssl-dev",
    "librsvg2-dev", "libayatana-appindicator3-dev",
)
VERSION = re.compile(r"[0-9][A-Za-z0-9.+:~\-]*\Z")
ENV = dict(os.environ, LC_ALL="C", DEBIAN_FRONTEND="noninteractive")
APT_OPTIONS = (
    "-o", "Acquire::Retries=2", "-o", "Acquire::http::Timeout=30",
    "-o", "Acquire::https::Timeout=30", "-o", "DPkg::Lock::Timeout=30",
)


def run(args, *, capture=False, check=True):
    return subprocess.run(args, env=ENV, check=check, text=True,
                          capture_output=capture)


def valid_version(version):
    if not VERSION.fullmatch(version):
        raise ValueError(f"Invalid package version: {version!r}")
    return version


def installed(package):
    result = run(["dpkg-query", "-W", "-f=${Status}\t${Version}\n", package],
                 capture=True, check=False)
    if result.returncode == 1 and not result.stdout.strip() and (
        "no packages found matching" in result.stderr
    ):
        return None
    result.check_returncode()
    status, version = result.stdout.strip().split("\t", 1)
    if status in ("install ok installed", "hold ok installed"):
        return valid_version(version)
    if status in ("deinstall ok config-files", "purge ok not-installed",
                  "unknown ok not-installed"):
        return None
    raise RuntimeError(f"{package}: unsupported dpkg state {status}")


def candidate(package):
    result = run(["apt-cache", "policy", package], capture=True)
    matches = re.findall(r"^\s*Candidate:\s*(\S+)\s*$",
                         result.stdout, flags=re.MULTILINE)
    if len(matches) != 1 or matches[0] == "(none)":
        raise RuntimeError(f"{package}: no unambiguous APT candidate")
    return valid_version(matches[0])


def is_newer(available, current):
    result = run(["dpkg", "--compare-versions", available, "gt", current],
                 check=False)
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0


def plan():
    targets = []
    for package in PACKAGES:
        current, available = installed(package), candidate(package)
        changed = current is None or is_newer(available, current)
        print(f"{package}: installed={current or 'missing'} "
              f"candidate={available} action={'change' if changed else 'keep'}",
              flush=True)
        if changed:
            targets.append(f"{package}={available}")
    return targets


def apt(seconds, *args):
    # The outer GNU timeout bounds slow but continuously progressing transfers.
    # APT's per-request timeout alone cannot bound these.
    run(["sudo", "-n", "timeout", "--kill-after=15s", str(seconds),
         "apt-get", *APT_OPTIONS, *args])


def require_plan(path):
    saved = json.loads(path.read_text())
    actual = plan()
    if saved != actual:
        raise RuntimeError("APT plan changed since planning; refusing stale operation")
    return actual


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("preflight", "update", "plan",
                                          "download", "install", "verify"))
    parser.add_argument("--plan", type=Path, required=True)
    args = parser.parse_args()
    start = time.monotonic()
    try:
        if args.phase == "preflight":
            for package in PACKAGES:
                print(f"{package}: {installed(package) or 'missing'}", flush=True)
        elif args.phase == "update":
            # Never treat a partial/failed refresh as proof of no updates.
            apt(180, "-o", "APT::Update::Error-Mode=any", "update")
        elif args.phase == "plan":
            targets = plan()
            args.plan.write_text(json.dumps(targets) + "\n")
            if targets:
                # Compare recommendations without changing the existing install policy.
                apt(60, "-s", "--no-remove", "install", *targets)
                apt(60, "-s", "--no-remove", "--no-install-recommends",
                    "install", *targets)
        elif args.phase in ("download", "install"):
            targets = require_plan(args.plan)
            if not targets:
                print("No missing packages or newer candidates; skipping", flush=True)
                return
            mode = "--download-only" if args.phase == "download" else "--no-download"
            apt(480 if args.phase == "download" else 240,
                "-y", "--no-remove", mode, "install", *targets)
        elif args.phase == "verify":
            if plan():
                raise RuntimeError("Required packages are missing or still outdated")
            # Full cargo test remains the final link/ABI verification.
            run(["pkg-config", "--exists", "webkit2gtk-4.1", "openssl", "librsvg-2.0"])
    finally:
        print(f"APT_PHASE {args.phase} seconds={time.monotonic()-start:.3f}",
              flush=True)


if __name__ == "__main__":
    main()
