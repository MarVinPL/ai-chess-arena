"""Canonical, fail-closed evidence for Android release build inputs.

This is an input fingerprint, not an authorization or proof of a trusted build.
Runtime provenance and APK digests are bound separately by the release lifecycle.
"""
import hashlib
import json
import re
import subprocess
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
PACKAGE = "pl.marvin.aichessarena.worker"
TOOLCHAIN = frozenset({"sdk", "ndk", "build_tools", "java", "node", "npm",
                       "rustc", "cargo", "gradle", "tauri", "cmake", "ninja"})
FILE_GROUPS = frozenset({"effective_config", "generated_manifest",
                         "generated_gradle", "dependency_resolution",
                         "workflow", "generator", "native_sources"})


class FingerprintError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise FingerprintError(message)


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def valid_hex(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def file_digest(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), "missing or unsafe input file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def source_snapshot(root, expected_sha):
    """Record actual checkout tree and recursively verify initialized gitlinks."""
    root = Path(root)
    require(valid_hex(expected_sha, SHA), "invalid source SHA")
    require(git(root, "rev-parse", "HEAD").decode().strip() == expected_sha,
            "checkout SHA differs")
    require(not git(root, "status", "--porcelain", "--untracked-files=all"),
            "source checkout is dirty")
    tree = git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    require(valid_hex(tree, SHA), "invalid source tree")
    links = {}
    for raw in git(root, "submodule", "status", "--recursive").decode().splitlines():
        require(raw.startswith(" "), "uninitialized or changed gitlink")
        sha, path, *_ = raw[1:].split()
        require(valid_hex(sha, SHA) and path not in links, "invalid gitlink")
        child = root / path
        require(not git(child, "status", "--porcelain", "--untracked-files=all"),
                "dirty submodule")
        links[path] = sha
    return {"sha": expected_sha, "tree": tree, "gitlinks": links}


def build_fingerprint(evidence):
    """Validate a complete evidence record before computing its canonical digest."""
    require(isinstance(evidence, dict) and set(evidence) == {
        "schema", "source", "workflow_sha", "version_code", "version_name",
        "package", "abi", "mode", "toolchain", "files"
    }, "incomplete build evidence")
    require(type(evidence["schema"]) is int and evidence["schema"] == 1, "invalid schema")
    source = evidence["source"]
    require(isinstance(source, dict) and set(source) == {"sha", "tree", "gitlinks"},
            "invalid source evidence")
    require(all(valid_hex(x, SHA) for x in (source["sha"], source["tree"],
                                          evidence["workflow_sha"])), "invalid commit evidence")
    links = source["gitlinks"]
    require(isinstance(links, dict) and all(
        isinstance(k, str) and k and valid_hex(v, SHA) for k, v in links.items()),
        "invalid gitlinks")
    code = evidence["version_code"]
    require(type(code) is int and 0 < code <= 999999999, "invalid versionCode")
    require(isinstance(evidence["version_name"], str) and
            re.fullmatch(r"(?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){2}",
                         evidence["version_name"]), "invalid versionName")
    require((evidence["package"], evidence["abi"], evidence["mode"]) ==
            (PACKAGE, "arm64-v8a", "debug"), "unexpected build identity")
    tools = evidence["toolchain"]
    require(isinstance(tools, dict) and set(tools) == TOOLCHAIN, "incomplete toolchain")
    require(all(isinstance(v, str) and v.strip() and
                v.strip().lower() not in {"unknown", "latest", "stable", "none", "n/a"}
                for v in tools.values()), "unknown toolchain input")
    files = evidence["files"]
    require(isinstance(files, dict) and set(files) == FILE_GROUPS, "incomplete file evidence")
    for group in files.values():
        require(isinstance(group, dict) and bool(group) and all(
            isinstance(k, str) and k and valid_hex(v, DIGEST) for k, v in group.items()),
            "invalid file evidence")
    return canonical_digest(evidence)
