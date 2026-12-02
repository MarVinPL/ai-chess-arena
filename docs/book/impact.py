#!/usr/bin/env python3
"""Conservative documentation impact gate. It reports review obligations, not semantic proof."""
import argparse
import fnmatch
import json
from pathlib import Path
import re
import subprocess
import sys

BOOK = "docs/book/"
SRC = BOOK + "src/"
MAP = BOOK + "impact-map.json"
ACTION = ".github/actions/build-docs/"
WORKFLOW = ".github/workflows/docs-check.yml"


def git(*args):
    return subprocess.check_output(["git", *args])


def match(path, pattern):
    # ** is recursive; * never crosses a directory boundary.
    regex = ""
    pos = 0
    while pos < len(pattern):
        if pattern[pos:pos+3] == "**/":
            regex += "(?:.*/)?"
            pos += 3
        elif pattern[pos:pos+2] == "**":
            regex += ".*"
            pos += 2
        elif pattern[pos] == "*":
            regex += "[^/]*"
            pos += 1
        else:
            regex += re.escape(pattern[pos])
            pos += 1
    return re.fullmatch(regex, path) is not None


def load_map(value):
    data = json.loads(value)
    if set(data) != {"schema", "exempt", "rules"} or data["schema"] != 1:
        raise ValueError("Invalid impact map schema")
    def valid_pattern(p):
        return isinstance(p, str) and p and not p.startswith("/") and ".." not in p.split("/")
    if not isinstance(data["exempt"], list) or not all(valid_pattern(p) for p in data["exempt"]):
        raise ValueError("Invalid exempt patterns")
    if not isinstance(data["rules"], list) or not data["rules"]:
        raise ValueError("Invalid impact rules")
    for rule in data["rules"]:
        if set(rule) != {"paths", "chapters"} or not rule["paths"] or not rule["chapters"]:
            raise ValueError("Invalid impact rule")
        if not all(valid_pattern(p) for p in rule["paths"]):
            raise ValueError("Invalid source pattern")
        if not all(re.fullmatch(r"[a-z0-9-]+\.md", c) and c != "SUMMARY.md"
                   for c in rule["chapters"]):
            raise ValueError("Invalid chapter name")
    return data


def classify(path, policy):
    chapters = {c for rule in policy["rules"]
                if any(match(path, p) for p in rule["paths"])
                for c in rule["chapters"]}
    if chapters:
        return chapters, True
    return set(), any(match(path, p) for p in policy["exempt"])


def parse_diff(raw):
    fields = raw.split(b"\0")
    if fields.pop() != b"":
        raise ValueError("Unterminated git diff")
    result = []
    i = 0
    while i < len(fields):
        status = fields[i].decode("ascii")
        i += 1
        if not re.fullmatch(r"(?:[ADMTUXB]|[RC][0-9]{1,3})", status):
            raise ValueError("Unexpected diff status")
        count = 2 if status[0] in "RC" else 1
        if i + count > len(fields):
            raise ValueError("Truncated git diff")
        paths = tuple(p.decode("utf-8", "surrogateescape") for p in fields[i:i+count])
        i += count
        result.append((status, paths))
    return result


def reasons(body):
    result = {"chapter": {}, "path": {}}
    for line in body.splitlines():
        m = re.fullmatch(r"Docs-(no-impact|unclassified): (.+?) \| (.+)", line)
        if not m:
            continue
        category = "chapter" if m[1] == "no-impact" else "path"
        key, reason = m[2], m[3].strip()
        if len(reason) < 20 or key in result[category]:
            raise ValueError("Missing detailed justification or duplicate Docs entry")
        result[category][key] = reason
    return result


def analyze(changes, old, new, body, updated):
    justified = reasons(body)
    required, unknown = set(), set()
    by_path = {}
    build = False
    for status, paths in changes:
        for path in paths:
            if path.startswith(BOOK) or path.startswith(ACTION) or path == WORKFLOW:
                build = True
            if path.startswith(BOOK):
                continue
            before, was_known = classify(path, old)
            after, is_known = classify(path, new)
            chapters = before | after
            if chapters:
                by_path[path] = sorted(chapters)
                required.update(chapters)
            elif not (was_known or is_known):
                unknown.add(path)
    pending = required - updated - justified["chapter"].keys()
    unclassified = unknown - justified["path"].keys()
    used_reasons = {
        "chapter": {k: v for k, v in justified["chapter"].items() if k in required - updated},
        "path": {k: v for k, v in justified["path"].items() if k in unknown},
    }
    return {"build": build, "required": sorted(required), "updated": sorted(updated),
            "missing": sorted(pending), "unclassified": sorted(unclassified),
            "mapping": by_path, "review_justifications": used_reasons,
            "passed": not pending and not unclassified}


def blob(rev, path):
    proc = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


def run_gate(base, head, body):
    if not all(re.fullmatch(r"[a-f0-9]{40}", x) for x in (base, head)):
        raise ValueError("Expected full commit SHA")
    if git("rev-parse", "HEAD").decode().strip() != head:
        raise ValueError("Checked out HEAD differs from PR head")
    ancestor = git("merge-base", base, head).decode().strip()
    current = blob(head, MAP)
    previous = blob(ancestor, MAP)
    new = load_map(current)
    old = load_map(previous) if previous is not None else new
    changes = parse_diff(git("diff", "--name-status", "-z", "-M", ancestor, head, "--"))
    chapters = {c for policy in (old, new) for rule in policy["rules"] for c in rule["chapters"]}
    for c in {c for rule in new["rules"] for c in rule["chapters"]}:
        if not (blob(head, SRC + c) or b"").strip():
            raise ValueError(f"Mapped chapter missing: {c}")
    updated = set()
    for c in chapters:
        path = SRC + c
        after = blob(head, path)
        before = blob(ancestor, path)
        if after and after.strip() and after != before:
            # A pure rename/copy of existing content is not a content update.
            if not any(s in ("R100", "C100") and p[-1] == path for s, p in changes):
                updated.add(c)
    return analyze(changes, old, new, body, updated)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--summary", required=True, type=Path)
    args = parser.parse_args()
    event = json.loads(args.event.read_text(encoding="utf-8"))
    pr = event.get("pull_request")
    if pr is None:
        raise ValueError("Expected pull_request event")
    result = run_gate(pr["base"]["sha"], pr["head"]["sha"], pr.get("body") or "")
    report = json.dumps(result, indent=2, ensure_ascii=True)
    # Do not print untrusted PR text as workflow commands or render it as Markdown.
    with args.summary.open("a", encoding="utf-8") as f:
        f.write("### Documentation impact\n\n" + ("PASS" if result["passed"] else "FAIL") +
                "\n\n```json\n" + report.replace("`", "\\u0060") +
                "\n```\n\nJustifications require human review; this is not semantic validation.\n")
    with args.output.open("a", encoding="utf-8") as f:
        f.write("build=" + str(result["build"]).lower() + "\n")
    print("Documentation gate:", "PASS" if result["passed"] else "FAIL",
          "missing chapters:", len(result["missing"]), "unknown paths:", len(result["unclassified"]))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
