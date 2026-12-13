"""3C: offline lifecycle and durable-CAS *contract*, never an executor.

External protected context supplies current boot/time, independently anchored
journal revision/digest, owner and storage keys, and one-use attempt IDs.
No IO, process inspection, signals, key provisioning or journal implementation.
A proposed transition is not persisted; a signed readback is not a storage
implementation or authority to launch/release anything.
"""
from dataclasses import dataclass, replace
from enum import Enum

from tools import light_development_contract as c
from tools import light_development_evidence as v

NS = v.NS
ZERO = "0" * 64
POLICY_DOMAIN = b"arena-light-lifecycle-policy-v1\x00"
EVENT_DOMAIN = b"arena-light-lifecycle-event-v1\x00"
SHARED_POOL_EVENT_DOMAIN = b"arena-light-lifecycle-event-v2\x00"
COMMIT_DOMAIN = b"arena-light-journal-commit-v1\x00"
SEAL_DOMAIN = b"arena-light-evidence-seal-v1\x00"
MAX_USED = 4096  # fail closed at capacity, never discard replay tombstones
MAX_EVENTS = 128
MAX_JOURNAL_BYTES = 2 * c.MIB


class Phase(str, Enum):
    RESERVED = "reserved"
    PREFLIGHT = "preflight"
    SANDBOX = "sandbox"
    RUNNING = "running"
    STOPPING = "stopping"
    QUIESCENT = "quiescent"
    SEALED = "sealed"
    COMPLETE = "complete"
    HOLD = "hold"


class Kind(str, Enum):
    PREFLIGHT = "preflight"
    SANDBOX = "sandbox"
    START = "start"
    CHECKPOINT = "checkpoint"
    EXIT = "exit"
    STOPPED = "stopped"
    SEAL = "seal"
    CLEANED = "cleaned"


@dataclass(frozen=True)
class Namespaces:
    pid: int
    mount: int
    network: int
    user: int
    cgroup: int


@dataclass(frozen=True)
class Boundary:
    namespaces: Namespaces
    cgroup_path: str
    cgroup_device: tuple[int, int]
    cgroup_mount_id: int
    cgroup_inode: int
    fs_type: str


@dataclass(frozen=True)
class Process:
    pid: int  # host PID, not namespace PID
    start_ticks: int
    pidfd_token_sha256: str  # opaque protected observer handle identity, not fd number
    boundary: Boundary
    executable: c.PathIdentity
    uid: int
    gid: int


@dataclass(frozen=True)
class Policy:
    pin_sha256: str
    storage_key_hex: str
    store_id: str
    host_namespaces: Namespaces
    cgroup_path: str
    # Owner must pin measured finite budgets, no inferred I/O defaults.
    read_bytes_max: int
    write_bytes_max: int
    root_log_bytes_max: int
    output_bytes_max: int


@dataclass(frozen=True)
class Usage:
    cpu_usec: int
    memory_current: int
    memory_peak: int
    swap_current: int
    tasks_current: int
    scratch_bytes: int
    scratch_inodes: int
    read_bytes: int
    write_bytes: int  # cumulative logical scratch writes
    block_write_bytes: int  # task cgroup physical writes must remain zero
    root_log_bytes: int
    output_bytes: int


@dataclass(frozen=True)
class Member:
    tid: int
    tgid: int
    start_ticks: int
    boundary_sha256: str
    uid: int
    gid: int


@dataclass(frozen=True)
class Sample:
    host: c.Snapshot
    sandbox: c.SandboxFacts
    usage: Usage
    members: tuple[Member, ...]
    # Claims by independently protected observer; not kernel measurements here.
    identity_verified: bool
    complete_visibility: bool
    inputs_intact: bool
    no_foreign_or_escaped_tasks: bool


@dataclass(frozen=True)
class Stop:
    process: Process  # retained original handle/identity, never a new PID lookup
    pidfd_exit_confirmed: bool
    same_cgroup: bool
    cgroup_populated: bool
    members: tuple[int, ...]
    no_writers: bool
    complete_visibility: bool
    exit_code: int


@dataclass(frozen=True)
class Seal:
    attempt_sha256: str
    prefix_sha256: str
    manifest_sha256: str
    bytes: int
    files: int
    verified_at_ns: int
    fsynced_and_readback: bool
    retention_days: int


@dataclass(frozen=True)
class Event:
    attempt_sha256: str
    sequence: int
    previous_sha256: str
    kind: Kind
    at_ns: int
    observer_code_sha256: str
    observer_uid: int
    observer_gid: int
    protected_observer: bool
    sample: Sample | None = None
    boundary: Boundary | None = None
    process: Process | None = None
    stop: Stop | None = None
    seal: Seal | None = None
    seal_signature_hex: str | None = None
    final_observation_sha256: str | None = None


@dataclass(frozen=True)
class SharedPoolSample(Sample):
    host: c.SharedPoolSnapshot


