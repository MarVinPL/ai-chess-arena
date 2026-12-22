"""AG-03.3: ArenaGraphModelV1, an offline model built from one AG02-LIVE-RESULT-V1 inventory.

Pure function of its input: no network, no clock, no randomness. Output is canonical JSON
(sorted keys, no spaces) with a SHA-256, holding only numbers, typed tokens, label names,
HOLD markers and the optional sanitized ``title`` (#843; absent for older inventories).
Bodies never reach this module.

Independent axes per node: ``state`` (OPEN/CLOSED), ``draft`` (PR only), ``hold``
(HOLD/NONE/UNKNOWN) and ``blocked`` (YES/NO/UNKNOWN). Missing data is UNKNOWN, never "no
blocker". ``hold`` is HOLD when the ``## Status`` section has a marker or when the node
carries the owner's ``HOLD`` state label (marker ``LABEL HOLD``, AG-06). The ``BLOCKED``
label stays a plain label: ``blocked`` is native dependencies only. Edges are typed: PARENT_OF, BLOCKS (both directions merged into one edge with
its evidence) and QUEUE_NEXT (a BLOCKS edge inside one ``kolejka:`` label). Closing
references are not modelled (PARTIAL/UNKNOWN by contract).
"""
import hashlib
import json
import os

from tools.arena_graph_title import clean_title

INPUT_SCHEMA = "AG02-LIVE-RESULT-V1"
SCHEMA = "AG03-MODEL-V1"
MAX_NODES = 4096
MAX_EDGES_PER_NODE = 2000
QUEUE_PREFIX = "kolejka: "
EPIC_LABEL = "epic"
HOLD_LABEL = "HOLD"
HOLD_LABEL_MARKER = "LABEL HOLD"
KINDS = ("ISSUE", "PR")
STATES = ("open", "closed")
HOLD_VALUES = ("HOLD", "NONE", "UNKNOWN")
FOREIGN = "FOREIGN"


class ModelError(ValueError):
    """Fixed code only; never contains input text."""


def _fail(code):
    raise ModelError(code) from None


def _int(value, code="INPUT_INVALID"):
    if type(value) is not int or value < 1 or value > 2**53 - 1:
        _fail(code)
    return value


def _edges_field(node, key):
    """(sorted own numbers, foreign count) or None when the relation was not read."""
    entry = node["edges"].get(key)
    if entry is None:
        return None
    own, foreign = entry.get("own"), entry.get("foreign")
    if (type(own) is not list or type(foreign) is not int or foreign < 0
            or len(own) > MAX_EDGES_PER_NODE or any(type(n) is not int for n in own)
            or own != sorted(set(own))):
        _fail("INPUT_INVALID")
    return own, foreign


def _check_input(document, nodes):
    if type(document) is not dict or document.get("schema") != INPUT_SCHEMA:
        _fail("SCHEMA_MISMATCH")
    if document.get("mode") != "LIVE_READONLY" or type(nodes) is not list:
        _fail("INPUT_INVALID")
    if len(nodes) > MAX_NODES:
        _fail("NODE_LIMIT")
    table = document.get("label_table")
    if type(table) is not list:
        _fail("INPUT_INVALID")
    label_names = {}
    for item in table:
        if (type(item) is not list or len(item) != 2 or type(item[0]) is not int
                or type(item[1]) is not str):
            _fail("INPUT_INVALID")
        label_names[item[0]] = item[1]
    seen = set()
    for node in nodes:
        if (type(node) is not dict or node.get("kind") not in KINDS
                or node.get("state") not in STATES or type(node.get("edges")) is not dict
                or type(node.get("label_ids")) is not list):
            _fail("INPUT_INVALID")
        if type(node.get("title")) not in (str, type(None)):
            _fail("INPUT_INVALID")
        _int(node.get("number"))
        if node["number"] in seen:
            _fail("DUPLICATE_NODE")
        seen.add(node["number"])
        hold = node.get("hold")
        if (type(hold) is not dict or hold.get("value") not in HOLD_VALUES
                or type(hold.get("markers")) is not list):
            _fail("INPUT_INVALID")
    return label_names


def _merge_edge(edges, kind, src, dst, evidence, extra=None):
    key = (kind, src, dst)
    entry = edges.setdefault(key, {"evidence": set(), **(extra or {})})
    entry["evidence"].add(evidence)


