"""Advisory Android candidates for a pairing already selected by Arena."""
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from android_model_resource_policy import (
    AndroidMemoryEstimate, AndroidModelConfiguration, AndroidOperatorLimits, Fit,
    assess_android_model,
)
from worker_telemetry import resource_sample_window

POLICY_VERSION = 1
RecommendationStatus = Literal['recommended', 'unavailable', 'unknown']


@dataclass(frozen=True)
class DecisionWindow:
    observed_at_ms: int
    valid_until_ms: int

    def is_current(self, now_ms):
        return 0 <= self.observed_at_ms <= now_ms < self.valid_until_ms


@dataclass(frozen=True)
class PairingEvidence:
    pairing_id: int
    dispatchable: bool
    configuration: AndroidModelConfiguration
    queue_window: DecisionWindow
    # Exact #460 artifact reauthorization for the configured GGUF and scope.
    artifact_admitted: bool | None
    admission_window: DecisionWindow | None


@dataclass(frozen=True)
class WorkerRecommendationEvidence:
    worker_id: str
    # Only the coordinator may supply this snapshot for the exact job/model.
    # Presence or a model alias alone cannot produce a positive eligibility.
    coordinator_eligible: bool | None
    coordinator_configuration: AndroidModelConfiguration | None
    coordinator_window: DecisionWindow | None
    telemetry: dict | None
    limits: AndroidOperatorLimits
    supported_backends: frozenset[str] | None
    memory: AndroidMemoryEstimate | None = None
    verified_cached_sha256: str | None = None


@dataclass(frozen=True)
class AssignmentRecommendation:
    pairing_id: int
    worker_id: str
    compatibility: Fit
    status: RecommendationStatus
    rank: int | None
    reasons: tuple[str, ...]
    computed_at_ms: int
    valid_until_ms: int | None
    resource_sample_id: str | None
    policy_version: int = POLICY_VERSION


def _decision(value, window, now_ms, name):
    if window is None or not window.is_current(now_ms):
        return 'unknown', f'{name}_evidence_unavailable'
    if value is False:
        return 'unavailable', f'{name}_blocked'
    if value is not True:
        return 'unknown', f'{name}_unconfirmed'
    return 'recommended', None


def recommend_android_workers(
    pairing: PairingEvidence, workers: Iterable[WorkerRecommendationEvidence], *, now_ms: int,
) -> tuple[AssignmentRecommendation, ...]:
    """Return expiring advice only; leave queue, checkpoint and leases to Arena."""
    if type(now_ms) is not int or now_ms <= 0:
        raise ValueError('Invalid recommendation time')
    queue = _decision(pairing.dispatchable, pairing.queue_window, now_ms, 'queue')
    admission = _decision(pairing.artifact_admitted, pairing.admission_window, now_ms, 'admission')
    rows = []
    seen = set()
    for worker in workers:
        if worker.worker_id in seen:
            raise ValueError('Duplicate Worker evidence')
        seen.add(worker.worker_id)
        eligibility = (_decision(worker.coordinator_eligible, worker.coordinator_window, now_ms, 'worker')
                       if worker.coordinator_configuration == pairing.configuration else
                       ('unknown', 'worker_configuration_unconfirmed'))
        fit = assess_android_model(
            pairing.configuration, now_ms=now_ms, telemetry=worker.telemetry,
            limits=worker.limits, supported_backends=worker.supported_backends,
            memory=worker.memory, verified_cached_sha256=worker.verified_cached_sha256,
        )
        flags = {queue[0], admission[0], eligibility[0]}
        status = ('unavailable' if 'unavailable' in flags or fit.status == 'incompatible' else
                  'unknown' if 'unknown' in flags or fit.status == 'unknown' else 'recommended')
        reasons = tuple(reason for _, reason in (queue, admission, eligibility) if reason) + tuple(
            f'{check.resource}_{check.status}' for check in fit.checks if check.status != 'compatible'
        )
        telemetry = worker.telemetry or {}
        resource = telemetry.get('resources') if telemetry.get('enabled') is True else None
        window = resource_sample_window(resource)
        current_sample = window is not None and window[0] <= now_ms <= window[1]
        sample_id = resource.get('sample_id') if current_sample else None
        valid_until = None
        if status == 'recommended':
            valid_until = min(pairing.queue_window.valid_until_ms, pairing.admission_window.valid_until_ms,
                              worker.coordinator_window.valid_until_ms, window[1] + 1)
        rows.append((status, worker.worker_id, fit.status, reasons, valid_until, sample_id))

    # Equal ranking for equally supported candidates is deliberate. Worker IDs
    # break ties deterministically without treating telemetry as throughput.
    rows.sort(key=lambda row: (row[0] != 'recommended', row[1]))
    return tuple(
        AssignmentRecommendation(
            pairing.pairing_id, worker_id, fit, status, index if status == 'recommended' else None,
            reasons, now_ms, valid_until, sample_id,
        )
        for index, (status, worker_id, fit, reasons, valid_until, sample_id) in enumerate(rows, 1)
    )
