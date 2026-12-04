"""Read-only admission for the dedicated VPS preview volume.

No mounting, privileged helper, installation or quota mutation. Runtime
identity comes from the kernel mount namespace and the root-owned backing
file; the expected filesystem UUID is checked by the separate provisioning
acceptance, not inferred from a pathname or supplied by the writer.
"""
from __future__ import annotations

import json
import os
import re
import stat
from contextlib import ExitStack
from pathlib import Path

from tools import visual_preview as vp

GIB = 1024**3
HOST_BYTES = 11 * GIB
HOST_INODES = 350_000
VOLUME = Path("/var/lib/arena-visual-preview")
STORE = VOLUME / "store"
DATA = Path("/data")
BACKING = DATA / "arena-visual-preview-volume/store.ext4"
CONFIG = Path("/etc/arena-visual-preview/volume.json")
REQUIRED_OPTIONS = {"nodev", "nosuid", "noexec"}
MAX_VOLUME_INODES = 65536


def unescape(value):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)


def mounts(lines):
    result = {}
    for line in lines.splitlines():
        left, right = line.split(" - ", 1)
        fields, fs = left.split(), right.split()
        mid = int(fields[0])
        vp.require(mid not in result, "duplicate mount ID")
        result[mid] = (fields[2], unescape(fields[3]), unescape(fields[4]),
                       set(fields[5].split(",")), fs[0], unescape(fs[1]))
    return result


def mount_id(fd):
    rows = Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
    ids = [int(x.split()[1]) for x in rows if x.startswith("mnt_id:")]
    vp.require(len(ids) == 1, "missing fd mount identity")
    return ids[0]


def devnum(dev):
    return f"{os.major(dev)}:{os.minor(dev)}"


def root_owned(path, *, directory):
    s = path.lstat()
    vp.require(s.st_uid == 0 and not s.st_mode & 0o022
               and (stat.S_ISDIR(s.st_mode) if directory else
                    stat.S_ISREG(s.st_mode) and s.st_nlink == 1),
               "unsafe root-owned volume configuration/backing path")
    return s


def load_config():
    for path in (CONFIG.parent, CONFIG.parent.parent):
        root_owned(path, directory=True)
    s = root_owned(CONFIG, directory=False)
    fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        actual = os.fstat(fd)
        vp.require((actual.st_dev, actual.st_ino) == (s.st_dev, s.st_ino)
                   and actual.st_size <= 4096, "volume config identity/size changed")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            config = json.loads(stream.read(4097), object_pairs_hook=vp._unique_pairs,
                                parse_constant=vp._reject_constant)
        vp.fields(config, {"schema", "backing_inode", "data_device", "filesystem_uuid", "filesystem_fsid"})
        vp.require(type(config["schema"]) is int and config["schema"] == 1
                   and vp.positive(config["backing_inode"])
                   and isinstance(config["data_device"], str)
                   and re.fullmatch(r"[0-9]+:[0-9]+", config["data_device"])
                   and type(config["filesystem_fsid"]) is int
                   and 0 <= config["filesystem_fsid"] < 2**64
                   and isinstance(config["filesystem_uuid"], str)
                   and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
                                    config["filesystem_uuid"]), "invalid volume config")
        return config
    finally:
        os.close(fd)


def check_mount(row, dev, path, *, volume=False):
    number, root, target, options, fstype, source = row
    vp.require(number == dev and root == "/" and target == str(path)
               and fstype == "ext4" and len({"ro", "rw"} & options) == 1,
               "unexpected mount identity")
    if volume:
        vp.require(REQUIRED_OPTIONS <= options
                   and re.fullmatch(r"/dev/loop[0-9]+", source),
                   "unsafe dedicated mount options/source")


def capacity(disk, usage, extra, inodes, budget):
    vp.require(0 < disk.f_blocks * disk.f_frsize <= GIB
               and 0 < disk.f_files <= MAX_VOLUME_INODES
               and max(usage[:2]) + extra <= budget
               and disk.f_bavail * disk.f_frsize >= extra
               and disk.f_favail >= inodes, "dedicated volume capacity insufficient")


def host_capacity(disk):
    vp.require(disk.f_bavail * disk.f_frsize >= HOST_BYTES
               and disk.f_favail >= HOST_INODES, "VPS reserve insufficient")


class DedicatedVolume:
    """Only explicit dedicated-volume callers use this policy."""
    def verify(self, store_fd):
        config = load_config()
        table = mounts(Path("/proc/self/mountinfo").read_text())
        with ExitStack() as stack:
            def opened(path):
                fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, fd)
                return fd
            host, data, volume, store = map(opened, (Path("/"), DATA, VOLUME, STORE))
            stats = [os.fstat(x) for x in (host, data, volume, store, store_fd)]
            h, d, v, s, caller = stats
            vp.require(len({h.st_dev, d.st_dev, v.st_dev}) == 3
                       and (s.st_dev, s.st_ino) == (caller.st_dev, caller.st_ino)
                       and s.st_dev == v.st_dev
                       and mount_id(store_fd) == mount_id(store) == mount_id(volume),
                       "wrong store or missing dedicated mount")
            for fd, st, path in ((host,h,Path("/")), (data,d,DATA), (volume,v,VOLUME)):
                row = table.get(mount_id(fd))
                vp.require(row is not None, "mount disappeared")
                check_mount(row, devnum(st.st_dev), path, volume=fd==volume)
            vp.require(devnum(d.st_dev) == config["data_device"], "data device changed")
            for path in (Path("/"), Path("/var"), Path("/var/lib"), DATA, BACKING.parent, VOLUME):
                root_owned(path, directory=True)
            backing = root_owned(BACKING, directory=False)
            vp.require(stat.S_IMODE(backing.st_mode) == 0o600
                       and backing.st_dev == d.st_dev and backing.st_ino == config["backing_inode"]
                       and backing.st_size == GIB and backing.st_blocks * 512 >= GIB,
                       "backing file identity or preallocation differs")
            sys = Path("/sys/dev/block") / devnum(v.st_dev)
            vp.require((sys/"loop/backing_file").read_text().strip() == str(BACKING)
                       and (sys/"loop/offset").read_text().strip() == "0"
                       and (sys/"loop/sizelimit").read_text().strip() in ("0", str(GIB))
                       and int((sys/"size").read_text()) * 512 == GIB,
                       "loop backing identity or capacity differs")
            # Verify actual host reserves independently of the 1 GiB volume.
            for fd in (host, data):
                host_capacity(os.fstatvfs(fd))
            disk = os.fstatvfs(store_fd)
            vp.require(disk.f_fsid == config["filesystem_fsid"], "filesystem ID differs")
            return disk

    def check(self, fd, usage, extra, inodes, budget):
        capacity(self.verify(fd), usage, extra, inodes, budget)
