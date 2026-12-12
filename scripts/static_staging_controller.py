"""Offline static-staging accounting. No writer, installer or runner admission.

Charges are a model of controlled allocations, not filesystem quota or receipts.
The actual write adapter and physical reserve qualification remain HOLD.
"""
from collections import Counter, deque
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

RESERVE = 10_000_000_000
BOOTSTRAP = 16_000_000_000
SNAPSHOT = 1_000_000_000
BYTE_CAP = 6_000_000_000
ENTRY_CAP = 65_000
AUX_BYTES = 100_000_000
AUX_ENTRIES = 2_000
MAX_MANIFEST = 8_000_000
PARENT = "16effffd6c1ad791e9cbaa33f5083dc7d255210120c19c45e3584503a3458fea"

class Refused(ValueError):
    pass

def require(ok, message):
    if not ok:
        raise Refused(message)

def integer(n):
    return type(n) is int and n >= 0

def rounded(n, block):
    require(integer(n) and type(block) is int and block > 0, "allocation input")
    return ((n + block - 1) // block) * block

def unique(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, "duplicate JSON key")
        out[key] = value
    return out

def decode(raw):
    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise Refused("invalid JSON") from exc

def digest(s):
    return isinstance(s, str) and re.fullmatch(r"[a-f0-9]{64}", s) is not None

@dataclass(frozen=True)
class Pin:
    item: str
    archive_bytes: int
    archive_sha256: str
    manifest_sha256: str
    format: str
    url: str
    entries: int
    logical_bytes: int
    regular_alloc_4096: int
    counts: tuple

def pins():
    raw = Path(__file__).with_name("static_staging_pins.json").read_bytes()
    obj = decode(raw)
    require(set(obj) == {"schema", "evidence_manifest_sha256", "artifacts"}
            and obj["schema"] == 1 and obj["evidence_manifest_sha256"] == PARENT,
            "pin registry")
    out = []
    for row in obj["artifacts"]:
        require(set(row) == {"item", "archive_bytes", "archive_sha256",
                "manifest_sha256", "format", "url", "entries", "logical_bytes",
                "regular_alloc_4096", "counts"}, "pin fields")
        require(digest(row["archive_sha256"]) and digest(row["manifest_sha256"])
                and row["format"] in ("sized", "hs-tree", "zip-reference")
                and row["url"].startswith("https://")
                and all(integer(row[k]) for k in ("archive_bytes", "entries",
                    "logical_bytes", "regular_alloc_4096"))
                and row["archive_bytes"] > 0 and row["entries"] > 0
                and all(k in ("file", "dir", "symlink") and integer(n)
                        for k, n in row["counts"].items())
                and sum(row["counts"].values()) == row["entries"], "pin value")
        out.append(Pin(**{**row, "counts": tuple(sorted(row["counts"].items()))}))
    require(len(out) == len({p.item for p in out}) == 16, "exact artifact set")
    require(out == sorted(out, key=lambda p: (-p.archive_bytes, p.item)), "pin order")
    return tuple(out)

@dataclass(frozen=True)
class Entry:
    path: str
    kind: str
    mode: int | None
    size: int
    target: str | None = None

def path_parts(path):
    require(isinstance(path, str) and path and len(path.encode("utf-8")) <= 4096
            and not path.startswith("/") and "\\" not in path
            and not any(ord(c) < 32 or ord(c) == 127 for c in path),
            "invalid path")
    parts = path.split("/")
    require(len(parts) <= 64 and all(p not in ("", ".", "..")
                                    and len(p.encode("utf-8")) <= 255 for p in parts),
            "invalid path parts")
    return parts

def validate_tree(pin, raw):
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_MANIFEST
            and hashlib.sha256(raw).hexdigest() == pin.manifest_sha256,
            "manifest identity")
    rows = {}
    for line in raw.splitlines():
        require(len(line) <= 16_384, "manifest line bound")
        row = decode(line)
        require(isinstance(row, dict) and {"path", "kind", "mode"} <= set(row)
                and set(row) <= {"path", "kind", "mode", "size", "target", "implicit", "sha256"},
                "manifest entry fields")
        path, kind, mode = row["path"], row["kind"], row["mode"]
        if path == ".":
            require(pin.format == "hs-tree" and kind == "dir", "unexpected root")
        else:
            path_parts(path)
        require(path not in rows and len(rows) < ENTRY_CAP, "duplicate or too many entries")
        require(kind in ("file", "dir", "symlink"), "unsupported entry type")
        require((kind == "dir" and mode is None and row.get("implicit") is True)
                or (type(mode) is int and (mode == 0o777 if kind == "symlink"
                    else 0 <= mode <= 0o777 and not mode & 0o022)), "unsafe mode")
        require("implicit" not in row or (kind == "dir" and mode is None
                and row["implicit"] is True), "implicit mode mismatch")
        size = row.get("size", 0)
        require(integer(size) and (kind == "file" and "size" in row or
                    kind != "file" and size == 0), "entry size")
        require("sha256" not in row or (kind == "file" and digest(row["sha256"])),
                "file digest")
        target = row.get("target")
        if kind == "symlink":
            require(isinstance(target, str) and target and not target.startswith("/")
                    and len(target.encode("utf-8")) <= 4096 and "\\" not in target
                    and not any(ord(c) < 32 or ord(c) == 127 for c in target),
                    "unsafe link target")
        else:
            require("target" not in row, "unexpected link target")
        rows[path] = Entry(path, kind, mode, size, target)
    require(pin.format != "hs-tree" or "." in rows, "missing explicit root")
    for path in tuple(rows):
        if path == ".":
            continue
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if parent not in rows:
                require(pin.format == "zip-reference" and len(rows) < ENTRY_CAP,
                        "missing parent")
                rows[parent] = Entry(parent, "dir", None, 0)
            require(rows[parent].kind == "dir", "non-directory parent")
    # Resolve links inside this archive namespace; no host filesystem access.
    for entry in rows.values():
        if entry.kind != "symlink":
            continue
        todo = deque(entry.path.split("/"))
        done = []
        hops = steps = 0
        while todo:
            steps += 1
            require(steps <= 4096, "link resolution bound")
            part = todo.popleft()
            if part in ("", "."):
                continue
            if part == "..":
                require(bool(done), "escaping link")
                done.pop()
                continue
            found = rows.get("/".join(done + [part]))
            require(found is not None, "dangling link")
            if found.kind == "symlink":
                hops += 1
                require(hops <= 64, "link cycle")
                todo.extendleft(reversed(found.target.split("/")))
            else:
                require(not todo or found.kind == "dir", "link through non-directory")
                done.append(part)
    require(len(rows) == pin.entries and Counter(e.kind for e in rows.values()) == dict(pin.counts)
            and sum(e.size for e in rows.values() if e.kind == "file") == pin.logical_bytes
            and sum(rounded(e.size, 4096) for e in rows.values() if e.kind == "file")
                == pin.regular_alloc_4096, "tree totals mismatch")
    return tuple(sorted(rows.values(), key=lambda e: (e.path.count("/"), e.path)))

