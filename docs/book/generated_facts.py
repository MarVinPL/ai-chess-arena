#!/usr/bin/env python3
"""Check or propose only explicitly allowed generated documentation fragments."""
import argparse
import ast
import difflib
import json
from pathlib import Path
import re
import sys
import tomllib

import contracts
import worker_facts

ROOT = Path(__file__).resolve().parents[2]


def positive_literal(source, name):
    values = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            values.append(ast.literal_eval(node.value))
    if len(values) != 1 or type(values[0]) is not int or values[0] <= 0:
        raise ValueError(f"{name} must be a single positive integer literal")
    return values[0]


def marked(name, content):
    return f"<!-- BEGIN generated: {name} -->\n\n{content}\n\n<!-- END generated: {name} -->"


def replace_fragment(text, name, expected):
    start = f"<!-- BEGIN generated: {name} -->"
    end = f"<!-- END generated: {name} -->"
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) >= text.index(end):
        raise ValueError(f"Missing, duplicate or reversed markers: {name}")
    a, b = text.index(start), text.index(end) + len(end)
    if "<!-- BEGIN generated:" in text[a + len(start):b] or "<!-- END generated:" in text[a:b - len(end)]:
        raise ValueError(f"Nested markers: {name}")
    return text[:a] + expected + text[b:]


def safe_version(value):
    # No arbitrary manifest content or markup can enter a generated block.
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-[0-9A-Za-z.-]{1,40})?(?:\+[0-9A-Za-z.-]{1,40})?", value):
        raise ValueError("Unsupported manifest version format")
    return value


def read_text(root, path):
    return (root / path).read_text(encoding="utf-8")


def proposals(root):
    read = lambda path: read_text(root, path)
    schema = positive_literal(read("tournament_checkpoint.py"), "SCHEMA_VERSION")
    worker = "remote_worker_gui/"
    versions = (
        ("package.json", json.loads(read(worker + "package.json"))["version"]),
        ("Cargo.toml", tomllib.loads(read(worker + "src-tauri/Cargo.toml"))["package"]["version"]),
        ("tauri.conf.json", json.loads(read(worker + "src-tauri/tauri.conf.json"))["version"]),
    )
    table = "| Manifest | Wersja w kodzie |\n| --- | --- |\n" + "\n".join(
        f"| {name} | {safe_version(value)} |" for name, value in versions
    )
    specs = (
        ("api.md", "remote-worker-message-limit", contracts.fragment(read("remote_worker_protocol.py"))),
        ("architektura.md", "checkpoint-schema", marked("checkpoint-schema", f"Wersja schematu checkpointu w kodzie: **{schema}**.")),
        ("workery.md", "worker-manifest-versions", marked("worker-manifest-versions", table)),
        ("workery-platformy.md", "worker-ci-gates", marked("worker-ci-gates", worker_facts.fragment(read(worker_facts.WORKFLOW), read(worker_facts.NATIVE)))),
    )
    changes = {}
    for chapter, name, expected in specs:
        path = "docs/book/src/" + chapter
        before = read(path)
        after = replace_fragment(before, name, expected)
        if before != after:
            changes[path] = (before, after)
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true")
    mode.add_argument("--patch", action="store_true")
    args = parser.parse_args()
    changes = proposals(ROOT)  # validate all sources before writing anything
    if args.patch:
        for path, (before, after) in changes.items():
            sys.stdout.writelines(difflib.unified_diff(
                before.splitlines(keepends=True), after.splitlines(keepends=True),
                fromfile="a/" + path, tofile="b/" + path,
            ))
        return 0
    if changes and not args.update:
        print("Stale generated fragments: " + ", ".join(changes), file=sys.stderr)
        print("Run python3 docs/book/generated_facts.py --update and review the diff.", file=sys.stderr)
        return 1
    for path, (_, after) in changes.items():
        (ROOT / path).write_text(after, encoding="utf-8")
    print("Generated fragments: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
