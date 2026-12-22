"""AG-02.8: live read-only inventory of Issues/PRs (profile AG02-LIVE-V1, #706).

Plan from the roots of observation A (E01, E02, E03, E08). Per-node scopes are read only
where the issue-view counters say a collection exists (E10/E11/E12 when the summary
total is above zero, E14 when ``parent_issue_url`` is present) plus E13 for every PR and
small deterministic control samples (E04, E14 without a parent). E05, E06 and E07 are OFF.
Observation B is a drift check: E02/E03 again by ``updated_at``; changed nodes are read
again and checked against their B counters.

COMPLETE means "terminal and self-consistent within the observation window", never an
atomic snapshot of a changing repository. Results and the stored inventory hold only
numbers, ids, states, timestamps and counts, plus one ``label_table`` (label id -> label
name, labels are repository metadata), and in the stored inventory the sanitized ``title``
of each node (#843, ``tools.arena_graph_title``): no bodies or file names. The emitted
result document has no titles.
The fixture reducer ``tools.arena_graph_inventory`` (FIXTURE_ONLY) is unchanged.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time

from tools.arena_graph_https import (
    RATE_FLOOR, CredentialError, HttpsTransport, collect_pages, load_app_source, load_token,
    project,
)
from tools.arena_graph_offline import ORIGIN, REPO_ID, Operation
from tools.arena_graph_title import clean_title

SCHEMA = "AG02-LIVE-RESULT-V1"
MODE = "LIVE_READONLY"
PROFILE = "AG02-LIVE-V1"
PLAN_SOURCE = "ROOTS_A"
REPO_FULL_NAME = "MarVinPL/ai-chess-arena"
OFF_OPS = ("E05", "E06", "E07")
MAX_REQUESTS = 3000
MAX_WINDOW_SECONDS = 4 * 3600
E03_PER_PAGE = 50  # one page of 100 PRs is ~1.8 MB against the 2 MB cap
SAMPLE_MODULUS = 25
EXAMPLES = 20
SAFE_INT = 2**53 - 1
STATES = ("open", "closed")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
OWN_ISSUE = re.compile(
    r"/(?:repos/MarVinPL/ai-chess-arena|repositories/%d)/issues/([1-9][0-9]{0,8})" % REPO_ID)
ANY_ISSUE = re.compile(
    r"/(?:repos/[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}|repositories/[1-9][0-9]{0,15})"
    r"/issues/[1-9][0-9]{0,8}")
FOREIGN = "FOREIGN"


def _parent(row):
    """In-repository parent number, FOREIGN, or None when the key is absent or null."""
    url = row.get("parent_issue_url")
    if url is None:
        return None
    if type(url) is not str or not url.startswith(ORIGIN):
        raise ValueError("JSON_INVALID")
    match = OWN_ISSUE.fullmatch(url[len(ORIGIN):])
    if match:
        return int(match.group(1))
    if ANY_ISSUE.fullmatch(url[len(ORIGIN):]):
        return FOREIGN
    raise ValueError("JSON_INVALID")


def _counter(summary, key):
    if type(summary) is not dict:
        return None
    value = summary.get(key)
    return value if type(value) is int and 0 <= value <= SAFE_INT else None


def _labels(row):
    labels = row.get("labels")
    if type(labels) is not list:
        raise ValueError("JSON_INVALID")
    result = []
    for label in labels:
        if (type(label) is not dict or type(label.get("id")) is not int
                or type(label.get("name")) is not str):
            raise ValueError("JSON_INVALID")
        result.append((label["id"], label["name"]))
    return tuple(sorted(result))


STATUS_HEADING = re.compile(r"(?m)^##[ \t]+Status[ \t]*$")
NEXT_HEADING = re.compile(r"(?m)^##[ \t]")
QUALIFIERS = ("COMPATIBILITY", "DATA", "DESIGN", "EVIDENCE", "IMPLEMENTATION", "INTEGRATION",
              "LIVE", "OPERATIONAL", "RECOVERY", "RELEASE", "RUNTIME", "SECURITY")
QUALIFIER_RES = tuple((q, re.compile(r"\b%s\b" % q)) for q in QUALIFIERS)
STATUS_WINDOW = 300


def extract_hold(body):
    """HOLD markers from the first lines of the `## Status` section, as closed tokens only.

    The text is read in memory and never returned or stored. Value is HOLD when a marker is
    present, NONE when a Status section exists without one, UNKNOWN when there is no section
    or no text. Heuristic evidence, not proof (a negation in prose is not understood).
    """
    if type(body) is not str:
        return "UNKNOWN", ()
    start = STATUS_HEADING.search(body)
    if start is None:
        return "UNKNOWN", ()
    rest = body[start.end():start.end() + STATUS_WINDOW + 200]
    nxt = NEXT_HEADING.search(rest)
    section = rest[:nxt.start()] if nxt else rest
    section = section[:STATUS_WINDOW]
    markers = set()
    has_hold = re.search(r"\bHOLD\b", section) is not None
    if has_hold:
        markers.add("HOLD")
        markers.update(f"{q} HOLD" for q, rx in QUALIFIER_RES if rx.search(section))
    if re.search(r"\bNO-GO\b", section):
        markers.add("RELEASE NO-GO" if re.search(r"\bRELEASE\b", section) else "NO-GO")
    return ("HOLD" if markers else "NONE"), tuple(sorted(markers))


def project_live(operation, row, repo_id):
    """F04 projection extended, for the issue-view only, by relation counters, labels and title."""
    base = project(operation, row, repo_id)
    if operation.value not in ("E02", "E04"):
        return base
    deps = row.get("issue_dependencies_summary")
    base.update({
        "parent": _parent(row),
        "sub_total": _counter(row.get("sub_issues_summary"), "total"),
        "blocked_by_total": _counter(deps, "total_blocked_by"),
        "blocking_total": _counter(deps, "total_blocking"),
        "labels": _labels(row),
        "title": clean_title(row.get("title")),
    })
    hold = extract_hold(row.get("body")) if "pull_request" not in row else ("UNKNOWN", ())
    base["hold"] = hold
    return base


def _valid(op, rec):
    if op == "E01":
        return type(rec.get("id")) is int and type(rec.get("full_name")) is str
    if op == "E08":
        return type(rec.get("id")) is int and type(rec.get("name")) is str
    ok = (type(rec.get("id")) is int and rec["id"] > 0 and type(rec.get("number")) is int
          and rec["number"] > 0 and rec.get("state") in STATES
          and type(rec.get("updated_at")) is str
          and TIMESTAMP.fullmatch(rec["updated_at"]) is not None)
    if op in ("E02", "E04"):
        return ok and type(rec.get("is_pr")) is bool
    if op in ("E03", "E05"):
        return ok and type(rec.get("draft")) is bool
    return ok


@dataclass(frozen=True)
class Scope:
    op: str
    number: int | None
    phase: str
    reason: str
    pages: int
    attempts: int
    status: int | None
    records: tuple = field(repr=False)


class Runner:
    """Cooperative request/time budget around ``collect_pages`` (checked between scopes)."""

    def __init__(self, transport, *, repo_id=REPO_ID, max_requests=MAX_REQUESTS,
                 window=MAX_WINDOW_SECONDS, clock=time.monotonic, rate_floor=RATE_FLOOR):
        self.transport = transport
        self.repo_id = repo_id
        self.max_requests = max_requests
        self.window = window
        self.clock = clock
        self.rate_floor = rate_floor
        self.started = clock()
        self.scopes = []
        self.rate = []
        self.stopped = None

    def collect(self, op, number=None, *, phase, per_page=100):
        if self.stopped is None and len(self.transport.calls) >= self.max_requests:
            self.stopped = "BUDGET_LIMIT"
        if self.stopped is None and self.clock() - self.started > self.window:
            self.stopped = "WINDOW_LIMIT"
        if self.stopped is not None:
            return None
        pages, reason = collect_pages(self.transport, Operation(op), repo_id=self.repo_id,
                                      number=number, per_page=per_page,
                                      rate_floor=self.rate_floor, projector=project_live)
        last = pages[-1] if pages else None
        status = last.attempts[-1][0] if last and last.attempts else None
        if last is not None and last.rate_remaining is not None:
            self.rate.append(last.rate_remaining)
            if last.rate_remaining < self.rate_floor:
                self.stopped = "RATE_FLOOR"
        if reason == "RATE_FLOOR":
            self.stopped = "RATE_FLOOR"
        scope = Scope(op, number, phase, reason, len(pages),
                      sum(len(p.attempts) for p in pages), status,
                      tuple(r for p in pages for r in p.records))
        self.scopes.append(scope)
        return scope


class Checks:
    def __init__(self):
        self.items = {}

    def add(self, name, bad, **info):
        bad = sorted(set(bad), key=repr)
        entry = {"ok": not bad, "failures": len(bad),
                 "examples": [b if type(b) in (int, str) else list(b) for b in bad[:EXAMPLES]]}
        entry.update(info)
        self.items[name] = entry

    def failing(self):
        return sorted(name for name, entry in self.items.items() if not entry["ok"])


def _index(scope, checks_bad, key="number"):
    """Deduplicate a list scope by key; identical repeats counted, conflicts reported."""
    view, identical, conflicts = {}, 0, []
    for rec in scope.records if scope else ():
        if not _valid(scope.op, rec):
            checks_bad.append((scope.op, "RECORD_INVALID"))
            continue
        k = rec[key]
        if k in view:
            if view[k] == rec:
                identical += 1
            else:
                conflicts.append((scope.op, k))
        else:
            view[k] = rec
    return view, identical, conflicts


def _terminal(scope):
    return scope is not None and scope.reason == "END"


def _targets(scope, repo_id):
    own, foreign = set(), 0
    for rec in scope.records:
        target = rec.get("target")
        if type(target) is dict and target.get("repo_id") == repo_id:
            own.add(target["number"])
        else:
            foreign += 1
    return own, foreign


def _edges_of(n, final, found):
    """Typed target lists per relation; a relation that was not read stays absent (UNKNOWN)."""
    out = {}
    for op, key in (("E10", "sub"), ("E11", "blocked_by"), ("E12", "blocking")):
        if op in found:
            own, foreign = found[op]
            out[key] = {"own": own, "foreign": foreign}
    return out


def _is_issue(rec):
    return rec is not None and rec["is_pr"] is False


def read_node(runner, rec, phase, checks_bad, edges=None, store=None):
    """Per-node scopes for one issue-view record; appends (check, number) failures."""
    n = rec["number"]
    out = {}
    if rec["is_pr"]:
        scope = runner.collect("E13", n, phase=phase)
        out["files"] = scope
        if scope is not None and scope.reason not in ("END", "FILES_LIMIT"):
            checks_bad.append(("PR_FILES", n))
        return out
    for op, key, check in (("E10", "sub_total", "SUB_ISSUES"),
                           ("E11", "blocked_by_total", "BLOCKED_BY"),
                           ("E12", "blocking_total", "BLOCKING")):
        total = rec[key]
        if total is None:
            checks_bad.append(("SUMMARIES", n))
            continue
        if total == 0:
            if store is not None:
                store.setdefault(n, {})[op] = ([], 0)
            continue
        scope = runner.collect(op, n, phase=phase)
        out[op] = scope
        if scope is None:
            continue
        if not _terminal(scope) or len(scope.records) != total:
            checks_bad.append((check, n))
        else:
            own, foreign = _targets(scope, runner.repo_id)
            if edges is not None:
                edges[op][n] = own
            if store is not None:
                store.setdefault(n, {})[op] = (sorted(own), foreign)
    parent = rec["parent"]
    if type(parent) is int or parent == FOREIGN:
        scope = runner.collect("E14", n, phase=phase)
        out["E14"] = scope
        if scope is not None:
            own, foreign = _targets(scope, runner.repo_id) if _terminal(scope) else (set(), 0)
            expected_ok = (own == {parent} and foreign == 0) if type(parent) is int \
                else (not own and foreign == 1)
            if not _terminal(scope) or len(scope.records) != 1 or not expected_ok:
                checks_bad.append(("PARENT", n))
    return out


def observe(transport, *, now=None, clock=time.monotonic, max_requests=MAX_REQUESTS,
            window=MAX_WINDOW_SECONDS, rate_floor=RATE_FLOOR, repo_id=REPO_ID):
    """Run observations A and B; returns (result document, inventory nodes)."""
    now = now or (lambda: datetime.now(timezone.utc))
    stamp = lambda: now().strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    runner = Runner(transport, repo_id=repo_id, max_requests=max_requests, window=window,
                    clock=clock, rate_floor=rate_floor)
    checks = Checks()
    window_doc = {"a_start": stamp()}

    # ---- observation A: roots
    roots = {op: runner.collect(op, phase="A", per_page=pp)
             for op, pp in (("E01", 100), ("E02", 100), ("E03", E03_PER_PAGE), ("E08", 100))}
    checks.add("ROOTS_TERMINAL", [op for op, s in roots.items() if not _terminal(s)])
    repo_rec = roots["E01"].records[0] if roots["E01"] and roots["E01"].records else {}
    checks.add("REPOSITORY", [] if (repo_rec.get("id") == repo_id
                                   and repo_rec.get("full_name") == REPO_FULL_NAME)
               else ["E01"])
    invalid = []
    issues, dup_i, conf_i = _index(roots["E02"], invalid)
    pulls, dup_p, conf_p = _index(roots["E03"], invalid)
    labels, dup_l, conf_l = _index(roots["E08"], invalid, key="id")
    checks.add("RECORDS_VALID", invalid)
    checks.add("DEDUP", conf_i + conf_p + conf_l, identical_repeats=dup_i + dup_p + dup_l)

    pr_numbers = {n for n, r in issues.items() if r["is_pr"]}
    bad = [("MISSING_IN_E03", n) for n in pr_numbers - set(pulls)]
    bad += [("MISSING_IN_E02", n) for n in set(pulls) - pr_numbers]
    bad += [("STATE", n) for n in pr_numbers & set(pulls) if issues[n]["state"] != pulls[n]["state"]]
    checks.add("PR_CROSSCHECK", bad)

    label_names = {i: r["name"] for i, r in labels.items()}
    checks.add("LABELS", [n for n, r in issues.items()
                          if any(label_names.get(i) != name for i, name in r["labels"])])

    # ---- number space: every number up to the highest must be listed or provably absent
    top = max(issues, default=0)
    gaps, unresolved = sorted(set(range(1, top + 1)) - set(issues)), []
    for n in gaps:
        scope = runner.collect("E04", n, phase="A")
        if scope is None or scope.status not in (301, 410):
            unresolved.append(n)
    checks.add("NUMBER_SPACE", unresolved, highest=top, gaps=len(gaps))

    # ---- per-node scopes
    node_bad, edges, nodes_out = [], {"E10": {}, "E11": {}, "E12": {}}, {}
    store_a, store_b = {}, {}
    for n in sorted(issues):
        nodes_out[n] = read_node(runner, issues[n], "A", node_bad, edges, store_a)
    children = {}
    for n, r in issues.items():
        if type(r["parent"]) is int:
            children.setdefault(r["parent"], set()).add(n)
    for p, kids in children.items():
        if _is_issue(issues.get(p)) and (issues[p]["sub_total"] or 0) == 0:
            node_bad.append(("SUB_ISSUES", p))
    for p, own in edges["E10"].items():
        if own != children.get(p, set()):
            node_bad.append(("SUB_ISSUES_INVERSE", p))
    blocked = {(a, b) for a, bs in edges["E11"].items() for b in bs}
    blocking = {(a, b) for b, as_ in edges["E12"].items() for a in as_}
    inverse_bad = []
    for a, b in blocked ^ blocking:
        if _is_issue(issues.get(a)) and _is_issue(issues.get(b)):
            inverse_bad.append(("DEPENDENCY_INVERSE", a if (a, b) in blocking else b))
    node_bad += inverse_bad
    for name in ("PR_FILES", "SUMMARIES", "SUB_ISSUES", "SUB_ISSUES_INVERSE", "BLOCKED_BY",
                 "BLOCKING", "DEPENDENCY_INVERSE", "PARENT"):
        checks.add(name, [n for c, n in node_bad if c == name])

    # ---- control samples
    sample = [n for n in sorted(issues) if n % SAMPLE_MODULUS == 0]
    no_parent_bad = []
    for n in sample:
        if _is_issue(issues[n]) and issues[n]["parent"] is None:
            scope = runner.collect("E14", n, phase="A")
            if scope is None or scope.reason != "HTTP_DENIED" or scope.status != 404:
                no_parent_bad.append(n)
    checks.add("NO_PARENT_SAMPLE", no_parent_bad)
    e04_bad, e04_drift = [], 0
    keys = ("id", "number", "is_pr", "state", "parent", "sub_total", "blocked_by_total",
            "blocking_total", "labels")
    for n in sample:
        scope = runner.collect("E04", n, phase="A")
        if not _terminal(scope) or len(scope.records) != 1 or not _valid("E04", scope.records[0]):
            e04_bad.append(n)
            continue
        rec = scope.records[0]
        if rec["updated_at"] != issues[n]["updated_at"]:
            e04_drift += 1
        elif any(rec[k] != issues[n][k] for k in keys):
            e04_bad.append(n)
    checks.add("E04_SAMPLE", e04_bad, sampled=len(sample), drift=e04_drift)
    window_doc["a_end"] = stamp()
    requests_a = len(transport.calls)

    # ---- observation B: drift check
    window_doc["b_start"] = stamp()
    b2 = runner.collect("E02", phase="B")
    b3 = runner.collect("E03", phase="B", per_page=E03_PER_PAGE)
    b_invalid = []
    issues_b, _, conf_b2 = _index(b2, b_invalid)
    pulls_b, _, conf_b3 = _index(b3, b_invalid)
    drift_bad = [("TERMINAL", op) for op, s in (("E02", b2), ("E03", b3)) if not _terminal(s)]
    drift_bad += [("RECORD", op) for op, _ in b_invalid] + list(conf_b2) + list(conf_b3)
    missing = sorted(set(issues) - set(issues_b))
    new = sorted(set(issues_b) - set(issues))
    changed = sorted(n for n in set(issues) & set(issues_b)
                     if issues[n]["updated_at"] != issues_b[n]["updated_at"]
                     or (n in pulls and n in pulls_b
                         and pulls[n]["updated_at"] != pulls_b[n]["updated_at"]))
    drift_bad += [("MISSING_IN_B", n) for n in missing]
    pr_b = {n for n, r in issues_b.items() if r["is_pr"]}
    drift_bad += [("PR_CROSSCHECK_B", n) for n in pr_b ^ set(pulls_b)]
    reread_bad = []
    for n in changed:
        nodes_out[n] = read_node(runner, issues_b[n], "B", reread_bad, None, store_b)
    checks.add("DRIFT", drift_bad, stable=len(set(issues) & set(issues_b)) - len(changed),
               changed=len(changed), new_after_a=len(new), missing=len(missing))
    checks.add("DRIFT_REREAD", [n for _, n in reread_bad], reread=len(changed))
    window_doc["b_end"] = stamp()

    # ---- inventory (safe fields only) and verdict
    final = {n: (issues_b[n] if n in changed else issues[n]) for n in issues}
    inventory = []
    for n in sorted(final):
        r = final[n]
        files = nodes_out.get(n, {}).get("files")
        inventory.append({
            "number": n, "id": r["id"], "kind": "PR" if r["is_pr"] else "ISSUE",
            "title": r["title"], "state": r["state"], "updated_at": r["updated_at"],
            "draft": pulls_b.get(n, pulls.get(n, {})).get("draft") if r["is_pr"] else None,
            "parent": r["parent"], "sub_total": r["sub_total"],
            "blocked_by_total": r["blocked_by_total"], "blocking_total": r["blocking_total"],
            "label_ids": [i for i, _ in r["labels"]],
            "hold": {"value": r["hold"][0], "markers": list(r["hold"][1])},
            "edges": _edges_of(n, final, (store_b if n in changed else store_a).get(n, {})),
            "files": len(files.records) if files else None,
            "files_reason": files.reason if files else None,
        })
    files_limited = sum(1 for s in runner.scopes if s.reason == "FILES_LIMIT")
    reasons = checks.failing()
    if runner.stopped:
        reasons.append(runner.stopped)
    if files_limited:
        reasons.append("FILES_LIMIT")
    status = "PARTIAL" if reasons else "COMPLETE"
    per_op = {}
    for s in runner.scopes:
        entry = per_op.setdefault(f"{s.phase}:{s.op}", {"scopes": 0, "pages": 0, "attempts": 0,
                                                          "records": 0, "reasons": {}})
        entry["scopes"] += 1
        entry["pages"] += s.pages
        entry["attempts"] += s.attempts
        entry["records"] += len(s.records)
        entry["reasons"][s.reason] = entry["reasons"].get(s.reason, 0) + 1
    nodes_bytes = json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()
    document = {
        "schema": SCHEMA, "mode": MODE, "profile": PROFILE, "plan_source": PLAN_SOURCE,
        "off": list(OFF_OPS), "status": status, "reasons": reasons, "window": window_doc,
        "requests": {"a": requests_a, "b": len(transport.calls) - requests_a,
                     "total": len(transport.calls), "budget": max_requests},
        "rate_remaining": {"first": runner.rate[0] if runner.rate else None,
                           "min": min(runner.rate) if runner.rate else None,
                           "last": runner.rate[-1] if runner.rate else None},
        "repo_id": repo_rec.get("id"),
        "label_table": [[i, label_names[i]] for i in sorted(label_names)],
        "counts": {"nodes": len(final), "issues": sum(1 for r in final.values() if not r["is_pr"]),
                   "prs": sum(1 for r in final.values() if r["is_pr"]), "labels": len(labels),
                   "parents": sum(1 for r in final.values() if r["parent"] is not None),
                   "edges_sub": sum(len(v) for v in edges["E10"].values()),
                   "edges_blocked_by": len(blocked), "edges_blocking": len(blocking),
                   "files_limited": files_limited},
        "scopes": per_op, "checks": checks.items,
        "inventory_sha256": hashlib.sha256(nodes_bytes).hexdigest(),
    }
    return document, inventory


def store(document, inventory, directory):
    """Write the result into its own slot: PARTIAL never replaces the last COMPLETE."""
    slot = "complete" if document["status"] == "COMPLETE" else "partial"
    data = json.dumps({"result": document, "nodes": inventory}, sort_keys=True,
                      separators=(",", ":")).encode() + b"\n"
    final = os.path.join(directory, f"ag02-live-{slot}.json")
    tmp = os.path.join(directory, f".ag02-live-{slot}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, final)
    dfd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return final


def _emit(document):
    os.write(1, (json.dumps(document, sort_keys=True) + "\n").encode("utf-8"))


def main():
    try:
        source = (load_app_source() if os.environ.get("ARENA_GRAPH_APP_ID") else load_token())
        transport = HttpsTransport(source)
    except CredentialError as exc:
        _emit({"schema": SCHEMA, "error": str(exc)})
        return 2
    try:
        document, inventory = observe(transport)
    except CredentialError as exc:
        _emit({"schema": SCHEMA, "error": str(exc), "requests": len(transport.calls)})
        return 2
    directory = os.environ.get("STATE_DIRECTORY")
    if directory:
        store(document, inventory, directory.split(":")[0])
    _emit(document)
    return 0 if document["status"] == "COMPLETE" else 3


if __name__ == "__main__":
    raise SystemExit(main())
