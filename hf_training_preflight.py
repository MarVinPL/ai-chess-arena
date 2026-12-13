"""#616 C1B: documented HF quota response adapter, fixture transport ONLY.

No socket/client, credentials, live authority, cost proof, or dispatch. Parsed
wire data is unverified; even a successful mock read is never a QuotaSnapshot
or an AdmissionPermit. The #451 coordinator owns durable generations and time.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
from threading import Lock
from typing import Protocol

from training_backend import Backend, BackendScope, MAX_AGE_SECONDS

SCHEMA = 1
MAX_BYTES = 16_384
MAX_NUMBER = 2**53 - 1
OPENAPI_SHA256 = "fd0dc93c53c53f13f75fa4e829e0c523f1df4ac55f7efd2b5cf9a9e1eab16820"
QUOTA_SCHEMA_SHA256 = "1c29ec035e08ab29580b10b0a989574870f63ed5f465d8e7baf8e218c325dd80"


class ReadError(ValueError):
    """Only fixed error codes, never raw payloads or transport exceptions."""


@dataclass(frozen=True)
class GetQuotaRequest:
    method: str = "GET"
    url: str = "https://huggingface.co/api/spaces/zero-gpu/quota"
    timeout_seconds: int = 10
    max_response_bytes: int = MAX_BYTES
    allow_redirects: bool = False
    allow_cache: bool = False


_REQUEST = GetQuotaRequest()


@dataclass(frozen=True)
class FixtureHttpResponse:
    status: int
    body: bytes


class FixtureTransport(Protocol):
    def __call__(self, request: GetQuotaRequest) -> FixtureHttpResponse: ...


@dataclass(frozen=True)
class UnverifiedQuota:
    """Normalized wire data, NOT authenticated, scoped or admissible evidence."""
    base_gpu_seconds: int
    remaining_gpu_seconds: int
    time_resets_at: int | None
    overquota_used_seconds: int
    runs_used: int
    runs_limit: int
    runs_remaining: int
    runs_resets_at: int | None
    schema: int = SCHEMA

    @property
    def live_allowed(self):
        return False


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReadError("DUPLICATE_FIELD")
        result[key] = value
    return result


def _constant(_):
    raise ReadError("INVALID_NUMBER")


def _number(value):
    if (type(value) not in (int, Decimal) or
        (type(value) is Decimal and not value.is_finite()) or
        not 0 <= value <= MAX_NUMBER):
        raise ReadError("INVALID_NUMBER")
    return value


def _count(value):
    value = _number(value)
    count = int(value)
    if count != value:
        raise ReadError("FRACTIONAL_RUN_COUNT")
    return count


def _reset(value):
    if value is None:
        return None
    # OpenAPI specifies UTC ISO 8601. Floor subsecond precision conservatively;
    # reject offsets/invalid calendars instead of guessing an instant.
    if type(value) is not str or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z", value
    ):
        raise ReadError("INVALID_RESET")
    try:
        dt = datetime.fromisoformat(value[:19]).replace(tzinfo=timezone.utc)
        epoch = dt - datetime(1970, 1, 1, tzinfo=timezone.utc)
        seconds = epoch.days * 86400 + epoch.seconds
    except (ValueError, OverflowError):
        raise ReadError("INVALID_RESET") from None
    if not 0 <= seconds <= MAX_NUMBER:
        raise ReadError("INVALID_RESET")
    return seconds


def normalize_quota(body: bytes) -> UnverifiedQuota:
    """Strict documented subset. Optional API fields are required by #450."""
    if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
        raise ReadError("RESPONSE_SIZE")
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_float=Decimal, parse_constant=_constant)
    except ReadError:
        raise
    except (ValueError, ArithmeticError, RecursionError):
        raise ReadError("INVALID_JSON") from None
    if type(data) is not dict or set(data) != {
        "base", "current", "resetsAt", "overquotaUsed", "runs"
    }:
        raise ReadError("QUOTA_SCHEMA")
    runs = data["runs"]
    if type(runs) is not dict or set(runs) != {"used", "limit", "remaining", "resetsAt"}:
        raise ReadError("RUNS_SCHEMA")
    base, current, over = (_number(data[k]) for k in ("base", "current", "overquotaUsed"))
    used, limit, remaining = (_count(runs[k]) for k in ("used", "limit", "remaining"))
    if current > base or used + remaining != limit:
        raise ReadError("QUOTA_INCONSISTENT")
    # Never round available seconds upwards or hide positive overquota.
    over_floor = int(over)
    return UnverifiedQuota(int(base), int(current), _reset(data["resetsAt"]),
                           over_floor + (over != over_floor), used, limit, remaining,
                           _reset(runs["resetsAt"]))