def verify_archive(pin, stream):
    """Bounded read-only verification. Does not stage, extract or open paths."""
    h = hashlib.sha256()
    remaining = pin.archive_bytes
    while remaining:
        limit = min(remaining, 1024 * 1024)
        chunk = stream.read(limit)
        require(isinstance(chunk, bytes) and 0 < len(chunk) <= limit, "archive length")
        h.update(chunk)
        remaining -= len(chunk)
    require(stream.read(1) == b"" and h.hexdigest() == pin.archive_sha256,
            "archive identity")

class StaticStagingLedger:
    """Pure simulation of ordered pre-write charges; not an execution receipt.

    All failures latch. No actual writes/deletes, no approval flag, no runner API.
    """
    def __init__(self, manifests, block=4096):
        self._pins = pins()
        require(type(block) is int and 512 <= block <= 65536
                and block & (block - 1) == 0, "unsupported block")
        require(set(manifests) == {p.item for p in self._pins}, "manifest set")
        self._trees = tuple(validate_tree(p, manifests[p.item]) for p in self._pins)
        self.block = block
        self.bytes = AUX_BYTES
        self.entries = AUX_ENTRIES
        self.peak_bytes = self.bytes
        self.peak_entries = self.entries
        self.index = self.cursor = 0
        self.state = "READY"

    def _require(self, ok, reason):
        if not ok or self.state == "FAILED":
            self.state = "FAILED"
            raise Refused(reason)

    def _charge(self, n, entries):
        self._require(self.bytes + n <= BYTE_CAP and self.entries + entries <= ENTRY_CAP,
                      "modeled budget exceeded")
        self.bytes += n
        self.entries += entries
        self.peak_bytes = max(self.peak_bytes, self.bytes)
        self.peak_entries = max(self.peak_entries, self.entries)

    def begin(self, item):
        self._require(self.state == "READY" and self.index < len(self._pins),
                      "unexpected archive begin")
        p = self._pins[self.index]
        self._require(item == p.item, "wrong archive order")
        self._charge(rounded(p.archive_bytes, self.block), 1)
        self.cursor = 0
        self.state = "TREE"

    def next_entry(self, path):
        self._require(self.state == "TREE", "unexpected entry")
        tree = self._trees[self.index]
        self._require(self.cursor < len(tree) and path == tree[self.cursor].path,
                      "wrong or duplicate entry")
        e = tree[self.cursor]
        self._charge(rounded(e.size, self.block) if e.kind == "file" else self.block, 1)
        self.cursor += 1

    def release_model_archive(self):
        self._require(self.state == "TREE" and self.cursor == len(self._trees[self.index]),
                      "incomplete tree")
        # This is only a simulation of release, not evidence of physical deletion.
        self.bytes -= rounded(self._pins[self.index].archive_bytes, self.block)
        self.entries -= 1
        self.index += 1
        self.state = "COMPLETE" if self.index == len(self._pins) else "READY"

    def summary(self):
        self._require(self.state == "COMPLETE", "incomplete model")
        return {"result": "MODEL_ONLY", "execution": "HOLD",
                "physical_byte_cap": None, "physical_inode_cap": None,
                "peak_accounted_bytes": self.peak_bytes,
                "peak_accounted_entries": self.peak_entries,
                "retained_accounted_bytes": self.bytes,
                "retained_accounted_entries": self.entries,
                "qualified_profiles": {}, "reclaim_credit": 0}

def model(manifests, block=4096):
    ledger = StaticStagingLedger(manifests, block)
    for pin, tree in zip(ledger._pins, ledger._trees):
        ledger.begin(pin.item)
        for entry in tree:
            ledger.next_entry(entry.path)
        ledger.release_model_archive()
    return ledger.summary()