@dataclass(frozen=True)
class SharedPoolEvent(Event):
    sample: SharedPoolSample | None = None


@dataclass(frozen=True)
class Used:
    challenge: str
    invocation_id: str


@dataclass(frozen=True)
class Attempt:
    key: Used
    boot_id: str
    pin_sha256: str
    policy_sha256: str
    attempt_sha256: str
    reserved_ns: int
    pin_valid_until_ns: int
    phase: Phase
    # Full signed event bodies remain external; prefix binds their order.
    sequence: int = 0
    prefix_sha256: str = ZERO
    first_ns: int = 0
    last_ns: int = 0
    sandbox_ns: int = 0
    started_ns: int = 0
    finished_ns: int = 0
    stopped_ns: int = 0
    evidence_ns: int = 0
    execution_seconds: int = 0
    stop_seconds: int = 0
    total_seconds: int = 0
    signed_bytes: int = 0
    seal_prefix_bytes: int = 0
    polls_ns: tuple[int, ...] = ()
    preflight_sha256: str = ZERO
    sandbox_sha256: str = ZERO
    boundary: Boundary | None = None
    process: Process | None = None
    usage: Usage | None = None
    seal: Seal | None = None
    hold_reason: str | None = None
    held_from: Phase | None = None


@dataclass(frozen=True)
class Journal:
    store_id: str
    revision: int
    previous_sha256: str
    used: tuple[Used, ...]
    active: Attempt | None
    last_completed_sha256: str = ZERO


@dataclass(frozen=True)
class Anchor:
    """Trusted, independently maintained anti-rollback head; not payload data."""
    store_id: str
    revision: int
    journal_sha256: str


@dataclass(frozen=True)
class Context:
    owner_key_hex: str
    storage_key_hex: str
    challenge: str
    invocation_id: str
    boot_id: str
    now_ns: int


@dataclass(frozen=True)
class Proposal:
    previous: Anchor
    candidate: Journal | None
    reasons: tuple[str, ...]

    @property
    def execution_authorized(self):
        return False

    @property
    def release_authorized(self):
        return False

    @property
    def hold_requested(self):
        return bool(self.reasons)

    @property
    def persisted(self):
        return False


@dataclass(frozen=True)
class CommitReceipt:
    store_id: str
    old_revision: int
    old_sha256: str
    new_revision: int
    new_sha256: str
    compare_and_swap: bool
    fsync_file: bool
    fsync_directory: bool
    independent_readback: bool
    anchor_advanced: bool
    archive_subject_sha256: str
    archive_fsynced_and_readback: bool


def digest(obj):
    return v._hash(v._canonical(obj))


def _namespaces_valid(n):
    return type(n) is Namespaces and all(c._uint(x, 1) for x in
        (n.pid, n.mount, n.network, n.user, n.cgroup))


def _context_valid(ctx):
    return (type(ctx) is Context and c._hex(ctx.owner_key_hex, 64)
            and c._hex(ctx.storage_key_hex, 64) and ctx.owner_key_hex != ctx.storage_key_hex
            and c._hex(ctx.challenge, 64) and c._uuid(ctx.invocation_id)
            and c._uuid(ctx.boot_id) and c._uint(ctx.now_ns, 1))