def build(document, nodes):
    """Return (model dict, canonical bytes, sha256 hex)."""
    label_names = _check_input(document, nodes)
    by = {n["number"]: n for n in nodes}
    contradictions, unknowns = [], []
    edges = {}

    # ---- node attributes
    out = {}
    for n in sorted(by):
        node = by[n]
        names, label_unknown = [], False
        for i in node["label_ids"]:
            if i in label_names:
                names.append(label_names[i])
            else:
                label_unknown = True
        if label_unknown:
            contradictions.append({"type": "LABEL_ID_UNKNOWN", "node": n})
        names.sort()
        is_pr = node["kind"] == "PR"
        if is_pr and EPIC_LABEL in names:
            contradictions.append({"type": "EPIC_ON_PR", "node": n})
        classification = "PR" if is_pr else ("EPIC" if EPIC_LABEL in names else "ISSUE")
        hold_value, hold_markers = node["hold"]["value"], set(node["hold"]["markers"])
        if HOLD_LABEL in names:  # owner's state label (AG-06): a deliberate HOLD/NO-GO
            hold_value = "HOLD"
            hold_markers.add(HOLD_LABEL_MARKER)
        out[n] = {
            "number": n, "kind": node["kind"], "classification": classification,
            "state": node["state"].upper(),
            "draft": (node.get("draft") if is_pr and type(node.get("draft")) is bool else None),
            "labels": names,
            "queues": [x[len(QUEUE_PREFIX):] for x in names if x.startswith(QUEUE_PREFIX)],
            "hold": {"value": hold_value, "markers": sorted(hold_markers)},
        }
        title = clean_title(node.get("title"))
        if title is not None:
            out[n]["title"] = title

    # ---- PARENT_OF: node.parent and E10 lists must agree where both sides were read
    external_parents = 0
    for n in sorted(by):
        node = by[n]
        parent = node.get("parent")
        if parent == FOREIGN or parent == -1:
            external_parents += 1
        elif type(parent) is int and parent > 0:
            if parent in by:
                _merge_edge(edges, "PARENT_OF", parent, n, "E02:parent_issue_url")
            else:
                external_parents += 1
                unknowns.append({"type": "PARENT_OUTSIDE_INVENTORY", "node": n})
    for n in sorted(by):
        sub = _edges_field(by[n], "sub") if by[n]["kind"] == "ISSUE" else None
        if sub is None:
            continue
        own, foreign = sub
        for child in own:
            if child in by:
                _merge_edge(edges, "PARENT_OF", n, child, "E10:sub_issues")
            else:
                unknowns.append({"type": "SUB_OUTSIDE_INVENTORY", "node": n, "target": child})
    for (kind, src, dst), entry in sorted(edges.items()):
        if kind != "PARENT_OF":
            continue
        if len(entry["evidence"]) == 1:
            other = by[src]
            read = _edges_field(other, "sub") is not None
            if read and "E02:parent_issue_url" in entry["evidence"]:
                contradictions.append({"type": "PARENT_NOT_IN_SUB_ISSUES", "from": src, "to": dst})
            elif "E10:sub_issues" in entry["evidence"] and by[dst].get("parent") != src:
                contradictions.append({"type": "SUB_WITHOUT_PARENT_FIELD", "from": src, "to": dst})
    # cycles
    graph = {}
    for (kind, src, dst) in edges:
        if kind == "PARENT_OF":
            graph.setdefault(src, []).append(dst)
    state = {}

    def visit(n):
        state[n] = 1
        for m in graph.get(n, ()):
            if state.get(m) == 1:
                contradictions.append({"type": "PARENT_CYCLE", "node": m})
            elif m not in state:
                visit(m)
        state[n] = 2
    for n in sorted(graph):
        if n not in state:
            visit(n)

    # ---- BLOCKS: blocker -> blocked, both directions merged
    for n in sorted(by):
        if by[n]["kind"] != "ISSUE":
            continue
        blocked_by = _edges_field(by[n], "blocked_by")
        blocking = _edges_field(by[n], "blocking")
        if blocked_by is not None:
            for b in blocked_by[0]:
                if b in by:
                    _merge_edge(edges, "BLOCKS", b, n, "E11:blocked_by")
                else:
                    unknowns.append({"type": "BLOCKER_OUTSIDE_INVENTORY", "node": n, "target": b})
        if blocking is not None:
            for b in blocking[0]:
                if b in by:
                    _merge_edge(edges, "BLOCKS", n, b, "E12:blocking")
                else:
                    unknowns.append({"type": "BLOCKED_OUTSIDE_INVENTORY", "node": n, "target": b})
    for (kind, src, dst), entry in sorted(edges.items()):
        if kind != "BLOCKS" or len(entry["evidence"]) != 1:
            continue
        if "E11:blocked_by" in entry["evidence"]:
            other_read = by[src]["kind"] == "ISSUE" and _edges_field(by[src], "blocking") is not None
        else:
            other_read = by[dst]["kind"] == "ISSUE" and _edges_field(by[dst], "blocked_by") is not None
        if other_read:
            contradictions.append({"type": "BLOCKS_ONE_DIRECTION", "from": src, "to": dst})
            entry["contradiction"] = True
        else:
            entry["one_sided"] = True

    # ---- per-node blocked (independent axis)
    blockers = {}
    for (kind, src, dst) in edges:
        if kind == "BLOCKS":
            blockers.setdefault(dst, []).append(src)
    for n in sorted(by):
        node, rec = by[n], out[n]
        open_blockers = sorted(b for b in blockers.get(n, ()) if by[b]["state"] == "open")
        if open_blockers:
            rec["blocked"] = "YES"
        elif node["kind"] == "PR":
            rec["blocked"] = "UNKNOWN"
        else:
            bb = _edges_field(node, "blocked_by")
            if bb is None or bb[1] > 0:
                rec["blocked"] = "UNKNOWN"
            else:
                total = node.get("blocked_by_total")
                inverse_ok = all(
                    _edges_field(by[b], "blocking") is None or n in _edges_field(by[b], "blocking")[0]
                    for b in bb[0] if b in by)
                rec["blocked"] = "NO" if (total == len(bb[0]) and inverse_ok) else "UNKNOWN"
        rec["open_blockers"] = open_blockers

    # ---- QUEUE_NEXT: BLOCKS inside one kolejka label only
    for (kind, src, dst), entry in sorted(edges.items()):
        if kind != "BLOCKS":
            continue
        shared = sorted(set(out[src]["queues"]) & set(out[dst]["queues"]))
        for q in shared:
            _merge_edge(edges, "QUEUE_NEXT", src, dst, "BLOCKS", {"queue": q})
    # QUEUE_NEXT entries share key (kind, src, dst); keep the first queue deterministically
    edge_list = []
    for (kind, src, dst), entry in sorted(edges.items()):
        item = {"type": kind, "from": src, "to": dst, "evidence": sorted(entry["evidence"])}
        for key in ("queue", "one_sided", "contradiction"):
            if key in entry:
                item[key] = entry[key]
        edge_list.append(item)

    contradictions = [json.loads(x) for x in sorted({json.dumps(c, sort_keys=True)
                                                    for c in contradictions})]
    unknowns = [json.loads(x) for x in sorted({json.dumps(u, sort_keys=True) for u in unknowns})]

    reasons = []
    if document.get("status") != "COMPLETE":
        reasons.append("INPUT_NOT_COMPLETE")
    if contradictions:
        reasons.append("CONTRADICTIONS")
    counts = {
        "nodes": len(out),
        "epics": sum(1 for r in out.values() if r["classification"] == "EPIC"),
        "drafts": sum(1 for r in out.values() if r["draft"] is True),
        "open": sum(1 for r in out.values() if r["state"] == "OPEN"),
        "hold_hold": sum(1 for r in out.values() if r["hold"]["value"] == "HOLD"),
        "hold_none": sum(1 for r in out.values() if r["hold"]["value"] == "NONE"),
        "hold_unknown": sum(1 for r in out.values() if r["hold"]["value"] == "UNKNOWN"),
        "hold_label": sum(1 for r in out.values() if HOLD_LABEL_MARKER in r["hold"]["markers"]),
        "blocked_yes": sum(1 for r in out.values() if r["blocked"] == "YES"),
        "blocked_no": sum(1 for r in out.values() if r["blocked"] == "NO"),
        "blocked_unknown": sum(1 for r in out.values() if r["blocked"] == "UNKNOWN"),
        "parent_of": sum(1 for e in edge_list if e["type"] == "PARENT_OF"),
        "blocks": sum(1 for e in edge_list if e["type"] == "BLOCKS"),
        "queue_next": sum(1 for e in edge_list if e["type"] == "QUEUE_NEXT"),
        "external_parents": external_parents,
        "contradictions": len(contradictions),
        "unknowns": len(unknowns),
    }
    model = {
        "schema": SCHEMA, "status": "PARTIAL" if reasons else "COMPLETE", "reasons": reasons,
        "source": {"schema": INPUT_SCHEMA, "inventory_sha256": document.get("inventory_sha256"),
                   "status": document.get("status"), "window": document.get("window"),
                   "repo_id": document.get("repo_id")},
        "closing_references": "PARTIAL/UNKNOWN",
        "counts": counts, "nodes": [out[n] for n in sorted(out)], "edges": edge_list,
        "contradictions": contradictions, "unknowns": unknowns,
    }
    data = json.dumps(model, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return model, data, hashlib.sha256(data).hexdigest()


def _emit(document):
    os.write(1, (json.dumps(document, sort_keys=True) + "\n").encode("utf-8"))


def main():
    directory = (os.environ.get("STATE_DIRECTORY") or "").split(":")[0]
    if not directory:
        _emit({"schema": SCHEMA, "error": "STATE_DIRECTORY_MISSING"})
        return 2
    try:
        with open(os.path.join(directory, "ag02-live-complete.json"), "rb") as handle:
            raw = handle.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise ModelError("INPUT_TOO_LARGE")
        stored = json.loads(raw)
        model, data, digest = build(stored["result"], stored["nodes"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _emit({"schema": SCHEMA, "error": str(exc) if isinstance(exc, ModelError) else "INPUT_UNREADABLE"})
        return 2
    slot = "complete" if model["status"] == "COMPLETE" else "partial"
    final = os.path.join(directory, f"ag03-model-{slot}.json")
    tmp = os.path.join(directory, f".ag03-model-{slot}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640)
    try:
        os.write(fd, data + b"\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, final)
    _emit({"schema": SCHEMA, "status": model["status"], "reasons": model["reasons"],
           "counts": model["counts"], "model_sha256": digest})
    return 0 if model["status"] == "COMPLETE" else 3


if __name__ == "__main__":
    raise SystemExit(main())
