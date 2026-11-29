from dataclasses import replace

import pytest

from android_model_resource_policy import (
    AndroidMemoryEstimate, AndroidModelConfiguration, AndroidOperatorLimits, assess_android_model,
)

MIB = 1024**2
NOW = 100_000
CONFIG = AndroidModelConfiguration('a' * 64, 512 * MIB, 'cpu', 2048, 4)
MEMORY = AndroidMemoryEstimate(CONFIG, 520 * MIB, 120 * MIB, 60 * MIB)
LIMITS = AndroidOperatorLimits(ram_reserve_bytes=100 * MIB, disk_reserve_bytes=64 * MIB)


def assess(*, sample=None, enabled=True, age_ms=0, memory=MEMORY, limits=LIMITS,
           configuration=CONFIG, backends=frozenset({'cpu'}), cached=None):
    observations = {
        'system_ram_available_bytes': 800 * MIB,
        'app_storage_available_bytes': 576 * MIB,
        'battery_percent': 40,
        'thermal_status': 2,
        'charging': False,
    }
    observations.update(sample or {})
    telemetry = {
        'enabled': enabled,
        'resources': {'payload': observations, 'observed_at_ms': NOW - age_ms,
                      'received_at_ms': NOW, 'fresh': True},
        'profile': {'payload': {'declared': {'vulkan_advertised': True},
                                'detected': {'process_logical_processors': 4}}},
    }
    result = assess_android_model(configuration, now_ms=NOW, telemetry=telemetry,
                                  supported_backends=backends, limits=limits,
                                  memory=memory, verified_cached_sha256=cached)
    return result.status, {item.resource: item for item in result.checks}


def test_exactly_sufficient_headroom_and_context():
    status, checks = assess(limits=replace(LIMITS, max_context_size=2048, max_threads=4))
    assert status == 'compatible'
    assert checks['ram_bytes'].required == checks['ram_bytes'].observed == 800 * MIB
    assert checks['disk_bytes'].required == checks['disk_bytes'].observed == 576 * MIB
    assert checks['ram_bytes'].evidence == 'runtime_peak_estimate_with_operator_reserve'


@pytest.mark.parametrize(('field', 'value', 'resource'), [
    ('system_ram_available_bytes', 800 * MIB - 1, 'ram_bytes'),
    ('app_storage_available_bytes', 576 * MIB - 1, 'disk_bytes'),
    ('system_ram_available_bytes', 0, 'ram_bytes'),
])
def test_real_shortfall_is_incompatible(field, value, resource):
    status, checks = assess(sample={field: value, 'swap_free_bytes': 12 * 1024**3})
    assert status == checks[resource].status == 'incompatible'


@pytest.mark.parametrize('inputs', [
    {'enabled': False},
    {'age_ms': 60_001},
    {'age_ms': 15_001, 'sample': {'active': True}},
    {'sample': {'system_ram_available_bytes': None}},
    {'sample': {'app_storage_available_bytes': True}},
    {'memory': replace(MEMORY, kv_cache_bytes=None)},
    {'memory': replace(MEMORY, configuration=replace(CONFIG, context_size=1024))},
    {'memory': replace(MEMORY, configuration=replace(CONFIG, sha256='b' * 64))},
    {'limits': replace(LIMITS, ram_reserve_bytes=None)},
    {'backends': None},
])
def test_unusable_evidence_is_unknown(inputs):
    assert assess(**inputs)[0] == 'unknown'


def test_active_and_idle_freshness_boundaries_match_telemetry():
    assert assess(age_ms=15_000, sample={'active': True})[0] == 'compatible'
    assert assess(age_ms=60_000)[0] == 'compatible'


def test_hardware_advertisement_does_not_prove_backend_support():
    vulkan = replace(CONFIG, backend='vulkan')
    assert assess(configuration=vulkan)[0] == 'incompatible'
    assert assess(configuration=vulkan, backends=None)[0] == 'unknown'


def test_only_verified_exact_cache_digest_avoids_new_artifact_allocation():
    sample = {'app_storage_available_bytes': 64 * MIB}
    assert assess(sample=sample)[0] == 'incompatible'
    assert assess(sample=sample, cached='b' * 64)[0] == 'incompatible'
    status, checks = assess(sample=sample, cached=CONFIG.sha256)
    assert status == 'compatible'
    assert checks['disk_bytes'].required == 64 * MIB


@pytest.mark.parametrize(('limit', 'value'), [
    ('max_context_size', 2047), ('max_threads', 3),
    ('max_execution_ram_bytes', 700 * MIB - 1), ('min_battery_percent', 41),
    ('max_thermal_status', 1), ('require_charging', True),
])
def test_owner_limits_cannot_be_overridden_by_free_resources(limit, value):
    assert assess(limits=replace(LIMITS, **{limit: value}))[0] == 'incompatible'


def test_conclusive_operator_rejection_even_with_missing_telemetry():
    assert assess(enabled=False, limits=replace(LIMITS, max_threads=3))[0] == 'incompatible'


def test_absent_sample_leaves_battery_thermal_and_charging_unknown():
    status, checks = assess(enabled=False, limits=replace(
        LIMITS, min_battery_percent=1, max_thermal_status=6, require_charging=True,
    ))
    assert status == 'unknown'
    assert all(checks[key].status == 'unknown' for key in ('battery_percent', 'thermal_status', 'charging'))


@pytest.mark.parametrize('limits', [
    replace(LIMITS, ram_reserve_bytes=-1), replace(LIMITS, max_threads=True),
    replace(LIMITS, max_thermal_status=7), replace(LIMITS, min_battery_percent=101),
])
def test_invalid_limit_fails_closed(limits):
    with pytest.raises(ValueError, match='operator limit'):
        assess(limits=limits)
