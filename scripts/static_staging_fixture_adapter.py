"""Fixture-only adapter: virtual namespace and actual bounded in-memory bytes.

No filesystem writer, archive extractor, network, CLI or operational admission.
Observations, ownership and release are simulated, never physical receipts.
"""
from dataclasses import dataclass
import hashlib
import io
from scripts import static_staging_controller as model

MAX_FIXTURE_BYTES = 65536
MAX_FIXTURE_ENTRIES = 64


def refuse_operational_admission(*args, **kwargs):
    raise model.Refused("physical admission HOLD; fixture cannot authorize execution")


@dataclass(frozen=True)
class Observation:
    identity: tuple
    sequence: int
    free: int
    inodes: int
    external_bytes: int | None = 4096
    external_inodes: int | None = 1


class FixtureStore:
    """Simulated private root, not an abstraction over a real filesystem."""
    def __init__(self):
        self.identity = ("fixture-root", "fixture-owner", "fixture-device", "fixture-mount")
        self.owner = None
        self.nodes = {}
        self.archives = {}
        self.unrelated = b"unrelated sentinel"
        self.sequence = 0
        self.generation = 0
        self.mutations = 0
        self.short_write = False
        self.release_confirmed = True
        self.free = 20_000_000_000
        self.inodes = 100_000
        self.external_bytes = 4096
        self.external_inodes = 1

    def observe(self):
        self.sequence += 1
        return Observation(self.identity, self.sequence, self.free, self.inodes,
                           self.external_bytes, self.external_inodes)

    def put(self, key, entry, payload):
        # Actual byte copying is restricted to this in-memory fixture.
        data = bytes(bytearray(payload[:len(payload)//2] if self.short_write else payload))
        self.nodes[key] = (entry, data)
        self.mutations += 1
        return len(data)


class FixtureAdapter:
    """Requires an existing ledger built with tiny synthetic pins only."""
    def __init__(self, ledger, manifests, store):
        model.require(type(ledger) is model.StaticStagingLedger and
                      type(store) is FixtureStore and ledger.state == "READY" and
                      ledger.index == ledger.cursor == 0, "fresh fixture ledger")
        pins = ledger._pins
        model.require(0 < len(pins) <= 4 and
                      all(p.url == "https://example.invalid/fixture.zip" and
                          p.item.startswith("fixture-") and
                          0 < p.archive_bytes <= MAX_FIXTURE_BYTES for p in pins) and
                      sum(p.entries for p in pins) <= MAX_FIXTURE_ENTRIES and
                      sum(p.logical_bytes for p in pins) <= MAX_FIXTURE_BYTES,
                      "fixture-only pins")
        model.require(set(manifests) == {p.item for p in pins}, "fixture manifest set")
        self.hashes = {}
        self.expected = {}
        for pin, tree in zip(pins, ledger._trees):
            raw = manifests[pin.item]
            model.require(model.validate_tree(pin, raw) == tree, "fixture tree mismatch")
            rows = {r["path"]: r for r in map(model.decode, raw.splitlines())}
            for entry in tree:
                model.require(entry.mode is not None, "implicit mode unresolved")
                if entry.kind == "file":
                    h = rows[entry.path].get("sha256")
                    model.require(model.digest(h), "fixture requires content digest")
                    self.hashes[pin.item, entry.path] = h
                self.expected[pin.item, entry.path] = entry
        model.require(store.owner is None and not store.nodes and not store.archives,
                      "fixture root not exclusive")
        self.ledger = ledger
        self.store = store
        self.identity = store.identity
        self.token = object()
        store.owner = self.token
        store.generation += 1
        self.generation = store.generation
        self.sequence = 0
        self.phase = "READY"
        self.payload = {}
        self._verified_nodes = {}
        self._owned_nodes = {}
        self._owned_archives = {}
        self.last_observation = None

    def _fail(self, message, uncertain=False):
        if self.phase not in ("FAILED", "UNCERTAIN"):
            self.phase = "UNCERTAIN" if uncertain else "FAILED"
        self.ledger.state = "FAILED"
        raise model.Refused(message)

    def _check(self, condition, message, uncertain=False):
        if not condition or self.phase in ("FAILED", "UNCERTAIN"):
            self._fail(message, uncertain)

    def _identity(self):
        self._check(self.store.owner is self.token and self.store.identity == self.identity and
                    self.store.generation == self.generation,
                    "fixture identity drift", True)

    def _observe(self, initial=False):
        self._identity()
        self._check(self.store.nodes == self._owned_nodes and
                    self.store.archives == self._owned_archives,
                    "unexpected fixture contents", True)
        o = self.store.observe()
        self._check(o.identity == self.identity and type(o.sequence) is int and
                    o.sequence > self.sequence, "stale fixture observation", True)
        self.sequence = o.sequence
        self.last_observation = o
        self._check(all(model.integer(n) for n in
                        (o.free, o.inodes, o.external_bytes, o.external_inodes)),
                    "unknown fixture bound")
        # A conservative mock envelope only. Do not equate this to physical A/J.
        self._check(o.free >= max(model.BOOTSTRAP if initial else model.RESERVE,
                    model.RESERVE + model.BYTE_CAP + o.external_bytes) and
                    o.inodes > model.ENTRY_CAP + o.external_inodes,
                    "fixture observation below modeled bound")

    def _account(self, operation, *args):
        try:
            operation(*args)
        except model.Refused:
            self._fail("fixture accounting refused")

    def begin(self, item, blob):
        self._check(self.phase == "READY" and self.ledger.index < len(self.ledger._pins),
                    "unexpected fixture begin")
        p = self.ledger._pins[self.ledger.index]
        self._check(item == p.item and type(blob) is bytes and
                    len(blob) <= MAX_FIXTURE_BYTES, "fixture identity/order")
        try:
            model.verify_archive(p, io.BytesIO(blob))
            obj = model.decode(blob)
            model.require(type(obj) is dict, "fixture payload object")
            expected = {path: e for (name, path), e in self.expected.items()
                        if name == item and e.kind == "file"}
            model.require(set(obj) == set(expected), "fixture payload paths")
            payload = {}
            for path, e in expected.items():
                value = obj[path]
                model.require(type(value) is str and len(value) == 2*e.size,
                              "fixture payload size")
                b = bytes.fromhex(value)
                model.require(len(b) == e.size and hashlib.sha256(b).hexdigest() ==
                              self.hashes[item, path], "fixture content mismatch")
                payload[path] = b
        except (ValueError, TypeError):
            self._fail("fixture archive verification")
        self._observe(initial=self.ledger.index == 0)
        self._check(item not in self.store.archives, "archive already present")
        self._account(self.ledger.begin, item)
        self.store.archives[item] = blob
        self._owned_archives[item] = blob
        self.store.mutations += 1
        self.payload = payload
        self.phase = "TREE_STAGING"

    def write_entry(self, path):
        self._check(self.phase == "TREE_STAGING", "unexpected fixture write")
        tree = self.ledger._trees[self.ledger.index]
        self._check(self.ledger.cursor < len(tree) and
                    path == tree[self.ledger.cursor].path, "unexpected fixture entry")
        e = tree[self.ledger.cursor]
        item = self.ledger._pins[self.ledger.index].item
        key = (item, path)
        self._observe()
        self._check(key not in self.store.nodes, "fixture destination conflict", True)
        if "/" in path:
            parent = self.store.nodes.get((item, path.rsplit("/", 1)[0]))
            self._check(parent is not None and parent[0].kind == "dir" and
                        parent == self._verified_nodes.get((item, path.rsplit("/", 1)[0])),
                        "fixture parent drift", True)
        payload = self.payload[path] if e.kind == "file" else b""
        self._account(self.ledger.next_entry, path)
        try:
            n = self.store.put(key, e, payload)
        except Exception:
            self._fail("fixture write exception", True)
        if key in self.store.nodes:
            self._owned_nodes[key] = self.store.nodes[key]
        self._check(n == len(payload) and self.store.nodes.get(key) == (e, payload),
                    "fixture partial write", True)
        self._verified_nodes[key] = (e, payload)

    def verify_tree(self):
        self._check(self.phase == "TREE_STAGING" and
                    self.ledger.cursor == len(self.ledger._trees[self.ledger.index]),
                    "fixture tree incomplete")
        self._observe()
        self._check(self.store.nodes == self._verified_nodes, "fixture tree drift", True)
        self.phase = "TREE_VERIFIED"

    def release(self):
        self._check(self.phase == "TREE_VERIFIED", "unverified fixture release")
        self._observe()
        p = self.ledger._pins[self.ledger.index]
        archive = self.store.archives.get(p.item)
        self._check(type(archive) is bytes and len(archive) == p.archive_bytes and
                    hashlib.sha256(archive).hexdigest() == p.archive_sha256 and
                    self.store.release_confirmed is True,
                    "fixture release unconfirmed", True)
        del self.store.archives[p.item]
        del self._owned_archives[p.item]
        self.store.mutations += 1
        self._account(self.ledger.release_model_archive)
        self.payload = {}
        self.phase = "COMPLETE" if self.ledger.state == "COMPLETE" else "READY"

    def finalize(self):
        self._check(self.phase == "COMPLETE" and not self.store.archives,
                    "incomplete fixture receipt", True)
        self._observe()
        self._check(self.store.nodes == self._verified_nodes and
                    set(self.store.nodes) == set(self.expected),
                    "fixture final drift", True)
        result = self.ledger.summary()
        self.phase = "FINALIZED"
        return {**result, "result": "FIXTURE_ONLY", "physical_receipt": None,
                "fixture_entries": len(self.store.nodes),
                "fixture_identity": self.identity,
                "fixture_generation": self.generation,
                "fixture_observation_sequence": self.sequence,
                "fixture_artifacts": tuple((p.item, p.archive_sha256, p.manifest_sha256)
                                           for p in self.ledger._pins)}

    def interrupt(self):
        self._fail("fixture interrupted without receipt", True)

    def cleanup(self):
        # Failure latch stays intact. Only discard an exactly owned virtual root.
        if (self.store.owner is not self.token or self.store.identity != self.identity or
                self.store.generation != self.generation or
                self.store.nodes != self._owned_nodes or self.store.archives != self._owned_archives):
            self._fail("fixture cleanup ownership unknown", True)
        if self.phase not in ("FINALIZED", "FAILED", "UNCERTAIN"):
            self._fail("fixture cleanup before terminal state", True)
        self.store.nodes.clear()
        self.store.archives.clear()
        self.store.owner = None
        self._owned_nodes.clear()
        self._owned_archives.clear()
        self.store.mutations += 1
        # No model refund or change of terminal verdict.
