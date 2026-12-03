"""Private, single-writer synthetic storage library (6P.1).

No service, production initializer, capture, network or deletion transport.
The trusted writer controls the scratch root and its parent. The ledger is
the independent receipt store. Interrupted transactions fail closed; an
explicit recovery procedure and real producer admission are later stages.
"""
from __future__ import annotations

import json
import os
import stat
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_local as local
from tools.visual_preview_retention import LOCK_NAME, local_lock

BUDGET = 1024**3
RESERVE_BYTES = 11 * 1024**3
RESERVE_INODES = 350_000
TRANSACTION_BYTES = 40 * 1024**2
TRANSACTION_INODES = 32
MAX_LEDGER = gallery.MAX_INVENTORY
MAX_INDEX = 1024**2
ROOT_ENTRIES = {"series", ".staging", ".state", "index.html"}
STATE_ENTRIES = {LOCK_NAME, "ledger.json"}


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def utcnow():
    return datetime.now(timezone.utc)


def safe_stat(s, device, *, directory):
    vp.require(s.st_dev == device and s.st_uid == os.geteuid()
               and stat.S_IMODE(s.st_mode) == (0o700 if directory else 0o600)
               and (stat.S_ISDIR(s.st_mode) if directory else
                    stat.S_ISREG(s.st_mode) and s.st_nlink == 1),
               "unsafe local storage entry")


@contextmanager
def directory(parent, name, device):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        safe_stat(os.fstat(fd), device, directory=True)
        yield fd
    finally:
        os.close(fd)


def write_new(fd, name, data):
    out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                  0o600, dir_fd=fd)
    try:
        with os.fdopen(out, "wb", closefd=False) as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    finally:
        os.close(out)


def replace_file(fd, name, data):
    # A leftover .next is an incomplete transaction, never silently overwritten.
    tmp = name + ".next"
    write_new(fd, tmp, data)
    os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
    os.fsync(fd)


def read_json(fd, name, limit):
    _, _, data = vp.read_regular(name, limit, dir_fd=fd, collect=True)
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=vp._unique_pairs,
                           parse_constant=vp._reject_constant)
        vp.require(type(value) is dict, "local ledger is not an object")
        return value
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise vp.PreviewError("invalid local ledger") from exc


def file_usage(fd, device, depth=0):
    """Bounded tree inventory including all staging/metadata, not just PNGs."""
    vp.require(depth <= 4, "unexpected storage depth")
    s = os.fstat(fd)
    safe_stat(s, device, directory=True)
    logical, allocated, entries = s.st_size, s.st_blocks * 512, 1
    names = os.listdir(fd)
    vp.require(len(names) <= 64, "too many storage entries")
    for name in names:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            with directory(fd, name, device) as child:
                a,b,c = file_usage(child, device, depth+1)
        else:
            safe_stat(st, device, directory=False)
            a,b,c = st.st_size, st.st_blocks*512, 1
        logical += a
        allocated += b
        entries += c
        vp.require(max(logical, allocated) <= BUDGET and entries <= 512,
                   "storage budget exceeded")
    return logical, allocated, entries


@dataclass(frozen=True)
class LocalSeries:
    receipt: dict
    manifest: dict
    expires: datetime


