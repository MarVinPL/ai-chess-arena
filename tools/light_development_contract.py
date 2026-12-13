"""Issue #586, stage 3A: pure source contract; NEVER an execution authority.

Inputs are synthetic or independently collected facts. This module cannot
authenticate an operator, observe the kernel, launch/stop a process, acquire
a lock, persist a receipt, or install a profile. No CLI is provided.
"""
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import json
import re

GIB = 1024 ** 3
MIB = 1024 ** 2
ROOT_RESERVE_BYTES = 10_000_000_000
SHARED_DATA_SOURCE = "/srv/arena-data"
MAX_RESERVATIONS = 256
MAX_U64 = (1 << 64) - 1
SDK = "/data/development/android-sdk"
RUSTUP = "/data/development/rustup"
TOOLCHAIN = "1.100.1-x86_64-unknown-linux-gnu"
RUST = f"{RUSTUP}/toolchains/{TOOLCHAIN}"
NDK = f"{SDK}/ndk/27.2.12479018"
TARGET_LIBDIR = f"{RUST}/lib/rustlib/aarch64-linux-android/lib"
SCRATCH = "/scratch"
TOTAL_SECONDS = 300
EXECUTION_SECONDS = 270
STOP_SECONDS = 30
POLL_SECONDS = 5
EVIDENCE_BYTES = 4 * MIB
EVIDENCE_FILES = 16


class ContractError(ValueError):
    """Malformed or disallowed proposed input."""


class Operation(str, Enum):
    RUST_VERSION = "rust-version"
    CARGO_VERSION = "cargo-version"
    RUST_TARGET = "rust-target"
    ADB_VERSION = "adb-version"
    AAPT_VERSION = "aapt-version"
    CLANG_VERSION = "clang-version"


# No caller-supplied argv, executable, path, environment, cwd or shell.
# Direct pinned binaries, not the rustup proxy or package installers.
_COMMANDS = {
    Operation.RUST_VERSION: (f"{RUST}/bin/rustc", "--version", "--verbose"),
    Operation.CARGO_VERSION: (f"{RUST}/bin/cargo", "--version"),
    Operation.RUST_TARGET: (f"{RUST}/bin/rustc", "--print", "target-libdir",
                            "--target", "aarch64-linux-android"),
    Operation.ADB_VERSION: (f"{SDK}/platform-tools/adb", "version"),
    Operation.AAPT_VERSION: (f"{SDK}/build-tools/36.0.0/aapt", "version"),
    Operation.CLANG_VERSION: (
        f"{NDK}/toolchains/llvm/prebuilt/linux-x86_64/bin/clang-18", "--version"),
}


def _uint(value, minimum=0):
    return type(value) is int and value >= minimum


def _hex(value, length):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def _uuid(value):
    return type(value) is str and re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value
    ) is not None and value != "00000000-0000-0000-0000-000000000000"


def _digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Plan:
    task_id: str
    source_sha: str
    policy_sha256: str
    inventory_sha256: str
    operation: Operation
    executable_sha256: str
    argv: tuple[str, ...]
    environment: tuple[tuple[str, str], ...]
    cwd: str
    binding_sha256: str


