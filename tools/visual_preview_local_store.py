"""Private, single-writer preview storage library.

No service, production initializer, capture, network or deletion transport.
Synthetic v2 and one pinned historical v1 import have separate admission
and recovery paths. The ledger and durable journal remain fail-closed.
No real producer is authorized.
"""
from __future__ import annotations

import json
import fcntl
import os
import stat
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_local as local
from tools import visual_preview_historical as historical
from tools.visual_preview_retention import LOCK_NAME, local_lock

BUDGET = 1024**3
RESERVE_BYTES = 11 * 1024**3
RESERVE_INODES = 350_000
TRANSACTION_BYTES = 48 * 1024**2
TRANSACTION_INODES = 32
MAX_LEDGER = gallery.MAX_INVENTORY
MAX_INDEX = 1024**2
MAX_JOURNAL = 2 * MAX_LEDGER + 65536
JOURNAL = 'transaction.json'
METADATA_BYTES = MAX_INDEX + MAX_LEDGER + MAX_JOURNAL + 65536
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


def check_fd(fd, device, *, directory, access=None):
    if access is None:
        safe_stat(os.fstat(fd), device, directory=directory)
    else:
        access.check(fd, device, directory=directory)


@contextmanager
def directory(parent, name, device, *, access=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        check_fd(fd, device, directory=True, access=access)
        yield fd
    finally:
        os.close(fd)


def write_new(fd, name, data, *, access=None):
    out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                  0o600, dir_fd=fd)
    try:
        with os.fdopen(out, "wb", closefd=False) as f:
            f.write(data)
            f.flush()
            if access is not None:
                access.grant_new(out, os.fstat(fd).st_dev, directory=False)
            os.fsync(f.fileno())
    finally:
        os.close(out)


def sync_regular(fd, name, *, access=None):
    """Make already validated bytes durable before recovering a rename."""
    f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        check_fd(f, os.fstat(fd).st_dev, directory=False, access=access)
        os.fsync(f)
    finally:
        os.close(f)


def replace_file(fd, name, data, *, access=None):
    # A leftover .next is an incomplete transaction, never silently overwritten.
    tmp = name + ".next"
    if access is None:
        write_new(fd, tmp, data)
    else:
        write_new(fd, tmp, data, access=access)
    os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
    os.fsync(fd)


def decode_json(data):
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=vp._unique_pairs,
                           parse_constant=vp._reject_constant)
        vp.require(type(value) is dict, "local ledger is not an object")
        return value
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise vp.PreviewError("invalid local ledger") from exc


def read_json(fd, name, limit):
    _, _, data = vp.read_regular(name, limit, dir_fd=fd, collect=True)
    return decode_json(data)


def entries(fd):
    result = []
    with os.scandir(fd) as scan:
        for entry in scan:
            vp.require(len(result) < 64, "too many storage entries")
            result.append(entry.name)
    return result


def file_usage(fd, device, depth=0, *, access=None):
    """Bounded tree inventory including all staging/metadata, not just PNGs."""
    vp.require(depth <= 4, "unexpected storage depth")
    s = os.fstat(fd)
    check_fd(fd, device, directory=True, access=access)
    logical, allocated, count = s.st_size, s.st_blocks * 512, 1
    names = entries(fd)
    vp.require(len(names) <= 64, "too many storage entries")
    for name in names:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            with directory(fd, name, device, access=access) as child:
                a,b,c = file_usage(child, device, depth+1, access=access)
        else:
            if access is None:
                safe_stat(st, device, directory=False)
            else:
                vp.require(stat.S_ISREG(st.st_mode), "unsafe storage file type")
                f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                try:
                    access.check(f, device, directory=False)
                    opened = os.fstat(f)
                    vp.require((st.st_dev, st.st_ino) == (opened.st_dev, opened.st_ino),
                               "storage inode changed")
                    st = opened
                finally:
                    os.close(f)
            a,b,c = st.st_size, st.st_blocks*512, 1
        logical += a
        allocated += b
        count += c
        vp.require(max(logical, allocated) <= BUDGET and count <= 512,
                   "storage budget exceeded")
    return logical, allocated, count


