"""Explicit Linux DAC contract for the dedicated preview store.

Named read-only ACL, never an ambient group grant. Root and the single
writer remain trusted. No account creation, migration or chmod CLI.
"""
from dataclasses import dataclass
import errno
import grp
import os
from pathlib import Path
import pwd
import stat
import struct

from tools import visual_preview as vp

CONFIG = Path("/etc/arena-visual-preview/access.json")
WRITER = "arena-visual-preview"
READER = "arena-visual-preview-reader"
OPERATOR = "arena-preview-operator"
ACCESS = "system.posix_acl_access"
DEFAULT = "system.posix_acl_default"


def acl_bytes(uid, directory):
    # Linux POSIX ACL xattr v2, little-endian, canonical order.
    return struct.pack("<I", 2) + b"".join(
        struct.pack("<HHI", tag, perm, ident)
        for tag, perm, ident in (
            (1, 7 if directory else 6, 0xffffffff),  # user::
            (2, 5 if directory else 4, uid),         # user:reader
            (4, 0, 0xffffffff),                    # group::
            (16, 5 if directory else 4, 0xffffffff), # mask::
            (32, 0, 0xffffffff)))                  # other::


def attribute(fd, name):
    try:
        return os.getxattr(fd, name)
    except OSError as exc:
        if exc.errno == errno.ENODATA:
            return None
        raise


@dataclass(frozen=True)
class Access:
    writer_uid: int
    writer_gid: int
    reader_uid: int
    reader_gid: int

    def __post_init__(self):
        vp.require(all(type(i) is int and 0 < i < 0xffffffff
                       for i in (self.writer_uid, self.writer_gid, self.reader_uid, self.reader_gid))
                   and self.writer_uid != self.reader_uid
                   and self.writer_gid != self.reader_gid, "invalid split identity")

    def actor(self, *, write=False):
        uid, gid = os.geteuid(), os.getegid()
        expected = self.writer_gid if uid == self.writer_uid else self.reader_gid
        vp.require(uid in (self.writer_uid, self.reader_uid)
                   and gid == expected and set(os.getgroups()) <= {expected}
                   and (not write or uid == self.writer_uid),
                   "wrong local storage actor")

    def check(self, fd, device, *, directory):
        s = os.fstat(fd)
        vp.require(s.st_dev == device and s.st_uid == self.writer_uid
                   and s.st_gid == self.writer_gid
                   and stat.S_IMODE(s.st_mode) == (0o750 if directory else 0o640)
                   and (stat.S_ISDIR(s.st_mode) if directory else
                        stat.S_ISREG(s.st_mode) and s.st_nlink == 1),
                   "unsafe split storage entry")
        vp.require(attribute(fd, ACCESS) == acl_bytes(self.reader_uid, directory)
                   and attribute(fd, DEFAULT) is None,
                   "storage ACL differs")

    def check_private(self, fd, device, *, directory):
        s = os.fstat(fd)
        vp.require(s.st_dev == device and s.st_uid == self.writer_uid
                   and s.st_gid == self.writer_gid
                   and stat.S_IMODE(s.st_mode) == (0o700 if directory else 0o600)
                   and (stat.S_ISDIR(s.st_mode) if directory else
                        stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
                   and attribute(fd, ACCESS) is None and attribute(fd, DEFAULT) is None,
                   "storage inode is not private")

    def grant_new(self, fd, device, *, directory):
        """Apply the exact ACL only to a verified private writer inode."""
        self.actor(write=True)
        self.check_private(fd, device, directory=directory)
        os.setxattr(fd, ACCESS, acl_bytes(self.reader_uid, directory))
        self.check(fd, device, directory=directory)
        os.fsync(fd)


def load_access():
    from tools.visual_preview_volume import root_owned
    root_owned(CONFIG.parent.parent, directory=True)
    root_owned(CONFIG.parent, directory=True)
    fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        s = os.fstat(fd)
        vp.require(stat.S_ISREG(s.st_mode) and s.st_uid == s.st_gid == 0
                   and s.st_nlink == 1 and stat.S_IMODE(s.st_mode) == 0o644
                   and 0 < s.st_size <= 4096
                   and attribute(fd, ACCESS) is None, "unsafe access pin")
        raw = os.read(fd, 4097)
        after = os.fstat(fd)
        vp.require(len(raw) == s.st_size == after.st_size
                   and s.st_ctime_ns == after.st_ctime_ns, "access pin changed")
        cfg = vp.load_manifest(raw)
    finally:
        os.close(fd)
    vp.fields(cfg, {"schema", "writer_uid", "writer_gid", "reader_uid", "reader_gid"})
    vp.require(type(cfg["schema"]) is int and cfg["schema"] == 1, "invalid access schema")
    access = Access(*(cfg[k] for k in ("writer_uid", "writer_gid", "reader_uid", "reader_gid")))
    for name, uid, gid in ((WRITER, access.writer_uid, access.writer_gid),
                           (READER, access.reader_uid, access.reader_gid)):
        account = pwd.getpwnam(name)
        group = grp.getgrnam(name)
        vp.require((account.pw_uid, account.pw_gid, group.gr_gid) == (uid, gid, gid)
                   and set(os.getgrouplist(name, gid)) == {gid},
                   "account identity or groups differ")
    for name in ("debian", "caddy", OPERATOR):
        try:
            account = pwd.getpwnam(name)
        except KeyError:
            if name == OPERATOR:
                continue
            raise
        vp.require(account.pw_uid not in (access.writer_uid, access.reader_uid)
                   and account.pw_gid not in (access.writer_gid, access.reader_gid),
                   "administrative identity overlaps storage")
    access.actor()
    return access