def _anchor_valid(j, a):
    if (type(j) is not Journal or type(a) is not Anchor
            or not c._uuid(j.store_id) or j.store_id != a.store_id
            or not c._uint(j.revision) or not c._uint(a.revision) or j.revision != a.revision
            or not c._hex(j.previous_sha256, 64) or not c._hex(j.last_completed_sha256, 64)
            or not c._hex(a.journal_sha256, 64) or type(j.used) is not tuple
            or len(j.used) > MAX_USED or j.revision < len(j.used)):
        return False
    if any(type(x) is not Used or not c._hex(x.challenge, 64)
           or not c._uuid(x.invocation_id) for x in j.used):
        return False
    if (len({x.challenge for x in j.used}) != len(j.used)
            or len({x.invocation_id for x in j.used}) != len(j.used)):
        return False
    if j.revision == 0 and (j.previous_sha256 != ZERO or j.used or j.active is not None
                            or j.last_completed_sha256 != ZERO):
        return False
    if j.revision > 0 and j.previous_sha256 == ZERO:
        return False
    if j.active is None and j.used and j.last_completed_sha256 == ZERO:
        return False
    if j.active is not None:
        x = j.active
        if (type(x) is not Attempt or not j.used or x.key != j.used[-1]
                or type(x.phase) is not Phase or x.phase is Phase.COMPLETE
                or not c._uint(x.sequence) or x.sequence > MAX_EVENTS
                or not c._uint(x.reserved_ns, 1) or not c._uuid(x.boot_id)
                or not c._uint(x.pin_valid_until_ns, 1)
                or not x.reserved_ns <= x.pin_valid_until_ns <= x.reserved_ns+c.TOTAL_SECONDS*NS
                or not c._uint(x.signed_bytes, 1) or x.signed_bytes > c.EVIDENCE_BYTES
                or not all(c._uint(n) for n in (x.first_ns,x.last_ns,x.sandbox_ns,
                           x.started_ns,x.finished_ns,x.stopped_ns,x.evidence_ns,
                           x.execution_seconds,x.stop_seconds,x.total_seconds,x.seal_prefix_bytes))
                or type(x.polls_ns) is not tuple or len(x.polls_ns) > MAX_EVENTS
                or not all(c._uint(n,1) for n in x.polls_ns)
                or (x.sequence == 0 and (x.prefix_sha256 != ZERO or x.last_ns != 0))
                or (x.sequence > 0 and (x.prefix_sha256 == ZERO or x.last_ns < x.reserved_ns))
                or not all(c._hex(h, 64) for h in
                           (x.pin_sha256, x.policy_sha256, x.attempt_sha256, x.prefix_sha256))
                or (x.phase is Phase.HOLD) != (x.hold_reason is not None)
                or (x.phase is Phase.HOLD) != (x.held_from is not None)
                or (x.held_from is not None and
                    (type(x.held_from) is not Phase or x.held_from in (Phase.HOLD,Phase.COMPLETE)))):
            return False
        phase = x.held_from if x.phase is Phase.HOLD else x.phase
        if phase is Phase.RESERVED:
            if x.sequence or x.polls_ns or x.first_ns or x.last_ns:
                return False
        elif (not x.sequence or not x.polls_ns or x.first_ns != x.polls_ns[0]
                or not x.reserved_ns <= x.first_ns <= x.last_ns <= x.pin_valid_until_ns
                or x.polls_ns[-1] > x.last_ns
                or any(not 0 < b-a <= c.POLL_SECONDS*NS
                       for a,b in zip(x.polls_ns,x.polls_ns[1:]))
                or not c._hex(x.preflight_sha256,64) or x.preflight_sha256 == ZERO
                or type(x.usage) is not Usage):
            return False
        if phase in (Phase.SANDBOX,Phase.RUNNING,Phase.STOPPING,Phase.QUIESCENT,Phase.SEALED):
            if (type(x.boundary) is not Boundary or not x.first_ns <= x.sandbox_ns <= x.last_ns
                    or not c._hex(x.sandbox_sha256,64) or x.sandbox_sha256 == ZERO
                    or not 1 <= x.execution_seconds <= c.EXECUTION_SECONDS
                    or not 1 <= x.stop_seconds <= c.STOP_SECONDS
                    or not x.execution_seconds+x.stop_seconds <= x.total_seconds <= c.TOTAL_SECONDS):
                return False
        if phase in (Phase.RUNNING,Phase.STOPPING,Phase.QUIESCENT,Phase.SEALED):
            if type(x.process) is not Process or not x.sandbox_ns <= x.started_ns <= x.last_ns:
                return False
        if phase in (Phase.STOPPING,Phase.QUIESCENT,Phase.SEALED):
            if not x.started_ns <= x.finished_ns <= x.last_ns:
                return False
        if phase in (Phase.QUIESCENT,Phase.SEALED):
            if not x.finished_ns <= x.stopped_ns <= x.last_ns or x.polls_ns[-1] != x.stopped_ns:
                return False
        if phase is Phase.SEALED:
            if type(x.seal) is not Seal or not x.stopped_ns <= x.evidence_ns <= x.last_ns:
                return False
    raw = v._canonical(j)
    return len(raw) <= MAX_JOURNAL_BYTES and v._hash(raw) == a.journal_sha256


def _next(j, a, *, active, used=None, completed=None, reasons=()):
    candidate = Journal(j.store_id, j.revision+1, a.journal_sha256,
                        j.used if used is None else used, active,
                        j.last_completed_sha256 if completed is None else completed)
    return Proposal(a, candidate, reasons)


def _hold(j, a, reason):
    if j.active is None or j.active.phase is Phase.HOLD:
        return Proposal(a, None, ("HOLD:" + reason,))
    return _next(j, a, active=replace(j.active, phase=Phase.HOLD, hold_reason=reason, held_from=j.active.phase),
                 reasons=("HOLD:" + reason,))


