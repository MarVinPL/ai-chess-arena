"""#584 stage 2: read-only host preflight; never a start or deployment permit.

Use independently protected pins. No CLI, provisioning, unit activation,
credential reads, automatic discovery or fallback. Reuses #583 checks.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import os
import stat

from tools import release_retention as r
from tools import release_slots as s
from tools import release_lifecycle as l

API = "ai-chess-arena.service"
LIGHT = "light-development"  # logical role, not an installed service
BASE = "/opt/ai-chess-arena/releases"
SDK = "/data/development/android-sdk"
RUSTUP = "/data/development/rustup"
SQLITE = "/var/lib/ai-chess-arena/arena.sqlite3"
MAX_MOUNTINFO = 1024 * 1024


@dataclass(frozen=True)
class DirectoryPin:
    path: str
    inode: int
    uid: int
    gid: int
    mode: int


@dataclass(frozen=True)
class HostPins:
    boot_id: str
    root: s.Mount
    data: s.Mount | None = None
    resources: tuple[DirectoryPin, ...] = ()
    root_growth: int = 0
    root_inodes: int = 0
    data_growth: int = 0
    data_inodes: int = 0
    root_inode_floor: int = s.INODE_RESERVE
    data_inode_floor: int = s.INODE_RESERVE
    data_byte_floor: int = s.DATA_RESERVE


@dataclass(frozen=True)
class RuntimePin:
    release: l.ReleasePin
    directory_inode: int


@dataclass(frozen=True)
class Result:
    observed: bool = True
    deployment_authorized: bool = False
    execution_authorized: bool = False


def _mountinfo():
    with open("/proc/self/mountinfo", "rb") as f:
        raw = f.read(MAX_MOUNTINFO + 1)
    s.require(0 < len(raw) <= MAX_MOUNTINFO and raw.endswith(b"\n"), "mountinfo bound")
    return raw


def _mount_rows(raw):
    s.require(type(raw) is bytes and 0 < len(raw) <= MAX_MOUNTINFO and raw.endswith(b"\n"),
              "invalid mountinfo")
    rows=[]
    for line in raw.splitlines():
        left, sep, right = line.partition(b" - ")
        a, b = left.split(), right.split()
        s.require(sep and len(a) >= 6 and len(b) == 3 and a[0].isdigit(),
                  "invalid mountinfo row")
        rows.append((a,b))
    return rows


def _mount_row(raw, pin, path):
    """Match exact mount ID, device, filesystem root, mountpoint and rw."""
    all_rows=_mount_rows(raw)
    rows=[(a,b) for a,b in all_rows if a[0]==str(pin.mount_id).encode("ascii")]
    s.require(len(rows) == 1, "missing or ambiguous mount ID")
    a,b=rows[0]
    dev = f"{os.major(pin.device)}:{os.minor(pin.device)}".encode("ascii")
    s.require(a[2] == dev and a[3] == b"/" and a[4] == path.encode("ascii")
              and b[0] == b"ext4" and b"rw" in a[5].split(b",")
              and b"ro" not in a[5].split(b",")
              and b"rw" in b[2].split(b",") and b"ro" not in b[2].split(b","),
              "wrong mountpoint, filesystem, device or access")
    s.require(sum(a[4] == path.encode("ascii") for a,b in all_rows) == 1,
              "stacked mount")


def _no_nested_resources(raw, selected=(SDK,RUSTUP)):
    # Reject any visible submount of the selected roots and their ancestor
    # /data/development, including same-device bind mounts. Other unrelated
    # /data consumers retain their own mount policy.
    paths=(b"/data/development",)+tuple(x.encode("ascii") for x in selected)
    for a,b in _mount_rows(raw):
        target=a[4]
        s.require(target not in paths and not any(
            target.startswith(path+b"/") for path in paths[1:]),
            "nested resource mount")


def _check_mount(fd, pin, path):
    s._mount(fd, pin)  # kernel descriptor dev/mount ID + trusted UUID alias
    _mount_row(_mountinfo(), pin, path)


def _capacity(fd, floor, growth, inode_floor, inodes):
    v = os.fstatvfs(fd)
    s.require(not (v.f_flag & os.ST_RDONLY)
              and s.uint(v.f_bavail) and s.uint(v.f_frsize, 1)
              and s.uint(v.f_favail)
              and v.f_bavail * v.f_frsize >= floor + growth
              and v.f_favail >= inode_floor + inodes,
              "insufficient or read-only filesystem")


def _pins(role, p):
    s.require(type(p) is HostPins and type(p.boot_id) is str
              and s.UUID.fullmatch(p.boot_id) and p.boot_id == s._boot()
              and all(s.uint(x) for x in (p.root_growth,p.root_inodes,p.data_growth,p.data_inodes))
              and s.uint(p.root_inode_floor,s.INODE_RESERVE)
              and s.uint(p.data_inode_floor,s.INODE_RESERVE)
              and s.uint(p.data_byte_floor,s.DATA_RESERVE), "invalid host pins or boot")
    s.require(type(p.resources) is tuple and type(p.root) is s.Mount,
              "invalid resource or root pins")
    if role == API:
        s.require(p.data is None and not p.resources and
                  p.data_growth == p.data_inodes == 0, "API must not depend on data")
    elif role == LIGHT:
        s.require(type(p.root) is s.Mount and type(p.data) is s.Mount
                  and p.data.device != p.root.device and p.data.uuid != p.root.uuid
                  and p.data.mount_id != p.root.mount_id
                  and all(type(x) is DirectoryPin for x in p.resources)
                  and tuple(x.path for x in p.resources) in ((SDK,), (RUSTUP,), (SDK,RUSTUP)),
                  "missing or aliased data resource pins")
    else:
        raise s.Refused("unsupported consumer")


def _resource(fd, d, p):
    a = os.fstat(fd)
    s.require(type(d) is DirectoryPin and s.uint(d.inode,1)
              and s.uint(d.uid) and s.uint(d.gid) and s.uint(d.mode)
              and stat.S_ISDIR(a.st_mode) and a.st_ino == d.inode
              and a.st_uid == d.uid and a.st_gid == d.gid
              and stat.S_IMODE(a.st_mode) == d.mode
              and not a.st_mode & 0o7002 and not os.listxattr(fd)
              and a.st_dev == p.data.device and r._mount_id(fd) == p.data.mount_id,
              "resource identity or mount mismatch")


def _resource_path(data, d, p, stack):
    # Fixed paths only. Check each ancestor below the actual /data descriptor.
    fd = data
    names = d.path.removeprefix("/data/").split("/")
    for i,name in enumerate(names):
        fd = r._dir(fd,name)
        stack.callback(os.close,fd)
        s.require(os.fstat(fd).st_dev == p.data.device
                  and r._mount_id(fd) == p.data.mount_id, "nested resource mount")
        if i < len(names)-1:
            _protected_parent(fd)
    _resource(fd,d,p)
    return fd


def _protected_parent(fd):
    a=os.fstat(fd)
    s.require(a.st_uid==0 and not a.st_mode & 0o7022 and not os.listxattr(fd),
              "unqualified protected ancestor")


def host_preflight(role, p):
    """Actual descriptor observations, with independently supplied pins.

    A read-only host observation is not the unit namespace check or
    continuing assurance of exclusive writers. No resource is created.
    """
    try:
        _pins(role,p)
        with ExitStack() as stack:
            root = os.open("/",os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            stack.callback(os.close,root)
            _check_mount(root,p.root,"/")
            _capacity(root,s.ROOT_RESERVE,p.root_growth,p.root_inode_floor,p.root_inodes)
            if role == LIGHT:
                data = r._dir(root,"data")
                stack.callback(os.close,data)
                _check_mount(data,p.data,"/data")
                _protected_parent(data)
                _no_nested_resources(_mountinfo(),tuple(d.path for d in p.resources))
                _capacity(data,p.data_byte_floor,p.data_growth,p.data_inode_floor,p.data_inodes)
                observed = tuple(_resource_path(data,d,p,stack) for d in p.resources)
                new = r._dir(root,"data")
                stack.callback(os.close,new)
                _check_mount(new,p.data,"/data")
                _protected_parent(new)
                _no_nested_resources(_mountinfo(),tuple(d.path for d in p.resources))
                s.require(r._identity(os.fstat(new)) == r._identity(os.fstat(data)),
                          "data replaced")
                _capacity(new,p.data_byte_floor,p.data_growth,p.data_inode_floor,p.data_inodes)
                for d,fd in zip(p.resources,observed):
                    check = _resource_path(new,d,p,stack)
                    s.require(r._identity(os.fstat(fd)) == r._identity(os.fstat(check)),
                              "resource replaced")
            _check_mount(root,p.root,"/")
            _capacity(root,s.ROOT_RESERVE,p.root_growth,p.root_inode_floor,p.root_inodes)
            s.require(p.boot_id == s._boot(),"boot changed")
            return Result()
    except (OSError,ValueError,TypeError,AttributeError,OverflowError,IndexError) as exc:
        if isinstance(exc,s.Refused):
            raise
        raise s.Refused("host preflight refused") from exc


def release_fragment(sha, template: str):
    """Render fixed-path candidate. Never read arbitrary template at runtime."""
    s.require(type(sha) is str and r.SHA.fullmatch(sha) and sha != "0"*40,
              "invalid release SHA")
    expected = ("# Render only from an independently qualified full SHA.\n"
                "# This does not clear the blocking ExecStartPre in the base.\n"
                "[Unit]\nRequiresMountsFor=/opt/ai-chess-arena/releases/@SHA@\n\n"
                "[Service]\nWorkingDirectory=/opt/ai-chess-arena/releases/@SHA@\n"
                "ExecStart=\nExecStart=/opt/ai-chess-arena/releases/@SHA@/runtime/bin/python "
                "/opt/ai-chess-arena/releases/@SHA@/server.py\n")
    s.require(type(template) is str and template == expected,"unexpected template")
    return template.replace("@SHA@",sha)


def resource_fragment(selected, template: str):
    """Render only an explicitly selected subset of copied resource roots."""
    s.require(type(selected) is tuple and selected in ((SDK,), (RUSTUP,), (SDK,RUSTUP)),
              "invalid selected resource set")
    expected = ("# Only for the future separately approved SDK/Rustup consumer of #586.\n"
                "# NEVER attach to the API, registry, supervisor, preview or runners.\n"
                "[Unit]\nRequiresMountsFor=@RESOURCES@\n\n"
                "[Service]\n"
                "# Until actual host AND unit mount preflight and controller are integrated.\n"
                "ExecStartPre=/usr/bin/false\nReadOnlyPaths=/data\n")
    s.require(type(template) is str and template==expected,"unexpected template")
    return template.replace("@RESOURCES@"," ".join(selected))


def _runtime_tree(releases,p,pin,stack,*,owner):
    """Descriptor helper; production caller fixes owner=0."""
    # Reuse the exact manifest verification already accepted in #583.
    class Context:
        uid=owner
        release_mount=p.root
    ident,h=l._verified(releases,pin.release.sha,pin.release,Context())
    s.require(ident==(p.root.device,pin.directory_inode)
              and h==pin.release.manifest_sha256,"wrong release identity")
    release=r._dir(releases,pin.release.sha)
    stack.callback(os.close,release)
    s.require(os.fstat(release).st_ino==pin.directory_inode,"release replaced")
    runtime=r._dir(release,"runtime")
    stack.callback(os.close,runtime)
    # tree_digest excludes a root release-manifest; forbid such a
    # file inside runtime so every runtime entry is committed.
    try:
        r._stat(runtime,r.MANIFEST)
    except FileNotFoundError:
        pass
    else:
        raise s.Refused("nested runtime manifest")
    s.require(l.tree_digest(runtime,p.root.mount_id,owner)==pin.release.runtime_sha256,
              "runtime digest mismatch")
    binary=r._dir(runtime,"bin")
    stack.callback(os.close,binary)
    for parent,name,execute in ((binary,"python",True),(release,"server.py",False)):
        a=r._stat(parent,name)
        s.require(stat.S_ISREG(a.st_mode) and a.st_uid==owner
                  and not a.st_mode & 0o7022 and a.st_nlink==1
                  and (not execute or a.st_mode & 0o001),"invalid runtime entry")
    # Verify again after the sub-tree inspection. Full writer
    # exclusion and namespace/exec binding remain later gates.
    s.require(l._verified(releases,pin.release.sha,pin.release,Context())==(ident,h),
              "release changed")


def _release_root(root,p,stack):
    fd=root
    for name in BASE.split("/")[1:]:
        fd=r._dir(fd,name)
        stack.callback(os.close,fd)
        _protected_parent(fd)
        s.require(os.fstat(fd).st_dev==p.root.device
                  and r._mount_id(fd)==p.root.mount_id,"unsafe release ancestor mount")
    return fd


def runtime_preflight(p: HostPins, pin: RuntimePin):
    """Verify root-owned release and runtime bytes using #583's manifest.

    Requires a real independently qualified ReleasePin from #585.
    Conservative no-link profile; no claim about external ELF/stdlib/
    shared library closure or runtime process identity. Never executes.
    """
    try:
        _pins(API,p)
        s.require(type(pin) is RuntimePin and type(pin.release) is l.ReleasePin
                  and type(pin.release.sha) is str and r.SHA.fullmatch(pin.release.sha)
                  and pin.release.sha != "0"*40 and s.uint(pin.directory_inode,1), "invalid runtime pin")
        with ExitStack() as stack:
            fd = os.open("/",os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
            stack.callback(os.close,fd)
            _check_mount(fd,p.root,"/")
            _capacity(fd,s.ROOT_RESERVE,p.root_growth,p.root_inode_floor,p.root_inodes)
            _protected_parent(fd)
            releases=_release_root(fd,p,stack)
            _runtime_tree(releases,p,pin,stack,owner=0)
            check=_release_root(fd,p,stack)
            s.require(r._identity(os.fstat(check))==r._identity(os.fstat(releases)),
                      "release root replaced")
            selected=r._dir(check,pin.release.sha)
            stack.callback(os.close,selected)
            s.require(os.fstat(selected).st_ino==pin.directory_inode
                      and os.fstat(selected).st_dev==p.root.device
                      and r._mount_id(selected)==p.root.mount_id,"release replaced")
            host_preflight(API,p)
            return Result()
    except (OSError,ValueError,TypeError,AttributeError,OverflowError,IndexError,KeyError) as exc:
        if isinstance(exc,s.Refused):
            raise
        raise s.Refused("runtime preflight refused") from exc
