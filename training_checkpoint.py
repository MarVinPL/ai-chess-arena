"""#451 B3C: private synthetic checkpoint store, no loader or execution.

All writers/readers cooperate with a single inode-pinned storage flock.
The authoritative lifecycle SQLite owns the reservations and CAS. Never
open a raw descriptor of its inode. This is a trusted Linux fixture, not
an OS sandbox for arbitrary Python callbacks or a production storage quota.
"""
from __future__ import annotations

from contextlib import contextmanager, closing
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
import hmac
import ctypes
import inspect
import json
import os
from pathlib import Path
import secrets
import stat
import sqlite3
import threading
import time

from training_backend import AdmissionPermit, AttemptRef, Backend, BackendScope, ContractError, _id, _int, MAX_AGE_SECONDS, digest, lineage_digest, ProfileEvidence
from training_lifecycle import (
    CHECKPOINT_STORE_CAP_BYTES, IsolatedTrainingLedger, _ACTIVE, _guard_bytes, _hex, fcntl, _resume_info,
)

# Conservative logical charging model for this explicit synthetic store:
# precharge the bounded control namespace and journal/metadata budget; each
# ticket retains a fixed metadata envelope even after its data is deleted.
# File/directory allocation allowance is checked against st_blocks, with
# filesystem capacity/inodes separately checked before any data growth.
BASE_BYTES = 8 * 1024 * 1024
ROOT_BYTES = 1024 * 1024
METADATA_BYTES = 4 * 1024 * 1024
ALLOCATION_BYTES = 65536
DIR_BYTES = 4 * ALLOCATION_BYTES
MANIFEST_MAX = 256 * 1024
STATE_MAX = 65536
MAX_FILES = 256
MAX_RECORDS = (CHECKPOINT_STORE_CAP_BYTES - BASE_BYTES) // METADATA_BYTES
ROOT_NAME = "training-checkpoints-fixture"
ANCHOR_NAME = "training-checkpoints-fixture.identity"
LOCK_NAME = "store.lock"
MANIFEST_NAME = "manifest.json"
_CP_RECEIPT_KINDS = {"CP_RESERVE":"RESERVED", "CP_PROMOTE":"COMMITTED",
                     "CP_DELETE_INTENT":"DELETE_INTENT", "CP_DELETE_DONE":"DELETED"}
_STORAGE_ACTIVE = threading.local()
_DTYPES = {"bf16": 2, "f32": 4, "i64": 8}
_TENSOR_ROLES = ("adapter", "optimizer-m", "optimizer-v")
_BASE_ROLES = (*_TENSOR_ROLES, "optimizer", "scheduler", "rng-python", "rng-cpu", "sampler")


def _deny(code="CHECKPOINT_EVIDENCE"):
    raise ContractError(code)


def _sha(data):
    return sha256(data).hexdigest()


def _json(raw, maximum=MANIFEST_MAX):
    if type(raw) is not bytes or not 0 < len(raw) <= maximum:
        _deny()
    try:
        value = json.loads(raw)
        if type(value) is not dict or _guard_bytes(value) != raw:
            _deny()
        return value
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        if isinstance(exc, ContractError):
            raise
        raise ContractError("CHECKPOINT_EVIDENCE") from exc


def _exact(value, keys):
    if type(value) is not dict or set(value) != set(keys.split()):
        _deny()


def _digest(value):
    return _sha(_guard_bytes(value))


def _signature(key, role, payload):
    return hmac.new(key, ("arena-checkpoint-v1:" + role).encode() + b"\0" + payload, sha256).hexdigest()


def _verify(key, role, payload, signature):
    if not _hex(signature, 64) or not hmac.compare_digest(_signature(key, role, payload), signature):
        _deny("CHECKPOINT_UNAUTHORIZED")


def _ref(value):
    try:
        _exact(value, "scope task_id operation_id attempt_id lease_id generation schema")
        scope = value["scope"]
        _exact(scope, "account_ref backend resource_ref schema")
        ref = AttemptRef(BackendScope(scope["account_ref"], Backend(scope["backend"]),
                                      scope["resource_ref"], scope["schema"]),
                         value["task_id"], value["operation_id"], value["attempt_id"],
                         value["lease_id"], value["generation"], value["schema"])
        if not ref.valid() or _guard_bytes(asdict(ref)) != _guard_bytes(value):
            _deny()
        return ref
    except (TypeError, KeyError, ValueError) as exc:
        if isinstance(exc, ContractError):
            raise
        raise ContractError("CHECKPOINT_EVIDENCE") from exc


@dataclass(frozen=True)
class CheckpointManifestV1:
    """Canonical producer statement; coordinator assigns immutable revision."""
    payload: bytes
    signature: str


@dataclass(frozen=True)
class CheckpointReceiptV1:
    checkpoint_id: str
    revision: str
    manifest_sha256: str
    state: str
    step: int

    @property
    def synthetic(self):
        return True

    @property
    def live_allowed(self):
        return False


@dataclass(frozen=True)
class CheckpointProfile:
    """Pinned full synthetic runtime identity, independently configured.

    Tensor layout is exact for this toy runtime; no real ML state is loaded.
    The immutable request/lineage/profile digests bind model, tokenizer,
    dataset, plan, LoRA configuration and step bound to the B2 attempt.
    """
    scope: BackendScope
    lineage_sha256: str
    profile_sha256: str
    code_revision: str
    runtime_lock_sha256: str
    abi: str
    platform: str
    precision: str
    hardware: str
    subset_sha256: str
    order_sha256: str
    seed: int
    target_modules: tuple[str, ...]
    tensors: tuple[tuple[str, str, tuple[int, ...]], ...]
    max_steps: int
    gpu_rng: bool
    scaler: bool

    def valid(self):
        if not (type(self.scope) is BackendScope and self.scope.valid()
                and all(_hex(v, 64) for v in (self.lineage_sha256, self.profile_sha256,
                    self.runtime_lock_sha256, self.subset_sha256, self.order_sha256))
                and _hex(self.code_revision, 40)
                and all(_id(v) for v in (self.abi, self.platform))
                and self.precision in ("bf16", "f32") and self.hardware in ("large", "xlarge")
                and _int(self.seed) and _int(self.max_steps, 1)
                and type(self.gpu_rng) is bool and type(self.scaler) is bool
                and type(self.target_modules) is tuple and 0 < len(self.target_modules) <= 64
                and all(_id(v) for v in self.target_modules)
                and len(set(self.target_modules)) == len(self.target_modules)
                and type(self.tensors) is tuple and len(self.tensors) == 3):
            return False
        for item, role in zip(self.tensors, _TENSOR_ROLES):
            if (type(item) is not tuple or len(item) != 3 or item[0] != role
                    or type(item[1]) is not str or item[1] not in _DTYPES
                    or type(item[2]) is not tuple or not 0 < len(item[2]) <= 8
                    or not all(_int(x, 1, CHECKPOINT_STORE_CAP_BYTES) for x in item[2])):
                return False
            if _tensor_size(item[1], item[2]) > CHECKPOINT_STORE_CAP_BYTES:
                return False
        return True


def _tensor_size(dtype, shape):
    total = _DTYPES[dtype]
    for dim in shape:
        total *= dim
        if total > CHECKPOINT_STORE_CAP_BYTES:
            return total
    return total


def _file_charge(files, manifest_size):
    # No dedup/compression credit. One namespace copy, including manifest,
    # each file allocation allowance and directory allocation allowance.
    return DIR_BYTES + manifest_size + ALLOCATION_BYTES + sum(f["size"] + ALLOCATION_BYTES for f in files)


def charged_bytes(charges):
    """Checked aggregate model, all history included; no actual allocation."""
    total = BASE_BYTES
    count = 0
    for reserved, metadata, observed, released in charges:
        count += 1
        if count > MAX_RECORDS:
            _deny("STORAGE_HOLD")
        if (not _int(reserved, 1, CHECKPOINT_STORE_CAP_BYTES)
                or metadata != METADATA_BYTES or type(metadata) is not int
                or not _int(observed, 0, CHECKPOINT_STORE_CAP_BYTES)
                or type(released) is not int or released not in (0, 1)):
            _deny("STORAGE_HOLD")
        total += metadata + (0 if released else max(reserved, observed))
        if total > CHECKPOINT_STORE_CAP_BYTES:
            _deny("STORAGE_HOLD")
    return total


def _safe_source(source):
    return callable(source) and all(not (inspect.iscoroutinefunction(f) or inspect.isgeneratorfunction(f)
        or inspect.isasyncgenfunction(f)) for f in (source,getattr(source,"__call__",None)))


@contextmanager
def closing_fd(fd):
    try:
        yield fd
    finally:
        os.close(fd)