def _pins_valid(plan, pins, pin_sig, policy, policy_sig, ctx, store_id):
    """Authenticate owner pins before reservation, not only after completion."""
    pin_domain = v._pin_domain(pins)
    if not _context_valid(ctx) or not c._valid_plan(plan) or not pin_domain or type(policy) is not Policy:
        return False
    e = pins.expected
    if (pins.source_sha != plan.source_sha or pins.operation is not plan.operation
            or e.binding_sha256 != plan.binding_sha256 or e.boot_id != ctx.boot_id
            or pins.challenge != ctx.challenge or pins.invocation_id != ctx.invocation_id
            or not c._uint(pins.valid_from_ns, 1) or not c._uint(pins.valid_until_ns, 1)
            or not pins.valid_from_ns <= ctx.now_ns <= pins.valid_until_ns
            or pins.valid_until_ns - pins.valid_from_ns > c.TOTAL_SECONDS*NS
            or not c._hex(pins.stdout_sha256, 64) or not c._hex(pins.observer_code_sha256, 64)
            or not c._hex(pins.observer_key_hex, 64)
            or pins.observer_key_hex in (ctx.owner_key_hex, ctx.storage_key_hex)
            or not c._uint(pins.observer_uid) or not c._uint(pins.observer_gid)
            or not c._uint(e.executor_uid, 1) or not c._uint(e.executor_gid, 1)
            or pins.observer_uid == e.executor_uid or pins.observer_gid == e.executor_gid
            or not c._mounts_expected(e)
            or not v._inputs_valid(plan, e, pins.inputs)
            or not v._dependencies_valid(plan, pins.inputs, pins.dependencies)
            or e.executable.content_sha256 != plan.executable_sha256
            or plan.policy_sha256 != v.policy_digest(pins)
            or plan.inventory_sha256 != v.inventory_digest(pins.inputs)):
        return False
    raw = v._canonical(pins)
    if len(raw) > v.MAX_PIN_BYTES or not v._verify(ctx.owner_key_hex, pin_sig, pin_domain, raw):
        return False
    if (policy.pin_sha256 != v._hash(raw) or policy.storage_key_hex != ctx.storage_key_hex
            or not c._uuid(policy.store_id) or policy.store_id != store_id
            or not _namespaces_valid(policy.host_namespaces)
            or (type(e) is c.SharedPoolExpected
                and policy.host_namespaces.mount != e.shared_pool.mount_namespace)
            or not v._valid_path(policy.cgroup_path) or policy.cgroup_path == "/"
            or policy.cgroup_path.rsplit("/", 1)[-1] != ctx.invocation_id
            or not all(c._uint(x, 1) for x in (policy.read_bytes_max, policy.write_bytes_max,
                                               policy.root_log_bytes_max, policy.output_bytes_max))
            or policy.root_log_bytes_max > e.root_growth_bytes
            or policy.output_bytes_max > 2*v.MAX_OUTPUT_BYTES):
        return False
    return v._verify(ctx.owner_key_hex, policy_sig, POLICY_DOMAIN, v._canonical(policy))


