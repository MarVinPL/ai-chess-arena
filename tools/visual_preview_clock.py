"""Read-only bounded time qualification and explicit root lease publication.

The trusted issuer attests a UTC error bound. Kernel synchronization is
a prerequisite, not proof of that bound. No service, timer or auto-seed.
"""
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
from functools import lru_cache
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

from tools import visual_preview as vp

ROOT = Path("/etc/arena-visual-preview/time")
STATE = "state.json"
LOCK = "issuer.lock"
NS = 1_000_000_000
MAX_LEASE = 300 * NS
MAX_ERROR = 2 * NS
MAX_SAMPLE = 100_000_000
MAX_INT = 2**63 - 1
IMPORT = "historical-import"
SERVING = "private-serving"
PURPOSES = (IMPORT, SERVING)
# Conservative oscillator/rate assumption, including clock discipline.
RATE = 100
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
BOOT = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


def upper_elapsed(delta):
    return (delta * 101 + 99) // RATE


def lower_elapsed(delta):
    return delta * 99 // RATE


@dataclass(frozen=True)
class Sample:
    boot: str
    tick: int
    wall: int
    kernel_error: int


def boot_tick():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


class _NtpTimeval(ctypes.Structure):
    # glibc LP64 struct ntptimeval from sys/timex.h. Read-only ntp_gettime,
    # never adjtimex with mutable modes. Unsupported ABI fails closed.
    _fields_ = [("seconds", ctypes.c_long), ("microseconds", ctypes.c_long),
                ("maxerror", ctypes.c_long), ("esterror", ctypes.c_long),
                ("tai", ctypes.c_long), ("reserved", ctypes.c_long * 4)]


@lru_cache(maxsize=1)
def _kernel_query():
    vp.require(sys.platform == "linux" and os.uname().machine in ("x86_64", "aarch64")
               and ctypes.sizeof(ctypes.c_long) == 8
               and ctypes.sizeof(ctypes.c_void_p) == 8
               and ctypes.sizeof(_NtpTimeval) == 72, "unsupported clock ABI")
    try:
        fn = ctypes.CDLL("libc.so.6", use_errno=True).ntp_gettime
    except (OSError, AttributeError) as exc:
        raise vp.PreviewError("kernel time query unavailable") from exc
    fn.argtypes = [ctypes.POINTER(_NtpTimeval)]
    fn.restype = ctypes.c_int
    return fn


def kernel_error():
    data = _NtpTimeval()
    # TIME_OK only; unsynchronized, pending leap and errors are refused.
    vp.require(_kernel_query()(ctypes.byref(data)) == 0
               and 0 <= data.maxerror <= MAX_ERROR // 1000,
               "kernel time not qualified")
    return data.maxerror * 1000


def sample_clock():
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    first = boot_tick()
    error = kernel_error()
    wall = time.time_ns()
    last = boot_tick()
    vp.require(0 <= last-first <= MAX_SAMPLE, "clock sample too slow")
    return Sample(boot, last, wall, error)


def valid_sample(s):
    vp.require(type(s) is Sample and type(s.boot) is str and BOOT.fullmatch(s.boot)
               and vp.positive(s.tick) and vp.positive(s.wall)
               and type(s.kernel_error) is int and 0 <= s.kernel_error <= MAX_ERROR,
               "invalid clock sample")


def encode(state):
    return (json.dumps(state, sort_keys=True, separators=(",", ":"))+"\n").encode("ascii")