def _rename_noreplace(root, old, new):
    # Linux RENAME_NOREPLACE: no destructive rename even of an empty directory.
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "renameat2", None)
    if fn is None:
        _deny("STORAGE_HOLD")
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(root, os.fsencode(old), root, os.fsencode(new), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _node_identity(st):
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


class FixtureCheckpointStore:
    """Explicit local fixture initialization. Four independent scoped keys.

    Trusted synchronous readback/inventory sources must invoke the supplied
    single-use scanner and sign its result; no public raw verification ACK.
    They cannot fork, reenter, retain handles/copies or mutate the store.
    All source and key configuration is a trusted fixture input.
    """

    def __init__(self, ledger, *, profiles, keys, readback_source, inventory_source, create=False):
        if (type(ledger) is not IsolatedTrainingLedger or type(create) is not bool
                or type(profiles) is not tuple or not 0 < len(profiles) <= 256
                or any(type(p) is not CheckpointProfile or not p.valid() or p.scope not in ledger._map for p in profiles)
                or type(keys) is not dict or set(keys) != {"producer", "readback", "inventory", "delete"}
                or any(type(k) is not bytes or len(k) != 32 for k in keys.values())
                or len(set(keys.values())) != 4
                or set(keys.values()) & {x[0] for x in (*ledger._terminal_config.values(),*ledger._settlement_config.values())}
                or any(type(role) is bytes and role in keys.values() for role in
                    (ledger._operator,ledger._observer,ledger._reader,ledger._stop,ledger._recovery))
                or not _safe_source(readback_source) or not _safe_source(inventory_source)):
            _deny("CHECKPOINT_CONFIGURATION")
        self.ledger = ledger
        self.root = ledger.path.parent / ROOT_NAME
        self._keys = dict(keys)
        self._profiles = {(p.scope, p.lineage_sha256, p.profile_sha256): p for p in profiles}
        if len(self._profiles) != len(profiles):
            _deny("CHECKPOINT_CONFIGURATION")
        self._config = _digest({"profiles": sorted(_guard_bytes(asdict(p)).decode() for p in profiles),
                                "key_fingerprints": {k: _sha(v) for k, v in keys.items()}})
        self._readback_source, self._inventory_source = readback_source, inventory_source
        self._identity = None
        self._init_account = min(p.scope.account_ref for p in profiles)
        if create:
            self._initialize(self._init_account)
        with self._lock() as root:
            graph = self._snapshot()
            self._inventory(root, graph)

    def _identity_body(self, root, lock):
        rs, ls = os.fstat(root), os.fstat(lock)
        if (not stat.S_ISDIR(rs.st_mode) or rs.st_mode & 0o077
                or not stat.S_ISREG(ls.st_mode) or ls.st_mode & 0o077 or ls.st_nlink != 1
                or rs.st_dev != ls.st_dev or rs.st_dev != os.stat(self.ledger.path,follow_symlinks=False).st_dev or ls.st_size != 0
                or not os.path.samestat(rs, os.stat(self.root, follow_symlinks=False))
                or not os.path.samestat(ls, os.stat(LOCK_NAME, dir_fd=root, follow_symlinks=False))):
            _deny("STORAGE_IDENTITY")
        return _guard_bytes({"schema": 1, "store_uuid": self.ledger._store_uuid,
            "root_device": rs.st_dev, "root_inode": rs.st_ino,
            "lock_device": ls.st_dev, "lock_inode": ls.st_ino, "config_sha256": self._config,
            "base_bytes": BASE_BYTES, "root_bytes": ROOT_BYTES, "metadata_bytes": METADATA_BYTES,"page_size":4096,"metadata_multiplier":4,
            "allocation_bytes": ALLOCATION_BYTES, "cap_bytes": CHECKPOINT_STORE_CAP_BYTES})

    def _initialize(self, account):
        # Base control/metadata allowance is implicit in the fixed policy
        # from explicit ledger creation; no checkpoint payload exists yet.
        with self.ledger._read() as db:
            if any(db.execute("SELECT 1 FROM "+t+" LIMIT 1").fetchone() for t in (
                    "training_checkpoint_store","training_checkpoints","training_storage_charges",
                    "training_checkpoint_receipts","training_checkpoint_heads","training_checkpoint_pins")):
                _deny("STORAGE_IDENTITY")
        if os.path.lexists(self.root) or os.path.lexists(self.root.parent/ANCHOR_NAME):
            _deny("STORAGE_IDENTITY")
        try:
            with closing_fd(os.open(self.root.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)) as parent:
                self._free(parent, BASE_BYTES, 2)
            self._barrier()
            os.mkdir(self.root, 0o700)
            with self._root_fd() as root:
                fd = os.open(LOCK_NAME, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=root)
                try:
                    os.fsync(fd)
                    os.fsync(root)
                finally:
                    os.close(fd)
            parent = os.open(self.root.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
            with self._lock(initializing=True) as root:
                self._create_anchor(self._identity)
                with self.ledger._guard() as guard, self.ledger._write((guard, account, "CP_INIT", _sha(self._identity))) as db:
                    guard.ensure(2)
                    self._check_history(db,guard)
                    self.ledger._check_reservations(db)
                    if db.execute("SELECT 1 FROM training_checkpoint_store").fetchone():
                        _deny("STORAGE_IDENTITY")
                    db.execute("INSERT INTO training_checkpoint_store VALUES (1,?,?)",
                               (self._identity, _sha(self._identity)))
                    self._check_history(db,guard,proposed=(account,"CP_INIT",_sha(self._identity)))
        except OSError as exc:
            raise ContractError("STORAGE_HOLD") from exc

    def _create_anchor(self,identity):
        if len(identity)>STATE_MAX:
            _deny("STORAGE_IDENTITY")
        with closing_fd(os.open(self.root.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)) as parent:
            with closing_fd(os.open(ANCHOR_NAME,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)) as fd:
                if os.write(fd,identity)!=len(identity):
                    _deny("STORAGE_SHORT_WRITE")
                os.fsync(fd)
            os.fsync(parent)

    def _anchor(self):
        # Independent initialization anchor: never rebuild from DB or root on
        # reopen. Stat before open to avoid SQLite hardlink/POSIX lock loss.
        with closing_fd(os.open(self.root.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)) as parent:
            st=self._file_stat(parent,ANCHOR_NAME)
            if not 0<st.st_size<=STATE_MAX or st.st_blocks*512>STATE_MAX+ALLOCATION_BYTES:
                _deny("STORAGE_IDENTITY")
            with closing_fd(os.open(ANCHOR_NAME,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)) as fd:
                if not os.path.samestat(st,os.fstat(fd)):
                    _deny("STORAGE_IDENTITY")
                raw=os.read(fd,STATE_MAX+1)
                if len(raw)!=st.st_size or os.read(fd,1) or _node_identity(os.fstat(fd))!=_node_identity(st):
                    _deny("STORAGE_IDENTITY")
            _json(raw,STATE_MAX)
            return raw

    @contextmanager
    def _root_fd(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def _lock(self, initializing=False):
        if fcntl is None or getattr(_ACTIVE, "held", False) or getattr(_STORAGE_ACTIVE, "held", False):
            _deny("STORAGE_LOCK_ORDER")
        try:
            with self._root_fd() as root:
                st = os.stat(LOCK_NAME, dir_fd=root, follow_symlinks=False)
                # Stat before open: a hardlink to SQLite must never be opened.
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_mode & 0o077:
                    _deny("STORAGE_IDENTITY")
                if os.path.samestat(st, os.stat(self.ledger.path, follow_symlinks=False)):
                    _deny("STORAGE_IDENTITY")
                lock = os.open(LOCK_NAME, os.O_RDWR | os.O_NOFOLLOW, dir_fd=root)
                try:
                    deadline = time.monotonic() + 2
                    while True:
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if time.monotonic() >= deadline:
                                _deny("STORAGE_BUSY")
                            time.sleep(.01)
                    if not os.path.samestat(st, os.fstat(lock)):
                        _deny("STORAGE_IDENTITY")
                    identity = self._identity_body(root, lock)
                    if initializing:
                        self._identity = identity
                    else:
                        if self._anchor()!=identity:
                            _deny("STORAGE_IDENTITY")
                        with self.ledger._read() as db:
                            if db.execute("SELECT identity,sha256 FROM training_checkpoint_store").fetchall() != [(identity, _sha(identity))]:
                                _deny("STORAGE_IDENTITY")
                        if self._identity is not None and self._identity != identity:
                            _deny("STORAGE_IDENTITY")
                        self._identity = identity
                    _STORAGE_ACTIVE.held = True
                    yield root
                finally:
                    _STORAGE_ACTIVE.held = False
                    os.close(lock)
        except OSError as exc:
            raise ContractError("STORAGE_HOLD") from exc

    def _manifest(self, statement):
        try:
            return self._manifest_checked(statement)
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError) as exc:
            if isinstance(exc,ContractError):
                raise
            raise ContractError("CHECKPOINT_EVIDENCE") from exc

    def _manifest_checked(self, statement):
        if type(statement) is not CheckpointManifestV1 or type(statement.payload) is not bytes:
            _deny()
        raw = statement.payload
        body = _json(raw)
        _verify(self._keys["producer"], "producer", raw, statement.signature)
        _exact(body, "schema origin store_uuid checkpoint_id ref request request_sha256 lineage_sha256 "
                     "profile_sha256 runtime resource_id mapping_rev incarnation previous_checkpoint "
                     "previous_manifest_sha256 step sampler_cursor accumulation_index observed_at expected_rev files total_bytes")
        ref = _ref(body["ref"])
        if (type(body["schema"]) is not int or body["schema"] != 1
                or body["origin"] != "SYNTHETIC_FIXTURE" or body["store_uuid"] != self.ledger._store_uuid
                or not _id(body["checkpoint_id"]) or not _id(body["resource_id"])
                or not _hex(body["request_sha256"], 64) or not _hex(body["lineage_sha256"], 64)
                or not _hex(body["profile_sha256"], 64) or not _hex(body["incarnation"], 64)
                or type(body["mapping_rev"]) is not int or body["mapping_rev"] != 1
                or not _int(body["step"], 1) or not _int(body["sampler_cursor"], 1)
                or not _int(body["total_bytes"],1,CHECKPOINT_STORE_CAP_BYTES)
                or type(body["accumulation_index"]) is not int or body["accumulation_index"] != 0
                or not _int(body["observed_at"]) or not _int(body["expected_rev"], 1, 2)):
            _deny()
        prev, prevsha = body["previous_checkpoint"], body["previous_manifest_sha256"]
        if not ((prev is None and prevsha is None) or (_id(prev) and _hex(prevsha, 64))):
            _deny()
        profile = self._profiles.get((ref.scope, body["lineage_sha256"], body["profile_sha256"]))
        if (profile is None or _guard_bytes(body["runtime"]) != _guard_bytes(asdict(profile))
                or body["step"] > profile.max_steps or body["resource_id"] != self.ledger._map.get(ref.scope)):
            _deny("CHECKPOINT_PROFILE")
        if (type(body["request"]) is not dict or len(_guard_bytes({k:v for k,v in body.items() if k!="files"})) > STATE_MAX):
            _deny()
        request = body["request"]
        if (_digest(request) != body["request_sha256"] or request.get("plan", {}).get("hardware") != profile.hardware
                or request.get("dataset", {}).get("split") != "train"
                or _digest({k: v for k, v in request.items() if k not in ("operation_id", "attempt_id")}) != body["lineage_sha256"]):
            _deny("CHECKPOINT_BINDING")
        files = body["files"]
        roles = set(_BASE_ROLES)
        if profile.gpu_rng:
            roles.add("rng-gpu")
        if profile.scaler:
            roles.add("scaler")
        if type(files) is not list or not 0 < len(files) <= MAX_FILES:
            _deny("CHECKPOINT_INCOMPLETE")
        seen = set()
        tensors = {r: (d, list(s)) for r, d, s in profile.tensors}
        for f in files:
            _exact(f, "role name format size sha256 dtype shape tensor_id")
            role = f["role"]
            if (type(role) is not str or role not in roles or role in seen
                    or not _hex(f["sha256"], 64) or not _int(f["size"], 1, CHECKPOINT_STORE_CAP_BYTES)):
                _deny("CHECKPOINT_INCOMPLETE")
            seen.add(role)
            if role in tensors:
                dtype, shape = tensors[role]
                if (f["name"] != role + ".bin" or f["format"] != "raw-le-v1"
                        or f["dtype"] != dtype or _guard_bytes(f["shape"]) != _guard_bytes(shape)
                        or f["tensor_id"] != role or f["size"] != _tensor_size(dtype, shape)):
                    _deny("CHECKPOINT_FORMAT")
            elif (f["name"] != role + ".json" or f["format"] != "canonical-json-v1"
                    or f["dtype"] is not None or f["shape"] is not None or f["tensor_id"] is not None
                    or f["size"] > STATE_MAX):
                _deny("CHECKPOINT_FORMAT")
        if seen != roles or files != sorted(files, key=lambda f: f["role"]):
            _deny("CHECKPOINT_INCOMPLETE")
        if sum(f["size"] for f in files)!=body["total_bytes"]:
            _deny("CHECKPOINT_SIZE")
        return body, ref, profile

    def _wrapped(self, raw):
        value = _json(raw)
        _exact(value, "revision producer_payload producer_signature")
        if not _hex(value["revision"], 32):
            _deny()
        body, ref, profile = self._manifest(CheckpointManifestV1(_guard_bytes(value["producer_payload"]), value["producer_signature"]))
        return value["revision"], body, ref, profile

    def _attempt(self, db, body, ref, profile):
        row = db.execute("""SELECT a.id,a.state,a.state_rev,a.dispatch_claim,a.resource_id,a.generation,
            a.request_sha256,a.request_payload,a.profile_sha256,a.lease_id,a.external_attempt_id,
            a.mapping_rev,t.lineage_sha256,t.current_attempt_id,e.incarnation,e.claimed_at
            FROM training_attempts a JOIN training_tasks t ON t.task_id=a.task_id
            JOIN training_execution_claims e ON e.attempt_id=a.id
            WHERE a.task_id=? AND a.account_ref=? AND a.operation_id=?""",
            (ref.task_id, ref.scope.account_ref, ref.operation_id)).fetchone()
        if (row is None or row[3:13] != (1, body["resource_id"], ref.generation, body["request_sha256"],
                _guard_bytes(body["request"]), body["profile_sha256"], ref.lease_id, ref.attempt_id,
                body["mapping_rev"], body["lineage_sha256"])
                or row[14] != body["incarnation"] or body["observed_at"] < row[15]):
            _deny("CHECKPOINT_BINDING")
        registered = db.execute("""SELECT profile_digest,profile_payload FROM training_fixture_profiles
            WHERE account_ref=? AND backend=? AND resource_ref=? AND profile_id=?""",
            (*self.ledger._scope_key(ref.scope), body["request"]["profile_id"])).fetchone()
        if (registered is None or registered[0] != profile.profile_sha256 or _sha(registered[1]) != registered[0]
                or _json(registered[1], STATE_MAX).get("max_optimizer_steps") != profile.max_steps):
            _deny("CHECKPOINT_PROFILE")
        return row[0], row[1], row[2], row[13]

    @staticmethod
    def _rows(db, table):
        cursor = db.execute("SELECT * FROM " + table)
        names = [c[0] for c in cursor.description]
        return [dict(zip(names, row)) for row in cursor]

    @staticmethod
    def _receipt_body(row, kind, **extra):
        return {"schema": 1, "origin": "SYNTHETIC_FIXTURE", "kind": kind,
                "checkpoint_id": row["checkpoint_id"], "revision": row["revision"],
                "manifest_sha256": row["sha256"], "task_id": row["task_id"],
                "attempt_id": row["attempt_id"], "step": row["step"], **extra}

    def _record(self, db, row, kind, **extra):
        payload = _guard_bytes(self._receipt_body(row, kind, **extra))
        if len(payload) > STATE_MAX:
            _deny()
        db.execute("INSERT INTO training_checkpoint_receipts VALUES (?,?,?,?)",
                   (row["checkpoint_id"], kind, payload, _sha(payload)))

    @staticmethod
    def _expected_files(row, body):
        result = [{"name": f["name"], "size": f["size"], "sha256": f["sha256"]} for f in body["files"]]
        result.append({"name": MANIFEST_NAME, "size": len(row["manifest"]), "sha256": row["sha256"]})
        return sorted(result, key=lambda x: x["name"])

    def _proof_challenge(self, row, kind):
        return {"schema": 1, "origin": "SYNTHETIC_FIXTURE", "kind": kind,
                "store_uuid": self.ledger._store_uuid, "checkpoint_id": row["checkpoint_id"],
                "revision": row["revision"], "manifest_sha256": row["sha256"], "nonce": secrets.token_hex(32)}

    def _check_proof(self, row, kind, proof, expected=None):
        _exact(proof, "payload signature")
        payload = proof["payload"]
        _exact(payload, "challenge result")
        c = payload["challenge"]
        _exact(c, "schema origin kind store_uuid checkpoint_id revision manifest_sha256 nonce")
        if (type(c["schema"]) is not int or c["schema"] != 1 or c["origin"] != "SYNTHETIC_FIXTURE"
                or c["kind"] != kind or c["store_uuid"] != self.ledger._store_uuid
                or (c["checkpoint_id"], c["revision"], c["manifest_sha256"]) !=
                   (row["checkpoint_id"], row["revision"], row["sha256"])
                or not _hex(c["nonce"], 64)):
            _deny("CHECKPOINT_PROOF")
        _verify(self._keys[kind], kind, _guard_bytes(payload), proof["signature"])
        if expected is not None and _guard_bytes(payload["result"]) != _guard_bytes(expected):
            _deny("CHECKPOINT_PROOF")
        return payload["result"]

    def _check_delete(self, row, proof):
        _exact(proof, "payload signature")
        body = proof["payload"]
        _exact(body, "schema origin store_uuid checkpoint_id revision manifest_sha256 plan_sha256 delete_id")
        if (type(body["schema"]) is not int or body["schema"] != 1 or body["origin"] != "SYNTHETIC_FIXTURE"
                or body["store_uuid"] != self.ledger._store_uuid or not _id(body["delete_id"])
                or not _hex(body["plan_sha256"], 64)
                or (body["checkpoint_id"], body["revision"], body["manifest_sha256"]) !=
                   (row["checkpoint_id"], row["revision"], row["sha256"])):
            _deny("CHECKPOINT_DELETE_BINDING")
        _verify(self._keys["delete"], "delete", _guard_bytes(body), proof["signature"])

    @staticmethod
    def _metadata_budget(db,count):
        # Count actual CP table and index pages plus all freelist pages.
        # Fourfold envelope covers main pages, rollback copies, index/split
        # allowance and journal headers; base includes root/anchor and
        # bounded admission journal/control pages. Unknown accounting HOLD.
        try:
            page=db.execute("PRAGMA page_size").fetchone()[0]
            if page!=4096:
                _deny("STORAGE_HOLD")
            allocated=db.execute("""SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN
                (SELECT name FROM sqlite_master WHERE tbl_name LIKE 'training_checkpoint%' OR tbl_name LIKE 'training_resume%' OR tbl_name='training_storage_charges')""").fetchone()[0]
            free=db.execute("PRAGMA freelist_count").fetchone()[0]*page
            if (not _int(allocated) or not _int(free) or
                    4*(allocated+free)+ROOT_BYTES+2*1024*1024+STATE_MAX+ALLOCATION_BYTES > BASE_BYTES+count*METADATA_BYTES):
                _deny("STORAGE_HOLD")
        except sqlite3.Error as exc:
            raise ContractError("STORAGE_HOLD") from exc

    def _graph(self, db):
        """Metadata only. No storage lock acquisition or file I/O here.

        B2 control never calls this validator. Checkpoint-specific damage
        cannot prevent an otherwise qualified independent T4/T6.
        """
        try:
            self.ledger._check_reservations(db)
            if db.execute("SELECT identity,sha256 FROM training_checkpoint_store").fetchall() != [(self._identity, _sha(self._identity))]:
                _deny("STORAGE_IDENTITY")
            count=db.execute("SELECT count(*) FROM training_checkpoints").fetchone()[0]
            if count > MAX_RECORDS:
                _deny("STORAGE_HOLD")
            self._metadata_budget(db,count)
            rows = {r["checkpoint_id"]: r for r in self._rows(db, "training_checkpoints")}
            charges = {r["checkpoint_id"]: r for r in self._rows(db, "training_storage_charges")}
            if set(rows) != set(charges):
                _deny("STORAGE_LEDGER")
            receipts = {}
            for r in self._rows(db, "training_checkpoint_receipts"):
                if _sha(r["payload"]) != r["sha256"]:
                    _deny("STORAGE_LEDGER")
                receipts[(r["checkpoint_id"], r["kind"])] = _json(r["payload"], STATE_MAX)
            expected_receipts = set()
            committed = {}
            delete_ids = set()
            for cp, row in rows.items():
                revision, body, ref, profile = self._wrapped(row["manifest"])
                aid, actual_state, actual_rev, actual_head = self._attempt(db, body, ref, profile)
                if (cp != body["checkpoint_id"] or row["task_id"] != ref.task_id or row["attempt_id"] != aid
                        or row["revision"] != revision or row["sha256"] != _sha(row["manifest"])
                        or row["step"] != body["step"] or row["reserved_rev"] != body["expected_rev"]
                        or not _int(row["reserved_at"]) or not 0 <= row["reserved_at"] - body["observed_at"] <= MAX_AGE_SECONDS):
                    _deny("STORAGE_LEDGER")
                binding=_resume_info(db,aid)
                if binding is not None and row["step"]<=binding[0]["step"]:
                    _deny("STORAGE_LEDGER")
                charge = charges[cp]
                budget = _file_charge(body["files"], len(row["manifest"]))
                if charge["reserved_bytes"] != budget or charge["metadata_bytes"] != METADATA_BYTES:
                    _deny("STORAGE_LEDGER")
                reserved = self._receipt_body(row, "RESERVED", reserved_at=row["reserved_at"],
                    reserved_rev=row["reserved_rev"], reserved_bytes=budget, metadata_bytes=METADATA_BYTES)
                if receipts.get((cp, "RESERVED")) != reserved:
                    _deny("STORAGE_LEDGER")
                expected_receipts.add((cp, "RESERVED"))
                proof = receipts.get((cp, "COMMITTED"))
                if proof is not None:
                    _exact(proof, "schema origin kind checkpoint_id revision manifest_sha256 task_id attempt_id step "
                                  "readback accepted_at accepted_state accepted_rev observed_bytes")
                    result = self._check_proof(row, "readback", proof["readback"])
                    _exact(result, "files_sha256 observed_bytes inventory_sha256")
                    if (result["files_sha256"] != _digest(self._expected_files(row, body))
                            or not _hex(result["inventory_sha256"],64)
                            or not _int(result["observed_bytes"], 1, budget)
                            or proof["observed_bytes"] != result["observed_bytes"]
                            or not _int(proof["accepted_at"], row["reserved_at"])
                            or not self._promotion_state(row, proof["accepted_state"], proof["accepted_rev"])
                            or proof["accepted_rev"]>actual_rev
                            or _guard_bytes(proof) != _guard_bytes(self._receipt_body(row, "COMMITTED",
                                readback=proof["readback"], accepted_at=proof["accepted_at"],
                                accepted_state=proof["accepted_state"], accepted_rev=proof["accepted_rev"],
                                observed_bytes=result["observed_bytes"]))):
                        _deny("STORAGE_LEDGER")
                    expected_receipts.add((cp, "COMMITTED"))
                    committed.setdefault(row["task_id"], []).append(row)
                observed = proof["observed_bytes"] if proof else 0
                if charge["observed_bytes"] != observed:
                    _deny("STORAGE_LEDGER")
                intent = receipts.get((cp, "DELETE_INTENT"))
                done = receipts.get((cp, "DELETED"))
                if intent is not None:
                    _exact(intent, "schema origin kind checkpoint_id revision manifest_sha256 task_id attempt_id step authorization prior plan")
                    self._validate_delete_plan(row, intent["plan"], intent["authorization"], body)
                    self._check_delete(row, intent["authorization"])
                    did = intent["authorization"]["payload"]["delete_id"]
                    if (did in delete_ids or intent["plan"]["prior"]!=("COMMITTED" if proof else "STAGING") or _guard_bytes(intent) != _guard_bytes(self._receipt_body(row, "DELETE_INTENT",
                            authorization=intent["authorization"], prior="COMMITTED" if proof else "STAGING", plan=intent["plan"]))):
                        _deny("STORAGE_LEDGER")
                    delete_ids.add(did)
                    expected_receipts.add((cp, "DELETE_INTENT"))
                if done is not None:
                    if intent is None:
                        _deny("STORAGE_LEDGER")
                    _exact(done, "schema origin kind checkpoint_id revision manifest_sha256 task_id attempt_id step absence intent_sha256")
                    self._check_proof(row, "inventory", done["absence"], {"absent": True, "readers_drained": True, "intent_sha256": _digest(intent)})
                    if _guard_bytes(done) != _guard_bytes(self._receipt_body(row, "DELETED",
                            absence=done["absence"], intent_sha256=_digest(intent))):
                        _deny("STORAGE_LEDGER")
                    expected_receipts.add((cp, "DELETED"))
                expected_state = "DELETED" if done else "DELETING" if intent else "COMMITTED" if proof else "STAGING"
                if row["state"] != expected_state or charge["released"] != int(done is not None):
                    _deny("STORAGE_LEDGER")
                row["body"], row["ref"], row["profile"] = body, ref, profile
                row["charge"], row["committed"], row["intent"], row["done"] = charge, proof, intent, done
            if set(receipts) != expected_receipts:
                _deny("STORAGE_LEDGER")
            heads = {}
            protected = set()
            for task, history in committed.items():
                history.sort(key=lambda r: r["step"])
                prev = (None, None)
                for row in history:
                    if (row["body"]["previous_checkpoint"], row["body"]["previous_manifest_sha256"]) != prev:
                        _deny("STORAGE_LEDGER")
                    prev = (row["checkpoint_id"], row["sha256"])
                last = history[-1]
                heads[task] = (last["checkpoint_id"], last["step"], last["sha256"])
                for row in history[-2:]:
                    if row["state"] != "COMMITTED":
                        _deny("STORAGE_LEDGER")
                    protected.add(row["checkpoint_id"])
            actual_heads = {t: (cp, step, sha) for t, cp, step, sha in
                            db.execute("SELECT task_id,checkpoint_id,step,manifest_sha256 FROM training_checkpoint_heads")}
            if heads != actual_heads:
                _deny("STORAGE_LEDGER")
            # Check every historical resume binding, but require a payload
            # pin only while the attempt can still execute. Metadata survives
            # deletion of a terminal ancestor's no-longer-protected payload.
            for aid,state,task in db.execute("""SELECT a.id,a.state,a.task_id FROM training_attempts a
                    JOIN training_resume_bindings b ON b.attempt_id=a.id"""):
                info,predecessor,_=_resume_info(db,aid)
                source=rows.get(info["checkpoint_id"])
                if (source is None or source["committed"] is None
                        or (source["task_id"],source["revision"],source["sha256"],source["step"],source["attempt_id"])
                        !=(task,info["revision"],info["manifest_sha256"],info["step"],info["source_attempt_id"])
                        or source["step"]>=source["profile"].max_steps):
                    _deny("STORAGE_LEDGER")
                pin=db.execute("SELECT checkpoint_id FROM training_checkpoint_pins WHERE attempt_id=?",(aid,)).fetchone()
                if state not in ("STOPPED","COMPLETED"):
                    if pin!=(info["checkpoint_id"],) or source["state"]!="COMMITTED":
                        _deny("STORAGE_LEDGER")
                elif pin is not None:
                    # An unexpected retained pin may only reduce availability.
                    _deny("STORAGE_LEDGER")
            # Existing fixture protection remains conservative, not a grant.
            for aid, cp in db.execute("SELECT attempt_id,checkpoint_id FROM training_checkpoint_pins"):
                if (cp not in rows or rows[cp]["state"] != "COMMITTED"
                        or db.execute("SELECT 1 FROM training_attempts WHERE id=?", (aid,)).fetchone() is None):
                    _deny("STORAGE_LEDGER")
                protected.add(cp)
            used = charged_bytes((c["reserved_bytes"], c["metadata_bytes"], c["observed_bytes"], c["released"])
                                 for c in charges.values())
            return {"rows": rows, "heads": heads, "protected": protected, "used": used}
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError) as exc:
            if isinstance(exc, ContractError):
                raise
            raise ContractError("STORAGE_LEDGER") from exc

    @staticmethod
    def _promotion_state(row, state, rev):
        return (type(rev) is int and
                ((row["reserved_rev"]==1 and (state,rev) in (("DISPATCH_PENDING",1),("UNKNOWN",2),("STOPPING",2),("STOPPING",3)))
                 or (row["reserved_rev"]==2 and (state,rev) in (("UNKNOWN",2),("STOPPING",3)))))

    @staticmethod
    def _head_matches(graph, body, ref):
        head = graph["heads"].get(ref.task_id)
        return ((head is None and body["previous_checkpoint"] is None)
                or (head is not None and body["previous_checkpoint"] == head[0]
                    and body["previous_manifest_sha256"] == head[2] and body["step"] > head[1]))

    def _check_history(self, db, guard, *, proposed=None):
        """Reconcile the complete journal history, not merely surviving rows.

        A pending COMMIT may have its exact receipt or no receipt. Neither
        case clears the uncertainty fence. Every acknowledged COMMIT must
        still have its exact receipt, and an unjournaled receipt is invalid.
        CP_INIT is bound to the identity record; all other operations bind
        the full canonical receipt, including proof, revision and outcome.
        """
        expected=Counter()
        pending=None
        for seq,(account,operation,receipt_sha,outcome) in guard.cp_transactions.items():
            entry=(account,operation,receipt_sha)
            if outcome=="COMMITTED":
                expected[entry]+=1
            elif outcome is None:
                if pending is not None or guard.tx_pending!=(seq,account):
                    _deny("STORAGE_LEDGER")
                pending=entry
            elif outcome!="ROLLED_BACK":
                _deny("STORAGE_LEDGER")
        if proposed is not None:
            if pending is not None or proposed in expected:
                _deny("STORAGE_LEDGER")
            expected[proposed]+=1
        if any(n!=1 for n in expected.values()) or pending in expected:
            _deny("STORAGE_LEDGER")
        actual=Counter()
        for raw,receipt_sha in db.execute("SELECT identity,sha256 FROM training_checkpoint_store"):
            if type(raw) is not bytes or _sha(raw)!=receipt_sha:
                _deny("STORAGE_LEDGER")
            actual[(self._init_account,"CP_INIT",receipt_sha)]+=1
        operations={kind:op for op,kind in _CP_RECEIPT_KINDS.items()}
        for account,kind,raw,receipt_sha in db.execute("""SELECT a.account_ref,r.kind,r.payload,r.sha256
                FROM training_checkpoint_receipts r LEFT JOIN training_checkpoints c ON c.checkpoint_id=r.checkpoint_id
                LEFT JOIN training_attempts a ON a.id=c.attempt_id"""):
            if not _id(account) or kind not in operations or type(raw) is not bytes or _sha(raw)!=receipt_sha:
                _deny("STORAGE_LEDGER")
            actual[(account,operations[kind],receipt_sha)]+=1
        if expected-actual or (actual-expected and actual-expected!=Counter([pending])):
            _deny("STORAGE_LEDGER")
        return pending is not None

    def _snapshot(self):
        # Same arbiter snapshot as the observation receipt history; no file
        # scan or storage lock acquisition while this arbiter is held.
        with self.ledger._guard() as guard, self.ledger._read() as db:
            graph=self._graph(db)
            pending=self._check_history(db,guard)
            graph["cp_pending"]=pending
            return graph

    @staticmethod
    def _answer(row, state):
        return CheckpointReceiptV1(row["checkpoint_id"], row["revision"], row["sha256"], state, row["step"])

    @contextmanager
    def _mutation(self, row, operation, *, timed=True):
        account = row["ref"].scope.account_ref
        # The existing writer consumes this action only on successful exit.
        # Seal it with the exact receipt written inside the same transaction,
        # before commit_action durably appends TX_PENDING.
        with self.ledger._guard() as guard:
            action=[guard,account,operation,None]
            with self.ledger._write(action) as db:
                self._check_history(db,guard)
                def seal():
                    receipt=db.execute("""SELECT payload,sha256 FROM training_checkpoint_receipts
                        WHERE checkpoint_id=? AND kind=?""",(row["checkpoint_id"],_CP_RECEIPT_KINDS[operation])).fetchone()
                    if receipt is None or _sha(receipt[0])!=receipt[1]:
                        _deny("STORAGE_LEDGER")
                    action[3]=receipt[1]
                    self._check_history(db,guard,proposed=(account,operation,receipt[1]))
                if timed:
                    with self.ledger._timed(db, account, guard) as now:
                        yield db, now
                        seal()
                else:
                    guard.ensure(2)
                    yield db, None
                    seal()

    def _barrier(self):
        # Before any file creation/unlink, verify a definite durable intent
        # and do not continue through CLOCK/TX uncertainty. No file I/O here.
        with self.ledger._guard() as guard:
            guard.ensure(0)
            with self.ledger._read() as db:
                self._check_history(db,guard)

    @staticmethod
    def _names(row):
        return "s-" + row["revision"], "r-" + row["revision"]

    @contextmanager
    def _directory(self, root, name):
        st = os.stat(name, dir_fd=root, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode) or st.st_dev != os.fstat(root).st_dev or st.st_mode & 0o077:
            _deny("STORAGE_INVENTORY")
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        try:
            if not os.path.samestat(st, os.fstat(fd)):
                _deny("STORAGE_INVENTORY")
            yield fd
        finally:
            os.close(fd)

    def _file_stat(self, parent, name):
        st = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_mode & 0o077
                or st.st_dev != os.fstat(parent).st_dev
                or os.path.samestat(st, os.stat(self.ledger.path, follow_symlinks=False))):
            _deny("STORAGE_INVENTORY")
        return st

    def _state_file(self, raw, role, body):
        value = _json(raw, STATE_MAX)
        if role == "optimizer":
            expected = {"step": body["step"], "kind": "adamw-fixture", "slots": ["optimizer-m", "optimizer-v"]}
            if _guard_bytes(value) != _guard_bytes(expected):
                _deny("CHECKPOINT_FORMAT")
        elif role == "scheduler":
            if _guard_bytes(value) != _guard_bytes({"step": body["step"], "position": body["step"]}):
                _deny("CHECKPOINT_FORMAT")
        elif role == "sampler":
            if _guard_bytes(value) != _guard_bytes({"cursor": body["sampler_cursor"],
                    "order_sha256": body["runtime"]["order_sha256"]}):
                _deny("CHECKPOINT_FORMAT")
        elif role.startswith("rng-"):
            _exact(value, "state")
            if type(value["state"]) is not list or not 1 <= len(value["state"]) <= 4096 or not all(_int(x, 0, 2**32-1) for x in value["state"]):
                _deny("CHECKPOINT_FORMAT")
        elif role == "scaler":
            _exact(value, "scale growth_tracker")
            if not _int(value["scale"], 1) or not _int(value["growth_tracker"]):
                _deny("CHECKPOINT_FORMAT")
        else:
            _deny("CHECKPOINT_FORMAT")

    def _scan_dir(self, root, name, row, *, sync=False):
        body = row["body"]
        expected = {f["name"]: f for f in self._expected_files(row, body)}
        roles = {f["name"]: f for f in body["files"]}
        with self._directory(root, name) as folder:
            names = set(os.listdir(folder))
            if not names <= set(expected):
                _deny("STORAGE_INVENTORY")
            actual = max(os.fstat(folder).st_size, os.fstat(folder).st_blocks * 512)
            if actual > DIR_BYTES:
                _deny("STORAGE_HOLD")
            complete = names == set(expected)
            for filename in sorted(names):
                spec = expected[filename]
                st = self._file_stat(folder, filename)
                allocated = max(st.st_size, st.st_blocks * 512)
                if st.st_size > spec["size"] or allocated > spec["size"] + ALLOCATION_BYTES:
                    _deny("STORAGE_HOLD")
                actual += allocated
                if st.st_size != spec["size"]:
                    complete = False
                    continue
                fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                try:
                    if not os.path.samestat(st, os.fstat(fd)):
                        _deny("STORAGE_INVENTORY")
                    hashed = sha256()
                    collect = filename == MANIFEST_NAME or roles[filename]["format"] == "canonical-json-v1"
                    raw = bytearray() if collect else None
                    remaining = spec["size"]
                    while remaining:
                        chunk = os.read(fd, min(remaining, 65536))
                        if not chunk:
                            _deny("STORAGE_INVENTORY")
                        hashed.update(chunk)
                        if raw is not None:
                            raw.extend(chunk)
                        remaining -= len(chunk)
                    if os.read(fd, 1) or _node_identity(os.fstat(fd)) != _node_identity(st):
                        _deny("STORAGE_INVENTORY")
                    if hashed.hexdigest() != spec["sha256"]:
                        complete = False
                    elif raw is not None:
                        if filename == MANIFEST_NAME:
                            if bytes(raw) != row["manifest"]:
                                complete = False
                        else:
                            try:
                                self._state_file(bytes(raw), roles[filename]["role"], body)
                            except ContractError:
                                complete = False
                    if sync:
                        os.fsync(fd)
                finally:
                    os.close(fd)
            if sync:
                os.fsync(folder)
            if actual > row["charge"]["reserved_bytes"]:
                _deny("STORAGE_HOLD")
            return complete, actual

    def _inventory(self, root, graph):
        # Logical charges are checked independent of physical space.
        # All actual namespace entries are accounted; no unexpected bytes
        # are adopted, ignored, or automatically deleted.
        fs = os.fstatvfs(root)
        if not 0 < fs.f_frsize <= ALLOCATION_BYTES or not 0 < fs.f_bsize <= ALLOCATION_BYTES:
            _deny("STORAGE_HOLD")
        rs, ls = os.fstat(root), os.stat(LOCK_NAME, dir_fd=root, follow_symlinks=False)
        if sum(max(s.st_size, s.st_blocks * 512) for s in (rs, ls)) > ROOT_BYTES:
            _deny("STORAGE_HOLD")
        remaining = set(os.listdir(root))
        remaining.remove(LOCK_NAME) if LOCK_NAME in remaining else _deny("STORAGE_IDENTITY")
        statuses = {}
        for cp, row in sorted(graph["rows"].items()):
            stage, immutable = self._names(row)
            found = remaining & {stage, immutable}
            remaining -= found
            if len(found) > 1 or (row["state"] == "DELETED" and found):
                _deny("STORAGE_INVENTORY")
            if not found:
                if row["state"] == "COMMITTED":
                    _deny("CHECKPOINT_READBACK")
                statuses[cp] = {"name": None, "complete": False, "observed_bytes": 0}
                continue
            name = next(iter(found))
            complete, observed = self._scan_dir(root, name, row)
            if row["state"] == "COMMITTED" and (name != immutable or not complete):
                _deny("CHECKPOINT_READBACK")
            statuses[cp] = {"name": name, "complete": complete, "observed_bytes": observed}
            if row["state"]=="COMMITTED":
                facts=row["committed"]["readback"]["payload"]["result"]
                if (observed!=facts["observed_bytes"] or
                        _digest(self._deletion_inventory(root,row,statuses[cp]))!=facts["inventory_sha256"]):
                    _deny("CHECKPOINT_READBACK")
        if remaining:
            _deny("STORAGE_INVENTORY")
        return statuses

    @staticmethod
    def _free(root, amount, file_count):
        fs = os.fstatvfs(root)
        if fs.f_bavail * fs.f_frsize < amount + BASE_BYTES or fs.f_favail < file_count + 32:
            _deny("STORAGE_HOLD")

    def recover_fixture(self):
        """Inventory-only recovery; no auto promotion, write, release or delete."""
        with self._lock() as root:
            graph = self._snapshot()
            if graph["cp_pending"]:
                _deny("COMMIT_HOLD")
            inventory = self._inventory(root, graph)
            return {"used_bytes": graph["used"], "cap_bytes": CHECKPOINT_STORE_CAP_BYTES,
                    "checkpoints": {cp: {"state": row["state"], **inventory[cp],
                        "protected": cp in graph["protected"]} for cp, row in graph["rows"].items()},
                    "live_allowed": False}

    def reserve_fixture(self, statement):
        body, ref, profile = self._manifest(statement)
        cp = body["checkpoint_id"]
        with self._lock() as root:
            graph = self._snapshot()
            existing = graph["rows"].get(cp)
            if existing is not None:
                saved = _json(existing["manifest"])
                if (_guard_bytes(saved["producer_payload"]), saved["producer_signature"]) != (statement.payload, statement.signature):
                    _deny("CHECKPOINT_ID_CONFLICT")
                # Historical reservation receipt, not a new right to write.
                return self._answer(existing, "STAGING")
            self._inventory(root, graph)
            revision = secrets.token_hex(16)
            raw = _guard_bytes({"revision": revision, "producer_payload": body, "producer_signature": statement.signature})
            if len(raw) > MANIFEST_MAX:
                _deny("CHECKPOINT_EVIDENCE")
            budget = _file_charge(body["files"], len(raw))
            if graph["used"] + METADATA_BYTES + budget > CHECKPOINT_STORE_CAP_BYTES:
                _deny("STORAGE_HOLD")
            self._free(root, budget + METADATA_BYTES, len(body["files"]) + 2)
            row = {"checkpoint_id": cp, "task_id": ref.task_id, "step": body["step"],
                   "revision": revision, "manifest": raw, "sha256": _sha(raw), "ref": ref}
            with self._mutation(row, "CP_RESERVE") as (db, now):
                if self._manifest(statement)!=(body,ref,profile):
                    _deny("CHECKPOINT_BINDING")
                current = self._graph(db)
                if current["used"] + METADATA_BYTES + budget > CHECKPOINT_STORE_CAP_BYTES:
                    _deny("STORAGE_HOLD")
                aid, state, rev, head = self._attempt(db, body, ref, profile)
                if (head != aid or (state, rev) not in (("DISPATCH_PENDING", 1), ("UNKNOWN", 2))
                        or rev != body["expected_rev"] or not self._head_matches(current, body, ref)
                        or db.execute("SELECT 1 FROM training_stop_intents WHERE attempt_id=?", (aid,)).fetchone()
                        or not 0 <= now - body["observed_at"] <= MAX_AGE_SECONDS):
                    _deny("CHECKPOINT_FENCED")
                if any(r["task_id"] == ref.task_id and r["step"] == body["step"] for r in current["rows"].values()):
                    _deny("CHECKPOINT_STEP_CONFLICT")
                row.update(attempt_id=aid, reserved_at=now, reserved_rev=rev)
                db.execute("INSERT INTO training_checkpoints VALUES (?,?,?,?,?,?,?,?,?,'STAGING')",
                           (cp, ref.task_id, aid, body["step"], revision, raw, row["sha256"], now, rev))
                db.execute("INSERT INTO training_storage_charges VALUES (?,?,?,?,0)",
                           (cp, budget, METADATA_BYTES, 0))
                self._record(db, row, "RESERVED", reserved_at=now, reserved_rev=rev,
                             reserved_bytes=budget, metadata_bytes=METADATA_BYTES)
                self._graph(db)
            return self._answer(row, "STAGING")

    def _bound_row(self, graph, statement, body):
        row = graph["rows"].get(body["checkpoint_id"])
        if row is None:
            _deny("CHECKPOINT_UNRESERVED")
        saved = _json(row["manifest"])
        if (_guard_bytes(saved["producer_payload"]), saved["producer_signature"]) != (statement.payload, statement.signature):
            _deny("CHECKPOINT_ID_CONFLICT")
        return row

    def _current_candidate(self, db, graph, row):
        aid, state, rev, head = self._attempt(db, row["body"], row["ref"], row["profile"])
        if (head != aid or aid != row["attempt_id"] or not self._promotion_state(row,state,rev)
                or not self._head_matches(graph,row["body"],row["ref"])):
            _deny("CHECKPOINT_FENCED")
        return state,rev

    def _write_file(self, folder, name, data, spec):
        # No writes (not even create) from mutable caller state. Check the
        # per-file bound from the durable manifest, not just len(data).
        if (type(data) is not bytes or name!=spec["name"]
                or len(data)!=spec["size"] or _sha(data)!=spec["sha256"]):
            _deny("CHECKPOINT_READBACK")
        with closing_fd(os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=folder)) as fd:
            view=memoryview(data)
            for offset in range(0,len(view),65536):
                chunk=view[offset:offset+65536]
                if os.write(fd,chunk)!=len(chunk):
                    _deny("STORAGE_SHORT_WRITE")
            st=os.fstat(fd)
            if st.st_size!=spec["size"] or st.st_blocks*512>spec["size"]+ALLOCATION_BYTES:
                _deny("STORAGE_HOLD")
            os.fsync(fd)

    def stage_fixture(self, statement, files):
        """Explicit bounded write; never grants a checkpoint or resume."""
        body,ref,profile=self._manifest(statement)
        expected={f["name"]:f for f in body["files"]}
        if type(files) is not dict:
            _deny("CHECKPOINT_READBACK")
        # A plain-dict copy under the trusted CPython fixture captures
        # immutable bytes references; never consult the caller map again.
        snapshot=tuple(files.copy().items())
        if (any(type(n) is not str for n,_ in snapshot)
                or {n for n,_ in snapshot}!=set(expected)
                or any(type(data) is not bytes or len(data)!=expected[n]["size"]
                       or _sha(data)!=expected[n]["sha256"] for n,data in snapshot)):
            _deny("CHECKPOINT_READBACK")
        for name,data in snapshot:
            f=expected[name]
            if f["format"]=="canonical-json-v1":
                self._state_file(data,f["role"],body)
        with self._lock() as root:
            graph=self._snapshot()
            row=self._bound_row(graph,statement,body)
            if row["state"]!="STAGING":
                _deny("CHECKPOINT_FENCED")
            inventory=self._inventory(root,graph)
            if inventory[row["checkpoint_id"]]["name"] is not None:
                # A crash is not permission to overwrite an existing revision.
                _deny("STORAGE_ORPHAN")
            with self.ledger._read() as db:
                current=self._graph(db)
                self._current_candidate(db,current,row)
            # Rebind the frozen payload (including the wrapper manifest) to
            # the exact durable revision and its full copy charge before IO.
            specs={f["name"]:f for f in self._expected_files(row,row["body"])}
            payloads=(*snapshot,(MANIFEST_NAME,row["manifest"]))
            budget=_file_charge(row["body"]["files"],len(row["manifest"]))
            if (budget!=row["charge"]["reserved_bytes"] or row["charge"]["released"]
                    or {n for n,_ in payloads}!=set(specs)
                    or any(len(data)!=specs[n]["size"] or _sha(data)!=specs[n]["sha256"] for n,data in payloads)):
                _deny("STORAGE_LEDGER")
            self._barrier()
            self._free(root,budget,len(payloads)+1)
            stage,_=self._names(row)
            os.mkdir(stage,0o700,dir_fd=root)
            os.fsync(root)
            with self._directory(root,stage) as folder:
                for name,data in sorted(payloads):
                    self._write_file(folder,name,data,specs[name])
                os.fsync(folder)
            os.fsync(root)
            return self._answer(row,"STAGING")

    def _observe_proof(self, row, kind, scanner):
        """Require one fresh, synchronous independent scan and signed response.

        The trusted source only sees a challenge and a bounded scanner; no
        path, open descriptor, or database transaction escapes this call.
        """
        challenge=self._proof_challenge(row,kind)
        challenge_raw=_guard_bytes(challenge)
        result=None
        live=True
        called=False
        invalid=False
        thread=threading.get_ident()
        pid=os.getpid()
        def scan():
            nonlocal called,result,invalid
            if (not live or called or threading.get_ident()!=thread or os.getpid()!=pid
                    or not getattr(_STORAGE_ACTIVE,"held",False)):
                invalid=True
                _deny("CHECKPOINT_PROOF")
            called=True
            result=scanner()
            return json.loads(_guard_bytes(result))
        source=self._readback_source if kind=="readback" else self._inventory_source
        try:
            proof=source(json.loads(challenge_raw),scan)
        finally:
            live=False
        if invalid or not called or result is None:
            _deny("CHECKPOINT_PROOF")
        self._check_proof(row,kind,proof,result)
        if _guard_bytes(proof["payload"]["challenge"])!=challenge_raw or len(_guard_bytes(proof))>STATE_MAX:
            _deny("CHECKPOINT_PROOF")
        return json.loads(_guard_bytes(proof))

    def promote_fixture(self, statement):
        body,ref,profile=self._manifest(statement)
        with self._lock() as root:
            graph=self._snapshot()
            row=self._bound_row(graph,statement,body)
            if row["committed"] is not None:
                # Verify current inventory before projecting historical success.
                self._inventory(root,graph)
                return self._answer(row,"COMMITTED")
            if row["state"]!="STAGING":
                _deny("CHECKPOINT_FENCED")
            inventory=self._inventory(root,graph)
            item=inventory[row["checkpoint_id"]]
            if not item["complete"]:
                _deny("CHECKPOINT_READBACK")
            with self.ledger._read() as db:
                self._current_candidate(db,self._graph(db),row)
            self._barrier()
            stage,immutable=self._names(row)
            if item["name"]==stage:
                complete,_=self._scan_dir(root,stage,row,sync=True)
                if not complete:
                    _deny("CHECKPOINT_READBACK")
                _rename_noreplace(root,stage,immutable)
                os.fsync(root)
            elif item["name"]!=immutable:
                _deny("STORAGE_INVENTORY")
            # Independent readback outside admission and writer, exact revision
            # stays protected by the same storage flock through the final CAS.
            def scan():
                complete,observed=self._scan_dir(root,immutable,row,sync=True)
                os.fsync(root)
                if not complete:
                    _deny("CHECKPOINT_READBACK")
                identity=self._deletion_inventory(root,row,{"name":immutable})
                return {"files_sha256":_digest(self._expected_files(row,body)),"observed_bytes":observed,
                        "inventory_sha256":_digest(identity)}
            proof=self._observe_proof(row,"readback",scan)
            observed=proof["payload"]["result"]["observed_bytes"]
            final=self._inventory(root,graph)[row["checkpoint_id"]]
            if (final!={"name":immutable,"complete":True,"observed_bytes":observed}
                    or _digest(self._deletion_inventory(root,row,final))!=proof["payload"]["result"]["inventory_sha256"]):
                _deny("CHECKPOINT_READBACK")
            with self._mutation(row,"CP_PROMOTE") as (db,now):
                if self._manifest(statement)!=(body,ref,profile):
                    _deny("CHECKPOINT_BINDING")
                self._check_proof(row,"readback",proof)
                current=self._graph(db)
                fresh=self._bound_row(current,statement,body)
                if fresh["state"]!="STAGING" or fresh["sha256"]!=row["sha256"]:
                    _deny("CHECKPOINT_FENCED")
                state,rev=self._current_candidate(db,current,fresh)
                if db.execute("UPDATE training_checkpoints SET state='COMMITTED' WHERE checkpoint_id=? AND state='STAGING' AND revision=? AND sha256=?",
                        (row["checkpoint_id"],row["revision"],row["sha256"])).rowcount!=1:
                    _deny("CHECKPOINT_FENCED")
                if db.execute("UPDATE training_storage_charges SET observed_bytes=? WHERE checkpoint_id=? AND released=0 AND observed_bytes=0",
                        (observed,row["checkpoint_id"])).rowcount!=1:
                    _deny("STORAGE_LEDGER")
                prev=current["heads"].get(row["task_id"])
                values=(row["checkpoint_id"],row["step"],row["sha256"])
                if prev is None:
                    db.execute("INSERT INTO training_checkpoint_heads VALUES (?,?,?,?)",(row["task_id"],*values))
                elif db.execute("UPDATE training_checkpoint_heads SET checkpoint_id=?,step=?,manifest_sha256=? WHERE task_id=? AND checkpoint_id=? AND step=? AND manifest_sha256=?",
                        (*values,row["task_id"],*prev)).rowcount!=1:
                    _deny("CHECKPOINT_FENCED")
                self._record(db,row,"COMMITTED",readback=proof,accepted_at=now,
                             accepted_state=state,accepted_rev=rev,observed_bytes=observed)
                self._graph(db)
            return self._answer(row,"COMMITTED")

    def _deletion_inventory(self, root, row, status):
        name=status["name"]
        if name is None:
            return {"name":None,"directory":None,"files":[]}
        with self._directory(root,name) as fd:
            ds=os.fstat(fd)
            files=[[n,_node_identity(self._file_stat(fd,n))] for n in sorted(os.listdir(fd))]
            return {"name":name,"directory":[ds.st_dev,ds.st_ino],"files":files}

    def _delete_plan(self, root, graph, row, statuses):
        cp=row["checkpoint_id"]
        if cp in graph["protected"] or row["state"] not in ("STAGING","COMMITTED"):
            _deny("CHECKPOINT_PROTECTED")
        return {"schema":1,"origin":"SYNTHETIC_FIXTURE","store_uuid":self.ledger._store_uuid,
                "checkpoint_id":cp,"revision":row["revision"],"manifest_sha256":row["sha256"],
                "prior":row["state"],"inventory":self._deletion_inventory(root,row,statuses[cp])}

    def _validate_delete_plan(self,row,plan,authorization,manifest_body):
        _exact(plan,"schema origin store_uuid checkpoint_id revision manifest_sha256 prior inventory")
        if (type(plan["schema"]) is not int or plan["schema"]!=1 or plan["origin"]!="SYNTHETIC_FIXTURE"
                or plan["store_uuid"]!=self.ledger._store_uuid or plan["prior"] not in ("STAGING","COMMITTED")
                or (plan["checkpoint_id"],plan["revision"],plan["manifest_sha256"])!=(row["checkpoint_id"],row["revision"],row["sha256"])
                or _digest(plan)!=authorization["payload"]["plan_sha256"]):
            _deny("CHECKPOINT_DELETE_BINDING")
        inv=plan["inventory"]
        _exact(inv,"name directory files")
        if inv["name"] is None:
            if inv["directory"] is not None or inv["files"]!=[]:
                _deny("CHECKPOINT_DELETE_BINDING")
            return
        if (inv["name"] not in self._names(row) or type(inv["directory"]) is not list
                or len(inv["directory"])!=2 or any(type(v) is not int or v<0 for v in inv["directory"])
                or type(inv["files"]) is not list or len(inv["files"])>MAX_FILES+1):
            _deny("CHECKPOINT_DELETE_BINDING")
        expected={f["name"] for f in self._expected_files(row,manifest_body)}
        names=set()
        for item in inv["files"]:
            if (type(item) is not list or len(item)!=2 or item[0] not in expected or item[0] in names
                    or type(item[1]) is not list or len(item[1])!=4
                    or any(type(v) is not int for v in item[1])):
                _deny("CHECKPOINT_DELETE_BINDING")
            names.add(item[0])

    def plan_delete_fixture(self,checkpoint_id):
        """Dry-run only; explicit separate signed authorization is required."""
        if not _id(checkpoint_id):_deny()
        with self._lock() as root:
            graph=self._snapshot()
            row=graph["rows"].get(checkpoint_id)
            if row is None:_deny("CHECKPOINT_UNRESERVED")
            statuses=self._inventory(root,graph)
            return self._delete_plan(root,graph,row,statuses)

    def _unlink_qualified(self,root,row,plan,statuses):
        actual=self._deletion_inventory(root,row,statuses[row["checkpoint_id"]])
        original=plan["inventory"]
        if actual["name"] is None:
            os.fsync(root)
            return
        if actual["name"]!=original["name"] or actual["directory"]!=original["directory"]:
            _deny("CHECKPOINT_DELETE_BINDING")
        expected=dict(original["files"])
        if any(expected.get(n)!=ident for n,ident in actual["files"]):
            _deny("CHECKPOINT_DELETE_BINDING")
        # All cooperating readers have closed descriptors before lock release.
        # Only known exact entries are removed; no recursive delete.
        with self._directory(root,actual["name"]) as fd:
            if [os.fstat(fd).st_dev,os.fstat(fd).st_ino]!=original["directory"]:
                _deny("CHECKPOINT_DELETE_BINDING")
            for n,ident in actual["files"]:
                if _node_identity(self._file_stat(fd,n))!=ident:
                    _deny("CHECKPOINT_DELETE_BINDING")
                os.unlink(n,dir_fd=fd)
            os.fsync(fd)
        os.rmdir(actual["name"],dir_fd=root)
        os.fsync(root)

    def delete_fixture(self,authorization):
        """Separate durable intent, explicit requalification, independent absence."""
        _exact(authorization,"payload signature")
        body=authorization["payload"]
        _exact(body,"schema origin store_uuid checkpoint_id revision manifest_sha256 plan_sha256 delete_id")
        _verify(self._keys["delete"],"delete",_guard_bytes(body),authorization["signature"])
        if not _id(body["checkpoint_id"]):_deny()
        with self._lock() as root:
            graph=self._snapshot()
            row=graph["rows"].get(body["checkpoint_id"])
            if row is None:_deny("CHECKPOINT_UNRESERVED")
            self._check_delete(row,authorization)
            statuses=self._inventory(root,graph)
            if row["intent"] is not None:
                if _guard_bytes(row["intent"]["authorization"])!=_guard_bytes(authorization):
                    _deny("CHECKPOINT_DELETE_BINDING")
                if row["done"] is not None:
                    return self._answer(row,"DELETED")
                plan=row["intent"]["plan"]
            else:
                plan=self._delete_plan(root,graph,row,statuses)
                if _digest(plan)!=body["plan_sha256"]:
                    _deny("CHECKPOINT_DELETE_BINDING")
                with self._mutation(row,"CP_DELETE_INTENT",timed=False) as (db,_):
                    self._check_delete(row,authorization)
                    self._validate_delete_plan(row,plan,authorization,row["body"])
                    current=self._graph(db)
                    fresh=current["rows"][row["checkpoint_id"]]
                    if (fresh["state"]!=row["state"] or fresh["sha256"]!=row["sha256"]
                            or row["checkpoint_id"] in current["protected"]):
                        _deny("CHECKPOINT_PROTECTED")
                    if db.execute("UPDATE training_checkpoints SET state='DELETING' WHERE checkpoint_id=? AND state=? AND sha256=?",
                            (row["checkpoint_id"],row["state"],row["sha256"])).rowcount!=1:
                        _deny("CHECKPOINT_FENCED")
                    self._record(db,row,"DELETE_INTENT",authorization=authorization,prior=row["state"],plan=plan)
                    self._graph(db)
            self._barrier()
            current=self._snapshot()
            fresh=current["rows"][row["checkpoint_id"]]
            if fresh["state"]!="DELETING" or row["checkpoint_id"] in current["protected"]:
                _deny("CHECKPOINT_PROTECTED")
            statuses=self._inventory(root,current)
            self._unlink_qualified(root,fresh,plan,statuses)
            intent_digest=_digest(fresh["intent"])
            def absent():
                if any(n in os.listdir(root) for n in self._names(fresh)):
                    _deny("STORAGE_INVENTORY")
                os.fsync(root)
                return {"absent":True,"readers_drained":True,"intent_sha256":intent_digest}
            proof=self._observe_proof(fresh,"inventory",absent)
            if self._inventory(root,current)[row["checkpoint_id"]]["name"] is not None:
                _deny("STORAGE_INVENTORY")
            with self._mutation(fresh,"CP_DELETE_DONE",timed=False) as (db,_):
                self._check_proof(fresh,"inventory",proof,{"absent":True,"readers_drained":True,"intent_sha256":intent_digest})
                g=self._graph(db);r=g["rows"][row["checkpoint_id"]]
                if (r["state"]!="DELETING" or _digest(r["intent"])!=intent_digest
                        or row["checkpoint_id"] in g["protected"]):
                    _deny("CHECKPOINT_FENCED")
                if db.execute("UPDATE training_storage_charges SET released=1 WHERE checkpoint_id=? AND released=0",(row["checkpoint_id"],)).rowcount!=1:
                    _deny("STORAGE_LEDGER")
                if db.execute("UPDATE training_checkpoints SET state='DELETED' WHERE checkpoint_id=? AND state='DELETING'",(row["checkpoint_id"],)).rowcount!=1:
                    _deny("CHECKPOINT_FENCED")
                self._record(db,row,"DELETED",absence=proof,intent_sha256=intent_digest)
                self._graph(db)
            return self._answer(row,"DELETED")