def make_plan(task_id, source_sha, policy_sha256, inventory_sha256,
              operation, executable_sha256):
    """Return a review description, not a command authorized to execute."""
    if (type(task_id) is not str or
            re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", task_id) is None):
        raise ContractError("invalid task identifier")
    if not (_hex(source_sha, 40) and _hex(policy_sha256, 64)
            and _hex(inventory_sha256, 64) and _hex(executable_sha256, 64)):
        raise ContractError("exact source, policy, inventory and binary digests required")
    if type(operation) is not Operation:
        raise ContractError("unknown or non-enumerated operation")
    argv = _COMMANDS[operation]
    env = tuple(sorted({
        "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin",
        "HOME": f"{SCRATCH}/home", "TMPDIR": f"{SCRATCH}/tmp",
        "XDG_CACHE_HOME": f"{SCRATCH}/cache",
        "XDG_CONFIG_HOME": f"{SCRATCH}/config",
        "XDG_DATA_HOME": f"{SCRATCH}/data",
        "XDG_STATE_HOME": f"{SCRATCH}/state",
        "XDG_RUNTIME_DIR": f"{SCRATCH}/run",
        "ANDROID_USER_HOME": f"{SCRATCH}/android",
        "CARGO_HOME": f"{SCRATCH}/cargo",
        "ANDROID_HOME": SDK, "ANDROID_SDK_ROOT": SDK,
        "NDK_HOME": NDK, "ANDROID_NDK_HOME": NDK,
        "RUSTUP_HOME": RUSTUP, "RUSTUP_TOOLCHAIN": TOOLCHAIN,
        "RUSTUP_AUTO_INSTALL": "0", "RUSTUP_NO_UPDATE_CHECK": "1",
        "CARGO_NET_OFFLINE": "true",
    }.items()))
    binding = _digest([1, task_id, source_sha, policy_sha256,
                       inventory_sha256, operation.value, executable_sha256,
                       argv, env, SCRATCH])
    return Plan(task_id, source_sha, policy_sha256, inventory_sha256,
                operation, executable_sha256, argv, env, SCRATCH, binding)


def _valid_plan(plan):
    if type(plan) is not Plan:
        return False
    try:
        return plan == make_plan(plan.task_id, plan.source_sha, plan.policy_sha256,
                                 plan.inventory_sha256, plan.operation,
                                 plan.executable_sha256)
    except ContractError:
        return False


@dataclass(frozen=True)
class MountIdentity:
    target: str
    uuid: str
    device: tuple[int, int]
    mount_id: int
    fs_type: str
    fs_root: str
    host_rw: bool


def _mount_valid(mount, target, fs_root="/"):
    return (type(mount) is MountIdentity and mount.target == target
            and _uuid(mount.uuid) and type(mount.device) is tuple
            and len(mount.device) == 2 and _uint(mount.device[0], 1)
            and _uint(mount.device[1]) and _uint(mount.mount_id, 1)
            and mount.fs_type == "ext4" and mount.fs_root == fs_root
            and mount.host_rw is True)


@dataclass(frozen=True)
class PathIdentity:
    path: str
    realpath: str
    device: tuple[int, int]
    mount_id: int
    inode: int
    uid: int
    gid: int
    mode: int
    acl_sha256: str
    content_sha256: str | None
    kind: str


def _path_valid(path, name, mount, kind):
    return (type(path) is PathIdentity and path.path == name
            and path.realpath == name and type(path.device) is tuple
            and len(path.device) == 2 and all(_uint(n) for n in path.device)
            and path.device == mount.device
            and _uint(path.mount_id, 1) and path.mount_id == mount.mount_id
            and _uint(path.inode, 1)
            and _uint(path.uid) and _uint(path.gid)
            and _uint(path.mode) and path.mode <= 0o777
            and _hex(path.acl_sha256, 64) and path.kind == kind
            and ((path.content_sha256 is None) if kind == "directory" else
                 (_hex(path.content_sha256, 64) and bool(path.mode & 0o111))))


@dataclass(frozen=True)
class Expected:
    """Independent, protected expectation required in a future integration.

    Not an authenticated policy: caller supplies these facts for offline review.
    """
    binding_sha256: str
    boot_id: str
    root: MountIdentity
    data: MountIdentity
    sdk: PathIdentity
    rustup: PathIdentity
    executable: PathIdentity
    executor_uid: int
    executor_gid: int
    root_inode_floor: int
    data_inode_floor: int
    root_growth_bytes: int
    root_growth_inodes: int
    data_growth_bytes: int
    data_growth_inodes: int


@dataclass(frozen=True)
class Snapshot:
    binding_sha256: str
    boot_id: str
    root: MountIdentity
    data: MountIdentity
    sdk: PathIdentity
    rustup: PathIdentity
    executable: PathIdentity
    root_free_bytes: int
    data_free_bytes: int
    root_free_inodes: int
    data_free_inodes: int
    cpus: int
    available_ram_bytes: int
    free_swap_bytes: int
    load1_milli: int
    # PSI avg10, thousandths of one percentage point (1% == 1000).
    psi_cpu_some: int
    psi_memory_some: int
    psi_memory_full: int
    psi_io_some: int
    psi_io_full: int
    observed_ns: int
    backup_observed_ns: int
    backup_clear_until_ns: int
    backup_clear: bool
    consumers_clear: bool
    services_healthy: bool
    no_nested_mounts_or_aliases: bool
    inputs_requalified: bool
    growth_budget_bounded: bool


@dataclass(frozen=True)
class PoolIdentity:
    mount_namespace: int
    filesystem_id: int
    source_inode: int


@dataclass(frozen=True)
class SharedPoolExpected(Expected):
    shared_pool: PoolIdentity
    reservation_sha256: str


@dataclass(frozen=True)
class PoolMountSample:
    identity: PoolIdentity
    source_path: str
    source_mount_id: int
    bind_inode: int
    ancestry_verified: bool


@dataclass(frozen=True)
class PoolReservation:
    reservation_sha256: str
    reserved_bytes: int
    reserved_inodes: int
    materialized_bytes: int
    materialized_inodes: int
    materialization_sha256: str | None


@dataclass(frozen=True)
class SharedPoolSnapshot(Snapshot):
    mounts_before: PoolMountSample
    mounts_after: PoolMountSample
    root_after: MountIdentity
    data_after: MountIdentity
    reservations: tuple[PoolReservation, ...]
    reservations_observed_ns: int
    reservation_account_verified: bool


def _pool_uint(value, minimum=0):
    return _uint(value, minimum) and value <= MAX_U64


def _reservation_id(value):
    return _hex(value, 64) and value != "0" * 64


def _mounts_expected(expected):
    root, data = expected.root, expected.data
    if type(expected) is Expected:
        return (_mount_valid(root, "/") and _mount_valid(data, "/data")
                and root.device != data.device and root.uuid != data.uuid
                and root.mount_id != data.mount_id)
    if type(expected) is not SharedPoolExpected:
        return False
    pool = expected.shared_pool
    return (_mount_valid(root, "/") and _mount_valid(data, "/data", SHARED_DATA_SOURCE)
            and root.device == data.device and root.uuid == data.uuid
            and root.mount_id != data.mount_id
            and type(pool) is PoolIdentity and _pool_uint(pool.mount_namespace, 1)
            and _pool_uint(pool.filesystem_id, 1) and _pool_uint(pool.source_inode, 1)
            and _reservation_id(expected.reservation_sha256))


def _mounts_observed(expected, snapshot):
    root, data = expected.root, expected.data
    if type(expected) is Expected:
        return (_mount_valid(snapshot.root, "/") and _mount_valid(snapshot.data, "/data")
                and snapshot.root == root and snapshot.data == data)
    expected_pool = expected.shared_pool
    for root_sample, data_sample, pool_sample in (
        (snapshot.root, snapshot.data, snapshot.mounts_before),
        (snapshot.root_after, snapshot.data_after, snapshot.mounts_after),
    ):
        if (not _mount_valid(root_sample, "/")
                or not _mount_valid(data_sample, "/data", SHARED_DATA_SOURCE)
                or root_sample != root or data_sample != data
                or type(pool_sample) is not PoolMountSample
                or type(pool_sample.identity) is not PoolIdentity
                or not _pool_uint(pool_sample.identity.mount_namespace, 1)
                or not _pool_uint(pool_sample.identity.filesystem_id, 1)
                or not _pool_uint(pool_sample.identity.source_inode, 1)
                or pool_sample.identity != expected_pool
                or pool_sample.source_path != SHARED_DATA_SOURCE
                or not _pool_uint(pool_sample.source_mount_id, 1)
                or pool_sample.source_mount_id != root.mount_id
                or not _pool_uint(pool_sample.bind_inode, 1)
                or pool_sample.bind_inode != expected_pool.source_inode
                or pool_sample.ancestry_verified is not True):
            return False
    return True


def _shared_pool_remaining(expected, snapshot):
    # The protected observer qualifies external reservations and binds any
    # already materialized allocation to independent evidence reflected in
    # this same sample. No credit is assumed for the current attempt.
    if (snapshot.reservation_account_verified is not True
            or not _pool_uint(snapshot.reservations_observed_ns, 1)
            or snapshot.reservations_observed_ns != snapshot.observed_ns
            or snapshot.data_free_bytes != 0 or snapshot.data_free_inodes != 0
            or not all(_pool_uint(value) for value in (
                snapshot.root_free_bytes, snapshot.root_free_inodes,
                expected.root_growth_bytes, expected.data_growth_bytes,
                expected.root_growth_inodes, expected.data_growth_inodes,
            ))
            or type(snapshot.reservations) is not tuple
            or len(snapshot.reservations) > MAX_RESERVATIONS):
        return None

    remaining_bytes = snapshot.root_free_bytes - expected.root_growth_bytes - expected.data_growth_bytes
    remaining_inodes = snapshot.root_free_inodes - expected.root_growth_inodes - expected.data_growth_inodes
    reservation_ids = {expected.reservation_sha256}
    materialization_ids = set()
    for row in snapshot.reservations:
        if (type(row) is not PoolReservation or not _reservation_id(row.reservation_sha256)
                or row.reservation_sha256 in reservation_ids
                or not all(_pool_uint(value) for value in (
                    row.reserved_bytes, row.reserved_inodes, row.materialized_bytes, row.materialized_inodes,
                ))
                or row.materialized_bytes > row.reserved_bytes
                or row.materialized_inodes > row.reserved_inodes):
            return None
        proof = row.materialization_sha256
        if row.materialized_bytes or row.materialized_inodes:
            if not _reservation_id(proof) or proof in materialization_ids:
                return None
            materialization_ids.add(proof)
        elif proof is not None:
            return None
        reservation_ids.add(row.reservation_sha256)
        remaining_bytes -= row.reserved_bytes - row.materialized_bytes
        remaining_inodes -= row.reserved_inodes - row.materialized_inodes
    return remaining_bytes, remaining_inodes


@dataclass(frozen=True)
class Review:
    reasons: tuple[str, ...]

    @property
    def source_checks_pass(self):
        return not self.reasons

    @property
    def execution_authorized(self):
        # Even a complete synthetic snapshot cannot authorize a live task.
        return False


def review_preflight(plan, expected, observation, now_ns):
    """Pure fail-closed checks of already supplied, untrusted-shaped facts."""
    if (not _valid_plan(plan) or (type(expected), type(observation)) not in (
            (Expected, Snapshot), (SharedPoolExpected, SharedPoolSnapshot),
    ) or not _uint(now_ns, 1)):
        return Review(("invalid-contract",))
    e, s = expected, observation
    if not (_uuid(e.boot_id) and e.binding_sha256 == plan.binding_sha256
            and s.binding_sha256 == plan.binding_sha256 and s.boot_id == e.boot_id
            and _uint(e.executor_uid, 1) and _uint(e.executor_gid, 1)):
        return Review(("binding-or-boot",))
    if not (_mounts_expected(e) and _mounts_observed(e, s)):
        return Review(("mount-identity",))
    for name, kind, exp, seen in (
        (SDK, "directory", e.sdk, s.sdk),
        (RUSTUP, "directory", e.rustup, s.rustup),
        (plan.argv[0], "executable", e.executable, s.executable),
    ):
        if not (_path_valid(exp, name, e.data, kind)
                and _path_valid(seen, name, e.data, kind) and exp == seen):
            return Review(("path-identity",))
    if e.executable.content_sha256 != plan.executable_sha256:
        return Review(("binary-digest",))
    if any(getattr(s, key) is not True for key in
           ("backup_clear", "consumers_clear", "services_healthy",
            "no_nested_mounts_or_aliases", "inputs_requalified", "growth_budget_bounded")):
        return Review(("unknown-or-conflicting-host-state",))
    numbers = (
        e.root_inode_floor, e.data_inode_floor, e.root_growth_bytes,
        e.root_growth_inodes, e.data_growth_bytes, e.data_growth_inodes,
        s.root_free_bytes, s.data_free_bytes, s.root_free_inodes, s.data_free_inodes,
        s.cpus, s.available_ram_bytes, s.free_swap_bytes, s.load1_milli,
        s.psi_cpu_some, s.psi_memory_some, s.psi_memory_full, s.psi_io_some,
        s.psi_io_full, s.observed_ns, s.backup_observed_ns, s.backup_clear_until_ns,
    )
    if not all(_uint(n) for n in numbers):
        return Review(("invalid-numeric-observation",))
    # No silent zero-growth assumptions: account separately for root logs,
    # evidence and metadata. Enforce minimum planned evidence allocation;
    # the future trusted writer must qualify actual finite upper bounds.
    if not (e.root_inode_floor >= 200_000 and e.data_inode_floor >= 200_000
            and e.root_growth_bytes > 0 and e.root_growth_inodes > 0
            and e.data_growth_bytes >= EVIDENCE_BYTES
            and e.data_growth_inodes >= EVIDENCE_FILES):
        return Review(("invalid-growth-or-reserve",))
    if type(e) is SharedPoolExpected:
        remaining = _shared_pool_remaining(e, s)
        if remaining is None:
            return Review(("shared-pool-accounting",))
        root_bytes, root_inodes = remaining
        data_bytes, data_inodes = remaining
    else:
        root_bytes = s.root_free_bytes - e.root_growth_bytes
        root_inodes = s.root_free_inodes - e.root_growth_inodes
        data_bytes = s.data_free_bytes - e.data_growth_bytes
        data_inodes = s.data_free_inodes - e.data_growth_inodes
    reasons = []
    if root_bytes < ROOT_RESERVE_BYTES or root_inodes < e.root_inode_floor:
        reasons.append("root-reserve")
    if data_bytes < 6 * GIB or data_inodes < e.data_inode_floor:
        reasons.append("data-reserve")
    if not (0 <= now_ns - s.observed_ns <= POLL_SECONDS * 10**9
            and 0 <= now_ns - s.backup_observed_ns <= TOTAL_SECONDS * 10**9
            and s.backup_clear_until_ns >= now_ns + TOTAL_SECONDS * 10**9):
        reasons.append("stale-or-short-observation")
    if (s.cpus < 2 or s.available_ram_bytes < 2560 * MIB
            or s.free_swap_bytes < 2 * GIB or s.load1_milli > 1000
            or max(s.psi_cpu_some, s.psi_memory_some, s.psi_memory_full,
                   s.psi_io_some, s.psi_io_full) > 1000):
        reasons.append("health-pressure")
    return Review(tuple(reasons))


@dataclass(frozen=True)
class SandboxFacts:
    binding_sha256: str
    boot_id: str
    uid: int
    gid: int
    expected_identity: bool
    no_admin_or_sudo: bool
    no_capabilities: bool
    no_new_privileges: bool
    private_mount_namespace: bool
    toolchain_ro: bool
    only_private_scratch_writable: bool
    unrelated_paths_hidden: bool
    network_isolated: bool
    host_sockets_hidden: bool
    no_delegation_or_restart: bool
    output_and_io_bounded: bool
    one_task_exclusive: bool
    cpu_quota_percent: int
    memory_max_bytes: int
    swap_max_bytes: int
    tasks_max: int
    scratch_bytes: int
    scratch_inodes: int
    total_seconds: int
    execution_seconds: int
    stop_seconds: int


def review_sandbox(plan, expected, facts):
    """Compare proposed effective-control facts; does not establish truth."""
    if (not _valid_plan(plan) or type(expected) not in (Expected, SharedPoolExpected)
            or type(facts) is not SandboxFacts):
        return Review(("invalid-sandbox-contract",))
    if not (_uuid(expected.boot_id)
            and expected.binding_sha256 == plan.binding_sha256
            and facts.binding_sha256 == plan.binding_sha256
            and facts.boot_id == expected.boot_id
            and _uint(expected.executor_uid, 1) and _uint(expected.executor_gid, 1)
            and _uint(facts.uid, 1) and _uint(facts.gid, 1)
            and facts.uid == expected.executor_uid and facts.gid == expected.executor_gid):
        return Review(("sandbox-binding-or-identity",))
    boolean_names = (
        "expected_identity", "no_admin_or_sudo", "no_capabilities",
        "no_new_privileges", "private_mount_namespace", "toolchain_ro",
        "only_private_scratch_writable", "unrelated_paths_hidden",
        "network_isolated", "host_sockets_hidden", "no_delegation_or_restart",
        "output_and_io_bounded", "one_task_exclusive",
    )
    if any(getattr(facts, name) is not True for name in boolean_names):
        return Review(("unproved-effective-control",))
    limits = {
        "cpu_quota_percent": 25, "memory_max_bytes": 256 * MIB,
        "swap_max_bytes": 0, "tasks_max": 32, "scratch_bytes": 64 * MIB,
        "scratch_inodes": 4096, "total_seconds": TOTAL_SECONDS,
        "execution_seconds": EXECUTION_SECONDS, "stop_seconds": STOP_SECONDS,
    }
    if any(not _uint(getattr(facts, name), 0 if name == "swap_max_bytes" else 1)
           or getattr(facts, name) > cap for name, cap in limits.items()):
        return Review(("effective-limit",))
    if (facts.execution_seconds + facts.stop_seconds > facts.total_seconds
            or facts.scratch_bytes > facts.memory_max_bytes):
        return Review(("deadline-budget",))
    return Review(())


@dataclass(frozen=True)
class CompletionFacts:
    binding_sha256: str
    boot_id: str
    elapsed_seconds: int
    max_poll_gap_seconds: int
    exit_code: int
    stop_confirmed: bool
    no_writers: bool
    controls_intact: bool
    output_verified: bool
    output_truncated: bool
    scratch_removed: bool
    inputs_unchanged: bool
    evidence_verified: bool
    evidence_verified_before_cleanup: bool
    evidence_bytes: int
    evidence_files: int
    retention_days: int


def review_completion(plan, expected, facts):
    """Conservative receipt shape; even a success-shaped receipt is not release.

    No persistence, cleanup or authorization side effects.
    """
    if (not _valid_plan(plan) or type(expected) not in (Expected, SharedPoolExpected)
            or type(facts) is not CompletionFacts
            or expected.binding_sha256 != plan.binding_sha256
            or not _uuid(expected.boot_id)
            or facts.binding_sha256 != plan.binding_sha256
            or facts.boot_id != expected.boot_id):
        return Review(("HOLD:receipt-binding",))
    numeric = ("elapsed_seconds", "max_poll_gap_seconds", "exit_code",
               "evidence_bytes", "evidence_files", "retention_days")
    if any(not _uint(getattr(facts, n)) for n in numeric):
        return Review(("HOLD:invalid-receipt",))
    if (facts.elapsed_seconds > TOTAL_SECONDS
            or facts.max_poll_gap_seconds > POLL_SECONDS
            or facts.output_truncated is not False
            or facts.evidence_bytes > EVIDENCE_BYTES
            or not 1 <= facts.evidence_files <= EVIDENCE_FILES
            or facts.evidence_bytes == 0 or facts.retention_days < 90
            or any(getattr(facts, name) is not True for name in
                   ("stop_confirmed", "no_writers", "controls_intact",
                    "output_verified", "scratch_removed", "inputs_unchanged",
                    "evidence_verified", "evidence_verified_before_cleanup"))):
        return Review(("HOLD:incomplete-or-unbounded-evidence",))
    if facts.exit_code != 0:
        return Review(("HOLD:operation-failed",))
    return Review(())