def reserve(j, a, plan, pins, pin_sig, policy, policy_sig, ctx):
    """CAS proposal to consume both replay IDs before any task can be prepared."""
    try:
        if not _anchor_valid(j, a):
            return Proposal(a, None, ("HOLD:untrusted-journal",))
        if j.active is not None:
            return Proposal(a, None, ("HOLD:occupied-or-held",))
        if not _pins_valid(plan, pins, pin_sig, policy, policy_sig, ctx, j.store_id):
            return Proposal(a, None, ("HOLD:invalid-pins",))
        if len(j.used) >= MAX_USED or any(x.challenge == ctx.challenge
                                         or x.invocation_id == ctx.invocation_id for x in j.used):
            return Proposal(a, None, ("HOLD:replay-or-capacity",))
        key = Used(ctx.challenge, ctx.invocation_id)
        p_hash, policy_hash = digest(pins), digest(policy)
        attempt_hash = c._digest([j.store_id, j.revision+1, a.journal_sha256,
                                  p_hash, policy_hash, ctx.boot_id, ctx.challenge,
                                  ctx.invocation_id, ctx.now_ns])
        x = Attempt(key, ctx.boot_id, p_hash, policy_hash, attempt_hash,
                    ctx.now_ns, pins.valid_until_ns, Phase.RESERVED,
                    signed_bytes=len(v._canonical(pins))+len(v._canonical(policy))+128)
        return _next(j, a, active=x, used=j.used+(key,))
    except (TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        return Proposal(a, None, ("HOLD:invalid-reservation",))


def _boundary_valid(b, policy):
    if (type(b) is not Boundary or not _namespaces_valid(b.namespaces)
            or b.cgroup_path != policy.cgroup_path
            or type(b.cgroup_device) is not tuple or len(b.cgroup_device) != 2
            or not all(c._uint(n) for n in b.cgroup_device)
            or b.cgroup_device == (0,0) or b.fs_type != "cgroup2"
            or not c._uint(b.cgroup_mount_id, 1) or not c._uint(b.cgroup_inode, 1)):
        return False
    # New isolated mount, network and PID namespaces required. User/cgroup
    # namespaces may be host namespaces but must remain pinned thereafter.
    return all(getattr(b.namespaces, n) != getattr(policy.host_namespaces, n)
               for n in ("pid", "mount", "network"))


def _process_valid(p, b, pins, policy):
    e = pins.expected
    return (type(p) is Process and _boundary_valid(p.boundary, policy)
            and p.boundary == b and c._uint(p.pid, 2) and c._uint(p.start_ticks, 1)
            and c._hex(p.pidfd_token_sha256, 64) and p.pidfd_token_sha256 != ZERO
            and c._path_valid(p.executable, e.executable.path, e.data, "executable")
            and p.executable == e.executable and c._uint(p.uid, 1) and c._uint(p.gid, 1)
            and (p.uid, p.gid) == (e.executor_uid, e.executor_gid))


def _members_valid(sample, process, *, require_leader=False):
    """Declared full pids.current membership; initial narrow profile permits threads only.

    No subprocesses/new TGIDs in the initial six operations. A real observer
    must independently enumerate descendants and detect escaped members.
    """
    members = sample.members
    if type(members) is not tuple or len(members) != sample.usage.tasks_current:
        return False
    if process is None:
        return members == ()
    if len(members) > 32:
        return False
    ids=[]
    leader=False
    for m in members:
        if (type(m) is not Member or not c._uint(m.tid,2)
                or not c._uint(m.tgid,2) or m.tgid != process.pid
                or not c._uint(m.start_ticks,1) or m.start_ticks < process.start_ticks
                or m.boundary_sha256 != digest(process.boundary)
                or not c._uint(m.uid,1) or not c._uint(m.gid,1)
                or (m.uid,m.gid) != (process.uid,process.gid)):
            return False
        ids.append(m.tid)
        if m.tid == process.pid:
            if m.start_ticks != process.start_ticks:
                return False
            leader=True
    return ids == sorted(set(ids)) and (leader or not require_leader)


def _sample_valid(plan, pins, policy, sample, previous, at_ns, first_ns, *, empty=False,
                  process=None, require_leader=False):
    expected_sample = SharedPoolSample if type(pins) is v.SharedPoolPins else Sample
    if type(sample) is not expected_sample:
        return False
    h, sb, u = sample.host, sample.sandbox, sample.usage
    # Reuse 3A's conservative full-window backup gate at every sample:
    # a refreshed clearance must cover 300 s from each checkpoint.
    if (h.observed_ns != at_ns or not c.review_preflight(plan, pins.expected, h, at_ns).source_checks_pass
            or not c.review_sandbox(plan, pins.expected, sb).source_checks_pass
            or type(u) is not Usage
            or any(flag is not True for flag in (sample.identity_verified,
                sample.complete_visibility, sample.inputs_intact, sample.no_foreign_or_escaped_tasks))):
        return False
    if not all(c._uint(n) for n in (u.cpu_usec, u.memory_current, u.memory_peak,
            u.swap_current, u.tasks_current, u.scratch_bytes, u.scratch_inodes,
            u.read_bytes, u.write_bytes, u.block_write_bytes, u.root_log_bytes, u.output_bytes)):
        return False
    if (u.memory_current > u.memory_peak or u.memory_peak > sb.memory_max_bytes
            or u.swap_current != 0 or u.tasks_current > sb.tasks_max
            or (empty and u.tasks_current != 0)
            or u.scratch_bytes > sb.scratch_bytes or u.scratch_inodes > sb.scratch_inodes
            or u.read_bytes > policy.read_bytes_max or u.write_bytes > policy.write_bytes_max
            or u.block_write_bytes != 0
            or u.root_log_bytes > policy.root_log_bytes_max
            or u.output_bytes > policy.output_bytes_max
            or at_ns - first_ns > sb.total_seconds*NS
            or not _members_valid(sample,process,require_leader=require_leader)):
        return False
    # cpu_usec is cumulative; CPU quota is checked as an effective-control
    # fact, not inferred from utilization (quota bursts and periods differ).
    if previous is not None and any(getattr(u, n) < getattr(previous, n) for n in
            ("cpu_usec", "memory_peak", "read_bytes", "write_bytes", "root_log_bytes", "output_bytes")):
        return False
    return True


def _event_fields(event, *required):
    names = ("sample", "boundary", "process", "stop", "seal", "seal_signature_hex",
             "final_observation_sha256")
    return all((getattr(event, n) is not None) == (n in required) for n in names)


def _stop_valid(stop, x, pins, policy):
    return (type(stop) is Stop and _process_valid(stop.process, x.boundary, pins, policy)
            and stop.process == x.process and stop.pidfd_exit_confirmed is True
            and stop.same_cgroup is True and stop.cgroup_populated is False
            and type(stop.members) is tuple and stop.members == ()
            and stop.no_writers is True and stop.complete_visibility is True
            and c._uint(stop.exit_code) and stop.exit_code == 0)


def _seal_valid(seal, sig_hex, x, at_ns, ctx):
    return (type(seal) is Seal and seal.attempt_sha256 == x.attempt_sha256
            and seal.prefix_sha256 == x.prefix_sha256 and c._hex(seal.manifest_sha256, 64)
            and seal.manifest_sha256 != ZERO and c._uint(seal.bytes, 1)
            and x.signed_bytes <= seal.bytes <= c.EVIDENCE_BYTES and c._uint(seal.files, 1)
            and seal.files <= c.EVIDENCE_FILES and c._uint(seal.retention_days, 90)
            and c._uint(seal.verified_at_ns, 1) and x.stopped_ns <= seal.verified_at_ns == at_ns
            and seal.fsynced_and_readback is True and c._hex(sig_hex, 128)
            and v._verify(ctx.storage_key_hex, bytes.fromhex(sig_hex), SEAL_DOMAIN,
                          v._canonical(seal)))


def advance(j, a, plan, pins, pin_sig, policy, policy_sig, ctx, event, signature,
            *, final_observation=None, final_signature=None):
    """Review one signed transition; failures propose sticky HOLD via CAS."""
    try:
        if not _anchor_valid(j, a):
            return Proposal(a, None, ("HOLD:untrusted-journal",))
        x = j.active
        if x is None or x.phase is Phase.HOLD:
            return Proposal(a, None, ("HOLD:no-active-or-held",))
        fail = lambda why: _hold(j, a, why)
        if (not _pins_valid(plan, pins, pin_sig, policy, policy_sig, ctx, j.store_id)
                or x.boot_id != ctx.boot_id or x.key != Used(ctx.challenge, ctx.invocation_id)
                or x.pin_sha256 != digest(pins) or x.policy_sha256 != digest(policy)):
            return fail("context-or-pins")
        shared_pool = type(pins) is v.SharedPoolPins
        event_type = SharedPoolEvent if shared_pool else Event
        if (type(event) is not event_type or type(event.kind) is not Kind
                or event.attempt_sha256 != x.attempt_sha256
                or event.observer_code_sha256 != pins.observer_code_sha256
                or not c._uint(event.observer_uid) or not c._uint(event.observer_gid)
                or (event.observer_uid,event.observer_gid) != (pins.observer_uid,pins.observer_gid)
                or event.protected_observer is not True
                or not c._uint(event.sequence, 1) or event.sequence != x.sequence+1
                or event.sequence > MAX_EVENTS or event.previous_sha256 != x.prefix_sha256
                or not c._uint(event.at_ns, 1) or event.at_ns > ctx.now_ns
                or ctx.now_ns-event.at_ns > c.POLL_SECONDS*NS
                or event.at_ns < x.reserved_ns or (x.sequence and event.at_ns <= x.last_ns)
                or event.at_ns-x.reserved_ns > c.TOTAL_SECONDS*NS):
            return fail("event-binding-time-or-replay")
        kind, at = event.kind, event.at_ns
        if ctx.now_ns-x.reserved_ns > (x.total_seconds or c.TOTAL_SECONDS)*NS:
            return fail("effective-total-deadline")
        first = x.first_ns or at
        if (x.phase in (Phase.PREFLIGHT, Phase.SANDBOX, Phase.RUNNING, Phase.STOPPING)
                and (at-x.last_ns > c.POLL_SECONDS*NS
                     or at-x.polls_ns[-1] > c.POLL_SECONDS*NS)):
            return fail("checkpoint-gap")
        if kind is not Kind.CLEANED and (final_observation is not None or final_signature is not None):
            return fail("unexpected-final-observation")
        changes = {}
        if kind is Kind.PREFLIGHT and x.phase is Phase.RESERVED:
            if (not _event_fields(event, "sample")
                    or not _sample_valid(plan,pins,policy,event.sample,None,at,first,empty=True)
                    or at-x.reserved_ns > c.POLL_SECONDS*NS):
                return fail("preflight")
            changes = dict(phase=Phase.PREFLIGHT, first_ns=at, polls_ns=(at,),
                           preflight_sha256=digest(event.sample.host), usage=event.sample.usage)
        elif kind is Kind.SANDBOX and x.phase is Phase.PREFLIGHT:
            if (not _event_fields(event,"sample","boundary")
                    or not _boundary_valid(event.boundary,policy)
                    or not _sample_valid(plan,pins,policy,event.sample,x.usage,at,first)
                    or ctx.now_ns-x.reserved_ns > event.sample.sandbox.total_seconds*NS
                    or at-x.reserved_ns > event.sample.sandbox.execution_seconds*NS):
                return fail("sandbox")
            changes = dict(phase=Phase.SANDBOX, sandbox_ns=at, boundary=event.boundary,
                           sandbox_sha256=digest(event.sample.sandbox), usage=event.sample.usage,
                           execution_seconds=event.sample.sandbox.execution_seconds,
                           stop_seconds=event.sample.sandbox.stop_seconds,
                           total_seconds=event.sample.sandbox.total_seconds)
        elif kind is Kind.START and x.phase is Phase.SANDBOX:
            if (not _event_fields(event,"sample","process")
                    or not _process_valid(event.process,x.boundary,pins,policy)
                    or not _sample_valid(plan,pins,policy,event.sample,x.usage,at,first,
                                         process=event.process,require_leader=True)
                    or digest(event.sample.sandbox)!=x.sandbox_sha256
                    or event.sample.usage.tasks_current < 1 or at-first > c.POLL_SECONDS*NS):
                return fail("start-identity-or-freshness")
            changes = dict(phase=Phase.RUNNING,started_ns=at,process=event.process,
                           usage=event.sample.usage)
        elif kind in (Kind.CHECKPOINT, Kind.EXIT) and x.phase is Phase.RUNNING:
            if (not _event_fields(event,"sample","process")
                    or not _process_valid(event.process,x.boundary,pins,policy)
                    or event.process!=x.process
                    or not _sample_valid(plan,pins,policy,event.sample,x.usage,at,first,
                                         process=x.process,require_leader=kind is Kind.CHECKPOINT)
                    or digest(event.sample.sandbox)!=x.sandbox_sha256
                    or at-x.reserved_ns > event.sample.sandbox.execution_seconds*NS
                    or (kind is Kind.CHECKPOINT and event.sample.usage.tasks_current < 1)):
                return fail("checkpoint-identity-health-or-budget")
            changes = dict(usage=event.sample.usage)
            if kind is Kind.CHECKPOINT:
                changes["polls_ns"] = x.polls_ns+(at,)
            else:
                changes.update(phase=Phase.STOPPING,finished_ns=at)
        elif kind is Kind.CHECKPOINT and x.phase is Phase.STOPPING:
            # Observer retains original identity even when leader is gone.
            # Continue checking bounded stop while remaining threads drain.
            if (not _event_fields(event,"sample","process")
                    or not _process_valid(event.process,x.boundary,pins,policy)
                    or event.process!=x.process
                    or not _sample_valid(plan,pins,policy,event.sample,x.usage,at,first,
                                         process=x.process)
                    or digest(event.sample.sandbox)!=x.sandbox_sha256
                    or at-x.finished_ns > x.stop_seconds*NS):
                return fail("stopping-checkpoint")
            changes = dict(usage=event.sample.usage,polls_ns=x.polls_ns+(at,))
        elif kind is Kind.STOPPED and x.phase is Phase.STOPPING:
            if (not _event_fields(event,"sample","stop") or not _stop_valid(event.stop,x,pins,policy)
                    or not _sample_valid(plan,pins,policy,event.sample,x.usage,at,first,empty=True)
                    or digest(event.sample.sandbox)!=x.sandbox_sha256
                    or at-x.finished_ns > event.sample.sandbox.stop_seconds*NS):
                return fail("stop-unconfirmed")
            changes = dict(phase=Phase.QUIESCENT, stopped_ns=at, polls_ns=x.polls_ns+(at,),
                           usage=event.sample.usage)
        elif kind is Kind.SEAL and x.phase is Phase.QUIESCENT:
            if (not _event_fields(event,"seal","seal_signature_hex")
                    or not _seal_valid(event.seal,event.seal_signature_hex,x,at,ctx)):
                return fail("evidence-not-durable")
            changes = dict(phase=Phase.SEALED,evidence_ns=at,seal=event.seal,
                           seal_prefix_bytes=x.signed_bytes)
        elif kind is Kind.CLEANED and x.phase is Phase.SEALED:
            if (not _event_fields(event,"final_observation_sha256")
                    or type(final_observation) is not (
                        v.SharedPoolObservation if shared_pool else v.Observation
                    )
                    or event.final_observation_sha256 != digest(final_observation)):
                return fail("final-evidence-binding")
            o=final_observation
            r=v.review_signed(plan,pins,pin_sig,o,final_signature,
                              owner_key_hex=ctx.owner_key_hex,expected_challenge=ctx.challenge,
                              expected_boot_id=ctx.boot_id,expected_invocation_id=ctx.invocation_id,
                              now_ns=ctx.now_ns)
            if (not r.source_checks_pass or digest(o.preflight)!=x.preflight_sha256
                    or digest(o.sandbox)!=x.sandbox_sha256
                    or (o.sandbox_ns,o.started_ns,o.finished_ns,o.stopped_ns,o.evidence_ns,o.cleanup_ns)
                       != (x.sandbox_ns,x.started_ns,x.finished_ns,x.stopped_ns,x.evidence_ns,at)
                    or o.polls_ns!=x.polls_ns
                    or x.seal.bytes > o.completion.evidence_bytes
                    or x.seal.files > o.completion.evidence_files
                    or x.usage.output_bytes != len(o.stdout.encode("ascii"))+len(o.stderr.encode("ascii"))
                    or at-x.reserved_ns > o.sandbox.total_seconds*NS
                    or at-x.reserved_ns > o.completion.elapsed_seconds*NS
                    or x.finished_ns-x.reserved_ns > o.sandbox.execution_seconds*NS):
                return fail("final-review-mismatch")
            changes = dict(phase=Phase.COMPLETE)
        else:
            return fail("illegal-transition")
        raw=v._canonical(event)
        event_domain = SHARED_POOL_EVENT_DOMAIN if shared_pool else EVENT_DOMAIN
        if not v._verify(pins.observer_key_hex, signature, event_domain, raw):
            return fail("observer-signature")
        signed_bytes=x.signed_bytes+len(raw)+64
        if signed_bytes > c.EVIDENCE_BYTES:
            return fail("event-evidence-budget")
        if kind is Kind.CLEANED:
            # At least the sealed prefix plus later signed events and final
            # 3B observation must fit; full archive overhead remains external.
            needed=x.seal.bytes+(signed_bytes-x.seal_prefix_bytes)+len(v._canonical(o))+64
            if needed > o.completion.evidence_bytes or needed > c.EVIDENCE_BYTES:
                return fail("combined-evidence-budget")
        updated=replace(x,sequence=event.sequence,last_ns=at,
                        prefix_sha256=v._hash(raw),signed_bytes=signed_bytes,**changes)
        # Completion is a proposed journal transition only. The caller must
        # not reuse the slot until independent protected CAS/readback succeeds.
        if updated.phase is Phase.COMPLETE:
            return _next(j,a,active=None,completed=digest(updated))
        return _next(j,a,active=updated)
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        try:
            if _anchor_valid(j,a):
                return _hold(j,a,"malformed-event")
        except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
            pass
        return Proposal(a,None,("HOLD:untrusted-or-malformed-state",))


def check_deadline(j,a,ctx):
    """Review absence of a timely next event. No timer or stop action here."""
    try:
        if not _anchor_valid(j,a):
            return Proposal(a,None,("HOLD:untrusted-journal",))
        x=j.active
        if x is None:
            return Proposal(a,None,())
        if x.phase is Phase.HOLD:
            return Proposal(a,None,("HOLD:latched",))
        if (not _context_valid(ctx) or x.boot_id != ctx.boot_id
                or x.key != Used(ctx.challenge,ctx.invocation_id)
                or ctx.now_ns < max(x.reserved_ns,x.last_ns)):
            return _hold(j,a,"clock-or-boot-ambiguity")
        total=x.total_seconds or c.TOTAL_SECONDS
        execution=x.execution_seconds or c.EXECUTION_SECONDS
        stop=x.stop_seconds or c.STOP_SECONDS
        if ctx.now_ns > x.pin_valid_until_ns:
            return _hold(j,a,"pin-expired")
        if ctx.now_ns-x.reserved_ns > total*NS:
            return _hold(j,a,"total-deadline")
        if x.phase in (Phase.RESERVED,Phase.PREFLIGHT,Phase.SANDBOX,Phase.RUNNING,Phase.STOPPING):
            if (ctx.now_ns-(x.last_ns or x.reserved_ns) > c.POLL_SECONDS*NS
                    or (x.polls_ns and ctx.now_ns-x.polls_ns[-1] > c.POLL_SECONDS*NS)):
                return _hold(j,a,"missing-checkpoint")
        if x.phase in (Phase.RESERVED,Phase.PREFLIGHT,Phase.SANDBOX,Phase.RUNNING):
            if ctx.now_ns-x.reserved_ns > execution*NS:
                return _hold(j,a,"execution-deadline")
        if x.phase is Phase.STOPPING and ctx.now_ns-x.finished_ns > stop*NS:
            return _hold(j,a,"stop-deadline")
        return Proposal(a,None,())
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Proposal(a,None,("HOLD:untrusted-journal",))


def recover(j,a):
    """A restart with an active attempt never infers stop or clears a HOLD."""
    try:
        if not _anchor_valid(j,a):
            return Proposal(a,None,("HOLD:untrusted-journal",))
        if j.active is None:
            return Proposal(a,None,())
        return _hold(j,a,"recovery-active-or-held")
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return Proposal(a,None,("HOLD:untrusted-journal",))


def confirm(proposal, receipt, signature, *, storage_key_hex, current_anchor):
    """Check a separately signed durable CAS/readback receipt and current head.

    A false result means freeze; never assume either old or candidate state is
    durable. No persistence, recovery authority or release is implemented.
    """
    try:
        if (type(proposal) is not Proposal or proposal.candidate is None
                or type(receipt) is not CommitReceipt or type(proposal.previous) is not Anchor
                or not _anchor_valid(proposal.candidate,current_anchor)):
            return False
        p,j=proposal.previous,proposal.candidate
        return (receipt.store_id==p.store_id==j.store_id
                and c._uint(receipt.old_revision) and receipt.old_revision==p.revision
                and receipt.old_sha256==p.journal_sha256==j.previous_sha256
                and c._uint(receipt.new_revision) and receipt.new_revision==p.revision+1==j.revision
                and receipt.new_sha256==current_anchor.journal_sha256
                and receipt.archive_subject_sha256==(digest(j.active) if j.active is not None
                                                      else j.last_completed_sha256)
                and receipt.archive_fsynced_and_readback is True
                and all(flag is True for flag in (receipt.compare_and_swap,receipt.fsync_file,
                    receipt.fsync_directory,receipt.independent_readback,receipt.anchor_advanced))
                and v._verify(storage_key_hex,signature,COMMIT_DOMAIN,v._canonical(receipt)))
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return False