class FixtureResumeAdmission:
    """Storage-qualified facade over the ONE lifecycle ledger.

    No restore copies, loader, actual execution or additional scheduler.
    The public root T2 does not accept resume permits. The two resume
    operations hold the same storage flock through their ledger COMMIT.
    """

    def __init__(self,store):
        if type(store) is not FixtureCheckpointStore:
            _deny("RESUME_CONFIGURATION")
        self.store=store
        self.ledger=store.ledger

    @staticmethod
    def _checkpoint_identity(receipt):
        if (type(receipt) is not CheckpointReceiptV1 or receipt.state!="COMMITTED"
                or not _id(receipt.checkpoint_id) or not _hex(receipt.revision,32)
                or not _hex(receipt.manifest_sha256,64) or not _int(receipt.step,1)):
            _deny("RESUME_CHECKPOINT")
        return (receipt.checkpoint_id,receipt.revision,receipt.manifest_sha256,receipt.step)

    def _source(self,graph,r,p,checkpoint):
        cp,revision,manifest_sha,step=self._checkpoint_identity(checkpoint)
        if type(p) is not ProfileEvidence:
            _deny("RESUME_PROFILE")
        row=graph["rows"].get(cp)
        profile=self.store._profiles.get((r.scope,lineage_digest(r),digest(p)))
        if (row is None or row["state"]!="COMMITTED" or row["committed"] is None
                or (row["revision"],row["sha256"],row["step"])!=(revision,manifest_sha,step)
                or graph["heads"].get(r.task_id)!=(cp,step,manifest_sha)
                or row["task_id"]!=r.task_id or row["ref"].scope!=r.scope
                or row["body"]["lineage_sha256"]!=lineage_digest(r)
                or profile is None or row["profile"]!=profile or step>=profile.max_steps):
            _deny("RESUME_CHECKPOINT")
        return row

    def _readback(self,root,graph,row):
        # Re-read the complete current inventory on each T1 and T2, with
        # exact historical committed proof and immutable inode binding.
        statuses=self.store._inventory(root,graph)
        item=statuses[row["checkpoint_id"]]
        _,immutable=self.store._names(row)
        if item["name"]!=immutable or not item["complete"]:
            _deny("CHECKPOINT_READBACK")
        def scan():
            complete,observed=self.store._scan_dir(root,immutable,row,sync=True)
            os.fsync(root)
            if not complete:_deny("CHECKPOINT_READBACK")
            return {"files_sha256":_digest(self.store._expected_files(row,row["body"])),
                "observed_bytes":observed,
                "inventory_sha256":_digest(self.store._deletion_inventory(root,row,item))}
        proof=self.store._observe_proof(row,"readback",scan)
        committed=row["committed"]["readback"]["payload"]["result"]
        if proof["payload"]["result"]!=committed:
            _deny("CHECKPOINT_READBACK")
        self.store._inventory(root,graph)
        return proof

    def _predecessor(self,db,r,predecessor,source,*,current):
        if type(predecessor) is not AttemptRef or not predecessor.valid() or predecessor.scope!=r.scope or predecessor.task_id!=r.task_id:
            _deny("RESUME_FENCED")
        row=db.execute("""SELECT a.id,a.external_attempt_id,a.lease_id,a.generation,a.state,a.profile_sha256,
                t.current_attempt_id,t.lineage_sha256,t.account_ref,t.backend,t.resource_ref
                FROM training_attempts a JOIN training_tasks t ON t.task_id=a.task_id
                WHERE a.account_ref=? AND a.operation_id=? AND a.task_id=?""",
                (r.account_ref,predecessor.operation_id,r.task_id)).fetchone()
        if (row is None or row[1:5]!=(predecessor.attempt_id,predecessor.lease_id,predecessor.generation,"STOPPED")
                or row[6]!=(row[0] if current is None else current)
                or row[7:]!=(lineage_digest(r),*self.ledger._scope_key(r.scope))
                or row[5]!=source["body"]["profile_sha256"]
                or source["ref"].generation>predecessor.generation):
            _deny("RESUME_FENCED")
        # Full linear-chain validator already ran in the same writer.
        return row[0]

    def _historical(self,db,r,row,predecessor,checkpoint):
        binding=_resume_info(db,row[0])
        if binding is None:
            _deny("ID_CONFLICT")
        info,pref,_=binding
        if (pref!=predecessor or
                (info["checkpoint_id"],info["revision"],info["manifest_sha256"],info["step"])!=self._checkpoint_identity(checkpoint)):
            _deny("ID_CONFLICT")
        return self.ledger._receipt(r,row,db)

    def resume_fixture(self,r,predecessor,checkpoint,q,c,p,*,authority):
        ledger=self.ledger;store=self.store
        ledger._request(r)
        ledger._auth(authority,ledger._operator,r.scope)
        if type(predecessor) is not AttemptRef or not predecessor.valid():
            _deny("RESUME_FENCED")
        self._checkpoint_identity(checkpoint)
        with store._lock() as root:
            graph=store._snapshot()
            # Exact historical response is not a new reservation or permission
            # to load the old checkpoint; it need not still have payload.
            with ledger._guard(),ledger._read() as db:
                ledger._auth(authority,ledger._operator,r.scope)
                ledger._check_reservations(db)
                existing=ledger._row(db,r)
                if existing:
                    return self._historical(db,r,existing,predecessor,checkpoint)
            source=self._source(graph,r,p,checkpoint)
            proof=self._readback(root,graph,source)
            with ledger._guard() as guard:
                action=[guard,r.account_ref,"RESUME_T1",None]
                with ledger._write(action) as db:
                    ledger._auth(authority,ledger._operator,r.scope)
                    store._check_history(db,guard)
                    current=store._graph(db)
                    existing=ledger._row(db,r)
                    if existing:
                        return self._historical(db,r,existing,predecessor,checkpoint)
                    with ledger._timed(db,r.account_ref,guard) as now:
                        fresh=self._source(current,r,p,checkpoint)
                        if fresh["sha256"]!=source["sha256"]:
                            _deny("RESUME_CHECKPOINT")
                        store._check_proof(fresh,"readback",proof,fresh["committed"]["readback"]["payload"]["result"])
                        predecessor_id=self._predecessor(db,r,predecessor,fresh,current=None)
                        if db.execute("SELECT 1 FROM training_attempts WHERE account_ref=? AND external_attempt_id=?",(r.account_ref,r.attempt_id)).fetchone():
                            _deny("ID_CONFLICT")
                        if db.execute("SELECT 1 FROM training_quota_claims WHERE account_ref=? AND settlement_state='UNCERTAIN'",(r.account_ref,)).fetchone():
                            _deny("QUOTA_SETTLEMENT_HOLD")
                        if r.account_ref in guard.pending:
                            _deny("OBSERVATION_UNCERTAIN")
                        decision,og=ledger._eligible(db,r,q,c,p,now,guard)
                        resource=ledger._map[r.scope]
                        locks=ledger._locks(r,resource)
                        if any(db.execute("SELECT 1 FROM training_active_locks WHERE lock_kind=? AND lock_key=?",k).fetchone() for k in locks):
                            _deny("RESOURCE_BUSY")
                        if db.execute("SELECT 1 FROM training_quota_claims WHERE account_ref=? AND observation_id=?",(r.account_ref,q.observation_id)).fetchone():
                            _deny("QUOTA_OBSERVATION_REPLAY")
                        resume={"predecessor":predecessor,"predecessor_id":predecessor_id,
                            "checkpoint_id":fresh["checkpoint_id"],"revision":fresh["revision"],
                             "manifest_sha256":fresh["sha256"],"step":fresh["step"],"next_optimizer_step":fresh["step"]+1,
                            "source_attempt_id":fresh["attempt_id"]}
                        result=ledger._allocate(db,r,q,p,decision,og,now,resource,locks,
                            resume=resume,guard=guard,action=action)
                        store._graph(db)
                        return result

    def claim_fixture(self,r,permit,q,c,p,*,expected_rev,authority):
        ledger=self.ledger;store=self.store
        ledger._request(r);ledger._auth(authority,ledger._operator,r.scope)
        if type(permit) is not AdmissionPermit or permit.operation!="resume":
            _deny("CLAIM_FENCED")
        with store._lock() as root:
            graph=store._snapshot()
            with ledger._read() as db:
                row=ledger._row(db,r)
                if row is None:_deny("ATTEMPT_UNKNOWN")
                result=ledger._receipt(r,row,db)
                binding=_resume_info(db,row[0])
                if result.permit!=permit or binding is None:
                    _deny("CLAIM_FENCED")
                if db.execute("SELECT 1 FROM training_stop_intents WHERE attempt_id=?",(row[0],)).fetchone():
                    _deny("STOP_LATCHED")
                if result.state!="RESERVED":_deny("CLAIM_FENCED")
                info,predecessor,rd=binding
            checkpoint=CheckpointReceiptV1(info["checkpoint_id"],info["revision"],info["manifest_sha256"],"COMMITTED",info["step"])
            source=self._source(graph,r,p,checkpoint)
            proof=self._readback(root,graph,source)
            def recheck(db,guard,current,receipt,fresh_binding):
                # Called only by the existing T2 writer, no filesystem I/O.
                if fresh_binding!=binding:
                    _deny("RESUME_FENCED")
                store._check_history(db,guard)
                current_graph=store._graph(db)
                fresh=self._source(current_graph,r,p,checkpoint)
                store._check_proof(fresh,"readback",proof,fresh["committed"]["readback"]["payload"]["result"])
                if (self._predecessor(db,r,predecessor,fresh,current=current[0])!=info["predecessor_id"]
                        or db.execute("SELECT checkpoint_id FROM training_checkpoint_pins WHERE attempt_id=?",(current[0],)).fetchone()!=(info["checkpoint_id"],)):
                    _deny("RESUME_FENCED")
            return ledger._claim_fixture(r,permit,q,c,p,expected_rev=expected_rev,authority=authority,resume_check=recheck)
