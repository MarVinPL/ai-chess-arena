from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from android_model_resource_policy import (
    AndroidMemoryEstimate, AndroidModelConfiguration, AndroidOperatorLimits,
)
from remote_worker_tokens import WorkerTokenStore
from worker_telemetry import TelemetryReport, WorkerTelemetryStore, resource_sample_is_fresh
from remote_worker_recommendations import (
    DecisionWindow, PairingEvidence, RecommendationTelemetry, WorkerRecommendationEvidence,
    read_recommendation_telemetry, recommend_android_workers,
)

NOW = 100_000
MODEL = AndroidModelConfiguration('a' * 64, 100, 'cpu', 2048, 2)
CURRENT = DecisionWindow(NOW, NOW + 20_000)
PAIRING = PairingEvidence(7, True, MODEL, CURRENT, True, CURRENT)


def worker(worker_id, *, sampled_at=NOW, active=True, **changes):
    data = {
        'enabled': True,
        'resources': {
            'sample_id': hashlib.sha256(worker_id.encode()).hexdigest()[:32],
            'observed_at_ms': sampled_at,
            'received_at_ms': NOW,
            'payload': {'system_ram_available_bytes': 200, 'app_storage_available_bytes': 200,
                        'active': active},
        },
        'profile': {'payload': {'detected': {'process_logical_processors': 2}}},
    }
    source = WorkerRecommendationEvidence(
        worker_id, True, MODEL, CURRENT,
        RecommendationTelemetry(worker_id, NOW, True, NOW + 60_000, 'a'*32, data),
        AndroidOperatorLimits(10, 10),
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
    assert result[0].resource_sample_id == hashlib.sha256(b'alpha').hexdigest()[:32]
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


@pytest.mark.parametrize('active,age,expected', [
    (True, 15_000, 'recommended'), (True, 15_001, 'unknown'),
    (False, 60_000, 'recommended'), (False, 60_001, 'unknown'),
    (None, 15_000, 'recommended'), (None, 15_001, 'unknown'),
])
def test_recommendation_freshness_does_not_change_www(active, age, expected):
    candidate = worker('alpha', active=active, sampled_at=NOW-age)
    result, = recommend_android_workers(PAIRING, [candidate], now_ms=NOW)
    assert result.status == expected
    assert resource_sample_is_fresh(candidate.telemetry.snapshot['resources'], NOW) == (
        age <= (15_000 if active is True else 60_000))
    if expected == 'recommended':
        assert result.valid_until_ms == NOW + 1
        assert result.policy_version == 2
    else:
        assert result.compatibility == 'unknown'
        assert result.resource_sample_id is None
        assert 'telemetry_resources_stale_or_missing' in result.reasons


def test_unknown_activity_missing_flag_and_stale_shortfall_are_not_current():
    candidate = worker('alpha', active=None, sampled_at=NOW-20_000)
    sample = candidate.telemetry.snapshot['resources']
    del sample['payload']['active']
    sample['payload']['system_ram_available_bytes'] = 0
    assert resource_sample_is_fresh(sample, NOW)
    result, = recommend_android_workers(PAIRING, [candidate], now_ms=NOW)
    assert result.status == result.compatibility == 'unknown'


@pytest.mark.parametrize('field,value,reason', [
    ('worker_id', 'wrong', 'telemetry_evidence_unavailable'),
    ('observed_at_ms', NOW-1, 'telemetry_evidence_unavailable'),
    ('credential_active', False, 'credential_inactive'),
    ('credential_active', None, 'credential_unconfirmed'),
    ('credential_expires_at_ms', NOW, 'credential_unconfirmed'),
    ('consent_epoch', None, 'telemetry_epoch_unconfirmed'),
    ('snapshot', None, 'telemetry_evidence_unavailable'),
])
def test_bound_evidence_is_required(field, value, reason):
    candidate = worker('alpha')
    result, = recommend_android_workers(PAIRING, [
        replace(candidate, telemetry=replace(candidate.telemetry, **{field:value}))
    ], now_ms=NOW)
    assert result.status == ('unavailable' if field == 'credential_active' and value is False else 'unknown')
    assert result.rank is None and result.resource_sample_id is None
    assert reason in result.reasons


def test_legacy_unbound_dict_cannot_recommend_and_expiry_caps_validity():
    candidate = worker('alpha')
    result, = recommend_android_workers(PAIRING, [
        replace(candidate, telemetry=candidate.telemetry.snapshot)], now_ms=NOW)
    assert result.status == 'unknown'
    result, = recommend_android_workers(PAIRING, [
        replace(candidate, telemetry=replace(candidate.telemetry, credential_expires_at_ms=NOW+1234))
    ], now_ms=NOW)
    assert result.status == 'recommended' and result.valid_until_ms == NOW+1234


@pytest.fixture
def store_fixture(tmp_path):
    now = [1_780_000_000.0]
    clock = lambda: now[0]
    path = tmp_path / 'arena.sqlite3'
    tokens = WorkerTokenStore(path, clock=clock)
    token = tokens.issue('android_test_01', ttl_seconds=60)
    store = WorkerTelemetryStore(path, clock=clock)
    store.ensure_schema()
    return path, tokens, token, store, now


def read_evidence(path, ms, worker_id='android_test_01', *, row_factory=None):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.row_factory = row_factory
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        result = read_recommendation_telemetry(db, worker_id, now_ms=ms)
        assert db.row_factory is row_factory and db.total_changes == 0
        return result


def real_rec(evidence, ms):
    window = DecisionWindow(ms, ms+90_000)
    pairing = replace(PAIRING, queue_window=window, admission_window=window)
    candidate = replace(worker(evidence.worker_id), telemetry=evidence, coordinator_window=window)
    return recommend_android_workers(pairing, [candidate], now_ms=ms)[0]


def fill(store, token, epoch, ms):
    worker_id = 'android_test_01'
    store.record(TelemetryReport(1, worker_id, epoch, 'profile', 1, '1'*32, ms,
        {'declared': {}, 'detected': {'process_logical_processors': 4}}), token)
    report = TelemetryReport(1, worker_id, epoch, 'resources', 1, '2'*32, ms,
        {'system_ram_available_bytes': 200, 'app_storage_available_bytes': 200, 'active': None})
    return report, store.record(report, token)


def test_real_store_cas_rotation_and_new_epoch(store_fixture):
    path, tokens, token, store, now = store_fixture
    ms = int(now[0]*1000)
    off = read_evidence(path, ms)
    assert real_rec(off, ms).status == 'unknown'
    epoch = store.set_consent('android_test_01', token, enabled=True)['consent_epoch']
    fill(store, token, epoch, ms)
    evidence = read_evidence(path, ms)
    assert evidence == read_evidence(path, ms, row_factory=sqlite3.Row)
    assert evidence.consent_epoch == epoch and real_rec(evidence, ms).status == 'recommended'
    assert token not in repr(evidence)
    replacement = tokens.issue('android_test_01', ttl_seconds=60)
    assert real_rec(read_evidence(path, ms), ms).status == 'unknown'
    # Rotation doesn't imply idle; old data is never read for the new epoch.
    off = store.consent('android_test_01', replacement)
    assert off['enabled'] is False
    with pytest.raises(ValueError):
        store.set_consent('android_test_01', replacement, enabled=True, expected_epoch=epoch)
    fresh = store.set_consent('android_test_01', replacement, enabled=True,
                             expected_epoch=off['consent_epoch'])['consent_epoch']
    assert fresh != epoch
    new = read_evidence(path, ms)
    assert new.consent_epoch == fresh and new.snapshot['resources'] is None and new.snapshot['profile'] is None
    assert real_rec(new, ms).status == 'unknown'
    # Previously read evidence cannot be reused in a later evaluation.
    assert real_rec(evidence, ms+1).status == 'unknown'
    fill(store, replacement, fresh, ms)
    assert real_rec(read_evidence(path, ms), ms).status == 'recommended'
    store.set_consent('android_test_01', replacement, enabled=False, expected_epoch=fresh)
    assert real_rec(read_evidence(path, ms), ms).status == 'unknown'


def test_real_store_retry_uses_original_observation_and_receipt(store_fixture):
    path, _, token, store, now = store_fixture
    ms = int(now[0]*1000)
    epoch = store.set_consent('android_test_01', token, enabled=True)['consent_epoch']
    report, receipt = fill(store, token, epoch, ms)
    now[0] += 15.001
    assert store.record(report, token) == receipt
    current = int(now[0]*1000)
    assert current == ms + 15_001
    evidence = read_evidence(path, current)
    assert evidence.snapshot['resources']['received_at_ms'] == ms
    assert evidence.snapshot['resources']['fresh'] is True  # global WWW 60 s
    assert real_rec(evidence, current).status == 'unknown'
    assert store.aggregate_history('android_test_01')[0]['counters']['system_ram_available_bytes']['count'] == 1


@pytest.mark.parametrize('revoke',[False,True])
def test_credential_expiry_or_revocation_denies_even_current_measurements(store_fixture,revoke):
    path, tokens, token, store, now = store_fixture
    if not revoke:
        now[0] += 59
    ms = int(now[0]*1000)
    epoch = store.set_consent('android_test_01', token, enabled=True)['consent_epoch']
    fill(store,token,epoch,ms)
    evidence = read_evidence(path,ms)
    result = real_rec(evidence,ms)
    assert result.status == 'recommended'
    if revoke:
        tokens.revoke('android_test_01')
    else:
        assert result.valid_until_ms == ms+1000
        now[0] += 1
    current=int(now[0]*1000)
    evidence=read_evidence(path,current)
    assert evidence.credential_active is False and evidence.snapshot is None
    result=real_rec(evidence,current)
    assert result.status == 'unavailable' and 'credential_inactive' in result.reasons


def test_missing_schema_and_transaction_precondition(tmp_path):
    with closing(sqlite3.connect(tmp_path/'empty.sqlite3')) as db:
        with pytest.raises(ValueError,match='transaction'):
            read_recommendation_telemetry(db,'android_test_01',now_ms=NOW)
        db.execute('BEGIN')
        evidence=read_recommendation_telemetry(db,'android_test_01',now_ms=NOW)
        assert real_rec(evidence,NOW).status=='unknown'
        assert db.execute('SELECT name FROM sqlite_schema').fetchall()==[]
        assert db.total_changes==0


def test_new_evaluation_reads_new_epoch_even_with_same_clock_and_concurrent_writer(store_fixture):
    path,tokens,token,store,now=store_fixture
    ms=int(now[0]*1000)
    epoch=store.set_consent('android_test_01',token,enabled=True)['consent_epoch']
    fill(store,token,epoch,ms)
    with closing(sqlite3.connect(path)) as setup:
        setup.execute('PRAGMA journal_mode=WAL')
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        before=read_recommendation_telemetry(db,'android_test_01',now_ms=ms)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(tokens.issue,'android_test_01').result(timeout=5)
        assert read_recommendation_telemetry(db,'android_test_01',now_ms=ms)==before
        assert db.total_changes==0
    after=read_evidence(path,ms)
    assert after.consent_epoch is None and real_rec(after,ms).status=='unknown'