@dataclass(frozen=True)
class FixtureReadOutcome:
    scope: BackendScope
    generation: int
    observed_at: int | None
    quota: UnverifiedQuota | None
    reason: str
    schema: int = SCHEMA

    @property
    def evidence_origin(self):
        return "MOCK_HTTP_FIXTURE"

    @property
    def synthetic(self):
        return True

    @property
    def live_allowed(self):
        return False

    @property
    def verdict(self):
        return "HOLD"


class OfflineQuotaReader:
    """Sequential mock observations only, never production authority.

    Scope is local request context, not a server-proven Space/identity binding.
    Account quota is shared across scopes; each authorized attempt supersedes
    the previous observation. A failed read advances the boundary using only
    the monotonic fixture clock. No cached old result can become admission.
    """

    def __init__(self, transport: FixtureTransport, clock, *, observer_authority, scopes):
        if (not callable(transport) or not callable(clock) or observer_authority is None
            or type(scopes) is not tuple or not scopes
            or any(type(s) is not BackendScope or not s.valid()
                   or s.backend is not Backend.ZEROGPU for s in scopes)):
            raise ReadError("INVALID_READER")
        self._transport, self._clock = transport, clock
        self._authority, self._scopes = observer_authority, frozenset(scopes)
        self._lock = Lock()
        self._clock_seen = {}
        self._watermark = {}
        self._failed = {}
        self._generation = {}
        self._latest = {}

    def _authorize(self, scope, authority):
        if (authority is not self._authority or type(scope) is not BackendScope
            or not scope.valid() or scope not in self._scopes):
            raise ReadError("UNAUTHORIZED_OBSERVATION")

    def _tick(self, account):
        try:
            now = self._clock()
        except Exception:
            raise ReadError("CLOCK_INVALID") from None
        if type(now) is not int or not 0 <= now <= MAX_NUMBER:
            raise ReadError("CLOCK_INVALID")
        if now < self._clock_seen.get(account, -1):
            raise ReadError("CLOCK_REGRESSION")
        self._clock_seen[account] = now
        return now

    def _mark_failed(self, account):
        self._latest.pop(account, None)
        self._failed[account] = max(self._failed.get(account, -1),
                                    self._clock_seen.get(account, -1))

    @staticmethod
    def _check_age(quota, started, now):
        if not 0 <= now - started <= MAX_AGE_SECONDS:
            raise ReadError("OBSERVATION_STALE")
        if any(t is not None and t <= now for t in (quota.time_resets_at, quota.runs_resets_at)):
            raise ReadError("RESET_BOUNDARY")

    def read(self, scope, *, authority):
        self._authorize(scope, authority)
        account = scope.account_ref
        with self._lock:
            generation = self._generation.get(account, 0) + 1
            self._generation[account] = generation
            self._latest.pop(account, None)
            try:
                started = self._tick(account)
                if started <= max(self._watermark.get(account, -1), self._failed.get(account, -1)):
                    raise ReadError("OBSERVATION_INVALID_OR_REPLAY")
                try:
                    response = self._transport(_REQUEST)
                except Exception:
                    raise ReadError("TRANSPORT_FAILED") from None
                if type(response) is not FixtureHttpResponse or type(response.status) is not int:
                    raise ReadError("TRANSPORT_INVALID")
                if response.status != 200:
                    raise ReadError("HTTP_STATUS")
                quota = normalize_quota(response.body)
                ended = self._tick(account)
                if ended - started > _REQUEST.timeout_seconds:
                    raise ReadError("READ_TIMEOUT")
                self._check_age(quota, started, ended)
                reason = ("OVERQUOTA" if quota.overquota_used_seconds else
                          "TIME_EXHAUSTED" if quota.remaining_gpu_seconds == 0 else
                          "RUNS_EXHAUSTED" if quota.runs_remaining == 0 else
                          "UNVERIFIED_OBSERVATION")
                outcome = FixtureReadOutcome(scope, generation, started, quota, reason)
                self._watermark[account] = started
                self._latest[account] = outcome
                return outcome
            except ReadError as exc:
                # A failed completion (including timeout/parse failure) is the
                # boundary, not the earlier request start. Never lower it.
                try:
                    self._tick(account)
                except ReadError:
                    pass
                self._mark_failed(account)
                return FixtureReadOutcome(scope, generation, None, None, str(exc))

    def current(self, scope, *, authority):
        self._authorize(scope, authority)
        account = scope.account_ref
        with self._lock:
            outcome = self._latest.get(account)
            if outcome is None or outcome.scope != scope:
                return None
            try:
                self._check_age(outcome.quota, outcome.observed_at, self._tick(account))
            except ReadError:
                self._mark_failed(account)
                return None
            return outcome
