#!/usr/bin/env python3
"""Read-only inventory of a committed source snapshot, outside the public book."""
import argparse
import ast
import collections
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def inventory(root, revision):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Expected full source commit SHA")
    sha = git(root, "rev-parse", "--verify", revision + "^{commit}").decode().strip()
    if sha != revision:
        raise ValueError("Expected a commit, not a tag or other object")
    entries = []
    for item in git(root, "ls-tree", "-r", "-z", "--full-tree", sha).split(b"\0"):
        if not item:
            continue
        metadata, raw_path = item.split(b"\t", 1)
        mode, kind, oid = metadata.decode("ascii").split()
        entries.append((raw_path.decode("utf-8"), mode, kind, oid))
    paths = [p for p, _, _, _ in entries]
    python_files = [e for e in entries if e[0].endswith(".py") and e[1] in ("100644", "100755")]
    errors = []
    for path, _, _, oid in python_files:
        try:
            # Parse bytes from the committed blob; do not import or execute code.
            ast.parse(git(root, "cat-file", "blob", oid), filename=path)
        except (SyntaxError, UnicodeError) as exc:
            errors.append({"path": path, "kind": type(exc).__name__})
    groups = {
        "root_python": [p for p, _, _, _ in python_files if "/" not in p],
        "tests_python": [p for p, _, _, _ in python_files if p.startswith("tests/")],
        "workflows": [p for p in paths if p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml"))],
        "worker_manifests": [p for p in paths if p.startswith("remote_worker_gui/") and PurePosixPath(p).name in ("Cargo.toml", "tauri.conf.json", "package.json", "build.gradle", "build.gradle.kts")],
        "web": [p for p in paths if p.startswith("web/") and p.endswith((".js", ".css", ".html"))],
        "deployment_templates": [p for p in paths if p.startswith(("caddy/", "deploy/", "systemd/"))],
        "book_markdown": [p for p in paths if p.startswith("docs/book/src/") and p.endswith(".md")],
    }
    # Count metadata only: no literals, configuration values, docstrings,
    # environment contents, private runtime data or arbitrary source excerpts.
    return {
        "source_sha": sha,
        "committer_timestamp": git(root, "show", "-s", "--format=%cI", sha).decode().strip(),
        "tracked_paths": len(paths),
        "python_files": len(python_files),
        "python_parse_errors": errors,
        "gitlinks": sum(kind == "commit" for _, _, kind, _ in entries),
        "suffix_counts": dict(sorted(collections.Counter(PurePosixPath(p).suffix for p in paths).items())),
        "group_counts": {name: len(items) for name, items in groups.items()},
        "groups": groups,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="Full SHA of the committed source snapshot")
    args = parser.parse_args()
    result = inventory(ROOT, args.ref)
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 1 if result["python_parse_errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