@dataclass(frozen=True)
class LocalSeries:
    receipt: dict
    manifest: dict
    expires: datetime


class Store:
    def __init__(self, root, *, clock=utcnow, volume_policy=None, access=None):
        self.root = Path(os.path.abspath(root))
        self.clock = clock
        self.volume_policy = volume_policy
        self.access = access
        vp.require(self.root.resolve() == self.root, "symlink in storage path")

    def directory(self, parent, name, dev):
        return directory(parent, name, dev, access=self.access)

    def usage(self, fd, dev):
        return file_usage(fd, dev, access=self.access)

    def read(self, fd, name, limit, *, collect=False):
        kwargs = {"dir_fd": fd, "collect": collect}
        if self.access is not None:
            kwargs["check_fd"] = lambda f: self.access.check(f, os.fstat(fd).st_dev, directory=False)
        return vp.read_regular(name, limit, **kwargs)

    def json(self, fd, name, limit):
        if self.access is None:
            return read_json(fd, name, limit)
        _, _, data = self.read(fd, name, limit, collect=True)
        return decode_json(data)

    def mkdir(self, fd, name):
        os.mkdir(name, 0o700, dir_fd=fd)
        if self.access is not None:
            f = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                self.access.grant_new(f, os.fstat(fd).st_dev, directory=True)
            finally:
                os.close(f)

    def write(self, fd, name, data):
        if self.access is None:
            return write_new(fd, name, data)
        return write_new(fd, name, data, access=self.access)

    def replace(self, fd, name, data):
        if self.access is None:
            return replace_file(fd, name, data)
        return replace_file(fd, name, data, access=self.access)

    def sync(self, fd, name):
        return sync_regular(fd, name, access=self.access)

    @contextmanager
    def initialize_lock(self, state, dev):
        if self.access is None:
            with local_lock(self.root / ".state"):
                yield
            return
        # The stable lock is an empty regular inode. Never replace it.
        lock = os.open(LOCK_NAME, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
                       0o600, dir_fd=state)
        try:
            self.access.grant_new(lock, dev, directory=False)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.fsync(state)
            yield
        finally:
            os.close(lock)

    @contextmanager
    def _root(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            dev = os.fstat(fd).st_dev
            check_fd(fd, dev, directory=True, access=self.access)
            if self.volume_policy is not None:
                self.volume_policy.verify(fd)
            yield fd, dev
        finally:
            os.close(fd)

    def initialize_synthetic(self):
        """Initialize only an empty, already private caller-owned test root."""
        if self.access is not None:
            self.access.actor(write=True)
        with self._root() as (fd, dev):
            vp.require(not entries(fd), "store is not empty")
            self._resources(fd, (0, 0, 0))
            for name in ("series", ".staging", ".state"):
                self.mkdir(fd, name)
            with self.directory(fd, "series", dev) as sf:
                for platform in gallery.PLATFORMS:
                    self.mkdir(sf, platform)
                os.fsync(sf)
            with self.directory(fd, ".state", dev) as state, self.initialize_lock(state, dev):
                now = self.clock()
                gallery.now_check(now)
                html = gallery.render_html([], [], now, local_synthetic=True).encode()
                self.write(fd, "index.html", html)
                ledger = {"schema": 1, "mode": "synthetic-test", "observed_at": gallery.iso(now),
                          "receipts": [], "index_sha256": gallery.digest(html)}
                self.write(state, "ledger.json", encode(ledger))
                os.fsync(state)
            os.fsync(fd)

    @contextmanager
    def _locked(self, *, read_only=False):
        if self.access is not None:
            self.access.actor(write=not read_only)
        with self._root() as (fd, dev):
            with self.directory(fd, ".state", dev) as state:
                vp.require(LOCK_NAME in entries(state), "missing stable lock")
                if self.access is None:
                    safe_stat(os.stat(LOCK_NAME, dir_fd=state, follow_symlinks=False), dev, directory=False)
                with self._existing_lock(state, dev, read_only=read_only):
                    actual_root = os.stat(self.root, follow_symlinks=False)
                    actual_state = os.stat(".state", dir_fd=fd, follow_symlinks=False)
                    vp.require((actual_root.st_dev, actual_root.st_ino) == (dev, os.fstat(fd).st_ino)
                               and (actual_state.st_dev, actual_state.st_ino) == (dev, os.fstat(state).st_ino),
                               "storage identity changed")
                    yield fd, dev, state

    @contextmanager
    def _existing_lock(self, state, dev, *, read_only=False):
        access = os.O_RDONLY if read_only else os.O_RDWR
        lock = os.open(LOCK_NAME, access | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=state)
        try:
            info = os.fstat(lock)
            check_fd(lock, dev, directory=False, access=self.access)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise vp.PreviewError("another retention operation holds the local lock") from exc
            current = os.stat(LOCK_NAME, dir_fd=state, follow_symlinks=False)
            vp.require((current.st_dev,current.st_ino)==(info.st_dev,info.st_ino),
                       "lock inode changed")
            yield
        finally:
            os.close(lock)

    @staticmethod
    def _ledger_rows(ledger, now):
        vp.fields(ledger, {"schema", "mode", "observed_at", "receipts", "index_sha256"})
        vp.require(type(ledger["schema"]) is int and ledger["schema"] == 1
                   and ledger["mode"] in ("synthetic-test", historical.MODE)
                   and vp.strict_time(ledger["observed_at"]) <= now
                   and vp.valid_hex(ledger["index_sha256"], vp.DIGEST), "invalid ledger or clock rollback")
        rows = ledger["receipts"]
        vp.require(type(rows) is list and len(rows) <= gallery.LIMIT * len(gallery.PLATFORMS),
                   "invalid receipt inventory")
        approved, executions = {}, set()
        for row in rows:
            local.validate_receipt(row, now)
            vp.require(local.is_historical(row) == (ledger["mode"] == historical.MODE),
                       "receipt does not match ledger mode")
            key, execution = local.capture_id(row), local.execution_key(row)
            vp.require(key not in approved and execution not in executions,
                       "duplicate local capture or execution")
            approved[key] = row
            executions.add(execution)
        if ledger["mode"] == historical.MODE:
            vp.require(len(approved) == 1, "historical ledger must contain exactly one approved series")
        return approved

    def _scan_series(self, fd, dev, approved, now, *, pending=None, structure_cache=None):
        series, seen = [], set()
        with self.directory(fd, "series", dev) as sf:
            vp.require(set(entries(sf)) == set(gallery.PLATFORMS), "unknown platform directory")
            for platform in gallery.PLATFORMS:
                with self.directory(sf, platform, dev) as pf:
                    ids = entries(pf)
                    vp.require(len(ids) <= gallery.LIMIT, "physical series limit exceeded")
                    for cid in sorted(ids):
                        vp.require(cid in approved and cid not in seen
                                   and local.capture(approved[cid])["platform"] == platform,
                                   "unknown or misplaced series")
                        with self.directory(pf, cid, dev) as bundle:
                            manifest, expiry = local.validate_bundle(bundle, approved[cid], now,
                                                                     stored=True, allow_expired=True,
                                                                     structure_cache=structure_cache, access=self.access)
                        series.append(LocalSeries(approved[cid], manifest, expiry))
                        seen.add(cid)
        vp.require(seen == set(approved) or
                   (pending is not None and seen == set(approved)-{pending}),
                   "missing trusted series")
        return series, seen

    def _inventory(self, fd, dev, state, now, structure_cache=None):
        gallery.now_check(now)
        vp.require(set(entries(fd)) == ROOT_ENTRIES
                   and set(entries(state)) == STATE_ENTRIES, "unknown store entry or interrupted commit")
        usage = self.usage(fd, dev)
        with self.directory(fd, ".staging", dev) as staging:
            vp.require(not entries(staging), "unresolved staging transaction")
        ledger = self.json(state, "ledger.json", MAX_LEDGER)
        approved = self._ledger_rows(ledger, now)
        _, index_pin, _ = self.read(fd, "index.html", MAX_INDEX)
        vp.require(index_pin == ledger["index_sha256"], "index/ledger mismatch")
        series, _ = self._scan_series(fd, dev, approved, now, structure_cache=structure_cache)
        return ledger, series, usage

    @staticmethod
    def _publication(ledger, series, now, *, mode=None):
        mode = ledger["mode"] if mode is None else mode
        series = sorted(series, key=lambda s: (local.capture(s.receipt)["created_at"],
                                                local.capture_id(s.receipt)), reverse=True)
        html = gallery.render_html(series, [], now, local_synthetic=mode=="synthetic-test",
                                   local_historical=mode==historical.MODE).encode()
        new = dict(ledger, mode=mode, observed_at=gallery.iso(now),
                   receipts=[s.receipt for s in series], index_sha256=gallery.digest(html))
        vp.require(len(html) <= MAX_INDEX and len(encode(new)) <= MAX_LEDGER,
                   "publication metadata too large")
        return new, html

    def _metadata_reserve(self, fd, dev):
        usage = self.usage(fd, dev)
        if self.volume_policy is not None:
            self.volume_policy.check(fd, usage, METADATA_BYTES, 4, BUDGET)
            return
        disk = os.fstatvfs(fd)
        vp.require(max(usage[:2]) + METADATA_BYTES <= BUDGET
                   and disk.f_bavail * disk.f_frsize >= RESERVE_BYTES + METADATA_BYTES
                   and disk.f_favail >= RESERVE_INODES + 4,
                   "resource reserve changed during staging")

    def _resume_file(self, fd, name, data):
        """Resume only an exact, independently expected temporary metadata file."""
        tmp = name + ".next"
        if tmp in entries(fd):
            _, _, actual = self.read(fd, tmp, len(data), collect=True)
            vp.require(actual == data, "incomplete or altered metadata temporary")
            self.sync(fd, tmp)
            os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        else:
            self.replace(fd, name, data)

    def _historical_admission(self):
        from tools.visual_preview_volume import DedicatedVolume, STORE
        from tools.visual_preview_access import load_access
        vp.require(self.root == STORE and type(self.volume_policy) is DedicatedVolume
                   and self.access == load_access(), "historical import requires dedicated split store")
        self.access.actor(write=True)
        return historical.Admission()

    def recover_historical(self):
        """Only explicit recovery of a previously approved historical import."""
        return self._recover(self._historical_admission())

    def recover_synthetic(self):
        """Finish a fully verified journal-bound synthetic commit under the lock.

        Never infer authorization from a staged receipt, remove a series,
        repair unknown/partial data, or refresh its original expiry.
        """
        return self._recover(None)

    def _recover(self, admission):
        with self._locked() as (fd, dev, state):
            now = self.clock() if admission is None else admission.observe().lower
            gallery.now_check(now)
            if JOURNAL not in entries(state):
                ledger, _, _ = self._inventory(fd, dev, state, now)
                vp.require(ledger["mode"] == ("synthetic-test" if admission is None else historical.MODE),
                           "wrong recovery mode")
                return {"status": "clean", "deletion_authorized": False}
            vp.require(set(entries(fd)) in (ROOT_ENTRIES, ROOT_ENTRIES | {"index.html.next"})
                       and set(entries(state)) in (STATE_ENTRIES | {JOURNAL},
                                                       STATE_ENTRIES | {JOURNAL,"ledger.json.next"}),
                       "unknown recovery entries")
            self._metadata_reserve(fd, dev)
            j = self.json(state, JOURNAL, MAX_JOURNAL)
            vp.fields(j, {"schema", "previous", "proposed", "capture_id"})
            vp.require(type(j["schema"]) is int and j["schema"] == 1, "invalid transaction journal")
            old, new, cid = j["previous"], j["proposed"], j["capture_id"]
            previous = self._ledger_rows(old, now)
            proposed = self._ledger_rows(new, now)
            vp.require(old["mode"] == "synthetic-test"
                       and new["mode"] == ("synthetic-test" if admission is None else historical.MODE)
                       and (admission is None or not previous),
                       "wrong recovery mode or nonempty historical transition")
            vp.require(vp.matches(cid, local.ID) and cid not in previous
                       and set(proposed) == set(previous) | {cid}
                       and all(proposed[k] == v for k,v in previous.items()),
                       "journal does not authorize exactly one new series")
            tx_time = vp.strict_time(new["observed_at"])
            vp.require(vp.strict_time(old["observed_at"]) <= tx_time <= now,
                       "journal clock rollback")
            # Verify all existing and proposed series from independent journal pins.
            series, seen = self._scan_series(fd, dev, proposed, now, pending=cid)
            receipt = proposed[cid]
            platform = local.capture(receipt)["platform"]
            vp.require(sum(local.capture(r)["platform"] == platform for r in proposed.values())
                       <= gallery.LIMIT, "recovery capacity exceeded")
            with ExitStack() as stack:
                staging = stack.enter_context(self.directory(fd, ".staging", dev))
                if cid in seen:
                    vp.require(not entries(staging), "unknown or duplicate recovery staging")
                else:
                    vp.require(set(entries(staging)) == {cid}, "missing or unknown recovery staging")
                    target = stack.enter_context(self.directory(staging, cid, dev))
                    manifest, expiry = local.validate_bundle(target, receipt, now, stored=True, access=self.access)
                    series.append(LocalSeries(receipt, manifest, expiry))
                vp.require(all(now < s.expires for s in series), "expired recovery evidence; preserve and report")
                expected, html = self._publication(old, series, tx_time, mode=new["mode"])
                vp.require(expected == new, "journal publication differs")
                # Require the old index to be the deterministic view of the old
                # approved series; this also checks the previous ledger's pin.
                prior_series = [s for s in series if local.capture_id(s.receipt) != cid]
                prior, _ = self._publication(old, prior_series, vp.strict_time(old["observed_at"]))
                vp.require(prior == old, "previous publication differs")
                current = self.json(state, "ledger.json", MAX_LEDGER)
                _, pin, _ = self.read(fd, "index.html", MAX_INDEX)
                vp.require(current == old or current == new, "unexpected recovery ledger")
                vp.require(pin in (old["index_sha256"], new["index_sha256"])
                           and not (current == old and pin == new["index_sha256"]),
                           "unexpected recovery index")
                ledger_tmp = "ledger.json.next" in entries(state)
                index_tmp = "index.html.next" in entries(fd)
                vp.require(not (ledger_tmp and current != old)
                           and not (index_tmp and (current != new or pin != old["index_sha256"]))
                           and not (ledger_tmp and index_tmp), "invalid metadata recovery order")
                # Validate every temporary before any mutation.
                for parent,name,data in ((state,"ledger.json.next",encode(new)),
                                         (fd,"index.html.next",html)):
                    if name in entries(parent):
                        _, _, raw = self.read(parent, name, len(data), collect=True)
                        vp.require(raw == data, "incomplete or altered metadata temporary")
                vp.require(cid in seen or (current == old and pin == old["index_sha256"]
                           and "ledger.json.next" not in entries(state)
                           and "index.html.next" not in entries(fd)), "invalid recovery order")
                current_ob = None if admission is None else admission.observe()
                current_now = self.clock() if current_ob is None else current_ob.lower
                upper = current_now if current_ob is None else current_ob.now
                vp.require(now <= current_now and all(upper < s.expires for s in series),
                           "clock or expiry changed during recovery")
                self._metadata_reserve(fd, dev)
                # A crash can happen after write but before fsync, or after
                # rename but before the directory sync. Re-establish durability
                # of the already verified candidate and journal in both cases.
                self.sync(state, JOURNAL)
                os.fsync(state)
                sf = stack.enter_context(self.directory(fd, "series", dev))
                pf = stack.enter_context(self.directory(sf, platform, dev))
                if cid not in seen:
                    vp.require(cid not in entries(pf), "recovery destination appeared")
                    for name in entries(target):
                        self.sync(target, name)
                    os.fsync(target)
                    if admission is not None:
                        admission.observe()
                        self.volume_policy.verify(fd)
                    os.rename(cid, cid, src_dir_fd=staging, dst_dir_fd=pf)
                else:
                    with self.directory(pf, cid, dev) as committed:
                        for name in entries(committed):
                            self.sync(committed, name)
                        os.fsync(committed)
                os.fsync(pf)
                os.fsync(staging)
            if admission is not None:
                admission.observe()
                self.volume_policy.verify(fd)
            if current != new or "ledger.json.next" in entries(state):
                self._resume_file(state, "ledger.json", encode(new))
            if pin != new["index_sha256"] or "index.html.next" in entries(fd):
                self._resume_file(fd, "index.html", html)
            if admission is None:
                self._finish_journal(fd, dev, state, now)
            else:
                self._finish_journal(fd, dev, state, now, admission=admission)
            return {"status": "recovered", "capture_id": cid, "deletion_authorized": False}

    def _finish_journal(self, fd, dev, state, now, *, admission=None):
        # Validate all committed files before removing only our transaction marker.
        vp.require(set(entries(fd)) == ROOT_ENTRIES
                   and set(entries(state)) == STATE_ENTRIES | {JOURNAL},
                   "incomplete journal finalization")
        ledger = self.json(state, "ledger.json", MAX_LEDGER)
        journal = self.json(state, JOURNAL, MAX_JOURNAL)
        vp.require(ledger == journal["proposed"], "final ledger differs")
        approved = self._ledger_rows(ledger, now)
        series, _ = self._scan_series(fd, dev, approved, now)
        _, pin, _ = self.read(fd, "index.html", MAX_INDEX)
        vp.require(pin == ledger["index_sha256"], "final index differs")
        with self.directory(fd, ".staging", dev) as staging:
            vp.require(not entries(staging), "unresolved final staging")
        self.usage(fd, dev)
        self.sync(state, "ledger.json")
        self.sync(fd, "index.html")
        os.fsync(fd)
        os.fsync(state)
        if admission is not None:
            current = admission.observe()
            vp.require(now <= current.lower and all(current.now < s.expires for s in series),
                       "historical expiry changed before journal finalization")
            self.volume_policy.verify(fd)
        os.unlink(JOURNAL, dir_fd=state)  # own verified transaction metadata only
        os.fsync(state)
        self._inventory(fd, dev, state, now)

    def _plan(self, series, usage, now):
        counts = {p: sum(local.capture(s.receipt)["platform"] == p for s in series)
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
                "expired_capture_ids": sorted(local.capture_id(s.receipt) for s in expired),
                "candidate_capture_ids": [] if conflict else sorted(
                    local.capture_id(s.receipt) for s in expired),
                "capacity_available": {p: not blocked and n < gallery.LIMIT for p,n in counts.items()},
                "blocked_reasons": blocked, "deletion_authorized": False,
                "real_capture_authorized": False}

    def dry_run(self):
        """No deletion, admission or index write. Invalid inventory raises."""
        with self._locked(read_only=True) as (fd, dev, state):
            initial = self.json(state, "ledger.json", MAX_LEDGER)
            vp.require(type(initial) is dict, "invalid audit ledger")
            real = initial.get("mode") == historical.MODE
            qualification = historical.clock.LeaseClock(purposes=historical.clock.PURPOSES) if real else None
            first = None if qualification is None else qualification.observe()
            now = self.clock() if first is None else first.lower
            ledger, series, usage = self._inventory(fd, dev, state, now)
            vp.require(ledger == initial, "audit ledger changed")
            last = None if qualification is None else qualification.observe()
            vp.require(last is None or (last.lower >= first.lower and last.now >= first.now
                       and last.deadline_tick == first.deadline_tick and last.grant == first.grant), "audit time qualification changed")
            upper = now if last is None else last.now
            plan = self._plan(series, usage, upper)
            if real:
                plan["capacity_available"] = dict.fromkeys(gallery.PLATFORMS, False)
                plan["time_qualified"] = True
            try:
                self._resources(fd, usage)
            except vp.PreviewError:
                plan["blocked_reasons"].append("insufficient disk, inode or transaction budget")
                plan["capacity_available"] = dict.fromkeys(gallery.PLATFORMS, False)
            return plan

    def _resources(self, fd, usage):
        if self.volume_policy is not None:
            self.volume_policy.check(fd, usage, TRANSACTION_BYTES, TRANSACTION_INODES, BUDGET)
            return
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
        vp.require(not local.is_historical(trusted_receipt), "synthetic admission only")
        return self._commit(candidate, trusted_receipt, None)

    def commit_historical(self, candidate):
        """Fixed artifact only; no network, producer or configurable receipt."""
        return self._commit(candidate, historical.approved_receipt(), self._historical_admission())

    def _commit(self, candidate, trusted_receipt, admission):
        receipt = json.loads(encode(trusted_receipt))
        with self._locked() as (fd, dev, state):
            ob = None if admission is None else admission.observe()
            now = self.clock() if ob is None else ob.lower
            upper = now if ob is None else ob.now
            expiry = local.validate_receipt(receipt, now)
            vp.require(upper < expiry, "candidate expired")
            ledger, series, usage = self._inventory(fd, dev, state, now)
            vp.require(ledger["mode"] == "synthetic-test"
                       and (admission is None or not series), "wrong or nonempty import mode")
            plan = self._plan(series, usage, upper)
            c = local.capture(receipt)
            cid, platform = local.capture_id(receipt), c["platform"]
            vp.require(plan["capacity_available"][platform], "local capacity blocked")
            vp.require(all(local.capture_id(s.receipt) != cid
                           and local.execution_key(s.receipt) != local.execution_key(receipt)
                           for s in series), "duplicate local identity")
            self._resources(fd, usage)
            with ExitStack() as stack:
                src = os.open(candidate, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, src)
                manifest, _ = local.validate_bundle(src, receipt, now)
                if admission is not None:
                    fresh = admission.observe()
                    vp.require(now <= fresh.lower and fresh.now < expiry,
                               "historical candidate expired during validation")
                    now = fresh.lower
                new, html = self._publication(ledger, series + [LocalSeries(receipt, manifest, expiry)], now,
                                              mode=historical.MODE if admission is not None else "synthetic-test")
                journal = encode({"schema": 1, "previous": ledger, "proposed": new,
                                  "capture_id": cid})
                vp.require(len(journal) <= MAX_JOURNAL, "journal too large")
                self.write(state, JOURNAL, journal)
                os.fsync(state)
                sf = stack.enter_context(self.directory(fd, "series", dev))
                pf = stack.enter_context(self.directory(sf, platform, dev))
                staging = stack.enter_context(self.directory(fd, ".staging", dev))
                vp.require(cid not in entries(pf), "destination already exists")
                self.mkdir(staging, cid)
                target = stack.enter_context(self.directory(staging, cid, dev))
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
                        vp.require(pin == local.manifest_pin(receipt), "manifest changed while copying")
                    self.write(target, name, raw)
                self.write(target, "receipt.json", encode(receipt))
                final_ob = None if admission is None else admission.observe()
                final_now = self.clock() if final_ob is None else final_ob.lower
                final_upper = final_now if final_ob is None else final_ob.now
                vp.require(now <= final_now and final_upper < expiry, "clock moved backwards or candidate expired")
                manifest, expiry = local.validate_bundle(target, receipt, final_now, stored=True, access=self.access)
                vp.require(all(final_upper < s.expires for s in series), "existing series expired during commit")
                os.fsync(target)
                self._metadata_reserve(fd, dev)
                # Same filesystem, private single writer under the stable lock.
                vp.require(cid not in entries(pf), "destination appeared")
                if admission is not None:
                    admission.observe()
                    self.volume_policy.verify(fd)
                os.rename(cid, cid, src_dir_fd=staging, dst_dir_fd=pf)
                os.fsync(pf)
                os.fsync(staging)
            if admission is not None:
                admission.observe()
                self.volume_policy.verify(fd)
            self.replace(state, "ledger.json", encode(new))
            self.replace(fd, "index.html", html)
            if admission is None:
                self._finish_journal(fd, dev, state, final_now)
            else:
                self._finish_journal(fd, dev, state, final_now, admission=admission)
            return cid