def validate(state):
    vp.fields(state, {"schema", "generation", "status", "boot", "tick", "wall",
                      "error", "duration", "ceiling", "purpose"})
    vp.require(type(state["schema"]) is int and state["schema"] == 2
               and vp.positive(state["ceiling"]), "invalid time state")
    g = state["generation"]
    vp.require(type(g) is int and 0 <= g < MAX_INT, "invalid time generation")
    if state["status"] == "seed":
        vp.require(g == 0 and state["boot"] == "" and state["purpose"] is None
                   and all(type(state[k]) is int and state[k] == 0
                           for k in ("tick", "wall", "error", "duration")),
                   "invalid time seed")
        return state
    vp.require(g > 0 and state["status"] in ("pending", "active", "revoked")
               and type(state["purpose"]) is str and state["purpose"] in PURPOSES,
               "invalid time status")
    valid_sample(Sample(state["boot"], state["tick"], state["wall"], 0))
    error, duration = state["error"], state["duration"]
    vp.require(type(error) is int and MAX_SAMPLE <= error <= MAX_ERROR
               and vp.positive(duration, MAX_LEASE)
               and state["wall"] > error
               and state["tick"] + duration <= MAX_INT
               and state["ceiling"] == state["wall"] + error + upper_elapsed(duration),
               "invalid time reservation")
    return state


def root_metadata(fd, mode, directory):
    s = os.fstat(fd)
    vp.require(s.st_uid == s.st_gid == 0 and stat.S_IMODE(s.st_mode) == mode
               and (stat.S_ISDIR(s.st_mode) if directory else
                    stat.S_ISREG(s.st_mode) and s.st_nlink == 1),
               "unsafe time state metadata")
    # No extra access/default ACL. Fail closed if unsupported.
    from tools.visual_preview_access import attribute, ACCESS, DEFAULT
    vp.require(attribute(fd, ACCESS) is None and attribute(fd, DEFAULT) is None,
               "unsafe time state ACL")
    return s


