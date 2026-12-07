"""Issue #450: offline-only TrainingBackend v1 contract; no runtime adapter.
All evidence is synthetic in B2. MOCK_ELIGIBLE is never a live admission.
Durability, shared account reservations and real evidence verification belong to #451.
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
    hardware: str
    work_seconds: int
    reserve_seconds: int
    allocations: int

    def valid(self):
        return (
            _schema(self.schema)
            and all(_id(x) for x in (self.task_id, self.operation_id, self.attempt_id, self.account_ref, self.profile_id))
            and isinstance(self.backend, Backend) and _hex(self.config_sha256, 64)
            and type(self.model) is ModelReference and self.model.valid()
            and type(self.tokenizer) is ModelReference and self.tokenizer.valid()
            and self.tokenizer.repo_id == self.model.repo_id
            and type(self.dataset) is DatasetReference and self.dataset.valid()
            and type(self.hardware) is str and self.hardware in ("large", "xlarge")
            and _int(self.work_seconds, 1, 86400) and _int(self.reserve_seconds, 1, 86400)
            and _int(self.allocations, 1, 100)
        )

@dataclass(frozen=True)
class BackendCapabilities:
    backend: Backend
    live_enabled: bool = False
    operations: tuple[str, ...] = ()
    devices: tuple[str, ...] = ()
    precisions: tuple[str, ...] = ()
    schema: int = SCHEMA

def capabilities(backend: Backend) -> BackendCapabilities:
    if not isinstance(backend, Backend):
        raise ContractError("INVALID_BACKEND")
    # Capabilities are explicitly mock-only; no claim about installed runtime.
    if backend is Backend.ZEROGPU:
        return BackendCapabilities(backend, False, ("preflight", "submit", "status", "cancel", "checkpoint", "resume", "result"), ("large", "xlarge"), ("bf16",))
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
    schema: int = SCHEMA

    def valid(self):
        return (
            _schema(self.schema) and _id(self.observation_id)
            and all(_int(x) for x in (self.base_gpu_seconds, self.remaining_gpu_seconds,
                 self.overquota_used_seconds, self.runs_limit, self.runs_used,
                 self.runs_remaining, self.observed_at))
            and self.remaining_gpu_seconds <= self.base_gpu_seconds
            and self.runs_used + self.runs_remaining == self.runs_limit
            and all(x is None or _int(x) for x in (self.time_resets_at, self.runs_resets_at))
            and _id(self.account_ref) and type(self.evidence_origin) is str and self.evidence_origin == "SYNTHETIC_FIXTURE"
            and (self.per_call_seconds is None or _int(self.per_call_seconds, 1))
        )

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
    schema: int = SCHEMA

@dataclass(frozen=True)
class PreflightDecision:
    verdict: str
    reasons: tuple[str, ...]
    request_sha256: str | None = None
    evidence_sha256: str | None = None
    valid_until: int | None = None
    schema: int = SCHEMA

    @property
    def live_allowed(self):
        return False

def preflight(request: TrainingRequest, quota: QuotaSnapshot | None, cost: CostEvidence | None, now: int) -> PreflightDecision:
    """Pure policy evaluation. No caller-supplied assertion can authorize live work."""
    hold = lambda reason: PreflightDecision("HOLD", (reason,))
    if type(request) is not TrainingRequest or not request.valid() or not _int(now):
        return hold("INVALID_REQUEST")
    if request.backend is not Backend.ZEROGPU:
        return hold("BACKEND_DISABLED")
    if type(quota) is not QuotaSnapshot or not quota.valid():
        return hold("QUOTA_INVALID")
    if quota.account_ref != request.account_ref or not 0 <= now - quota.observed_at <= MAX_AGE_SECONDS:
        return hold("QUOTA_STALE_OR_SCOPE")
    if quota.overquota_used_seconds != 0:
        return hold("OVERQUOTA")
    if (type(cost) is not CostEvidence or not _schema(cost.schema)
        or not _id(cost.account_ref) or cost.account_ref != request.account_ref
        or cost.backend is not request.backend or type(cost.plan) is not str or cost.plan != "FREE"
        or type(cost.hardware) is not str or cost.hardware != request.hardware
        or not _int(cost.max_cost_microusd, 0, 0)
        or cost.paid_overquota_blocked is not True or cost.storage_transport_rebuild_free is not True
        or not _int(cost.observed_at) or not _int(cost.expires_at)
        or not 0 <= now - cost.observed_at <= MAX_AGE_SECONDS or not now < cost.expires_at
        or type(cost.evidence_origin) is not str or cost.evidence_origin != "SYNTHETIC_FIXTURE"):
        return hold("COST_UNPROVEN")
    duration = request.work_seconds + request.reserve_seconds
    if quota.per_call_seconds is None or duration > quota.per_call_seconds:
        return hold("PER_CALL_UNPROVEN_OR_EXCEEDED")
    required = duration * (2 if request.hardware == "xlarge" else 1) * request.allocations
    if quota.remaining_gpu_seconds < required:
        return hold("TIME_EXHAUSTED")
    if quota.runs_remaining < request.allocations:
        return hold("RUNS_EXHAUSTED")
    evidence = sha256((digest(quota) + digest(cost)).encode()).hexdigest()
    return PreflightDecision("MOCK_ELIGIBLE", (), digest(request), evidence,
                             min(quota.observed_at + MAX_AGE_SECONDS, cost.observed_at + MAX_AGE_SECONDS, cost.expires_at - 1))

class ContractError(ValueError):
    """Closed error codes only: no external exception messages or secrets."""

@dataclass(frozen=True)
class AdmissionPermit:
    schema: int
    operation: str
    request_sha256: str
    evidence_sha256: str
    account_ref: str
    backend: Backend
    task_id: str
    attempt_id: str
    lease_id: str
    generation: int
    issued_at: int
    expires_at: int
    quota_observation_id: str
    checkpoint_sha256: str | None = None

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
    schema: int = SCHEMA

    def valid(self):
        return (_schema(self.schema) and isinstance(self.backend, Backend)
                and all(_id(x) for x in (self.task_id, self.attempt_id, self.account_ref, self.lease_id))
                and _int(self.generation, 1) and _hex(self.request_sha256, 64)
                and _hex(self.lineage_sha256, 64))

@dataclass(frozen=True)
class SubmissionReceipt:
    handle: TrainingHandle
    state: State
    synthetic: bool = True
    schema: int = SCHEMA

@dataclass(frozen=True)
class TrainingStatus:
    handle: TrainingHandle
    state: State
    release_allowed: bool = False
    schema: int = SCHEMA

@dataclass(frozen=True)
class CancellationReceipt:
    handle: TrainingHandle
    state: State
    # ACK is not termination.
    release_allowed: bool = False
    schema: int = SCHEMA

@dataclass(frozen=True)
class CheckpointReceipt:
    handle: TrainingHandle
    revision: str
    manifest_sha256: str
    optimizer_step: int
    size_bytes: int
    verified: bool
    schema: int = SCHEMA

@dataclass(frozen=True)
class TrainingResult:
    handle: TrainingHandle
    state: State
    verified: bool = False
    schema: int = SCHEMA

class TrainingBackend(Protocol):
    def capabilities(self, backend: Backend) -> BackendCapabilities: ...
    def preflight(self, request: TrainingRequest, quota: QuotaSnapshot | None, cost: CostEvidence | None, now: int) -> PreflightDecision: ...
    def submit(self, request: TrainingRequest, permit: AdmissionPermit, now: int) -> SubmissionReceipt: ...
    def status(self, handle: TrainingHandle) -> TrainingStatus: ...
    def cancel(self, handle: TrainingHandle, authority: object) -> CancellationReceipt: ...
    def checkpoint(self, handle: TrainingHandle, generation: int) -> CheckpointReceipt: ...
    def resume(self, request: TrainingRequest, checkpoint: CheckpointReceipt, permit: AdmissionPermit, now: int) -> SubmissionReceipt: ...
    def result(self, handle: TrainingHandle) -> TrainingResult: ...

def lineage_digest(request):
    # Stable across attempts; includes all model/tokenizer/dataset/profile settings.
    payload = asdict(request)
    for field in ("operation_id", "attempt_id", "work_seconds", "reserve_seconds", "allocations"):
        del payload[field]
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

class OfflineFixtureBackend:
    """Single-process synthetic test double, NOT a durable coordinator or security boundary.

    The test harness owns opaque authority objects. Object identity is intentional:
    no deserialized permit/authority can enter this mock. No actual IO is available.
    #451 must replace fixture ownership with durable authenticated authority and fencing.
    """
    capabilities = staticmethod(capabilities)
    preflight = staticmethod(preflight)

    def __init__(self, *, operator_authority: object, stop_authority: object, observer_authority: object):
        if any(x is None for x in (operator_authority, stop_authority, observer_authority)) or len({id(operator_authority), id(stop_authority), id(observer_authority)}) != 3:
            raise ContractError("AUTHORITY_SEPARATION")
        self._operator = operator_authority
        self._stop = stop_authority
        self._observer = observer_authority
        self._issued = {}
        self._active = {}
        self._states = {}
        self._operations = set()
        self._attempts = set()
        self._generations = {}
        self._checkpoints = {}
        self._latest_checkpoint = {}
        self._used_observations = set()

    def issue_fixture_permit(self, request, quota, cost, now, *, authority, operation, lease_id, generation, checkpoint=None):
        if authority is not self._operator:
            raise ContractError("UNAUTHORIZED")
        decision = preflight(request, quota, cost, now)
        if decision.verdict != "MOCK_ELIGIBLE":
            raise ContractError("PREFLIGHT_HOLD")
        if operation not in ("submit", "resume") or not _id(lease_id) or not _int(generation, 1):
            raise ContractError("INVALID_PERMIT")
        if request.account_ref in self._active or generation <= self._generations.get(request.account_ref, 0):
            raise ContractError("LEASE_CONFLICT")
        if (request.account_ref, quota.observation_id) in self._used_observations:
            raise ContractError("QUOTA_OBSERVATION_REPLAY")
        if operation == "resume":
            self._validate_resume(request, checkpoint)
        elif checkpoint is not None:
            raise ContractError("INVALID_PERMIT")
        permit = AdmissionPermit(SCHEMA, operation, decision.request_sha256, decision.evidence_sha256,
                                 request.account_ref, request.backend, request.task_id, request.attempt_id,
                                 lease_id, generation, now, decision.valid_until, quota.observation_id,
                                 digest(checkpoint) if checkpoint is not None else None)
        self._issued[id(permit)] = permit
        return permit

    def _submit(self, request, permit, now, operation):
        if type(permit) is not AdmissionPermit or self._issued.get(id(permit)) is not permit:
            raise ContractError("UNAUTHORIZED_PERMIT")
        if type(request) is not TrainingRequest or not request.valid() or not _int(now):
            raise ContractError("INVALID_REQUEST")
        if not permit.issued_at <= now <= permit.expires_at:
            del self._issued[id(permit)]
            raise ContractError("PERMIT_SCOPE_OR_EXPIRY")
        if permit.operation != operation or digest(request) != permit.request_sha256:
            raise ContractError("PERMIT_SCOPE_OR_EXPIRY")
        if (request.account_ref in self._active or permit.generation <= self._generations.get(request.account_ref, 0)
            or (request.account_ref, request.operation_id) in self._operations
            or (request.account_ref, request.attempt_id) in self._attempts):
            raise ContractError("LEASE_OR_DUPLICATE")
        if (request.account_ref, permit.quota_observation_id) in self._used_observations:
            raise ContractError("QUOTA_OBSERVATION_REPLAY")
        del self._issued[id(permit)]
        self._used_observations.add((request.account_ref, permit.quota_observation_id))
        handle = TrainingHandle(request.task_id, request.attempt_id, request.backend, request.account_ref,
                                permit.lease_id, permit.generation, digest(request), lineage_digest(request))
        self._operations.add((request.account_ref, request.operation_id))
        self._attempts.add((request.account_ref, request.attempt_id))
        self._generations[request.account_ref] = permit.generation
        self._active[request.account_ref] = handle
        self._states[handle] = State.SUBMITTED
        return SubmissionReceipt(handle, State.SUBMITTED)

    def submit(self, request, permit, now):
        return self._submit(request, permit, now, "submit")

    def status(self, handle):
        if type(handle) is not TrainingHandle or not handle.valid() or handle not in self._states:
            raise ContractError("UNKNOWN_HANDLE")
        state = self._states[handle]
        return TrainingStatus(handle, state, state in (State.STOPPED, State.COMPLETED))

    def observe_fixture_running(self, handle, *, authority):
        if authority is not self._observer:
            raise ContractError("UNVERIFIED_STATUS")
        if self.status(handle).state is not State.SUBMITTED or self._active.get(handle.account_ref) != handle:
            raise ContractError("INVALID_TRANSITION")
        self._states[handle] = State.RUNNING
        return self.status(handle)

    def lost_response(self, handle):
        if self.status(handle).release_allowed:
            raise ContractError("ALREADY_TERMINAL")
        # Once STOP is requested, a later transport failure cannot erase it.
        if self._states[handle] is not State.STOPPING:
            self._states[handle] = State.UNKNOWN

    def cancel(self, handle, authority):
        if authority is not self._stop:
            raise ContractError("UNAUTHORIZED_STOP")
        status = self.status(handle)
        if status.release_allowed:
            return CancellationReceipt(handle, status.state, True)
        self._states[handle] = State.STOPPING
        return CancellationReceipt(handle, State.STOPPING)

    def observe_fixture_terminal(self, handle, *, authority, state):
        if authority is not self._observer or type(state) is not State or state not in (State.STOPPED, State.COMPLETED):
            raise ContractError("UNVERIFIED_TERMINATION")
        if type(handle) is not TrainingHandle or not handle.valid() or self._active.get(handle.account_ref) != handle:
            raise ContractError("STALE_GENERATION")
        if self.status(handle).state is State.STOPPING and state is not State.STOPPED:
            raise ContractError("STOP_NOT_CONFIRMED")
        self._states[handle] = state
        del self._active[handle.account_ref]
        return self.status(handle)

    def record_fixture_checkpoint(self, receipt, *, authority):
        if authority is not self._observer or type(receipt) is not CheckpointReceipt:
            raise ContractError("UNVERIFIED_CHECKPOINT")
        h = receipt.handle
        if type(h) is not TrainingHandle or not h.valid():
            raise ContractError("INVALID_CHECKPOINT")
        if (self._active.get(h.account_ref) != h or not _schema(receipt.schema) or receipt.verified is not True
            or not _hex(receipt.revision, 40) or not _hex(receipt.manifest_sha256, 64)
            or not _int(receipt.optimizer_step, 1) or not _int(receipt.size_bytes, 1, 2_000_000_000)):
            raise ContractError("INVALID_CHECKPOINT")
        prior = self._latest_checkpoint.get(h.lineage_sha256)
        if prior is not None and receipt.optimizer_step <= prior.optimizer_step:
            raise ContractError("CHECKPOINT_ROLLBACK")
        self._checkpoints[h] = receipt
        self._latest_checkpoint[h.lineage_sha256] = receipt

    def checkpoint(self, handle, generation):
        if type(handle) is not TrainingHandle or not handle.valid() or not _int(generation, 1) or handle.generation != generation or handle not in self._checkpoints:
            raise ContractError("CHECKPOINT_UNVERIFIED")
        return self._checkpoints[handle]

    def _validate_resume(self, request, checkpoint):
        if (type(checkpoint) is not CheckpointReceipt or type(checkpoint.handle) is not TrainingHandle or not checkpoint.handle.valid() or self._checkpoints.get(checkpoint.handle) is not checkpoint
            or self._latest_checkpoint.get(checkpoint.handle.lineage_sha256) is not checkpoint
            or not self.status(checkpoint.handle).release_allowed or type(request) is not TrainingRequest
            or not request.valid() or lineage_digest(request) != checkpoint.handle.lineage_sha256
            or request.attempt_id == checkpoint.handle.attempt_id):
            raise ContractError("CHECKPOINT_MISMATCH")
    def resume(self, request, checkpoint, permit, now):
        self._validate_resume(request, checkpoint)
        if type(permit) is not AdmissionPermit or permit.checkpoint_sha256 != digest(checkpoint):
            raise ContractError("CHECKPOINT_MISMATCH")
        return self._submit(request, permit, now, "resume")

    def result(self, handle):
        return TrainingResult(handle, self.status(handle).state, False)
