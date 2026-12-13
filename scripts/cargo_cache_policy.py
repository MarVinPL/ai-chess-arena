#!/usr/bin/env python3
"""Offline policy and resolved identity collector for Worker Cargo caches.

No network, cache API, budget controller or secret input. Release trust and
budget decisions must come from independently qualified callers. The workflow
CLI deliberately has no way to grant those permissions while #578 is on HOLD.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

if __package__:
    from .cargo_cache_key import fingerprint
else:
    from cargo_cache_key import fingerprint

PIN = "d1527c8f67ef9af357290475d4af4b0fab8f12e0"
WORKER_DOMAINS = frozenset({
    "android-pr", "android-main", "windows-pr", "windows-main",
    "rust-tests-pr", "rust-tests-main",
    "trusted-release-prerelease", "trusted-release-latest",
})
RELEASE_DOMAINS = frozenset({
    "trusted-release-prerelease", "trusted-release-latest",
})
SAVE_DOMAINS = frozenset({"windows-main", "trusted-release-latest", "rust-tests-main"})
SCOPE_REQUIRED_DOMAINS = RELEASE_DOMAINS | {"android-main", "windows-main", "rust-tests-main"}
SAFE_CARGO_ENV = frozenset({
    "CARGO_HOME", "CARGO_INCREMENTAL", "CARGO_BUILD_JOBS", "CARGO_PROFILE_TEST_DEBUG",
    "CARGO_TERM_COLOR", "CARGO_NET_RETRY", "CARGO_TERM_PROGRESS_WHEN",
    "CARGO_TERM_PROGRESS_WIDTH",
})
RUST_OVERRIDES = frozenset({
    "RUSTFLAGS", "RUSTDOCFLAGS", "RUSTC", "RUSTDOC",
    "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER",
})
GITHUB_API_URL = "https://api.github.com"
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
WINDOWS_CACHE_BUDGET_BYTES = 8_000_000_000


def valid_sha(value):
    return (isinstance(value, str)
            and re.fullmatch(r"[0-9a-f]{40}", value) is not None
            and value != "0" * 40)


def worker_domain(platform, event, ref):
    """Do not infer trust from a main ref alone or from arbitrary events."""
    if platform not in ("android", "windows", "rust-tests") or not isinstance(ref, str):
        raise ValueError("Unsupported Worker platform")
    if (event == "push" or (platform == "rust-tests" and event == "workflow_dispatch")) and ref == "refs/heads/main":
        return platform + "-main"
    if event == "pull_request" and re.fullmatch(r"refs/pull/[1-9][0-9]*/merge", ref):
        return platform + "-pr"
    raise ValueError("Unsupported Worker event/ref")


def release_domain(channel, *, event, ref, source_sha, workflow_sha,
                   exact_pr_source_verified, merged_main_source_verified):
    """Classify already verified provenance, not caller-supplied trust labels.

    The release workflow's existing protected preflight is responsible for
    verifying PR identity and merge state. This function performs no API calls.
    """
    if (event != "workflow_dispatch" or ref != "refs/heads/main"
            or not valid_sha(source_sha) or not valid_sha(workflow_sha)):
        raise ValueError("Unsupported release context")
    if (channel == "Pre-release" and exact_pr_source_verified is True
            and merged_main_source_verified is False):
        return "trusted-release-prerelease"
    if (channel == "Latest" and merged_main_source_verified is True
            and exact_pr_source_verified is False and source_sha == workflow_sha):
        return "trusted-release-latest"
    raise ValueError("Unverified release source")


def decide(identity, *, source_verified=False, cache_scope_verified=False,
           budget_allows_save=False):
    """Return policy; boolean approvals are independent, never inferred.

    Scope evidence is mandatory for release/trusted-main restore and every write. Budget
    approval is an input from the future #578/#579 controller, not computed here.
    Rust test writes require the same independent approvals.
    """
    keys = fingerprint(identity)
    if identity["domain"].startswith("rust-tests-") and (
            identity["os"] != "linux" or identity["arch"] != "x86_64"
            or identity["target"] != "x86_64-unknown-linux-gnu"
            or identity["profile"] != "test" or any(v is not None for v in identity["native"].values())):
        return {"domain": identity["domain"], "prefix": "", "restore": False, "save": False}
    domain = identity["domain"]
    restore = (identity["action_sha"] == PIN and domain in WORKER_DOMAINS
               and source_verified is True
               and (domain not in SCOPE_REQUIRED_DOMAINS or cache_scope_verified is True))
    save = (restore and domain in SAVE_DOMAINS
            and cache_scope_verified is True and budget_allows_save is True)
    return {
        "domain": domain,
        "prefix": keys["restore_prefix"].removesuffix("-") if restore else "",
        "restore": restore,
        "save": save,
    }


def digest_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing or unsupported identity file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def config_digest(workspace, env):
    """Qualify the current no-custom-config Worker contract.

    Unknown configuration is not silently ignored or hashed with credentials.
    Until a safe config collector is reviewed, its presence disables caching.
    Cargo.toml and explicit incremental/job configuration are non-secret inputs.
    """
    if env.get("CARGO_INCREMENTAL") != "0":
        raise ValueError("Incremental must be disabled")
    if any((name.startswith("CARGO_") and name not in SAFE_CARGO_ENV)
           or name in RUST_OVERRIDES for name in env):
        raise ValueError("Unqualified Cargo configuration override")
    jobs = env.get("CARGO_BUILD_JOBS")
    if jobs is not None and not re.fullmatch(r"[1-9][0-9]{0,3}", jobs):
        raise ValueError("Invalid Cargo build jobs")
    cargo_home = Path(env.get("CARGO_HOME", str(Path.home() / ".cargo")))
    if not cargo_home.is_absolute():
        raise ValueError("Relative Cargo home")
    configs = {cargo_home / name for name in ("config", "config.toml")}
    for ancestor in (workspace, *workspace.parents):
        configs.update(ancestor / ".cargo" / name
                       for name in ("config", "config.toml"))
    if any(p.exists() or p.is_symlink() for p in configs):
        raise ValueError("Unqualified Cargo config file")
    debug = env.get("CARGO_PROFILE_TEST_DEBUG")
    if debug not in (None, "0"):
        raise ValueError("Unqualified test debug setting")
    record = {
        "schema": "arena-worker-cargo-config-v1",
        "manifest_sha256": digest_file(workspace / "Cargo.toml"),
        "cargo_config": "absent",
        "incremental": "0",
        "build_jobs": jobs,
    }
    if debug is not None:
        record["test_debug"] = debug
    encoded = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def run_command(args, cwd):
    return subprocess.check_output(
        args, cwd=cwd, text=True, encoding="utf-8",
        stderr=subprocess.DEVNULL, timeout=10,
    ).strip()


def tool_identity(output):
    fields = {}
    for line in output.splitlines():
        key, sep, value = line.partition(": ")
        if sep and key in ("release", "commit-hash", "host"):
            if key in fields:
                raise ValueError("Duplicate toolchain field")
            fields[key] = value
    if set(fields) != {"release", "commit-hash", "host"}:
        raise ValueError("Incomplete toolchain identity")
    return {"version": fields["release"], "commit": fields["commit-hash"]}, fields["host"]


def android_native(workspace, env, run):
    ndk = Path(env.get("NDK_HOME", ""))
    if not ndk.is_absolute():
        raise ValueError("Missing NDK home")
    props = ndk / "source.properties"
    if not props.is_file() or props.is_symlink():
        raise ValueError("Missing NDK version metadata")
    versions = re.findall(r"^Pkg\.Revision\s*=\s*([^\s]+)\s*$",
                          props.read_text(encoding="utf-8"), re.MULTILINE)
    if versions != ["27.2.12479018"]:
        raise ValueError("Unqualified NDK revision")
    if not (ndk / "build/cmake/android.toolchain.cmake").is_file():
        raise ValueError("Missing NDK toolchain")
    cmake = run(["cmake", "--version"], workspace).splitlines()
    if not cmake or not cmake[0].startswith("cmake version "):
        raise ValueError("Missing CMake version")
    return {
        "ndk": versions[0], "cmake": cmake[0].removeprefix("cmake version "),
        "ninja": run(["ninja", "--version"], workspace),
    }


def windows_main_scope_verified(env):
    repo = env.get("GITHUB_REPOSITORY", "")
    ref_name = env.get("GITHUB_REF_NAME")
    return (
        env.get("GITHUB_EVENT_NAME") == "push"
        and env.get("GITHUB_REF") == "refs/heads/main"
        and ref_name in (None, "main")
        and isinstance(repo, str)
        and REPO_PATTERN.fullmatch(repo) is not None
    )


def check_github_cache_budget(env, *, max_bytes=WINDOWS_CACHE_BUDGET_BYTES,
                              urlopen=urllib.request.urlopen):
    """Fail-closed read-only check of repository GitHub Actions cache usage."""
    token = env.get("GITHUB_TOKEN", "")
    repo = env.get("GITHUB_REPOSITORY", "")
    if (not isinstance(token, str) or not token.strip()
            or not isinstance(repo, str) or REPO_PATTERN.fullmatch(repo) is None):
        return False
    request = urllib.request.Request(
        f"{GITHUB_API_URL}/repos/{repo}/actions/cache/usage",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token.strip()}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-chess-arena-cargo-cache-policy",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=5) as response:
            if getattr(response, "status", 200) != 200:
                return False
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    used = payload.get("active_caches_size_in_bytes") if isinstance(payload, dict) else None
    return isinstance(used, int) and not isinstance(used, bool) and 0 <= used <= max_bytes


def collect_worker(platform, root, env, run=run_command,
                   budget_checker=check_github_cache_budget):
    root = Path(root).resolve()
    workspace = root / "remote_worker_gui/src-tauri"
    domain = worker_domain(platform, env.get("GITHUB_EVENT_NAME", ""),
                           env.get("GITHUB_REF", ""))
    sha = env.get("GITHUB_SHA")
    if not valid_sha(sha) or run(["git", "rev-parse", "HEAD"], root) != sha:
        raise ValueError("Unverified checkout")
    expected_os = "Windows" if platform == "windows" else "Linux"
    if env.get("RUNNER_OS") != expected_os or env.get("RUNNER_ARCH") != "X64":
        raise ValueError("Unqualified runner")
    rustc, host = tool_identity(run(["rustc", "-vV"], workspace))
    cargo, cargo_host = tool_identity(run(["cargo", "-vV"], workspace))
    expected_host = ("x86_64-unknown-linux-gnu" if platform != "windows"
                     else "x86_64-pc-windows-msvc")
    if host != expected_host or cargo_host != host:
        raise ValueError("Unqualified toolchain host")
    if platform == "rust-tests" and env.get("CARGO_PROFILE_TEST_DEBUG") != "0":
        raise ValueError("Test debug must be disabled")
    identity = {
        "action_sha": PIN, "domain": domain,
        "os": expected_os.lower(), "arch": "x86_64",
        "rustc": rustc, "cargo": cargo,
        "target": "aarch64-linux-android" if platform == "android" else host,
        "profile": {"android": "dev", "windows": "release", "rust-tests": "test"}[platform],
        "lock_sha256": digest_file(workspace / "Cargo.lock"),
        "config_sha256": config_digest(workspace, env),
        "native": (android_native(workspace, env, run) if platform == "android"
                   else {"ndk": None, "cmake": None, "ninja": None}),
    }
    if domain == "windows-main":
        scope_verified = windows_main_scope_verified(env)
        budget_ok = bool(scope_verified and budget_checker(env))
        return decide(identity, source_verified=True,
                      cache_scope_verified=scope_verified,
                      budget_allows_save=budget_ok)
    if domain == "windows-pr":
        result = decide(identity, source_verified=True)
        if result["restore"]:
            main_decision = decide(dict(identity, domain="windows-main"),
                                   source_verified=True, cache_scope_verified=True)
            result["prefix"] = main_decision["prefix"]
        return result
    # Android and rust-tests main remain cold until their cache scopes are qualified.
    return decide(identity, source_verified=True)


def workflow_outputs(platform, root, env, run=run_command,
                     budget_checker=check_github_cache_budget):
    try:
        return collect_worker(platform, root, env, run, budget_checker=budget_checker)
    except (ValueError, OSError, UnicodeError, subprocess.SubprocessError):
        return {"domain": "", "prefix": "", "restore": False, "save": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("android", "windows", "rust-tests"))
    args = parser.parse_args()
    outputs = workflow_outputs(args.platform, Path.cwd(), os.environ)
    if not outputs["restore"]:
        print("Cargo cache skipped: identity or policy not qualified.")
    else:
        print("Cargo cache domain:", outputs["domain"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        for name in ("prefix", "restore", "save"):
            value = outputs[name]
            print(f"{name}={str(value).lower() if isinstance(value, bool) else value}", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
