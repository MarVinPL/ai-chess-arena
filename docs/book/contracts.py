#!/usr/bin/env python3
"""Check an explicitly generated protocol fragment without importing application code."""
import argparse
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START = "<!-- BEGIN generated: remote-worker-message-limit -->"
END = "<!-- END generated: remote-worker-message-limit -->"


def fragment(source):
    tree = ast.parse(source)
    values = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "MAX_MESSAGE_BYTES" for t in node.targets):
            values.append(ast.literal_eval(node.value))
    if len(values) != 1 or type(values[0]) is not int or values[0] <= 0:
        raise ValueError("MAX_MESSAGE_BYTES is not one positive integer literal")
    return f"{START}\n\nLimit rozmiaru reprezentacji komunikatu w walidatorze protokołu: **{values[0]} bajtów**.\n\n{END}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true")
    args = parser.parse_args()
    target = ROOT / "docs/book/src/api.md"
    expected = fragment((ROOT / "remote_worker_protocol.py").read_text(encoding="utf-8"))
    text = target.read_text(encoding="utf-8")
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) >= text.index(END):
        raise ValueError("Missing, duplicated or reversed generated fragment")
    start = text.index(START)
    end = text.index(END) + len(END)
    if text[start:end] != expected:
        if not args.update:
            raise SystemExit("Generated protocol fragment is stale; run python3 docs/book/contracts.py --update")
        target.write_text(text[:start] + expected + text[end:], encoding="utf-8")
    print("Generated protocol fragment: PASS")


if __name__ == "__main__":
    main()
