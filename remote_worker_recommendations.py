"""Advisory Android candidates for a pairing already selected by Arena."""
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from android_model_resource_policy import (
    AndroidMemoryEstimate, AndroidModelConfiguration, AndroidOperatorLimits, Fit,
    assess_android_model,
)
from worker_telemetry import HEX, WORKER, WorkerTelemetryStore, resource_sample_window

POLICY_VERSION = 2
RecommendationStatus = Literal['recommended', 'unavailable', 'unknown']


@dataclass(frozen=True)
class DecisionWindow:
    observed_at_ms: int
    valid_until_ms: int

    def is_current(self, now_ms):
        return (type(self.observed_at_ms) is int and type(self.valid_until_ms) is int
                and 0 <= self.observed_at_ms <= now_ms < self.valid_until_ms)


@dataclass(frozen=True)
class PairingEvidence:
    pairing_id: int
    dispatchable: bool | None
    configuration: AndroidModelConfiguration
    queue_window: DecisionWindow
    # Exact #460 artifact reauthorization for the configured GGUF and scope.
    artifact_admitted: bool | None
    admission_window: DecisionWindow | None


@dataclass(frozen=True)
class RecommendationTelemetry:
    """Trusted, request-local evidence; never a durable authorization or cache.

    The caller must read this in the same SQLite transaction and evaluation
    as the selected pairing, admission and eligibility. No token material.
    A later transaction must read again even if the millisecond is unchanged.
    """
    worker_id: str
    observed_at_ms: int
    credential_active: bool | None
    credential_expires_at_ms: int | None
    consent_epoch: str | None
    snapshot: dict | None


def read_recommendation_telemetry(db, worker_id: str, *, now_ms: int) -> RecommendationTelemetry:
    """Read #396 consent and credential from the caller-owned snapshot.

    No schema setup, writes, new connection or independent clock. Unknown
    schema/evidence cannot authorize advice; SQL failures propagate to caller.
    """
    if not db.in_transaction:
        raise ValueError('Recommendation telemetry requires an active transaction')
    if (not isinstance(worker_id, str) or not WORKER.fullmatch(worker_id)
            or type(now_ms) is not int or now_ms <= 0):
        raise ValueError('Invalid recommendation identity or time')
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    active = None
    expires = None
    if 'worker_tokens' in tables:
        credential = db.execute(
            'SELECT expires_at,revoked_at FROM worker_tokens WHERE worker_id=?',
            (worker_id,),
        ).fetchone()
        if credential is None:
            active = False
        elif type(credential[0]) is int:
            expires = credential[0] * 1000
            active = credential[1] is None and expires > now_ms
    evidence = RecommendationTelemetry(worker_id, now_ms, active, expires, None, None)
    if active is not True:
        return evidence
    if not {'worker_telemetry_preferences', 'worker_telemetry_profiles',
            'worker_telemetry_samples'} <= tables:
        return evidence
    preference = db.execute(
        'SELECT epoch,enabled FROM worker_telemetry_preferences WHERE worker_id=?',
        (worker_id,),
    ).fetchone()
    if not preference or preference[1] != 1:
        return RecommendationTelemetry(worker_id, now_ms, active, expires, None,
                                       {'enabled': False, 'profile': None, 'resources': None})
    epoch = preference[0]
    if not isinstance(epoch, str) or not HEX.fullmatch(epoch):
        return evidence
    snapshot = WorkerTelemetryStore(None).snapshot_in_transaction(db, worker_id, now_ms=now_ms)
    return RecommendationTelemetry(worker_id, now_ms, active, expires, epoch, snapshot)


def recommendation_sample_window(sample, now_ms):
    """15s active/unknown, 60s explicitly inactive; preserve WWW semantics."""
    window = resource_sample_window(sample)
    if window is None:
        return None
    active = sample['payload'].get('active')
    if active is not None and type(active) is not bool:
        return None
    if (type(sample.get('sample_id')) is not str or not HEX.fullmatch(sample['sample_id'])
            or window[0] <= 0 or sample['received_at_ms'] > now_ms):
        return None
    return window[0], window[0] + (60_000 if active is False else 15_000)


def _telemetry_for_fit(worker, now_ms):
    evidence = worker.telemetry
    if (not isinstance(evidence, RecommendationTelemetry)
            or evidence.worker_id != worker.worker_id
            or type(evidence.observed_at_ms) is not int or evidence.observed_at_ms != now_ms):
        return 'unknown', 'telemetry_evidence_unavailable', None, None
    if evidence.credential_active is False:
        return 'unavailable', 'credential_inactive', None, None
    if (evidence.credential_active is not True
            or type(evidence.credential_expires_at_ms) is not int
            or evidence.credential_expires_at_ms <= now_ms):
        return 'unknown', 'credential_unconfirmed', None, None
    snapshot = evidence.snapshot
    if not isinstance(snapshot, dict):
        return 'unknown', 'telemetry_evidence_unavailable', None, None
    if snapshot.get('enabled') is not True:
        return 'unknown', 'telemetry_consent_disabled', None, None
    if not isinstance(evidence.consent_epoch, str) or not HEX.fullmatch(evidence.consent_epoch):
        return 'unknown', 'telemetry_epoch_unconfirmed', None, None
    window = recommendation_sample_window(snapshot.get('resources'), now_ms)
    if window is None or not window[0] <= now_ms <= window[1]:
        # #399 must not assess a sample that only the broader WWW policy
        # considers fresh. Keep same-epoch hardware profile, not resources.
        return 'unknown', 'telemetry_resources_stale_or_missing', {**snapshot, 'resources': None}, None
    return 'recommended', None, snapshot, window


@dataclass(frozen=True)
class WorkerRecommendationEvidence:
    worker_id: str
    # Only the coordinator may supply this snapshot for the exact job/model.
    # Presence or a model alias alone cannot produce a positive eligibility.
    coordinator_eligible: bool | None
    coordinator_configuration: AndroidModelConfiguration | None
    coordinator_window: DecisionWindow | None
    telemetry: RecommendationTelemetry | None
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
    """Compute advice from one trusted evaluation; never reuse old evidence.

    A result can become obsolete immediately after the read snapshot. The
    deadline is an upper bound, not a lease; actual assignment must recheck.
    """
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
        telemetry_status, telemetry_reason, telemetry, window = _telemetry_for_fit(worker, now_ms)
        fit = assess_android_model(
            pairing.configuration, now_ms=now_ms, telemetry=telemetry,
            limits=worker.limits, supported_backends=worker.supported_backends,
            memory=worker.memory, verified_cached_sha256=worker.verified_cached_sha256,
        )
        flags = {queue[0], admission[0], eligibility[0], telemetry_status}
        status = ('unavailable' if 'unavailable' in flags or fit.status == 'incompatible' else
                  'unknown' if 'unknown' in flags or fit.status == 'unknown' else 'recommended')
        reasons = tuple(reason for _, reason in (queue, admission, eligibility) if reason) + tuple(
            f'{check.resource}_{check.status}' for check in fit.checks if check.status != 'compatible'
        )
        if telemetry_reason:
            reasons += (telemetry_reason,)
        sample_id = telemetry['resources']['sample_id'] if window is not None else None
        valid_until = None
        if status == 'recommended':
            valid_until = min(pairing.queue_window.valid_until_ms, pairing.admission_window.valid_until_ms,
                              worker.coordinator_window.valid_until_ms, window[1] + 1,
                              worker.telemetry.credential_expires_at_ms)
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