def open_root(root):
    # Pin all ancestors by descriptor, no symlink traversal.
    vp.require(root.is_absolute() and ".." not in root.parts, "invalid time path")
    fd = os.open("/", os.O_DIRECTORY | os.O_RDONLY)
    try:
        for name in root.parts[1:]:
            s = os.fstat(fd)
            vp.require(s.st_uid == 0 and not s.st_mode & 0o022, "unsafe time ancestor")
            child = os.open(name, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        root_metadata(fd, 0o755, True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_state(fd):
    try:
        os.stat(STATE+".next", dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        raise vp.PreviewError("interrupted time state update")
    f = os.open(STATE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        before = root_metadata(f, 0o644, False)
        vp.require(0 < before.st_size <= 4096, "invalid time state size")
        raw = os.read(f, 4097)
        after = root_metadata(f, 0o644, False)
        current = os.stat(STATE, dir_fd=fd, follow_symlinks=False)
        vp.require(len(raw) == before.st_size == after.st_size
                   and before.st_ctime_ns == after.st_ctime_ns
                   and (after.st_dev, after.st_ino) == (current.st_dev, current.st_ino),
                   "time state changed")
        return validate(vp.load_manifest(raw))
    finally:
        os.close(f)


@dataclass(frozen=True)
class Observation:
    now: datetime
    deadline_tick: int
    sample_tick: int
    lower: datetime
    # Full immutable reservation identity, not merely its deadline.
    grant: tuple

    @property
    def purpose(self):
        return self.grant[0]

    @property
    def generation(self):
        return self.grant[1]


def allowed(purposes):
    vp.require(type(purposes) is tuple and purposes in ((IMPORT,), (SERVING,), PURPOSES),
               "explicit time consumer purpose required")


def observe(state, s, *, purposes):
    allowed(purposes)
    validate(state)
    valid_sample(s)
    vp.require(state["status"] == "active" and s.boot == state["boot"],
               "time lease not active for this boot")
    vp.require(state["purpose"] in purposes, "time lease purpose differs")
    delta = s.tick - state["tick"]
    vp.require(0 <= delta < state["duration"], "time lease expired or monotonic rollback")
    error = state["error"]
    vp.require(s.kernel_error + MAX_SAMPLE <= error, "clock uncertainty exceeds lease")
    low = state["wall"] - error + lower_elapsed(delta)
    high = state["wall"] + error + upper_elapsed(delta)
    # Wall is a consistency check only, never advances effective time.
    # Up to the attested uncertainty of the current wall sample is tolerated.
    vp.require(low-error <= s.wall <= high+error, "wall clock outside qualified interval")
    # Round up so TTL cannot be extended by datetime precision.
    now = EPOCH + timedelta(microseconds=(high+999)//1000)
    lower = EPOCH + timedelta(microseconds=low//1000)
    grant = tuple(state[k] for k in ("purpose", "generation", "boot", "tick", "wall",
                                     "error", "duration", "ceiling"))
    return Observation(now, state["tick"] + state["duration"], s.tick, lower, grant)


class LeaseClock:
    def __init__(self, root=ROOT, sample=sample_clock, *, purposes):
        allowed(purposes)
        self.purposes = purposes
        self.root = root
        self.sample = sample

    def observe(self):
        fd = open_root(self.root)
        try:
            state = read_state(fd)
            result = observe(state, self.sample(), purposes=self.purposes)
            # Recheck after sampling; pending/revoked/rotated state is not a grant.
            vp.require(read_state(fd) == state, "time lease changed")
            return result
        finally:
            os.close(fd)


def reservation(previous, s, uncertainty, duration, *, purpose):
    vp.require(type(purpose) is str and purpose in PURPOSES, "invalid lease purpose")
    validate(previous)
    valid_sample(s)
    vp.require(previous["status"] in ("seed", "active", "revoked"),
               "interrupted reservation needs manual recovery")
    vp.require(type(uncertainty) is int and MAX_SAMPLE <= uncertainty <= MAX_ERROR
               and vp.positive(duration, MAX_LEASE)
               and s.kernel_error + MAX_SAMPLE <= uncertainty, "invalid lease bounds")
    # No overlapping leases, even on the same boot. A crash/reboot cannot
    # issue a grant earlier than any upper time admitted by the old lease.
    vp.require(s.wall-uncertainty >= previous["ceiling"], "durable time floor not reached")
    if s.boot == previous["boot"]:
        vp.require(s.tick >= previous["tick"] + previous["duration"],
                   "previous monotonic lease not ended")
    return validate(dict(schema=2, purpose=purpose, generation=previous["generation"]+1,
                         status="pending", boot=s.boot, tick=s.tick, wall=s.wall,
                         error=uncertainty, duration=duration,
                         ceiling=s.wall+uncertainty+upper_elapsed(duration)))


def replace_state(fd, state):
    raw = encode(validate(state))
    # A leftover .next blocks subsequent publication; never silently discard.
    name = STATE + ".next"
    f = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600, dir_fd=fd)
    try:
        with os.fdopen(f, "wb", closefd=False) as out:
            out.write(raw)
            out.flush()
        os.fchmod(f, 0o644)
        root_metadata(f, 0o644, False)
        os.fsync(f)
        os.replace(name, STATE, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(f)


@contextmanager
def locked_issuer(root):
    vp.require(os.geteuid() == 0, "root issuer required")
    fd = open_root(root)
    try:
        lock = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            s = root_metadata(lock, 0o600, False)
            vp.require(s.st_size == 0, "invalid time lock")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = os.stat(LOCK, dir_fd=fd, follow_symlinks=False)
            vp.require((current.st_dev,current.st_ino)==(s.st_dev,s.st_ino), "time lock changed")
            yield fd
        finally:
            os.close(lock)
    finally:
        os.close(fd)


def publish(root, sample, uncertainty, duration, *, synchronized, purpose):
    """Explicit trusted root invocation; never creates a missing state or lock."""
    vp.require(synchronized is True, "time issuer not qualified")
    with locked_issuer(root) as fd:
        pending = reservation(read_state(fd), sample(), uncertainty, duration, purpose=purpose)
        # Durable pending fence before publishing active. Readers refuse pending.
        replace_state(fd, pending)
        active = dict(pending, status="active")
        # If time is no longer qualified, leave pending and require recovery.
        observe(active, sample(), purposes=(purpose,))
        replace_state(fd, active)
        return active


def revoke(root):
    """Explicit revoke preserves the durable ceiling, even if NTP is lost."""
    with locked_issuer(root) as fd:
        state = read_state(fd)
        vp.require(state["status"] in ("active", "revoked"),
                   "time lease requires manual recovery")
        if state["status"] == "active":
            replace_state(fd, dict(state, status="revoked"))
