"""Issue #583 stage 1: bounded read-only release inventory and retention dry-run.

Linux directory-descriptor inspection only. No deletion, reservation,
publication, materialization, lock creation or execution API.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import argparse
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import stat
import sys

BASE = "/opt/ai-chess-arena"
DEFAULT_RETAIN = 3
HARD_LIMIT = 5
MAX_ENTRIES = 64
MAX_MANIFEST = 32 * 1024
MANIFEST = "release-manifest.json"
SHA = re.compile(r"[0-9a-f]{40}\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")
STAGING = re.compile(r"\.staging-[0-9a-f]{40}-[0-9a-f]{32}\Z")
MANIFEST_FIELDS = {
    "schema", "source_sha", "tree_sha", "inventory_sha256", "runtime_sha256",
    "config_sha256", "db_compat_sha256", "origin_sha256",
}


class InventoryError(ValueError):
    """Incomplete/unsafe observation: no retention plan may be used."""


def _require(ok, message):
    if not ok:
        raise InventoryError(message)


def _identity(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink,
            s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _mount_id(fd):
    # st_dev alone misses bind mounts. Linux fdinfo is a bounded kernel file.
    with open(f"/proc/self/fdinfo/{fd}", "rb") as f:
        raw = f.read(4097)
    _require(len(raw) <= 4096, "oversize fdinfo")
    rows = [line.split()[1:] for line in raw.splitlines() if line.startswith(b"mnt_id:")]
    _require(len(rows) == 1 and len(rows[0]) == 1 and rows[0][0].isdigit(),
             "unknown mount identity")
    return int(rows[0][0])


def _dir(parent, name):
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                   dir_fd=parent)


def _canonical_base(base):
    _require(type(base) is str and base.startswith("/") and base != "/"
             and "\x00" not in base and len(base) <= 4096
             and str(PurePosixPath(base)) == base
             and all(x not in ("", ".", "..") for x in base.split("/")[1:]),
             "noncanonical base")


def _open_base(base):
    _canonical_base(base)
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for component in base.split("/")[1:]:
            child = _dir(fd, component)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _stat(fd, name):
    return os.stat(name, dir_fd=fd, follow_symlinks=False)


def _protected(s, uid):
    return s.st_uid == uid and not (s.st_mode & 0o022)


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        _require(key not in out, "duplicate manifest key")
        out[key] = value
    return out


def _manifest(fd, sha, mount, uid):
    """Structural metadata only, not a verified release/backup manifest."""
    initial = _stat(fd, MANIFEST)
    _require(stat.S_ISREG(initial.st_mode) and initial.st_nlink == 1
             and _protected(initial, uid) and 0 < initial.st_size <= MAX_MANIFEST,
             "unsafe manifest metadata")
    # Pin a regular inode with O_PATH before opening for data. Do not
    # read a swapped symlink/FIFO/device. The only intentional magic-link
    # reopen is our own already validated descriptor in kernel procfs.
    pin = os.open(MANIFEST, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
    mfd = None
    try:
        before = os.fstat(pin)
        _require(_identity(before) == _identity(initial) and _mount_id(pin) == mount,
                 "manifest replaced or mount crossing")
        mfd = os.open(f"/proc/self/fd/{pin}", os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        _require(_identity(os.fstat(mfd)) == _identity(before) and _mount_id(mfd) == mount,
                 "pinned manifest changed")
        raw = bytearray()
        while len(raw) <= MAX_MANIFEST:
            chunk = os.read(mfd, min(4096, MAX_MANIFEST + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
        _require(0 < len(raw) <= MAX_MANIFEST and len(raw) == before.st_size
                 and _identity(os.fstat(mfd)) == _identity(before)
                 and _identity(_stat(fd, MANIFEST)) == _identity(before),
                 "manifest changed during read")
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
        _require(type(doc) is dict and set(doc) == MANIFEST_FIELDS
                 and type(doc["schema"]) is int and doc["schema"] == 1
                 and doc["source_sha"] == sha
                 and type(doc["source_sha"]) is str
                 and type(doc["tree_sha"]) is str and SHA.fullmatch(doc["tree_sha"])
                 and all(type(doc[k]) is str and HASH.fullmatch(doc[k])
                         and doc[k] != "0"*64 for k in MANIFEST_FIELDS
                         if k.endswith("_sha256")), "manifest schema mismatch")
        return hashlib.sha256(raw).hexdigest(), _identity(before)
    finally:
        if mfd is not None:
            os.close(mfd)
        os.close(pin)


@dataclass(frozen=True)
class Entry:
    name: str
    kind: str  # release, staging, unknown
    identity: tuple
    mount_id: int | None
    manifest_sha256: str | None
    manifest_identity: tuple | None
    reason: str | None


@dataclass(frozen=True)
class Selector:
    name: str
    target: str | None
    identity: tuple | None
    valid: bool


@dataclass(frozen=True)
class Inventory:
    base: str
    base_identity: tuple
    releases_identity: tuple
    mount_id: int
    entries: tuple[Entry, ...]
    selectors: tuple[Selector, ...]

    @property
    def digest(self):
        raw = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
        return hashlib.sha256(raw).hexdigest()


def _selector(fd, base, name):
    try:
        info = _stat(fd, name)
    except FileNotFoundError:
        return Selector(name, None, None, True)
    if not stat.S_ISLNK(info.st_mode):
        return Selector(name, None, _identity(info), False)
    raw = os.readlink(name, dir_fd=fd)
    prefixes = ("releases/", base + "/releases/")
    target = next((raw[len(p):] for p in prefixes if raw.startswith(p)), "")
    valid = bool(SHA.fullmatch(target))
    _require(_identity(_stat(fd, name)) == _identity(info), "selector changed")
    return Selector(name, target if valid else None, _identity(info), valid)


def _entries(fd):
    names = []
    with os.scandir(fd) as iterator:
        for entry in iterator:
            _require(len(names) < MAX_ENTRIES, "inventory entry limit exceeded")
            names.append(entry.name)
    return sorted(names)


def _entry(fd, name, mount, uid):
    info = _stat(fd, name)
    identity = _identity(info)
    kind = "release" if SHA.fullmatch(name) else "staging" if STAGING.fullmatch(name) else "unknown"
    if kind == "unknown" or not stat.S_ISDIR(info.st_mode) or not _protected(info, uid):
        return Entry(name, "unknown", identity, None, None, None, "unqualified-directory")
    child = None
    try:
        child = _dir(fd, name)
        actual_mount = _mount_id(child)
        _require(_identity(os.fstat(child)) == identity and actual_mount == mount,
                 "directory replaced or mount crossing")
        if kind == "staging":
            return Entry(name, kind, identity, mount, None, None, None)
        digest, mid = _manifest(child, name, mount, uid)
        _require(_identity(os.fstat(child)) == identity, "release changed")
        return Entry(name, kind, identity, mount, digest, mid, None)
    except (OSError, ValueError, UnicodeError, RecursionError, OverflowError):
        return Entry(name, "unknown", identity, None, None, None, "unqualified-release-or-mount")
    finally:
        if child is not None:
            os.close(child)


def scan(base=BASE):
    """Read only one directory level + small manifests + selectors.

    A missing root, invalid ancestor, inaccessible or changing inventory
    raises InventoryError. No recursive walk; no claim of actual byte size,
    manifest authenticity, complete consumers, mount UUID or quiescence.
    Callers must never authorize writes from this snapshot.
    """
    fd = rfd = None
    try:
        fd = _open_base(base)
        bs = os.fstat(fd)
        rfd = _dir(fd, "releases")
        root = os.fstat(rfd)
        mount = _mount_id(rfd)
        _require(_mount_id(fd) == mount and root.st_dev == bs.st_dev
                 and _protected(bs, bs.st_uid) and _protected(root, bs.st_uid),
                 "unqualified release root")
        selectors = tuple(_selector(fd, base, n) for n in ("current", "previous"))
        names = _entries(rfd)
        entries = tuple(_entry(rfd, n, mount, root.st_uid) for n in names)
        # Re-read names, metadata and bounded manifest digests to detect
        # observable changes. Not a lock or immunity to concurrent writers.
        _require(_entries(rfd) == names and
                 tuple(_entry(rfd, n, mount, root.st_uid) for n in names) == entries
                 and tuple(_selector(fd, base, n) for n in ("current", "previous")) == selectors
                 and _identity(os.fstat(fd)) == _identity(bs)
                 and _identity(os.fstat(rfd)) == _identity(root)
                 and _identity(_stat(fd, "releases")) == _identity(root),
                 "inventory changed during scan")
        check = _open_base(base)
        try:
            _require(_identity(os.fstat(check)) == _identity(bs)
                     and _mount_id(check) == mount, "base replaced")
        finally:
            os.close(check)
        return Inventory(base, _identity(bs), _identity(root), mount, entries, selectors)
    except (OSError, ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise InventoryError("incomplete or unsafe inventory") from exc
    finally:
        if rfd is not None:
            os.close(rfd)
        if fd is not None:
            os.close(fd)


@dataclass(frozen=True)
class Qualification:
    """Independent review inputs, NOT authority or self-authenticating proof.

    Exact snapshot digest; all releases ordered newest-first using
    verified publication history, never directory mtime. Complete
    manifest/origin/backup and consumer/rollback/pin review is external.
    Missing/uncertain protections => no candidate.
    """
    inventory_sha256: str
    newest_first: tuple[str, ...]
    protected_releases: tuple[str, ...]
    manifests_verified: bool
    consumers_complete: bool
    protection_complete: bool
    writers_excluded: bool


def plan(inventory, qualification=None, *, retain=DEFAULT_RETAIN):
    """Non-authorizing dry-run; physical count includes unknown and staging.

    Even a candidate needs independent requalification under the future
    common writer lock. No space-reclaim estimate or reservation is made.
    """
    _require(type(inventory) is Inventory and type(retain) is int
             and DEFAULT_RETAIN <= retain <= HARD_LIMIT, "invalid retention request")
    _canonical_base(inventory.base)
    _require(type(inventory.entries) is tuple and len(inventory.entries) <= MAX_ENTRIES
             and all(type(e) is Entry and e.kind in ("release", "staging", "unknown")
                     and type(e.name) is str and e.name not in ("", ".", "..")
                     and "/" not in e.name and "\x00" not in e.name
                     and (e.kind != "release" or (SHA.fullmatch(e.name)
                          and type(e.manifest_sha256) is str and HASH.fullmatch(e.manifest_sha256)))
                     and (e.kind != "staging" or STAGING.fullmatch(e.name))
                     for e in inventory.entries)
             and type(inventory.selectors) is tuple and len(inventory.selectors) == 2
             and all(type(s) is Selector and type(s.valid) is bool
                     and (s.target is None or (type(s.target) is str and SHA.fullmatch(s.target)))
                     for s in inventory.selectors)
             and tuple(s.name for s in inventory.selectors) == ("current", "previous"),
             "invalid inventory")
    names = tuple(e.name for e in inventory.entries)
    _require(len(set(names)) == len(names), "duplicate inventory name")
    releases = {e.name for e in inventory.entries if e.kind == "release"}
    protected = {e.name for e in inventory.entries if e.kind != "release"}
    reasons = []
    if any(e.kind == "unknown" for e in inventory.entries):
        reasons.append("unknown_entries")
    for s in inventory.selectors:
        if s.valid is not True or (s.target is not None and s.target not in releases):
            reasons.append("invalid_selector")
        if s.target in releases:
            protected.add(s.target)
    if (inventory.selectors[0].target is not None and
            inventory.selectors[0].target == inventory.selectors[1].target):
        reasons.append("duplicate_selector_target")
    if len(names) > HARD_LIMIT:
        reasons.append("hard_limit_exceeded")
    q = qualification
    valid = (type(q) is Qualification and q.inventory_sha256 == inventory.digest
             and all(x is True for x in (q.manifests_verified, q.consumers_complete,
                                         q.protection_complete, q.writers_excluded))
             and type(q.newest_first) is tuple and type(q.protected_releases) is tuple
             and all(type(x) is str for x in q.newest_first + q.protected_releases)
             and len(q.newest_first) == len(releases) and set(q.newest_first) == releases
             and len(set(q.protected_releases)) == len(q.protected_releases)
             and set(q.protected_releases) <= releases)
    if not valid:
        reasons.append("missing_or_changed_qualification")
    else:
        protected.update(q.protected_releases)
    kept = set(names) if reasons else set(protected)
    candidates = []
    if not reasons:
        for name in q.newest_first:
            if len(kept) < retain:
                kept.add(name)
        candidates = [name for name in reversed(q.newest_first) if name not in kept]
    return {
        "mode": "dry-run", "inventory_sha256": inventory.digest, "retain": retain,
        "hard_limit": HARD_LIMIT, "observed_slots": len(names),
        "observed_below_hard_limit": len(names) < HARD_LIMIT,
        "planning_ready": not reasons, "blocked_reasons": sorted(set(reasons)),
        "protected": sorted(protected), "keep": sorted(kept), "candidates": candidates,
        "retention_target_unmet": len(kept) > retain,
        "materialization_authorized": False, "deletion_authorized": False,
        "reservation_created": False,
    }


def main(argv=None):
    """CLI never accepts qualification flags or writes a plan to disk."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--retain", type=int, choices=range(DEFAULT_RETAIN, HARD_LIMIT+1),
                        default=DEFAULT_RETAIN)
    args = parser.parse_args(argv)
    try:
        snapshot = scan(args.base)
        print(json.dumps({"inventory": asdict(snapshot), "plan": plan(snapshot, retain=args.retain)},
                         sort_keys=True, ensure_ascii=True, indent=2))
    except InventoryError:
        print(json.dumps({"mode": "dry-run", "planning_ready": False,
                          "blocked_reasons": ["incomplete_or_unsafe_inventory"],
                          "candidates": [], "deletion_authorized": False,
                          "materialization_authorized": False, "reservation_created": False}),
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
