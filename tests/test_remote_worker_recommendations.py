from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace

import pytest

from android_model_resource_policy import (
    AndroidMemoryEstimate, AndroidModelConfiguration, AndroidOperatorLimits,
)
from remote_worker_recommendations import (
    DecisionWindow, PairingEvidence, WorkerRecommendationEvidence, recommend_android_workers,
)

NOW = 100_000
MODEL = AndroidModelConfiguration('a' * 64, 100, 'cpu', 2048, 2)
CURRENT = DecisionWindow(NOW, NOW + 20_000)
PAIRING = PairingEvidence(7, True, MODEL, CURRENT, True, CURRENT)


def worker(worker_id, *, sampled_at=NOW, active=True, **changes):
    data = {
        'enabled': True,
        'resources': {
            'sample_id': f'sample-{worker_id}',
            'observed_at_ms': sampled_at,
            'received_at_ms': NOW,
            'payload': {'system_ram_available_bytes': 200, 'app_storage_available_bytes': 200,
                        'active': active},
        },
        'profile': {'payload': {'detected': {'process_logical_processors': 2}}},
    }
    source = WorkerRecommendationEvidence(
        worker_id, True, MODEL, CURRENT, data, AndroidOperatorLimits(10, 10),
        frozenset({'cpu'}), AndroidMemoryEstimate(MODEL, 100, 40, 30),
    )
    return replace(source, **changes)


def test_stable_ranks_only_for_confirmed_candidates_and_earliest_window_applies():
    candidates = [
        worker('zeta'),
        worker('held', coordinator_eligible=False),
        worker('alpha', coordinator_window=DecisionWindow(NOW, NOW + 1000)),
        worker('old', sampled_at=NOW - 15_001),
    ]
    result = recommend_android_workers(PAIRING, candidates, now_ms=NOW)
    assert [(item.worker_id, item.rank, item.status) for item in result] == [
        ('alpha', 1, 'recommended'), ('zeta', 2, 'recommended'),
        ('held', None, 'unavailable'), ('old', None, 'unknown'),
    ]
    assert result[0].valid_until_ms == NOW + 1000
    assert result[1].valid_until_ms == NOW + 15_001
    assert result[0].resource_sample_id == 'sample-alpha'
    assert result[-1].resource_sample_id is None
    assert 'worker_blocked' in result[2].reasons
    assert 'ram_bytes_unknown' in result[-1].reasons


@pytest.mark.parametrize(('changes', 'status', 'reason'), [
    ({'coordinator_window': None}, 'unknown', 'worker_evidence_unavailable'),
    ({'coordinator_window': DecisionWindow(0, NOW)}, 'unknown', 'worker_evidence_unavailable'),
    ({'coordinator_eligible': None}, 'unknown', 'worker_unconfirmed'),
    ({'coordinator_configuration': replace(MODEL, sha256='b' * 64)}, 'unknown',
     'worker_configuration_unconfirmed'),
    ({'supported_backends': frozenset({'vulkan'})}, 'unavailable', 'backend_incompatible'),
])
def test_hardware_fit_cannot_override_coordinator_or_evidence(changes, status, reason):
    result, = recommend_android_workers(PAIRING, [worker('alpha', **changes)], now_ms=NOW)
    assert result.status == status
    assert result.valid_until_ms is None
    assert result.rank is None
    assert reason in result.reasons


@pytest.mark.parametrize(('pairing', 'status', 'reason'), [
    (replace(PAIRING, dispatchable=False), 'unavailable', 'queue_blocked'),
    (replace(PAIRING, artifact_admitted=False), 'unavailable', 'admission_blocked'),
    (replace(PAIRING, admission_window=None), 'unknown', 'admission_evidence_unavailable'),
    (replace(PAIRING, queue_window=DecisionWindow(NOW + 1, NOW + 10)), 'unknown',
     'queue_evidence_unavailable'),
])
def test_queue_and_admission_must_be_current(pairing, status, reason):
    result, = recommend_android_workers(pairing, [worker('alpha')], now_ms=NOW)
    assert result.compatibility == 'compatible'
    assert result.status == status
    assert result.reasons == (reason,)


def test_simultaneous_readers_leave_pairing_and_evidence_unchanged():
    candidates = [worker('alpha'), worker('zeta')]
    before = deepcopy(candidates)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(
            lambda _: recommend_android_workers(PAIRING, candidates, now_ms=NOW), range(12),
        ))
    assert all(result == results[0] for result in results)
    assert candidates == before
    assert PAIRING.pairing_id == 7


def test_duplicate_worker_reports_are_rejected_to_prevent_double_ranking():
    with pytest.raises(ValueError, match='Duplicate'):
        recommend_android_workers(PAIRING, [worker('alpha'), worker('alpha')], now_ms=NOW)
