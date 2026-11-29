"""Read-only resource fit for an exact Android GGUF configuration."""
from dataclasses import dataclass
from typing import Literal
import re

from worker_telemetry import resource_sample_is_fresh

Fit = Literal['compatible', 'incompatible', 'unknown']
Limit = int | None
_SHA256 = re.compile(r'[a-f0-9]{64}')


@dataclass(frozen=True)
class AndroidModelConfiguration:
    sha256: str
    size_bytes: int
    backend: str
    context_size: int
    threads: int


@dataclass(frozen=True)
class AndroidMemoryEstimate:
    """Peak additional bytes above the resource sample, for this configuration."""

    configuration: AndroidModelConfiguration
    weights_bytes: Limit = None
    kv_cache_bytes: Limit = None
    runtime_overhead_bytes: Limit = None


@dataclass(frozen=True)
class AndroidOperatorLimits:
    # Zero reserve is an explicit choice; None means reserve policy is not known.
    ram_reserve_bytes: Limit = None
    disk_reserve_bytes: Limit = None
    max_execution_ram_bytes: Limit = None
    max_context_size: Limit = None
    max_threads: Limit = None
    min_battery_percent: Limit = None
    max_thermal_status: Limit = None
    require_charging: bool = False


@dataclass(frozen=True)
class FitCheck:
    resource: str
    status: Fit
    required: int | str | bool | None
    observed: int | str | bool | None
    evidence: str


@dataclass(frozen=True)
class AndroidModelFit:
    configuration: AndroidModelConfiguration
    status: Fit
    checks: tuple[FitCheck, ...]


def _nonnegative(value):
    return value if type(value) is int and value >= 0 else None


def _minimum(resource, required, observed, evidence):
    if required is None or observed is None:
        status = 'unknown'
    else:
        status = 'compatible' if observed >= required else 'incompatible'
    return FitCheck(resource, status, required, observed, evidence)


def assess_android_model(
    configuration: AndroidModelConfiguration, *, now_ms: int,
    telemetry: dict | None, limits: AndroidOperatorLimits,
    supported_backends: frozenset[str] | None,
    memory: AndroidMemoryEstimate | None = None,
    verified_cached_sha256: str | None = None,
) -> AndroidModelFit:
    """Assess projected costs using a current coordinator telemetry snapshot.

    Like the VPS runtime policy, this accounts separately for model demand
    and host reserves. Android uses supplied estimates and reserves only.
    The optional cache digest comes from verification of the exact local file.
    """
    if (not isinstance(configuration.sha256, str) or not _SHA256.fullmatch(configuration.sha256)
            or not isinstance(configuration.backend, str) or not configuration.backend.strip()
            or any(type(value) is not int or value < minimum for value, minimum in (
                (configuration.size_bytes, 4), (configuration.context_size, 1),
                (configuration.threads, 1), (now_ms, 1),
            ))):
        raise ValueError('Invalid Android model configuration or assessment time')
    for value in (limits.ram_reserve_bytes, limits.disk_reserve_bytes,
                  limits.max_execution_ram_bytes, limits.max_context_size,
                  limits.max_threads, limits.min_battery_percent, limits.max_thermal_status):
        if value is not None and _nonnegative(value) is None:
            raise ValueError('Invalid Android operator limit')
    if ((limits.min_battery_percent is not None and limits.min_battery_percent > 100)
            or (limits.max_thermal_status is not None and limits.max_thermal_status > 6)
            or type(limits.require_charging) is not bool):
        raise ValueError('Invalid Android operator limit')

    consent = telemetry if telemetry and telemetry.get('enabled') is True else {}
    sample = consent.get('resources')
    observations = sample['payload'] if resource_sample_is_fresh(sample, now_ms) else {}
    profile = (consent.get('profile') or {}).get('payload') or {}
    detected = profile.get('detected') or {}
    logical = _nonnegative(detected.get('process_logical_processors'))
    backend_known = supported_backends is not None
    checks = [
        FitCheck('backend', ('compatible' if configuration.backend in supported_backends
                             else 'incompatible') if backend_known else 'unknown',
                 configuration.backend, configuration.backend if backend_known
                 and configuration.backend in supported_backends else None,
                 'runtime_backend_support'),
        _minimum('logical_processors', configuration.threads, logical, 'detected_hardware'),
    ]
    estimate = None
    if memory is not None and memory.configuration == configuration:
        components = tuple(map(_nonnegative, (
            memory.weights_bytes, memory.kv_cache_bytes, memory.runtime_overhead_bytes,
        )))
        if None not in components and components[0] > 0:
            estimate = sum(components)
    ram_required = (estimate + limits.ram_reserve_bytes
                    if estimate is not None and limits.ram_reserve_bytes is not None else None)
    checks.append(_minimum('ram_bytes', ram_required,
                           _nonnegative(observations.get('system_ram_available_bytes')),
                           'runtime_peak_estimate_with_operator_reserve'))
    cached = verified_cached_sha256 == configuration.sha256
    disk_required = (limits.disk_reserve_bytes + (0 if cached else configuration.size_bytes)
                     if limits.disk_reserve_bytes is not None else None)
    checks.append(_minimum('disk_bytes', disk_required,
                           _nonnegative(observations.get('app_storage_available_bytes')),
                           'verified_cache_with_operator_reserve' if cached
                           else 'artifact_size_with_operator_reserve'))
    for resource, demand, ceiling in (
        ('execution_ram_limit_bytes', estimate, limits.max_execution_ram_bytes),
        ('context_limit', configuration.context_size, limits.max_context_size),
        ('thread_limit', configuration.threads, limits.max_threads),
    ):
        if ceiling is not None:
            checks.append(_minimum(resource, demand, ceiling, 'operator_limit'))
    if limits.min_battery_percent is not None:
        checks.append(_minimum('battery_percent', limits.min_battery_percent,
                               _nonnegative(observations.get('battery_percent')), 'operator_limit'))
    if limits.max_thermal_status is not None:
        thermal = _nonnegative(observations.get('thermal_status'))
        status = ('unknown' if thermal is None else
                  'compatible' if thermal <= limits.max_thermal_status else 'incompatible')
        checks.append(FitCheck('thermal_status', status, limits.max_thermal_status,
                               thermal, 'operator_maximum'))
    if limits.require_charging:
        charging = observations.get('charging')
        status = ('compatible' if charging is True else
                  'incompatible' if charging is False else 'unknown')
        checks.append(FitCheck('charging', status, True, charging, 'operator_limit'))
    states = {check.status for check in checks}
    result = ('incompatible' if 'incompatible' in states else
              'unknown' if 'unknown' in states else 'compatible')
    return AndroidModelFit(configuration, result, tuple(checks))
