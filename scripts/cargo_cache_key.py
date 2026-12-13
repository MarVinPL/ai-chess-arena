#!/usr/bin/env python3
"""Offline Cargo cache identity contract v1; no cache or workflow side effects.

Inputs are explicit, non-secret identities supplied by a future trusted caller.
Tool versions are resolved versions, never channel aliases. Native applicability
outside Android is declared by the caller; this helper does not discover tools
or establish trust in a caller's domain.
"""
import hashlib
import json
import re
import sys

NAMESPACE = "arena-cargo-v1"
DOMAINS = frozenset({"android-pr", "android-main", "windows-pr", "windows-main",
                     "rust-tests-pr", "rust-tests-main",
                     "trusted-release-prerelease", "trusted-release-latest"})
FIELDS = frozenset({"action_sha", "domain", "os", "arch", "rustc", "cargo",
                    "target", "profile", "lock_sha256", "config_sha256", "native"})
NATIVE_TOOLS = frozenset({"ndk", "cmake", "ninja"})


def _match(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _version(value):
    return _match(value, r"[0-9]+(?:\.[0-9]+){1,3}(?:[-+][A-Za-z0-9.-]+)?")


def _digest(value):
    return _match(value, r"[0-9a-f]{64}")


def fingerprint(inputs):
    """Return exact key and safe prefix; no broader fallback is returned."""
    if not isinstance(inputs, dict) or set(inputs) != FIELDS:
        raise ValueError("Invalid input fields")
    if not _match(inputs["action_sha"], r"[0-9a-f]{40}") or inputs["action_sha"] == "0" * 40:
        raise ValueError("Invalid action SHA")
    if not isinstance(inputs["domain"], str) or inputs["domain"] not in DOMAINS:
        raise ValueError("Invalid domain")
    if not isinstance(inputs["os"], str) or inputs["os"] not in {"linux", "windows", "macos"}:
        raise ValueError("Invalid OS")
    if not isinstance(inputs["arch"], str) or inputs["arch"] not in {"x86_64", "aarch64", "x86", "arm"}:
        raise ValueError("Invalid architecture")
    # Include exact version and compiler commit, not a mutable channel.
    for name in ("rustc", "cargo"):
        identity = inputs[name]
        if (not isinstance(identity, dict) or set(identity) != {"version", "commit"}
                or not _version(identity["version"])
                or not _match(identity["commit"], r"[0-9a-f]{40}")
                or identity["commit"] == "0" * 40):
            raise ValueError("Invalid toolchain identity")
    if not _match(inputs["target"], r"[a-z0-9_]+(?:-[a-z0-9_]+){1,5}"):
        raise ValueError("Invalid target")
    if not _match(inputs["profile"], r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}"):
        raise ValueError("Invalid profile")
    if not all(_digest(inputs[name]) for name in ("lock_sha256", "config_sha256")):
        raise ValueError("Invalid Cargo digest")
    native = inputs["native"]
    if not isinstance(native, dict) or set(native) != NATIVE_TOOLS:
        raise ValueError("Missing native applicability declaration")
    for name, value in native.items():
        if value is not None and not _version(value):
            raise ValueError("Invalid native tool version")
        if "android" in inputs["target"] and value is None:
            raise ValueError("Missing Android native tool")
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256((NAMESPACE + "\0" + encoded).encode("ascii")).hexdigest()
    prefix = f"{NAMESPACE}-{digest}-"
    return {"fingerprint": digest, "key": prefix + "exact", "restore_prefix": prefix}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate input field")
        result[key] = value
    return result


def main():
    try:
        inputs = json.load(sys.stdin, object_pairs_hook=_unique_pairs)
        print(json.dumps(fingerprint(inputs), sort_keys=True))
    except (ValueError, TypeError):
        print("Invalid Cargo cache identity", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
