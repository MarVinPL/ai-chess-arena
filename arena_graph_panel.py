"""Read-only loader of the stored AG-03 graph model for the panel (Issue #709, AG-05).

The panel never calls GitHub and holds no token: it only reads a local copy of
``ag03-model-complete.json`` produced offline by ``tools.arena_graph_model``.
The document is validated and projected onto a fixed set of fields, so unknown
fields (and therefore any accidental text) never reach the browser. The optional ``title``
(#843) is sanitized here again; model files without titles stay valid.
"""
import hashlib
import json
import os
from pathlib import Path

from tools.arena_graph_title import clean_title

SCHEMA = "AG03-MODEL-V1"
FILE_NAME = "ag03-model-complete.json"
MAX_BYTES = 2 * 1024 * 1024
MAX_NODES = 4096
MAX_EDGES = 16384
MAX_LIST = 64
MAX_TEXT = 64
KINDS = ("ISSUE", "PR")
CLASSES = ("ISSUE", "PR", "EPIC")
STATES = ("OPEN", "CLOSED")
HOLDS = ("HOLD", "NONE", "UNKNOWN")
BLOCKED = ("YES", "NO", "UNKNOWN")
EDGE_TYPES = ("PARENT_OF", "BLOCKS", "QUEUE_NEXT")


class ModelError(ValueError):
    """Fixed reason code only; never file contents or paths."""


def model_path(db_path, environ=None):
    environ = os.environ if environ is None else environ
    configured = environ.get("ARENA_GRAPH_MODEL_FILE")
    if configured:
        return Path(configured)
    return Path(db_path).resolve().parent / "arena-graph" / FILE_NAME


def _text(value):
    if type(value) is not str or not 0 < len(value) <= MAX_TEXT or not value.isprintable():
        raise ModelError("INVALID_TEXT")
    return value


def _number(value):
    if type(value) is not int or not 0 < value < 10 ** 9:
        raise ModelError("INVALID_NUMBER")
    return value


def _choice(value, allowed):
    if value not in allowed:
        raise ModelError("INVALID_VALUE")
    return value


def _texts(values):
    if type(values) is not list or len(values) > MAX_LIST:
        raise ModelError("INVALID_LIST")
    return [_text(v) for v in values]


def project(document):
    if type(document) is not dict or document.get("schema") != SCHEMA:
        raise ModelError("SCHEMA_MISMATCH")
    status = _choice(document.get("status"), ("COMPLETE", "PARTIAL"))
    raw_nodes, raw_edges = document.get("nodes"), document.get("edges")
    if type(raw_nodes) is not list or type(raw_edges) is not list:
        raise ModelError("INVALID_SHAPE")
    if len(raw_nodes) > MAX_NODES or len(raw_edges) > MAX_EDGES:
        raise ModelError("LIMIT")
    nodes, seen = [], set()
    for raw in raw_nodes:
        if type(raw) is not dict:
            raise ModelError("INVALID_SHAPE")
        number = _number(raw.get("number"))
        if number in seen:
            raise ModelError("DUPLICATE_NODE")
        seen.add(number)
        hold = raw.get("hold")
        if type(hold) is not dict:
            raise ModelError("INVALID_SHAPE")
        draft = raw.get("draft")
        if draft is not None and type(draft) is not bool:
            raise ModelError("INVALID_VALUE")
        blockers = raw.get("open_blockers")
        if type(blockers) is not list or len(blockers) > MAX_LIST:
            raise ModelError("INVALID_LIST")
        title = raw.get("title")
        if type(title) not in (str, type(None)):
            raise ModelError("INVALID_TITLE")
        title = clean_title(title)
        nodes.append({
            "number": number,
            "kind": _choice(raw.get("kind"), KINDS),
            "classification": _choice(raw.get("classification"), CLASSES),
            "state": _choice(raw.get("state"), STATES),
            "draft": draft,
            "hold": {"value": _choice(hold.get("value"), HOLDS),
                     "markers": _texts(hold.get("markers", []))},
            "blocked": _choice(raw.get("blocked"), BLOCKED),
            "labels": _texts(raw.get("labels", [])),
            "queues": _texts(raw.get("queues", [])),
            "open_blockers": [_number(b) for b in blockers],
        })
        if title is not None:
            nodes[-1]["title"] = title
    edges = []
    for raw in raw_edges:
        if type(raw) is not dict:
            raise ModelError("INVALID_SHAPE")
        edge = {"type": _choice(raw.get("type"), EDGE_TYPES),
                "from": _number(raw.get("from")), "to": _number(raw.get("to")),
                "evidence": _texts(raw.get("evidence", []))}
        if edge["from"] not in seen or edge["to"] not in seen:
            raise ModelError("DANGLING_EDGE")
        if raw.get("queue") is not None:
            edge["queue"] = _text(raw["queue"])
        edges.append(edge)
    counts = document.get("counts")
    counts = ({k: v for k, v in counts.items() if type(k) is str and type(v) is int}
              if type(counts) is dict else {})
    return {"schema": SCHEMA, "status": status, "counts": counts, "nodes": nodes, "edges": edges,
            "closing_references": "PARTIAL/UNKNOWN"}


def load(db_path, environ=None):
    """Return the API payload; state is OK, EMPTY (no file) or INVALID (fixed reason)."""
    path = model_path(db_path, environ)
    try:
        size = path.stat().st_size
    except OSError:
        return {"state": "EMPTY"}
    if size > MAX_BYTES:
        return {"state": "INVALID", "reason": "TOO_LARGE"}
    try:
        raw = path.read_bytes()
    except OSError:
        return {"state": "EMPTY"}
    if len(raw) > MAX_BYTES:
        return {"state": "INVALID", "reason": "TOO_LARGE"}
    try:
        model = project(json.loads(raw.decode("utf-8")))
    except ModelError as error:
        return {"state": "INVALID", "reason": str(error)}
    except (ValueError, UnicodeError):
        return {"state": "INVALID", "reason": "NOT_JSON"}
    return {"state": "OK", "sha256": hashlib.sha256(raw).hexdigest(), "model": model}
