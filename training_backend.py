"""Issue #450: offline TrainingBackend contract. No runtime or live admission.

Fixture authority, observations and lifecycle are in-memory, sequential examples,
not a security boundary or the durable coordinator of #451. No network or IO.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from hashlib import sha256
import json
import re
from typing import Protocol

SCHEMA = 1
MAX_AGE_SECONDS = 30
DATASET_ID = "uci-format-only-v2"
DATASET_SHA = "973b1b3f6841270fad457475559acc0b239bec1c9bd0165d0e55f93f536ef9a4"
MODELS = frozenset(("HuggingFaceTB/SmolLM2-360M-Instruct", "Qwen/Qwen2-0.5B-Instruct", "Qwen/Qwen2.5-0.5B-Instruct"))


class Backend(str, Enum):
    ZEROGPU = "zerogpu"
    GRANT = "grant"
    WINDOWS = "windows"
    JOBS = "jobs"
    VPS = "vps"


class State(str, Enum):
    SUBMITTED = "SUBMITTED"
    RUNNING = "RUNNING"
    UNKNOWN = "UNKNOWN"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    COMPLETED = "COMPLETED"


def _schema(value):
    return type(value) is int and value == SCHEMA


def _hex(value, length):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def _id(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value) is not None


def _int(value, minimum=0, maximum=2**53-1):
    return type(value) is int and minimum <= value <= maximum


def digest(value):
    return sha256(json.dumps(asdict(value), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class ContractError(ValueError):
    """Closed error codes only."""


@dataclass(frozen=True)
class BackendScope:
    account_ref: str
    backend: Backend
    resource_ref: str
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and _id(self.account_ref)
                and isinstance(self.backend, Backend) and _id(self.resource_ref))


@dataclass(frozen=True)
class ModelReference:
    repo_id: str
    revision: str
    manifest_sha256: str
    license: str
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and type(self.repo_id) is str and self.repo_id in MODELS
                and _hex(self.revision, 40) and _hex(self.manifest_sha256, 64)
                and type(self.license) is str and self.license == "Apache-2.0")


@dataclass(frozen=True)
class DatasetReference:
    dataset_id: str
    sha256: str
    split: str
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and type(self.dataset_id) is str and self.dataset_id == DATASET_ID
                and type(self.sha256) is str and self.sha256 == DATASET_SHA
                and type(self.split) is str and self.split == "train")


@dataclass(frozen=True)
class ZeroGpuPlan:
    hardware: str
    work_seconds: int
    reserve_seconds: int
    allocations: int
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and type(self.hardware) is str and self.hardware in ("large", "xlarge")
                and _int(self.work_seconds, 1, 86400) and _int(self.reserve_seconds, 1, 86400)
                and _int(self.allocations, 1, 100))


@dataclass(frozen=True)
class LocalPlan:
    device: str
    min_ram_bytes: int
    min_vram_bytes: int
    min_disk_bytes: int
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and type(self.device) is str and self.device in ("cpu", "cuda")
                and _int(self.min_ram_bytes, 1) and _int(self.min_disk_bytes, 1)
                and _int(self.min_vram_bytes, 1 if self.device == "cuda" else 0)
                and (self.device != "cpu" or self.min_vram_bytes == 0))


@dataclass(frozen=True)
class GrantPlan:
    grant_ref: str
    hardware_ref: str
    work_seconds: int
    reserve_seconds: int
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and _id(self.grant_ref) and _id(self.hardware_ref)
                and _int(self.work_seconds, 1, 86400) and _int(self.reserve_seconds, 1, 86400))


@dataclass(frozen=True)
class TrainingRequest:
    schema: int
    task_id: str
    operation_id: str
    attempt_id: str
    account_ref: str
    backend: Backend
    profile_id: str
    config_sha256: str
    model: ModelReference
    tokenizer: ModelReference
    dataset: DatasetReference
    resource_ref: str
    plan: ZeroGpuPlan | LocalPlan | GrantPlan | None

    @property
    def scope(self):
        return BackendScope(self.account_ref, self.backend, self.resource_ref)

    def valid(self):
        if not (_schema(self.schema) and self.scope.valid()
                and all(_id(x) for x in (self.task_id, self.operation_id, self.attempt_id, self.profile_id))
                and _hex(self.config_sha256, 64)
                and type(self.model) is ModelReference and self.model.valid()
                and type(self.tokenizer) is ModelReference and self.tokenizer.valid()
                and self.tokenizer.repo_id == self.model.repo_id
                and type(self.dataset) is DatasetReference and self.dataset.valid()):
            return False
        expected = {Backend.ZEROGPU: ZeroGpuPlan, Backend.WINDOWS: LocalPlan, Backend.GRANT: GrantPlan}
        if self.backend not in expected:
            return self.plan is None
        return type(self.plan) is expected[self.backend] and self.plan.valid()


@dataclass(frozen=True)
class ProfileEvidence:
    """Immutable synthetic-only qualification; no real P1 or live profile admitted."""
    scope: BackendScope
    profile_id: str
    config_sha256: str
    model: ModelReference
    tokenizer: ModelReference
    dataset: DatasetReference
    plan: ZeroGpuPlan | LocalPlan | GrantPlan
    max_optimizer_steps: int
    synthetic: bool = True
    schema: int = SCHEMA

    def matches(self, request):
        return (_schema(self.schema) and self.synthetic is True
                and type(self.profile_id) is str and self.profile_id.startswith("fixture-")
                and _int(self.max_optimizer_steps, 1)
                and type(self.scope) is BackendScope and self.scope.valid()
                and self.scope == request.scope and self.profile_id == request.profile_id
                and type(self.config_sha256) is str and self.config_sha256 == request.config_sha256
                and type(self.model) is ModelReference and self.model.valid() and self.model == request.model
                and type(self.tokenizer) is ModelReference and self.tokenizer.valid() and self.tokenizer == request.tokenizer
                and type(self.dataset) is DatasetReference and self.dataset.valid() and self.dataset == request.dataset
                and type(self.plan) is type(request.plan) and self.plan.valid() and self.plan == request.plan)


@dataclass(frozen=True)
class BackendCapabilities:
    backend: Backend
    live_enabled: bool = False
    operations: tuple[str, ...] = ()
    devices: tuple[str, ...] = ()
    precisions: tuple[str, ...] = ()
    synthetic: bool = True
    schema: int = SCHEMA


def capabilities(backend: Backend) -> BackendCapabilities:
    if not isinstance(backend, Backend):
        raise ContractError("INVALID_BACKEND")
    if backend is Backend.ZEROGPU:
        return BackendCapabilities(backend, False, ("preflight", "submit", "status", "reconcile", "cancel", "cancel_attempt", "checkpoint", "resume", "result"), ("large", "xlarge"), ("bf16",))
    return BackendCapabilities(backend)


@dataclass(frozen=True)
class QuotaSnapshot:
    base_gpu_seconds: int
    remaining_gpu_seconds: int
    time_resets_at: int | None
    overquota_used_seconds: int
    runs_limit: int
    runs_used: int
    runs_remaining: int
    runs_resets_at: int | None
    observed_at: int
    account_ref: str
    evidence_origin: str
    per_call_seconds: int | None
    observation_id: str
    resource_ref: str
    hardware: str
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and _id(self.observation_id) and _id(self.resource_ref)
                and type(self.hardware) is str and self.hardware in ("large", "xlarge")
                and all(_int(x) for x in (self.base_gpu_seconds, self.remaining_gpu_seconds,
                    self.overquota_used_seconds, self.runs_limit, self.runs_used,
                    self.runs_remaining, self.observed_at))
                and self.remaining_gpu_seconds <= self.base_gpu_seconds
                and self.runs_used + self.runs_remaining == self.runs_limit
                and all(x is None or _int(x) for x in (self.time_resets_at, self.runs_resets_at))
                and _id(self.account_ref) and type(self.evidence_origin) is str
                and self.evidence_origin == "SYNTHETIC_FIXTURE"
                and (self.per_call_seconds is None or _int(self.per_call_seconds, 1)))


@dataclass(frozen=True)
class CostEvidence:
    account_ref: str
    backend: Backend
    plan: str
    hardware: str
    max_cost_microusd: int
    paid_overquota_blocked: bool
    storage_transport_rebuild_free: bool
    observed_at: int
    expires_at: int
    evidence_origin: str
    resource_ref: str
    schema: int = SCHEMA


@dataclass(frozen=True)
class PreflightDecision:
    verdict: str
    reasons: tuple[str, ...]
    request_sha256: str | None = None
    evidence_sha256: str | None = None
    valid_until: int | None = None
    synthetic: bool = True
    schema: int = SCHEMA

    @property
    def live_allowed(self):
        return False


def preflight(request: TrainingRequest, quota: QuotaSnapshot | None, cost: CostEvidence | None,
              now: int, profile: ProfileEvidence | None = None) -> PreflightDecision:
    """Pure synthetic evaluation; authority and supersession checked separately."""
    hold = lambda reason: PreflightDecision("HOLD", (reason,))
    if type(request) is not TrainingRequest or not request.valid() or not _int(now):
        return hold("INVALID_REQUEST")
    if request.backend is not Backend.ZEROGPU:
        return hold("BACKEND_DISABLED")
    plan = request.plan
    if type(quota) is not QuotaSnapshot or not quota.valid():
        return hold("QUOTA_INVALID")
    if (quota.account_ref != request.account_ref or quota.resource_ref != request.resource_ref
        or quota.hardware != plan.hardware or not 0 <= now - quota.observed_at <= MAX_AGE_SECONDS):
        return hold("QUOTA_STALE_OR_SCOPE")
    resets = tuple(x for x in (quota.time_resets_at, quota.runs_resets_at) if x is not None)
    if any(x <= now for x in resets):
        return hold("QUOTA_RESET_BOUNDARY")
    if quota.overquota_used_seconds != 0:
        return hold("OVERQUOTA")
    if (type(cost) is not CostEvidence or not _schema(cost.schema)
        or not _id(cost.account_ref) or cost.account_ref != request.account_ref
        or type(cost.resource_ref) is not str or cost.resource_ref != request.resource_ref
        or cost.backend is not request.backend or type(cost.plan) is not str or cost.plan != "FREE"
        or type(cost.hardware) is not str or cost.hardware != plan.hardware
        or not _int(cost.max_cost_microusd, 0, 0)
        or cost.paid_overquota_blocked is not True or cost.storage_transport_rebuild_free is not True
        or not _int(cost.observed_at) or not _int(cost.expires_at)
        or not 0 <= now - cost.observed_at <= MAX_AGE_SECONDS or not now < cost.expires_at
        or type(cost.evidence_origin) is not str or cost.evidence_origin != "SYNTHETIC_FIXTURE"):
        return hold("COST_UNPROVEN")
    duration = plan.work_seconds + plan.reserve_seconds
    if quota.per_call_seconds is None or duration > quota.per_call_seconds:
        return hold("PER_CALL_UNPROVEN_OR_EXCEEDED")
    required = duration * (2 if plan.hardware == "xlarge" else 1) * plan.allocations
    if quota.remaining_gpu_seconds < required:
        return hold("TIME_EXHAUSTED")
    if quota.runs_remaining < plan.allocations:
        return hold("RUNS_EXHAUSTED")
    if type(profile) is not ProfileEvidence or not profile.matches(request):
        return hold("PROFILE_UNQUALIFIED")
    evidence = sha256((digest(quota) + digest(cost) + digest(profile)).encode()).hexdigest()
    expiry = min(quota.observed_at + MAX_AGE_SECONDS, cost.observed_at + MAX_AGE_SECONDS,
                 cost.expires_at - 1, *(x - 1 for x in resets))
    return PreflightDecision("MOCK_ELIGIBLE", (), digest(request), evidence, expiry)


@dataclass(frozen=True)
class AttemptRef:
    scope: BackendScope
    task_id: str
    operation_id: str
    attempt_id: str
    lease_id: str
    generation: int
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and type(self.scope) is BackendScope and self.scope.valid()
                and all(_id(x) for x in (self.task_id, self.operation_id, self.attempt_id, self.lease_id))
                and _int(self.generation, 1))


@dataclass(frozen=True)
class AdmissionPermit:
    schema: int
    operation: str
    request_sha256: str
    evidence_sha256: str
    ref: AttemptRef
    issued_at: int
    expires_at: int
    quota_observation_id: str
    observation_generation: int
    profile_sha256: str
    checkpoint_sha256: str | None = None
    predecessor: AttemptRef | None = None
    synthetic: bool = True


@dataclass(frozen=True)
class TrainingHandle:
    task_id: str
    attempt_id: str
    backend: Backend
    account_ref: str
    lease_id: str
    generation: int
    request_sha256: str
    lineage_sha256: str
    operation_id: str
    resource_ref: str
    synthetic: bool = True
    schema: int = SCHEMA

    @property
    def ref(self):
        return AttemptRef(BackendScope(self.account_ref, self.backend, self.resource_ref),
                          self.task_id, self.operation_id, self.attempt_id, self.lease_id, self.generation)

    def valid(self):
        return (_schema(self.schema) and self.synthetic is True and self.ref.valid() and _hex(self.request_sha256, 64)
                and _hex(self.lineage_sha256, 64))


@dataclass(frozen=True)
class SubmissionReceipt:
    handle: TrainingHandle
    state: State
    synthetic: bool = True
    schema: int = SCHEMA


@dataclass(frozen=True)
class TrainingStatus:
    """release_allowed describes only the synthetic state; never release live resources."""
    handle: TrainingHandle
    state: State
    release_allowed: bool = False
    synthetic: bool = True
    schema: int = SCHEMA


@dataclass(frozen=True)
class AttemptStatus:
    """An absent handle is not proof of absence or release."""
    ref: AttemptRef
    state: State
    handle: TrainingHandle | None = None
    release_allowed: bool = False
    synthetic: bool = True
    schema: int = SCHEMA


@dataclass(frozen=True)
class CancellationReceipt:
    handle: TrainingHandle
    state: State
    release_allowed: bool = False
    synthetic: bool = True
    schema: int = SCHEMA


@dataclass(frozen=True)
class CheckpointReceipt:
    """Verified refers only to the fixture; no bytes/storage are inspected here."""
    handle: TrainingHandle
    revision: str
    manifest_sha256: str
    optimizer_step: int
    size_bytes: int
    verified: bool
    synthetic: bool = True
    schema: int = SCHEMA


@dataclass(frozen=True)
class TrainingResult:
    handle: TrainingHandle
    state: State
    verified: bool = False
    synthetic: bool = True
    schema: int = SCHEMA


class TrainingBackend(Protocol):
    def capabilities(self, backend: Backend) -> BackendCapabilities: ...
    def preflight(self, request: TrainingRequest, quota: QuotaSnapshot | None, cost: CostEvidence | None, now: int, profile: ProfileEvidence | None = None) -> PreflightDecision: ...
    def submit(self, request: TrainingRequest, permit: AdmissionPermit, now: int) -> SubmissionReceipt: ...
    def status(self, handle: TrainingHandle, *, authority: object) -> TrainingStatus: ...
    def reconcile(self, ref: AttemptRef, *, authority: object) -> AttemptStatus: ...
    def cancel(self, handle: TrainingHandle, authority: object) -> CancellationReceipt: ...
    def cancel_attempt(self, ref: AttemptRef, *, authority: object) -> AttemptStatus: ...
    def checkpoint(self, handle: TrainingHandle, generation: int, *, authority: object) -> CheckpointReceipt: ...
    def resume(self, request: TrainingRequest, checkpoint: CheckpointReceipt, permit: AdmissionPermit, now: int) -> SubmissionReceipt: ...
    def result(self, handle: TrainingHandle, *, authority: object) -> TrainingResult: ...


def lineage_digest(request):
    payload = asdict(request)
    for field in ("operation_id", "attempt_id"):
        del payload[field]
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class OfflineFixtureBackend:
    """Sequential, scope-bound test double. All receipts are synthetic.

    Opaque identity is fixture-only. The observer publishes authoritative example
    observations for an account; invalid/negative newer observations revoke old permits.
    #451 owns atomic persistent generations, trusted time and durable attempt records.
    """
    capabilities = staticmethod(capabilities)
    preflight = staticmethod(preflight)

    def __init__(self, *, operator_authority: object, stop_authority: object,
                 observer_authority: object, reader_authority: object, scopes: tuple[BackendScope, ...]):
        auth = (operator_authority, stop_authority, observer_authority, reader_authority)
        if any(x is None for x in auth) or len({id(x) for x in auth}) != 4:
            raise ContractError("AUTHORITY_SEPARATION")
        if type(scopes) is not tuple or not scopes or any(type(s) is not BackendScope or not s.valid() for s in scopes):
            raise ContractError("INVALID_SCOPE")
        self._operator, self._stop, self._observer, self._reader = auth
        self._scopes = frozenset(scopes)
        self._issued = {}
        self._active = {}
        self._states = {}
        self._operations = {}
        self._attempts = set()
        self._generations = {}
        self._checkpoints = {}
        self._latest_checkpoint = {}
        self._used_observations = set()
        self._seen_observations = set()
        self._observations = {}
        self._observation_generations = {}
        self._observation_watermark = {}
        self._cost_watermark = {}
        self._failed_read_boundary = {}
        self._profiles = {}
        self._task_heads = {}
        self._stop_intents = set()
        self._known_refs = set()
        self._operation_bindings = {}
        self._attempt_bindings = {}
        self._clock = {}
        self._handle_profiles = {}

    def _authorize(self, authority, expected, scope, error="UNAUTHORIZED"):
        if (authority is not expected or type(scope) is not BackendScope
            or not scope.valid() or scope not in self._scopes):
            raise ContractError(error)

    def _advance_clock(self, account, now):
        # Synthetic monotonic integer clock only; #451 supplies trusted time.
        if not _int(now) or now < self._clock.get(account, -1):
            raise ContractError("CLOCK_REGRESSION")
        self._clock[account] = now

    def observe_fixture_quota(self, scope, quota, cost, now, *, authority):
        self._authorize(authority, self._observer, scope, "UNAUTHORIZED_OBSERVATION")
        account = scope.account_ref
        # Even a failed fresh read invalidates the previous permit generation.
        self._observation_generations[account] = self._observation_generations.get(account, 0) + 1
        self._observations.pop(account, None)
        try:
            self._advance_clock(account, now)
        except ContractError:
            # Do not let an invalid clock move the trusted failure boundary backwards.
            self._mark_failed_read(account)
            raise
        failed = self._failed_read_boundary.get(account, -1)
        if (type(quota) is not QuotaSnapshot or not quota.valid()
            or quota.account_ref != account or quota.resource_ref != scope.resource_ref
            or scope.backend is not Backend.ZEROGPU or not 0 <= now - quota.observed_at <= MAX_AGE_SECONDS
            or quota.observed_at <= max(failed, self._observation_watermark.get(account, -1))
            or (account, quota.observation_id) in self._seen_observations
            or type(cost) is not CostEvidence or not _schema(cost.schema)
            or type(cost.account_ref) is not str or cost.account_ref != account
            or cost.backend is not scope.backend
            or type(cost.resource_ref) is not str or cost.resource_ref != scope.resource_ref
            or type(cost.hardware) is not str or cost.hardware != quota.hardware
            or type(cost.evidence_origin) is not str or cost.evidence_origin != "SYNTHETIC_FIXTURE"
            or not _int(cost.observed_at) or not 0 <= now - cost.observed_at <= MAX_AGE_SECONDS
            or cost.observed_at <= max(failed, self._cost_watermark.get(account, -1))):
            self._mark_failed_read(account)
            raise ContractError("OBSERVATION_INVALID_OR_REPLAY")
        self._seen_observations.add((account, quota.observation_id))
        self._observation_watermark[account] = quota.observed_at
        self._cost_watermark[account] = cost.observed_at
        # A structurally scoped negative pair remains authoritative; preflight HOLDs.
        # Neither component may be replaced by an older positive component.
        self._observations[account] = (scope, quota, cost)
        return self._observation_generations[account]

    def _mark_failed_read(self, account):
        self._failed_read_boundary[account] = max(
            self._failed_read_boundary.get(account, -1), self._clock.get(account, -1))

    def register_fixture_profile(self, request, profile, *, authority):
        if type(request) is not TrainingRequest or not request.valid():
            raise ContractError("INVALID_REQUEST")
        self._authorize(authority, self._observer, request.scope, "UNAUTHORIZED_PROFILE")
        if type(profile) is not ProfileEvidence or not profile.matches(request):
            raise ContractError("PROFILE_UNQUALIFIED")
        key = (request.scope, request.profile_id)
        prior = self._profiles.get(key)
        if prior is not None and prior != profile:
            raise ContractError("PROFILE_IMMUTABLE")
        self._profiles[key] = profile

    def _profile(self, request):
        return self._profiles.get((request.scope, request.profile_id))

    def issue_fixture_permit(self, request, quota, cost, now, *, authority, operation,
                             lease_id, generation, checkpoint=None, predecessor=None):
        if type(request) is not TrainingRequest or not request.valid():
            raise ContractError("INVALID_REQUEST")
        self._authorize(authority, self._operator, request.scope)
        account = request.account_ref
        self._advance_clock(account, now)
        if not _id(lease_id) or not _int(generation, 1) or type(operation) is not str or operation not in ("submit", "resume"):
            raise ContractError("INVALID_PERMIT")
        if account in self._active or generation <= self._generations.get(account, 0):
            raise ContractError("LEASE_CONFLICT")
        current = self._observations.get(account)
        if current is None or current[0] != request.scope or current[1] is not quota or current[2] is not cost:
            raise ContractError("OBSERVATION_NOT_CURRENT")
        if (account, quota.observation_id) in self._used_observations:
            raise ContractError("QUOTA_OBSERVATION_REPLAY")
        profile = self._profile(request)
        decision = preflight(request, quota, cost, now, profile)
        if decision.verdict != "MOCK_ELIGIBLE":
            raise ContractError("PREFLIGHT_HOLD")
        if request.plan.allocations != 1:
            raise ContractError("ONE_ALLOCATION_PER_PERMIT")
        if operation == "resume":
            self._validate_resume(request, checkpoint, predecessor)
        elif checkpoint is not None or predecessor is not None:
            raise ContractError("INVALID_PERMIT")
        elif request.task_id in self._task_heads:
            raise ContractError("TASK_REQUIRES_RESUME")
        ref = AttemptRef(request.scope, request.task_id, request.operation_id, request.attempt_id, lease_id, generation)
        if self._stop_latched(ref):
            raise ContractError("STOP_LATCHED")
        checkpoint_sha = digest(checkpoint) if checkpoint is not None else None
        # An operation/attempt identifier cannot be rebound to a different
        # request or scope, even when its first permit was never submitted.
        binding = (self._attempt_key(ref), decision.request_sha256, operation, checkpoint_sha, predecessor)
        op_key = (account, ref.operation_id)
        attempt_key = (account, ref.attempt_id)
        if (self._operation_bindings.get(op_key, binding) != binding
            or self._attempt_bindings.get(attempt_key, binding) != binding):
            raise ContractError("ATTEMPT_ID_CONFLICT")
        permit = AdmissionPermit(SCHEMA, operation, decision.request_sha256, decision.evidence_sha256,
                                 ref, now, decision.valid_until, quota.observation_id,
                                 self._observation_generations[account], digest(profile),
                                 checkpoint_sha, predecessor)
        self._operation_bindings[op_key] = binding
        self._attempt_bindings[attempt_key] = binding
        self._known_refs.add(ref)
        self._issued[id(permit)] = permit
        return permit

    @staticmethod
    def _attempt_key(ref):
        return (ref.scope, ref.task_id, ref.operation_id, ref.attempt_id)

    def _stop_latched(self, ref):
        return self._attempt_key(ref) in self._stop_intents

    def _submit(self, request, permit, now, operation):
        if type(permit) is not AdmissionPermit or self._issued.get(id(permit)) is not permit:
            raise ContractError("UNAUTHORIZED_PERMIT")
        if type(request) is not TrainingRequest or not request.valid() or not _int(now):
            raise ContractError("INVALID_REQUEST")
        if not permit.issued_at <= now <= permit.expires_at:
            del self._issued[id(permit)]
            if now > permit.expires_at:
                self._advance_clock(permit.ref.scope.account_ref, now)
            raise ContractError("PERMIT_SCOPE_OR_EXPIRY")
        if permit.operation != operation or digest(request) != permit.request_sha256:
            raise ContractError("PERMIT_SCOPE_OR_EXPIRY")
        ref = permit.ref
        account = request.account_ref
        self._advance_clock(account, now)
        if (account in self._active or ref.generation <= self._generations.get(account, 0)
            or (account, request.operation_id) in self._operations
            or (account, request.attempt_id) in self._attempts):
            raise ContractError("LEASE_OR_DUPLICATE")
        if self._stop_latched(ref):
            raise ContractError("STOP_LATCHED")
        current = self._observations.get(account)
        if current is None or permit.observation_generation != self._observation_generations.get(account):
            raise ContractError("OBSERVATION_SUPERSEDED")
        if (account, permit.quota_observation_id) in self._used_observations:
            raise ContractError("QUOTA_OBSERVATION_REPLAY")
        profile = self._profile(request)
        decision = preflight(request, current[1], current[2], now, profile)
        if (current[0] != request.scope or decision.verdict != "MOCK_ELIGIBLE"
            or decision.evidence_sha256 != permit.evidence_sha256 or digest(profile) != permit.profile_sha256):
            raise ContractError("PREFLIGHT_HOLD")
        if operation == "submit" and request.task_id in self._task_heads:
            raise ContractError("TASK_REQUIRES_RESUME")
        if operation == "resume" and self._task_heads.get(request.task_id) != permit.predecessor:
            raise ContractError("PREDECESSOR_SUPERSEDED")
        del self._issued[id(permit)]
        self._used_observations.add((account, permit.quota_observation_id))
        handle = TrainingHandle(request.task_id, request.attempt_id, request.backend, account,
                                ref.lease_id, ref.generation, digest(request), lineage_digest(request),
                                request.operation_id, request.resource_ref)
        self._operations[(account, request.operation_id)] = handle
        self._attempts.add((account, request.attempt_id))
        self._generations[account] = ref.generation
        self._task_heads[request.task_id] = ref
        self._active[account] = handle
        self._states[handle] = State.SUBMITTED
        self._handle_profiles[handle] = profile
        return SubmissionReceipt(handle, State.SUBMITTED)

    def submit(self, request, permit, now):
        return self._submit(request, permit, now, "submit")

    def submit_fixture_response_lost(self, request, permit, now):
        receipt = self.submit(request, permit, now)
        self._states[receipt.handle] = State.UNKNOWN
        raise ContractError("RESPONSE_UNKNOWN")

    def _status(self, handle):
        if type(handle) is not TrainingHandle or not handle.valid() or handle not in self._states:
            raise ContractError("UNKNOWN_HANDLE")
        state = self._states[handle]
        return TrainingStatus(handle, state, state in (State.STOPPED, State.COMPLETED))

    def _handle_for(self, ref):
        h = self._operations.get((ref.scope.account_ref, ref.operation_id))
        return h if h is not None and h.ref == ref else None

    def _resolve_attempt(self, ref):
        # Only refs actually issued by this fixture are valid aliases. A lease
        # alias can identify its logical attempt, not a different attempt.
        if ref not in self._known_refs:
            return None
        handle = self._operations.get((ref.scope.account_ref, ref.operation_id))
        if handle is not None and self._attempt_key(handle.ref) == self._attempt_key(ref):
            return handle
        return None

    def status(self, handle, *, authority):
        if type(handle) is not TrainingHandle or not handle.valid():
            raise ContractError("UNKNOWN_HANDLE")
        self._authorize(authority, self._reader, handle.ref.scope, "UNAUTHORIZED_READ")
        return self._status(handle)

    def reconcile(self, ref, *, authority):
        if type(ref) is not AttemptRef or not ref.valid():
            raise ContractError("INVALID_ATTEMPT_REF")
        self._authorize(authority, self._reader, ref.scope, "UNAUTHORIZED_READ")
        handle = self._resolve_attempt(ref)
        if handle is None:
            latched = ref in self._known_refs and self._stop_latched(ref)
            return AttemptStatus(ref, State.STOPPING if latched else State.UNKNOWN)
        status = self._status(handle)
        return AttemptStatus(handle.ref, status.state, handle, status.release_allowed)

    def observe_fixture_running(self, handle, *, authority):
        if type(handle) is not TrainingHandle or not handle.valid():
            raise ContractError("UNKNOWN_HANDLE")
        self._authorize(authority, self._observer, handle.ref.scope, "UNVERIFIED_STATUS")
        if (self._status(handle).state not in (State.SUBMITTED, State.UNKNOWN)
            or self._active.get(handle.account_ref) != handle or self._stop_latched(handle.ref)):
            raise ContractError("INVALID_TRANSITION")
        self._states[handle] = State.RUNNING
        return self._status(handle)

    def lost_response(self, handle, *, authority):
        if type(handle) is not TrainingHandle or not handle.valid():
            raise ContractError("UNKNOWN_HANDLE")
        self._authorize(authority, self._observer, handle.ref.scope, "UNVERIFIED_STATUS")
        if self._status(handle).release_allowed:
            raise ContractError("ALREADY_TERMINAL")
        if self._stop_latched(handle.ref):
            self._states[handle] = State.STOPPING
        elif self._states[handle] is not State.STOPPING:
            self._states[handle] = State.UNKNOWN

    def cancel(self, handle, authority):
        if type(handle) is not TrainingHandle or not handle.valid():
            raise ContractError("UNKNOWN_HANDLE")
        self._authorize(authority, self._stop, handle.ref.scope, "UNAUTHORIZED_STOP")
        status = self._status(handle)
        if status.release_allowed:
            return CancellationReceipt(handle, status.state, True)
        self._stop_intents.add(self._attempt_key(handle.ref))
        self._states[handle] = State.STOPPING
        return CancellationReceipt(handle, State.STOPPING)

    def cancel_attempt(self, ref, *, authority):
        if type(ref) is not AttemptRef or not ref.valid():
            raise ContractError("INVALID_ATTEMPT_REF")
        self._authorize(authority, self._stop, ref.scope, "UNAUTHORIZED_STOP")
        handle = self._resolve_attempt(ref)
        if handle is None:
            # Unknown cannot be represented as STOPPED. Only an actually issued
            # reference can latch pre-submit cancellation of its logical attempt.
            if ref in self._known_refs:
                self._stop_intents.add(self._attempt_key(ref))
                return AttemptStatus(ref, State.STOPPING)
            return AttemptStatus(ref, State.UNKNOWN)
        result = self.cancel(handle, authority)
        return AttemptStatus(handle.ref, result.state, handle, result.release_allowed)

    def observe_fixture_terminal(self, handle, *, authority, state):
        if (type(handle) is not TrainingHandle or not handle.valid()
            or type(state) is not State or state not in (State.STOPPED, State.COMPLETED)):
            raise ContractError("UNVERIFIED_TERMINATION")
        self._authorize(authority, self._observer, handle.ref.scope, "UNVERIFIED_TERMINATION")
        if self._active.get(handle.account_ref) != handle:
            raise ContractError("STALE_GENERATION")
        if ((self._status(handle).state is State.STOPPING or self._stop_latched(handle.ref))
            and state is not State.STOPPED):
            raise ContractError("STOP_NOT_CONFIRMED")
        self._states[handle] = state
        del self._active[handle.account_ref]
        return self._status(handle)

    def record_fixture_checkpoint(self, receipt, *, authority):
        if type(receipt) is not CheckpointReceipt:
            raise ContractError("UNVERIFIED_CHECKPOINT")
        h = receipt.handle
        if type(h) is not TrainingHandle or not h.valid():
            raise ContractError("INVALID_CHECKPOINT")
        self._authorize(authority, self._observer, h.ref.scope, "UNVERIFIED_CHECKPOINT")
        if (self._active.get(h.account_ref) != h or not _schema(receipt.schema)
            or receipt.verified is not True or receipt.synthetic is not True
            or not _hex(receipt.revision, 40) or not _hex(receipt.manifest_sha256, 64)
            or not _int(receipt.optimizer_step, 1, self._handle_profiles[h].max_optimizer_steps)
            or not _int(receipt.size_bytes, 1, 2_000_000_000)):
            raise ContractError("INVALID_CHECKPOINT")
        prior = self._latest_checkpoint.get(h.lineage_sha256)
        if prior is not None and receipt.optimizer_step <= prior.optimizer_step:
            raise ContractError("CHECKPOINT_ROLLBACK")
        self._checkpoints[h] = receipt
        self._latest_checkpoint[h.lineage_sha256] = receipt

    def checkpoint(self, handle, generation, *, authority):
        if type(handle) is not TrainingHandle or not handle.valid():
            raise ContractError("CHECKPOINT_UNVERIFIED")
        self._authorize(authority, self._reader, handle.ref.scope, "UNAUTHORIZED_READ")
        if not _int(generation, 1) or handle.generation != generation or handle not in self._checkpoints:
            raise ContractError("CHECKPOINT_UNVERIFIED")
        return self._checkpoints[handle]

    def _validate_resume(self, request, checkpoint, predecessor):
        if (type(checkpoint) is not CheckpointReceipt or type(checkpoint.handle) is not TrainingHandle
            or not checkpoint.handle.valid() or self._checkpoints.get(checkpoint.handle) is not checkpoint
            or self._latest_checkpoint.get(checkpoint.handle.lineage_sha256) is not checkpoint
            or self._status(checkpoint.handle).state is not State.STOPPED
            or type(request) is not TrainingRequest or not request.valid()
            or lineage_digest(request) != checkpoint.handle.lineage_sha256
            or type(predecessor) is not AttemptRef or not predecessor.valid()
            or self._task_heads.get(request.task_id) != predecessor
            or predecessor.scope != request.scope or predecessor.task_id != request.task_id
            or request.attempt_id in (checkpoint.handle.attempt_id, predecessor.attempt_id)):
            raise ContractError("CHECKPOINT_MISMATCH")
        profile = self._profile(request)
        if profile is None or checkpoint.optimizer_step >= profile.max_optimizer_steps:
            raise ContractError("CHECKPOINT_STEP_LIMIT")
        latest = self._handle_for(predecessor)
        if latest is None or self._status(latest).state is not State.STOPPED or latest.lineage_sha256 != checkpoint.handle.lineage_sha256:
            raise ContractError("PREDECESSOR_UNRESOLVED")

    def resume(self, request, checkpoint, permit, now):
        if type(permit) is not AdmissionPermit or self._issued.get(id(permit)) is not permit:
            raise ContractError("UNAUTHORIZED_PERMIT")
        self._validate_resume(request, checkpoint, permit.predecessor)
        if permit.checkpoint_sha256 != digest(checkpoint):
            raise ContractError("CHECKPOINT_MISMATCH")
        return self._submit(request, permit, now, "resume")

    def resume_fixture_response_lost(self, request, checkpoint, permit, now):
        receipt = self.resume(request, checkpoint, permit, now)
        self._states[receipt.handle] = State.UNKNOWN
        raise ContractError("RESPONSE_UNKNOWN")

    def result(self, handle, *, authority):
        status = self.status(handle, authority=authority)
        return TrainingResult(handle, status.state, False)
