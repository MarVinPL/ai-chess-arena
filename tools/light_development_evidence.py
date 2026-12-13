"""3B: offline signed-evidence contract, NOT a trusted collector or executor.

Trust anchor, nonce and time must come from an independent protected owner
in future integration. This module has no key loading, signing, IO, replay
store, or authority to start, stop, clean up or release an actual task.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tools import light_development_contract as c

PIN_DOMAIN = b"arena-light-pins-v1\x00"
OBS_DOMAIN = b"arena-light-observation-v1\x00"
SHARED_POOL_PIN_DOMAIN = b"arena-light-pins-v2\x00"
SHARED_POOL_OBS_DOMAIN = b"arena-light-observation-v2\x00"
MAX_ENTRIES = 256
MAX_EDGES = 1024
MAX_INPUT_BYTES = 512 * c.MIB  # qualification bound, NOT a light-task hash budget
MAX_OUTPUT_BYTES = 4096
MAX_PIN_BYTES = 512 * 1024
MAX_OBSERVATION_BYTES = 2 * c.MIB
MAX_POLLS = 256
NS = 10**9


@dataclass(frozen=True)
class InputEntry:
    identity: c.PathIdentity
    role: str  # directory, executable, loader, library, target
    size: int
    links: int


@dataclass(frozen=True)
class Dependency:
    source: str
    target: str


@dataclass(frozen=True)
class Pins:
    source_sha: str
    operation: c.Operation
    expected: c.Expected
    inputs: tuple[InputEntry, ...]
    dependencies: tuple[Dependency, ...]
    stdout_sha256: str
    observer_key_hex: str
    observer_code_sha256: str
    observer_uid: int
    observer_gid: int
    invocation_id: str
    challenge: str
    valid_from_ns: int
    valid_until_ns: int


@dataclass(frozen=True)
class Observation:
    pin_sha256: str
    challenge: str
    invocation_id: str
    observer_code_sha256: str
    observer_uid: int
    observer_gid: int
    protected_observer: bool
    closure_complete: bool
    preflight: c.Snapshot
    sandbox: c.SandboxFacts
    completion: c.CompletionFacts
    inputs_before: tuple[InputEntry, ...]
    inputs_after: tuple[InputEntry, ...]
    dependencies_before: tuple[Dependency, ...]
    dependencies_after: tuple[Dependency, ...]
    # Boot-relative monotonic times; no wall-clock or cross-boot comparison.
    sandbox_ns: int
    started_ns: int
    finished_ns: int
    stopped_ns: int
    evidence_ns: int
    cleanup_ns: int
    polls_ns: tuple[int, ...]
    stdout: str
    stderr: str


@dataclass(frozen=True)
class SharedPoolPins(Pins):
    expected: c.SharedPoolExpected


@dataclass(frozen=True)
class SharedPoolObservation(Observation):
    preflight: c.SharedPoolSnapshot


def _pin_domain(pins):
    if type(pins) is Pins and type(pins.expected) is c.Expected:
        return PIN_DOMAIN
    if type(pins) is SharedPoolPins and type(pins.expected) is c.SharedPoolExpected:
        return SHARED_POOL_PIN_DOMAIN
    return None


def _canonical(obj):
    return json.dumps(asdict(obj), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _hash(raw):
    return sha256(raw).hexdigest()


def inventory_digest(entries):
    return _hash(json.dumps([asdict(x) for x in entries], sort_keys=True,
                            separators=(",", ":"), allow_nan=False).encode("ascii"))


def policy_digest(pins):
    # Avoid circularity: plan.binding is derived from these independent pins.
    obj = asdict(pins)
    del obj["expected"]["binding_sha256"]
    del obj["inputs"]
    return _hash(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                            allow_nan=False).encode("ascii"))


def _verify(key_hex, signature, domain, payload):
    if not c._hex(key_hex, 64) or type(signature) is not bytes or len(signature) != 64:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex)).verify(
            signature, domain + payload)
        return True
    except (InvalidSignature, ValueError):
        return False


def _valid_path(name):
    if type(name) is not str or len(name) > 512:
        return False
    if name == "/":
        return True
    return (re.fullmatch(r"/[A-Za-z0-9._+@/-]+", name) is not None
            and all(part not in ("", ".", "..") for part in name[1:].split("/")))


def _parents(name):
    while name != "/":
        name = name.rsplit("/", 1)[0] or "/"
        yield name


def _inputs_valid(plan, expected, entries):
    if type(entries) is not tuple or not 1 <= len(entries) <= MAX_ENTRIES:
        return False
    if any(type(x) is not InputEntry or type(x.identity) is not c.PathIdentity
           for x in entries):
        return False
    names = [x.identity.path for x in entries]
    if not all(_valid_path(n) for n in names) or names != sorted(set(names)):
        return False
    by_name = dict(zip(names, entries))
    if type(expected) is c.SharedPoolExpected:
        data_entry = by_name.get("/data")
        if data_entry is None or data_entry.identity.inode != expected.shared_pool.source_inode:
            return False
    seen = set()
    total = 0
    roles = set()
    for entry in entries:
        x = entry.identity
        name = x.path
        if entry.role not in ("directory", "executable", "loader", "library", "target"):
            return False
        if not (c._uint(entry.size) and c._uint(entry.links, 1)):
            return False
        in_data = name == "/data" or name.startswith("/data/")
        mount = expected.data if in_data else expected.root
        if in_data:
            allowed = (name in ("/data", "/data/development", c.SDK, c.RUSTUP)
                       or name.startswith((c.SDK + "/", c.RUSTUP + "/")))
        else:
            allowed = name in ("/", "/usr", "/usr/lib", "/usr/lib64") or name.startswith(
                ("/usr/lib/", "/usr/lib64/"))
        if not allowed:
            return False
        kind = "directory" if entry.role == "directory" else "executable"
        if entry.role in ("library", "target"):
            # Read-only data need not be executable.
            kind = "file"
            if (x.kind != kind or x.realpath != name or x.device != mount.device
                    or not c._uint(x.mount_id, 1) or x.mount_id != mount.mount_id
                    or not c._uint(x.inode, 1) or not c._uint(x.uid)
                    or not c._uint(x.gid) or not c._uint(x.mode) or x.mode > 0o777
                    or not c._hex(x.acl_sha256, 64) or not c._hex(x.content_sha256, 64)):
                return False
        elif not c._path_valid(x, name, mount, kind):
            return False
        # Reject malformed device numbers even if Python bool == int.
        if (type(x.device) is not tuple or len(x.device) != 2
                or not all(c._uint(n) for n in x.device)):
            return False
        identity = (x.device, x.inode)
        if identity in seen:
            return False
        seen.add(identity)
        if entry.role == "directory":
            if entry.size != 0:
                return False
        else:
            if entry.links != 1 or entry.size == 0:
                return False
            total += entry.size
        if entry.role == "executable" and name != plan.argv[0]:
            return False
        if entry.role == "loader" and (in_data or not re.fullmatch(
                r"ld-linux-x86-64\.so\.2", name.rsplit("/", 1)[-1])):
            return False
        if entry.role == "library" and not re.fullmatch(
                r"[^/]+\.so(?:\.[A-Za-z0-9._+-]+)?", name.rsplit("/", 1)[-1]):
            return False
        if entry.role == "target" and (plan.operation is not c.Operation.RUST_TARGET
                or not name.startswith(c.TARGET_LIBDIR + "/")
                or not re.fullmatch(r"lib[^/]+\.rlib", name.rsplit("/", 1)[-1])):
            return False
        if any(parent not in by_name or by_name[parent].role != "directory"
               for parent in _parents(name)):
            return False
        roles.add(entry.role)
    if (total > MAX_INPUT_BYTES or not {"directory", "executable", "loader", "library"} <= roles
            or sum(x.role == "loader" for x in entries) != 1
            or sum(x.role == "executable" for x in entries) != 1):
        return False
    for name, identity in ((c.SDK, expected.sdk), (c.RUSTUP, expected.rustup),
                           (plan.argv[0], expected.executable)):
        if name not in by_name or by_name[name].identity != identity:
            return False
    if plan.operation is c.Operation.RUST_TARGET:
        if (c.TARGET_LIBDIR not in by_name or by_name[c.TARGET_LIBDIR].role != "directory"
                or not any(
                x.role == "target" and re.fullmatch(r"libstd-[0-9a-f]+\.rlib",
                                                    x.identity.path.rsplit("/", 1)[-1])
                for x in entries)):
            return False
    return True


def _dependencies_valid(plan, entries, dependencies):
    """Check declared closure shape, not ELF dependency discovery.

    Only canonical in-manifest edges, no extraneous or unreachable dynamic
    inputs. Completeness against actual ELF/runtime loading remains an
    independently attested obligation; graph structure alone cannot prove it.
    """
    if type(dependencies) is not tuple or not 1 <= len(dependencies) <= MAX_EDGES:
        return False
    if any(type(edge) is not Dependency or not _valid_path(edge.source)
           or not _valid_path(edge.target) for edge in dependencies):
        return False
    pairs = [(edge.source, edge.target) for edge in dependencies]
    if pairs != sorted(set(pairs)):
        return False
    roles = {entry.identity.path: entry.role for entry in entries}
    graph = {}
    for parent, child in pairs:
        if (parent == child or roles.get(parent) not in ("executable", "loader", "library")
                or roles.get(child) not in ("loader", "library")):
            return False
        graph.setdefault(parent, set()).add(child)
    root = plan.argv[0]
    loader = next(x.identity.path for x in entries if x.role == "loader")
    if loader not in graph.get(root, set()):
        return False
    seen = {root}
    todo = [root]
    while todo:
        node = todo.pop()
        for child in graph.get(node, ()):
            if child not in seen:
                seen.add(child)
                todo.append(child)
    return seen == {name for name, role in roles.items()
                    if role in ("executable", "loader", "library")}


def output_matches(operation, stdout, stderr):
    """Strict 2D reference-format checks; raw bytes also require pinned hash."""
    if type(operation) is not c.Operation or type(stdout) is not str or type(stderr) is not str:
        return False
    if stderr != "" or not 1 <= len(stdout) <= MAX_OUTPUT_BYTES:
        return False
    if any(ch != "\n" and not " " <= ch <= "~" for ch in stdout):
        return False
    fixed = {
        c.Operation.RUST_VERSION: (
            "rustc 1.100.1 (20ddd0171 2026-11-25)\n"
            "binary: rustc\ncommit-hash: 20ddd01716a87c0fcf06ae4752d85a4abc15bcdf\n"
            "commit-date: 2026-11-25\nhost: x86_64-unknown-linux-gnu\n"
            "release: 1.100.1\nLLVM version: 23.1.5\n"),
        c.Operation.CARGO_VERSION: "cargo 1.100.1 (3acc79c0c 2026-11-05)\n",
        c.Operation.RUST_TARGET: c.TARGET_LIBDIR + "\n",
        c.Operation.AAPT_VERSION: "Android Asset Packaging Tool, v0.2-13193326\n",
        c.Operation.CLANG_VERSION: (
            "Android (12470979, +pgo, +bolt, +lto, +mlgo, based on r522817c) "
            "clang version 18.0.3 (https://android.googlesource.com/toolchain/llvm-project "
            "d8003a456d14a3deb8054cdaa529ffbf02d9b262)\n"
            "Target: x86_64-unknown-linux-gnu\nThread model: posix\n"
            f"InstalledDir: {c.NDK}/toolchains/llvm/prebuilt/linux-x86_64/bin\n"),
    }
    if operation in fixed:
        return stdout == fixed[operation]
    # Kernel release is independently pinned by exact output digest, not a wildcard
    # authority to accept arbitrary host output.
    return re.fullmatch(
        "Android Debug Bridge version 1\\.0\\.41\nVersion 37\\.0\\.3-16887417\n"
        + re.escape(f"Installed as {c.SDK}/platform-tools/adb\n")
        + r"Running on Linux [A-Za-z0-9._+-]{1,128} \(x86_64\)" + "\n", stdout
    ) is not None


def review_signed(plan, pins, pin_signature, observation, observation_signature,
                  *, owner_key_hex, expected_challenge, expected_boot_id,
                  expected_invocation_id, now_ns):
    """Validate signed shapes and cross-bindings only; never authorize execution.

    Trust anchor and challenge MUST NOT be sourced from the submitted payload.
    Live observer provenance, replay store and input closure measurement remain
    external prerequisites. No real keys or paths are collected here.
    """
    hold = c.Review(("HOLD:invalid-or-untrusted-evidence",))
    try:
        pin_domain = _pin_domain(pins)
        if (not c._valid_plan(plan) or not pin_domain
                or (type(pins), type(observation)) not in (
                    (Pins, Observation), (SharedPoolPins, SharedPoolObservation),
                )
                or not c._hex(owner_key_hex, 64)
                or not c._hex(expected_challenge, 64)
                or not c._uuid(expected_boot_id) or not c._uuid(expected_invocation_id)
                or not c._uint(now_ns, 1)):
            return hold
        e, o = pins.expected, observation
        if (pins.source_sha != plan.source_sha or pins.operation is not plan.operation
                or e.binding_sha256 != plan.binding_sha256
                or not c._hex(pins.stdout_sha256, 64)
                or not c._hex(pins.observer_key_hex, 64)
                or pins.observer_key_hex == owner_key_hex
                or not c._hex(pins.observer_code_sha256, 64)
                or not c._uint(pins.observer_uid) or not c._uint(pins.observer_gid)
                or pins.observer_uid == e.executor_uid or pins.observer_gid == e.executor_gid
                or pins.invocation_id != expected_invocation_id
                or pins.challenge != expected_challenge or o.challenge != expected_challenge
                or e.boot_id != expected_boot_id or o.invocation_id != expected_invocation_id
                or not c._uint(pins.valid_from_ns, 1) or not c._uint(pins.valid_until_ns, 1)
                or not pins.valid_from_ns <= now_ns <= pins.valid_until_ns
                or pins.valid_until_ns - pins.valid_from_ns > c.TOTAL_SECONDS * NS):
            return hold
        if (not _inputs_valid(plan, e, pins.inputs)
                or not _dependencies_valid(plan, pins.inputs, pins.dependencies)):
            return c.Review(("HOLD:input-manifest",))
        if (plan.policy_sha256 != policy_digest(pins)
                or plan.inventory_sha256 != inventory_digest(pins.inputs)):
            return c.Review(("HOLD:pin-digest",))
        raw = _canonical(pins)
        if len(raw) > MAX_PIN_BYTES or not _verify(owner_key_hex, pin_signature, pin_domain, raw):
            return c.Review(("HOLD:owner-signature",))
        if (o.pin_sha256 != _hash(raw)
                or o.observer_code_sha256 != pins.observer_code_sha256
                or not c._uint(o.observer_uid) or not c._uint(o.observer_gid)
                or (o.observer_uid, o.observer_gid) != (pins.observer_uid, pins.observer_gid)
                or o.protected_observer is not True or o.closure_complete is not True
                or type(o.sandbox) is not c.SandboxFacts
                or type(o.completion) is not c.CompletionFacts
                or not _inputs_valid(plan, e, o.inputs_before)
                or not _inputs_valid(plan, e, o.inputs_after)
                or o.inputs_before != pins.inputs or o.inputs_after != pins.inputs
                or not _dependencies_valid(plan, o.inputs_before, o.dependencies_before)
                or not _dependencies_valid(plan, o.inputs_after, o.dependencies_after)
                or o.dependencies_before != pins.dependencies
                or o.dependencies_after != pins.dependencies):
            return c.Review(("HOLD:observation-binding-or-input-change",))
        if (type(o.polls_ns) is not tuple or not 2 <= len(o.polls_ns) <= MAX_POLLS
                or not output_matches(plan.operation, o.stdout, o.stderr)
                or _hash(o.stdout.encode("ascii")) != pins.stdout_sha256):
            return c.Review(("HOLD:output-or-poll-shape",))
        if not (c._uint(o.completion.elapsed_seconds)
                and c._uint(o.completion.max_poll_gap_seconds)):
            return hold
        times = (o.preflight.observed_ns, o.sandbox_ns, o.started_ns, o.finished_ns,
                 o.stopped_ns, o.evidence_ns, o.cleanup_ns)
        if (not all(c._uint(t, 1) for t in times + o.polls_ns)
                or tuple(sorted(times)) != times
                or not pins.valid_from_ns <= times[0] <= times[-1] <= now_ns
                or now_ns - times[-1] > c.POLL_SECONDS * NS
                or times[-1] - times[0] > c.TOTAL_SECONDS * NS
                or o.started_ns - times[0] > c.POLL_SECONDS * NS
                or o.finished_ns - times[0] > c.EXECUTION_SECONDS * NS
                or o.stopped_ns - o.finished_ns > c.STOP_SECONDS * NS
                or o.polls_ns[0] != times[0] or o.polls_ns[-1] != o.stopped_ns
                or any(not 0 < b-a <= c.POLL_SECONDS*NS
                       for a, b in zip(o.polls_ns, o.polls_ns[1:]))
                or o.completion.elapsed_seconds * NS < times[-1]-times[0]
                or o.completion.max_poll_gap_seconds * NS < max(
                    b-a for a, b in zip(o.polls_ns, o.polls_ns[1:]))):
            return c.Review(("HOLD:observation-order-or-deadline",))
        for review in (c.review_preflight(plan, e, o.preflight, o.started_ns),
                       c.review_sandbox(plan, e, o.sandbox),
                       c.review_completion(plan, e, o.completion)):
            if not review.source_checks_pass:
                return c.Review(tuple("HOLD:" + reason for reason in review.reasons))
        if (times[-1] - times[0] > o.sandbox.total_seconds * NS
                or o.completion.elapsed_seconds > o.sandbox.total_seconds
                or o.finished_ns - times[0] > o.sandbox.execution_seconds * NS
                or o.stopped_ns - o.finished_ns > o.sandbox.stop_seconds * NS):
            return c.Review(("HOLD:effective-deadline",))
        encoded = _canonical(o)
        observation_domain = SHARED_POOL_OBS_DOMAIN if type(o) is SharedPoolObservation else OBS_DOMAIN
        if (len(encoded) > MAX_OBSERVATION_BYTES
                or len(raw) + len(encoded) + 128 > o.completion.evidence_bytes
                or len(raw) + len(encoded) + 128 > c.EVIDENCE_BYTES
                or not _verify(pins.observer_key_hex, observation_signature, observation_domain, encoded)):
            return c.Review(("HOLD:observer-signature-or-size",))
        return c.Review(())
    except (TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        return hold
