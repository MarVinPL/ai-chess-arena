#!/usr/bin/env python3
"""Run the CI documentation gate locally, before opening or updating a PR.

    python3 docs/book/check_pr_docs.py --body pr-body.md

Commit first: the gate compares commits. It prints what CI would reject and
the lines to paste into the PR body (replace the placeholder with a real reason).
"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import impact  # noqa: E402

REASON = "<uzasadnienie, co najmniej 20 znaków>"


def suggestions(result):
    lines = [f"Docs-no-impact: {c} | {REASON}" for c in result["missing"]]
    lines += [f"Docs-unclassified: {p} | {REASON}" for p in result["unclassified"]]
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--body", type=Path, help="file with the PR description")
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args(argv)
    body = args.body.read_text(encoding="utf-8") if args.body else ""
    # An unedited placeholder is long enough to pass the gate, so reject it here.
    if REASON in body:
        print("W opisie został niewypełniony placeholder uzasadnienia.")
        return 1
    base = impact.git("rev-parse", "--verify", args.base + "^{commit}").decode().strip()
    head = impact.git("rev-parse", "HEAD").decode().strip()
    if impact.git("status", "--porcelain", "--untracked-files=no").strip():
        print("Uwaga: niezacommitowane zmiany nie są sprawdzane.")
    result = impact.run_gate(base, head, body)
    if result["passed"]:
        print("Dokumentacja: PASS")
        return 0
    print("Dokumentacja: FAIL. Uzupełnij rozdział w docs/book/src albo dodaj do opisu PR:\n")
    print("\n".join(suggestions(result)))
    return 1


if __name__ == "__main__":
    sys.exit(main())
