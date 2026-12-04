"""Mount/profile checks for the existing build launcher; no allocation or activation."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from build_preflight import (GIB, SHARED_MAX_BUDGET as MAX_BUDGET,
                             SHARED_RESERVE as RESERVE,
                             SHARED_INODE_RESERVE as INODE_RESERVE)
MOUNT = Path("/data")
SDK = MOUNT / "development/android-sdk"
RUSTUP = MOUNT / "development/rustup"
CONFIG = Path("/etc/ai-chess-arena/development-storage.json")
TOOLCHAIN = "1.100.1-x86_64-unknown-linux-gnu"
NDK = "27.2.12479018"
ROOT_FLOOR = 11 * GIB
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class StorageIdentityError(ValueError):
    """An approved storage identity is unavailable or changed."""


def data_path(value):
    return Path(value).is_relative_to(MOUNT)


def profile_bytes(path=CONFIG):
    # The approved file and every ancestor must be protected from the build UID.
    for parent in path.parents:
        s = parent.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
            raise ValueError("unprotected storage profile parent")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        before = os.fstat(f.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_mode & 0o022:
            raise ValueError("unprotected storage profile")
        raw = f.read(4097)
        after = os.fstat(f.fileno())
        if not raw or len(raw) > 4096 or (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_dev, after.st_ino, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("storage profile changed")
    final = path.lstat()
    if (final.st_dev, final.st_ino, final.st_mtime_ns, final.st_ctime_ns) != (
            after.st_dev, after.st_ino, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("storage profile replaced")
    return raw


def decode_profile(raw):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("duplicate storage profile field")
            result[k] = v
        return result
    p = json.loads(raw, object_pairs_hook=unique)
    expected = dict(schema=1, mount=str(MOUNT), filesystem="ext4", sdk=str(SDK),
                    rustup=str(RUSTUP), uid=1000, gid=1000, mode=0o775,
                    toolchain=TOOLCHAIN, ndk=NDK)
    if type(p) is not dict or set(p) != set(expected) | {"uuid"} or any(
            type(p[k]) is not type(v) or p[k] != v for k, v in expected.items()
    ) or type(p["uuid"]) is not str or not UUID.fullmatch(p["uuid"]):
        raise ValueError("unsupported development storage profile")
    return p


def mount_rows(raw):
    """Parse Linux mountinfo, not a path-prefix guess or a device label."""
    rows = []
    def unescape(value):
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)
    for line in raw.splitlines():
        left, right = line.split(" - ", 1)
        fields, tail = left.split(), right.split()
        if len(fields) < 6 or len(tail) != 3 or not re.fullmatch(r"[0-9]+:[0-9]+", fields[2]):
            raise ValueError("invalid mountinfo")
        rows.append(dict(id=int(fields[0]), device=fields[2], root=unescape(fields[3]),
                         path=unescape(fields[4]), options=fields[5].split(","),
                         fstype=tail[0], super=tail[2].split(",")))
    if not rows or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("ambiguous mountinfo")
    return rows


def mount_view(rows, device, *, unit=False):
    """Allow only exact systemd write-root binds in the private unit view."""
    root = [r for r in rows if r["path"] == str(MOUNT)]
    if len(root) != 1:
        raise ValueError("missing/ambiguous data mount")
    root = root[0]
    def match(row, relative):
        if (row["device"], row["fstype"], row["root"]) != (device, "ext4", relative):
            raise ValueError("storage device/type/root mismatch")
        if "rw" not in row["super"] or "ro" in row["super"]:
            raise ValueError("read-only storage filesystem")
    match(root, "/")
    if not unit and ("rw" not in root["options"] or "ro" in root["options"]):
        raise ValueError("read-only host data mount")
    # Other /data consumers may have independent mounts; do not touch them.
    relevant = {str(SDK), str(RUSTUP)}
    selected = {}
    for r in rows:
        path = Path(r["path"])
        if any(path.is_relative_to(Path(p)) for p in relevant) or (
                path != MOUNT and any(Path(p).is_relative_to(path) for p in relevant)
                and path.is_relative_to(MOUNT)):
            if not unit or r["path"] not in relevant or r["path"] in selected:
                raise ValueError("unexpected nested storage mount")
            match(r, "/" + str(path.relative_to(MOUNT)))
            if "rw" not in r["options"] or "ro" in r["options"]:
                raise ValueError("read-only unit write root")
            selected[r["path"]] = r["id"]
    if ("rw" not in root["options"] or "ro" in root["options"]) and set(selected) != relevant:
        raise ValueError("unit data mount lacks exact writable roots")
    return {"mount_id": root["id"], "write_mounts": selected}


def root_identity(path, device, uid, gid, mode):
    if path.resolve(strict=True) != path:
        raise ValueError("noncanonical storage directory")
    s = path.lstat()
    if (not stat.S_ISDIR(s.st_mode) or s.st_dev != device or
            (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) != (uid, gid, mode)):
        raise ValueError("storage root owner/mode/device mismatch")
    if any(x.startswith("system.posix_acl_") for x in os.listxattr(path)):
        raise ValueError("unexpected storage ACL")
    # Open the directory without following a final symlink and compare identity.
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        actual = os.fstat(fd)
        if (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid) != (
                actual.st_dev, actual.st_ino, actual.st_mode, actual.st_uid, actual.st_gid):
            raise ValueError("storage directory replaced")
    finally:
        os.close(fd)
    return s.st_ino


def observe(paths):
    if paths.get("sdk") != str(SDK) or paths.get("rustup") != str(RUSTUP):
        raise ValueError("mixed or unapproved SDK/Rustup roots")
    if any(data_path(v) for k, v in paths.items() if k not in {"sdk", "rustup"}):
        raise ValueError("other data write roots need separate approval")
    raw = profile_bytes()
    p = decode_profile(raw)
    dev = (Path("/dev/disk/by-uuid") / p["uuid"]).resolve(strict=True).stat()
    if not stat.S_ISBLK(dev.st_mode):
        raise ValueError("UUID does not name a block device")
    device = dev.st_rdev
    number = f"{os.major(device)}:{os.minor(device)}"
    for key, value in paths.items():
        if key not in {"sdk", "rustup"} and Path(value).stat().st_dev == device:
            raise ValueError("unapproved data device write root")
    # Independent host view is required even in the sandbox. Access denial is
    # a hard refusal, not permission to assume a cached host observation.
    host = mount_view(mount_rows(Path("/proc/1/mountinfo").read_text()), number)
    local = mount_view(mount_rows(Path("/proc/self/mountinfo").read_text()), number, unit=True)
    inodes = {"data": root_identity(MOUNT, device, 0, 0, 0o755),
              "development": root_identity(MOUNT / "development", device, 0, 0, 0o755),
              "sdk": root_identity(SDK, device, p["uid"], p["gid"], p["mode"]),
              "rustup": root_identity(RUSTUP, device, p["uid"], p["gid"], p["mode"])}
    for directory in (SDK, RUSTUP):
        if os.statvfs(directory).f_flag & os.ST_RDONLY:
            raise ValueError("storage write root is read-only")
    # Verify pinned tool paths are present, internal and on the approved device.
    for base, relative in (
        (SDK, "ndk/" + NDK + "/build/cmake/android.toolchain.cmake"),
        (SDK, "platforms/android-37.0/android.jar"),
        (SDK, "build-tools/36.0.0/apksigner"),
        (RUSTUP, "toolchains/" + TOOLCHAIN + "/bin/rustc"),
        (RUSTUP, "toolchains/" + TOOLCHAIN + "/bin/cargo"),
    ):
        f = (base / relative).resolve(strict=True)
        if (not f.is_relative_to(base) or not f.is_file() or f.stat().st_dev != device
                or (f.name in {"rustc", "cargo", "apksigner"} and not os.access(f, os.X_OK))):
            raise ValueError("missing or foreign pinned tool")
    lib = RUSTUP / "toolchains" / TOOLCHAIN / "lib/rustlib/aarch64-linux-android/lib"
    if (not lib.is_dir() or lib.resolve(strict=True) != lib or lib.stat().st_dev != device
            or not any(f.is_file() and f.resolve(strict=True).is_relative_to(lib)
                       and f.stat().st_dev == device for f in lib.glob("libstd-*.rlib"))):
        raise ValueError("missing Android ARM64 target")
    for relative, expected in (
        ("ndk/" + NDK, {"Pkg.Revision": NDK}),
        ("platforms/android-37.0", {"Pkg.Revision": "2", "AndroidVersion.ApiLevel": "37.0"}),
        ("build-tools/36.0.0", {"Pkg.Revision": "36.0.0"}),
    ):
        f = SDK / relative / "source.properties"
        if f.resolve(strict=True) != f or not f.is_file() or f.stat().st_dev != device or f.stat().st_size > 65536:
            raise ValueError("invalid pinned SDK metadata")
        props = {}
        for line in f.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in expected:
                if key.strip() in props:
                    raise ValueError("duplicate SDK metadata")
                props[key.strip()] = value.strip()
        if props != expected:
            raise ValueError("SDK pin mismatch")
    binding = dict(schema=1, profile_sha256=sha256(raw).hexdigest(),
                   boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                   uuid=p["uuid"], device=number, host=host, inodes=inodes)
    return binding, dict(view=local, namespace=os.readlink("/proc/self/ns/mnt"))


def capture(paths):
    binding, local = observe(paths)
    if local["view"] != binding["host"]:
        raise ValueError("profile must be captured in host mount view")
    return binding


def verify(paths, binding, *, host=False):
    if binding is None:
        if any(data_path(v) for v in paths.values()):
            raise ValueError("explicit approved storage profile required")
        return None
    current, local = observe(paths)
    if json.dumps(binding, sort_keys=True, allow_nan=False) != json.dumps(current, sort_keys=True, allow_nan=False):
        raise ValueError("storage profile or host mount identity changed")
    if host and local["view"] != current["host"]:
        raise ValueError("unexpected launcher mount namespace")
    return local


def capacity_failures(filesystems, *, root=None, emergency=False):
    """Extra data-profile floors; independent root observation even if no writes."""
    if root is None:
        s, v = os.stat("/"), os.statvfs("/")
        root = (s.st_dev, v.f_bavail * v.f_frsize, v.f_favail)
    device, available, inodes = root
    if any(type(n) is not int or n < 0 for n in root):
        return ("storage_snapshot_invalid",)
    grouped = {}
    for fs in filesystems:
        if any(type(n) is not int or n < 0 for n in (fs.device, fs.available, fs.inodes, fs.budget)) or not fs.budget:
            return ("storage_snapshot_invalid",)
        a, i, b = grouped.get(fs.device, (fs.available, fs.inodes, 0))
        grouped[fs.device] = (min(a, fs.available), min(i, fs.inodes), b + fs.budget)
    failures = []
    if not grouped or sum(v[2] for v in grouped.values()) > MAX_BUDGET:
        failures.append("storage_budget")
    for d, (a, i, b) in grouped.items():
        if a < RESERVE + (0 if emergency else b) or i < INODE_RESERVE:
            failures.append("storage_device_reserve")
    a, i, b = grouped.get(device, (available, inodes, 0))
    if min(a, available) < ROOT_FLOOR + (0 if emergency else b) or min(i, inodes) < INODE_RESERVE:
        failures.append("storage_root_reserve")
    return tuple(dict.fromkeys(failures))