class Store:
    def __init__(self, root, *, clock=utcnow):
        self.root = Path(os.path.abspath(root))
        self.clock = clock
        vp.require(self.root.resolve() == self.root, "symlink in storage path")

    @contextmanager
    def _root(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            dev = os.fstat(fd).st_dev
            safe_stat(os.fstat(fd), dev, directory=True)
            yield fd, dev
        finally:
            os.close(fd)

    def initialize_synthetic(self):
        """Initialize only an empty, already private caller-owned test root."""
        with self._root() as (fd, dev):
            vp.require(not os.listdir(fd), "store is not empty")
            self._resources(fd, (0, 0, 0))
            for name in ("series", ".staging", ".state"):
                os.mkdir(name, 0o700, dir_fd=fd)
            with directory(fd, "series", dev) as sf:
                for platform in gallery.PLATFORMS:
                    os.mkdir(platform, 0o700, dir_fd=sf)
                os.fsync(sf)
            with local_lock(self.root / ".state"), directory(fd, ".state", dev) as state:
                now = self.clock()
                gallery.now_check(now)
                html = gallery.render_html([], [], now, local_synthetic=True).encode()
                write_new(fd, "index.html", html)
                ledger = {"schema": 1, "mode": "synthetic-test", "observed_at": gallery.iso(now),
                          "receipts": [], "index_sha256": gallery.digest(html)}
                write_new(state, "ledger.json", encode(ledger))
                os.fsync(state)
            os.fsync(fd)

    @contextmanager
    def _locked(self):
        with self._root() as (fd, dev):
            with directory(fd, ".state", dev) as state:
                vp.require(LOCK_NAME in os.listdir(state), "missing stable lock")
                safe_stat(os.stat(LOCK_NAME, dir_fd=state, follow_symlinks=False),
                          dev, directory=False)
                with local_lock(self.root / ".state"):
                    vp.require(os.stat(self.root, follow_symlinks=False).st_ino == os.fstat(fd).st_ino
                               and os.stat(".state", dir_fd=fd, follow_symlinks=False).st_ino
                               == os.fstat(state).st_ino, "storage identity changed")
                    yield fd, dev, state

    def _inventory(self, fd, dev, state, now):
        gallery.now_check(now)
        vp.require(set(os.listdir(fd)) == ROOT_ENTRIES
                   and set(os.listdir(state)) == STATE_ENTRIES, "unknown store entry or interrupted commit")
        usage = file_usage(fd, dev)
        with directory(fd, ".staging", dev) as staging:
            vp.require(not os.listdir(staging), "unresolved staging transaction")
        ledger = read_json(state, "ledger.json", MAX_LEDGER)
        vp.fields(ledger, {"schema", "mode", "observed_at", "receipts", "index_sha256"})
        vp.require(type(ledger["schema"]) is int and ledger["schema"] == 1
                   and ledger["mode"] == "synthetic-test"
                   and vp.strict_time(ledger["observed_at"]) <= now
                   and vp.valid_hex(ledger["index_sha256"], vp.DIGEST), "invalid ledger or clock rollback")
        _, index_pin, _ = vp.read_regular("index.html", MAX_INDEX, dir_fd=fd)
        vp.require(index_pin == ledger["index_sha256"], "index/ledger mismatch")
        rows = ledger["receipts"]
        vp.require(type(rows) is list and len(rows) <= gallery.LIMIT * len(gallery.PLATFORMS),
                   "invalid receipt inventory")
        approved = {}
        executions = set()
        for row in rows:
            local.validate_receipt(row, now)
            c = row["capture"]
            key = c["capture_id"]
            vp.require(key not in approved and c["execution_id"] not in executions,
                       "duplicate local capture or execution")
            approved[key] = row
            executions.add(c["execution_id"])
        series = []
        seen = set()
        with directory(fd, "series", dev) as sf:
            vp.require(set(os.listdir(sf)) == set(gallery.PLATFORMS), "unknown platform directory")
            for platform in gallery.PLATFORMS:
                with directory(sf, platform, dev) as pf:
                    ids = os.listdir(pf)
                    vp.require(len(ids) <= gallery.LIMIT, "physical series limit exceeded")
                    for cid in sorted(ids):
                        vp.require(cid in approved and cid not in seen
                                   and approved[cid]["capture"]["platform"] == platform,
                                   "unknown or misplaced series")
                        with directory(pf, cid, dev) as bundle:
                            manifest, expiry = local.validate_bundle(bundle, approved[cid], now,
                                                                     stored=True, allow_expired=True)
                        series.append(LocalSeries(approved[cid], manifest, expiry))
                        seen.add(cid)
        vp.require(seen == set(approved), "missing trusted series")
        return ledger, series, usage

    def _plan(self, series, usage, now):
        counts = {p: sum(s.receipt["capture"]["platform"] == p for s in series)
                  for p in gallery.PLATFORMS}
        expired = [s for s in series if now >= s.expires]
        conflict = any(s.receipt["protected"] for s in expired)
        blocked = []
        if expired:
            blocked.append("expired series require separately authorized maintenance")
        if conflict:
            blocked.append("protected evidence expired")
        return {"schema": 1, "mode": "dry-run", "inventory_complete": True,
                "physical_counts": counts, "logical_bytes": usage[0], "allocated_bytes": usage[1],
                "entries": usage[2], "max_series_per_platform": gallery.LIMIT,
                "max_retention_days": vp.RETENTION_DAYS, "budget_bytes": BUDGET,
                "expired_capture_ids": sorted(s.receipt["capture"]["capture_id"] for s in expired),
                "candidate_capture_ids": [] if conflict else sorted(
                    s.receipt["capture"]["capture_id"] for s in expired),
                "capacity_available": {p: not blocked and n < gallery.LIMIT for p,n in counts.items()},
                "blocked_reasons": blocked, "deletion_authorized": False,
                "real_capture_authorized": False}

    def dry_run(self):
        """No deletion, admission or index write. Invalid inventory raises."""
        with self._locked() as (fd, dev, state):
            now = self.clock()
            _, series, usage = self._inventory(fd, dev, state, now)
            plan = self._plan(series, usage, now)
            try:
                self._resources(fd, usage)
            except vp.PreviewError:
                plan["blocked_reasons"].append("insufficient disk, inode or transaction budget")
                plan["capacity_available"] = dict.fromkeys(gallery.PLATFORMS, False)
            return plan

    @staticmethod
    def _resources(fd, usage):
        disk = os.fstatvfs(fd)
        vp.require(max(usage[:2]) + TRANSACTION_BYTES <= BUDGET
                   and disk.f_bavail * disk.f_frsize >= RESERVE_BYTES + TRANSACTION_BYTES
                   and disk.f_favail >= RESERVE_INODES + TRANSACTION_INODES,
                   "insufficient disk, inode or transaction budget")

    def commit_synthetic(self, candidate, trusted_receipt):
        """Commit an independently pinned test bundle; never invoke a producer.

        Caller supplies a stable candidate directory and separately trusted
        receipt. A private copy is validated again after copying. No automatic
        rollback/deletion on failure; unresolved staging blocks admission.
        """
        receipt = json.loads(encode(trusted_receipt))
        with self._locked() as (fd, dev, state):
            now = self.clock()
            expiry = local.validate_receipt(receipt, now)
            vp.require(now < expiry, "candidate expired")
            ledger, series, usage = self._inventory(fd, dev, state, now)
            plan = self._plan(series, usage, now)
            c = receipt["capture"]
            cid, platform = c["capture_id"], c["platform"]
            vp.require(plan["capacity_available"][platform], "local capacity blocked")
            vp.require(all(s.receipt["capture"]["capture_id"] != cid
                           and s.receipt["capture"]["execution_id"] != c["execution_id"]
                           for s in series), "duplicate local identity")
            self._resources(fd, usage)
            with ExitStack() as stack:
                src = os.open(candidate, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, src)
                manifest, _ = local.validate_bundle(src, receipt, now)
                sf = stack.enter_context(directory(fd, "series", dev))
                pf = stack.enter_context(directory(sf, platform, dev))
                staging = stack.enter_context(directory(fd, ".staging", dev))
                vp.require(cid not in os.listdir(pf), "destination already exists")
                os.mkdir(cid, 0o700, dir_fd=staging)
                target = stack.enter_context(directory(staging, cid, dev))
                # Copy only independently pinned bytes, with cumulative bounds.
                total = 0
                expected = {i["path"]: (i["size"], i["sha256"]) for i in manifest["images"]}
                for name, limit in [("manifest.json", vp.MAX_MANIFEST),
                                    ("SHA256SUMS", gallery.MAX_SUMS)] + [
                                        (i["path"], vp.MAX_PNG) for i in manifest["images"]]:
                    size, pin, raw = vp.read_regular(name, limit, dir_fd=src, collect=True)
                    if name in expected:
                        vp.require((size, pin) == expected[name], "candidate changed while copying")
                        total += size
                        vp.require(total <= vp.MAX_TOTAL, "staging exceeds series limit")
                    elif name == "manifest.json":
                        vp.require(pin == receipt["manifest_sha256"], "manifest changed while copying")
                    write_new(target, name, raw)
                write_new(target, "receipt.json", encode(receipt))
                final_now = self.clock()
                vp.require(now <= final_now, "clock moved backwards")
                manifest, expiry = local.validate_bundle(target, receipt, final_now, stored=True)
                vp.require(all(final_now < s.expires for s in series), "existing series expired during commit")
                os.fsync(target)
                staged_usage = file_usage(fd, dev)
                # Recheck the remaining metadata allowance and VPS reserves
                # after staging; this cannot replace a filesystem hard quota.
                disk = os.fstatvfs(fd)
                vp.require(max(staged_usage[:2]) + MAX_INDEX + MAX_LEDGER + 65536 <= BUDGET
                           and disk.f_bavail * disk.f_frsize >= RESERVE_BYTES + MAX_INDEX + MAX_LEDGER + 65536
                           and disk.f_favail >= RESERVE_INODES + 4,
                           "resource reserve changed during staging")
                # Same filesystem, private single writer under the stable lock.
                vp.require(cid not in os.listdir(pf), "destination appeared")
                os.rename(cid, cid, src_dir_fd=staging, dst_dir_fd=pf)
                os.fsync(pf)
                os.fsync(staging)
            series.append(LocalSeries(receipt, manifest, expiry))
            series.sort(key=lambda s: (s.receipt["capture"]["created_at"],
                                       s.receipt["capture"]["capture_id"]), reverse=True)
            html = gallery.render_html(series, [], final_now, local_synthetic=True).encode()
            vp.require(len(html) <= MAX_INDEX, "local index too large")
            new = dict(ledger, observed_at=gallery.iso(final_now),
                       receipts=[s.receipt for s in series], index_sha256=gallery.digest(html))
            vp.require(len(encode(new)) <= MAX_LEDGER, "local ledger too large")
            # Atomic per-file publication; any crash between these operations
            # makes a subsequent inventory fail closed. No auto-repair here.
            replace_file(state, "ledger.json", encode(new))
            replace_file(fd, "index.html", html)
            self._inventory(fd, dev, state, final_now)
            return cid
