"""C1B: only isolated mock transports and wire fixtures; no HF traffic."""
from dataclasses import replace
from datetime import datetime, timezone
import json

import pytest

from hf_training_preflight import (
    FixtureHttpResponse, OfflineQuotaReader, ReadError, MAX_BYTES, MAX_NUMBER,
    UnverifiedQuota, normalize_quota,
)
from training_backend import Backend, BackendScope, QuotaSnapshot, preflight
from test_training_backend import fixtures

SCOPE = BackendScope("account", Backend.ZEROGPU, "space1")
OTHER = replace(SCOPE, resource_ref="space2")
ACCOUNT2 = replace(SCOPE, account_ref="account2")
AUTH = object()


def wire(**changes):
    data = {"base": 300, "current": 300, "resetsAt": None, "overquotaUsed": 0,
            "runs": {"used": 0, "limit": 8, "remaining": 8, "resetsAt": None}}
    data.update(changes)
    return json.dumps(data).encode()


class Mock:
    def __init__(self):
        self.now = 100
        self.response = FixtureHttpResponse(200, wire())
        self.requests = []
        self.delay = 0

    def clock(self):
        return self.now

    def transport(self, req):
        self.requests.append(req)
        self.now += self.delay
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.fixture
def env():
    m = Mock()
    return m, OfflineQuotaReader(m.transport, m.clock, observer_authority=AUTH,
                                 scopes=(SCOPE, OTHER, ACCOUNT2))


def test_historical_wire_complete_but_never_admissible(env):
    m, reader = env
    q = normalize_quota(wire())
    assert q == UnverifiedQuota(300, 300, None, 0, 0, 8, 8, None)
    a = reader.read(SCOPE, authority=AUTH)
    assert a.quota == q and a.generation == 1 and a.observed_at == 100
    assert a.synthetic and a.evidence_origin == "MOCK_HTTP_FIXTURE"
    assert a.verdict == "HOLD" and not a.live_allowed and not q.live_allowed
    assert type(q) is not QuotaSnapshot
    request, _, cost = fixtures()
    assert preflight(request, q, cost, 100).verdict == "HOLD"
    assert reader.current(SCOPE, authority=AUTH) is a
    assert len(m.requests) == 1
    req = m.requests[0]
    assert req.method == "GET" and req.url == "https://huggingface.co/api/spaces/zero-gpu/quota"
    assert not req.allow_redirects and not req.allow_cache
    assert req.timeout_seconds == 10 and req.max_response_bytes == MAX_BYTES


@pytest.mark.parametrize("key", ["base", "current", "resetsAt", "overquotaUsed", "runs"])
def test_missing_top_level_field(key):
    d = json.loads(wire()); del d[key]
    with pytest.raises(ReadError, match="^QUOTA_SCHEMA$"):
        normalize_quota(json.dumps(d).encode())


@pytest.mark.parametrize("key", ["used", "limit", "remaining", "resetsAt"])
def test_missing_runs_field(key):
    d = json.loads(wire()); del d["runs"][key]
    with pytest.raises(ReadError, match="^RUNS_SCHEMA$"):
        normalize_quota(json.dumps(d).encode())


@pytest.mark.parametrize("body,code", [
    (b"", "RESPONSE_SIZE"), (b"x" * (MAX_BYTES + 1), "RESPONSE_SIZE"),
    (b"\xff", "INVALID_JSON"), (b"{", "INVALID_JSON"),
    (b"[]", "QUOTA_SCHEMA"), (b'{"base":1,"base":2}', "DUPLICATE_FIELD"),
    (wire(base=True), "INVALID_NUMBER"), (wire(current=-1), "INVALID_NUMBER"),
    (wire(base=MAX_NUMBER+1), "INVALID_NUMBER"), (wire(base="300"), "INVALID_NUMBER"),
    (wire(overquotaUsed=None), "INVALID_NUMBER"),
    (wire(current=301), "QUOTA_INCONSISTENT"),
    (wire(runs=None), "RUNS_SCHEMA"),
    (wire(runs={"used":1,"limit":8,"remaining":8,"resetsAt":None}), "QUOTA_INCONSISTENT"),
    (wire(runs={"used":0.5,"limit":8,"remaining":7.5,"resetsAt":None}), "FRACTIONAL_RUN_COUNT"),
    (wire(runs={"used":False,"limit":8,"remaining":8,"resetsAt":None}), "INVALID_NUMBER"),
    (wire(runs={"used":0,"limit":8,"remaining":8,"resetsAt":None,"extra":1}), "RUNS_SCHEMA"),
    (wire(extra=1), "QUOTA_SCHEMA"), (wire(base=float("nan")), "INVALID_NUMBER"),
    (wire(current=float("inf")), "INVALID_NUMBER"),
    (wire(resetsAt="2026-02-29T00:00:00Z"), "INVALID_RESET"),
    (wire(resetsAt="2026-12-07T25:00:00Z"), "INVALID_RESET"),
    (wire(resetsAt="2026-12-07T12:00:00+01:00"), "INVALID_RESET"),
    (wire(resetsAt=100), "INVALID_RESET"),
    (wire(resetsAt="1969-12-31T23:59:59Z"), "INVALID_RESET"),
])
def test_strict_wire_rejection(body, code):
    with pytest.raises(ReadError, match="^"+code+"$"):
        normalize_quota(body)


def test_decimal_normalization_never_increases_budget_or_hides_overquota():
    q = normalize_quota(wire(base=300.99, current=299.999, overquotaUsed=0.00000001))
    assert (q.base_gpu_seconds, q.remaining_gpu_seconds, q.overquota_used_seconds) == (300, 299, 1)
    q = normalize_quota(wire().replace(b'"overquotaUsed": 0',b'"overquotaUsed": 1e-1000'))
    assert q.overquota_used_seconds == 1
    # Compare raw decimals before flooring.
    with pytest.raises(ReadError, match="QUOTA_INCONSISTENT"):
        normalize_quota(wire(base=300.1,current=300.2))


def test_independent_resets_floor_and_null():
    q = normalize_quota(wire(resetsAt="1970-01-01T00:02:00.999999999Z",
        runs={"used":1,"limit":8,"remaining":7,"resetsAt":"1970-01-01T00:02:01Z"}))
    assert (q.time_resets_at,q.runs_resets_at)==(120,121)
    assert normalize_quota(wire()).runs_resets_at is None


@pytest.mark.parametrize("status", [301,302,304,401,403,429,500])
def test_http_error_revokes_previous_read(env,status):
    m,r=env
    assert r.read(SCOPE,authority=AUTH).quota is not None
    m.now=101;m.response=FixtureHttpResponse(status,wire())
    a=r.read(SCOPE,authority=AUTH)
    assert a.reason=="HTTP_STATUS" and a.quota is None and a.generation==2
    assert r.current(SCOPE,authority=AUTH) is None


def test_transport_exception_is_redacted_and_failed_completion_boundary(env):
    m,r=env
    old=r.read(SCOPE,authority=AUTH)
    m.now=101;m.delay=4;m.response=RuntimeError("private-example")
    failure=r.read(SCOPE,authority=AUTH)
    assert failure.reason=="TRANSPORT_FAILED" and "private-example" not in repr(failure)
    assert r.current(SCOPE,authority=AUTH) is None and m.now==105
    m.delay=0;m.response=FixtureHttpResponse(200,wire())
    for now in (104,105):
        m.now=now
        assert r.read(SCOPE,authority=AUTH).quota is None
    m.now=106
    new=r.read(SCOPE,authority=AUTH)
    assert new.generation>old.generation and new.observed_at==106 and new.quota is not None
    assert old.verdict==new.verdict=="HOLD"


def test_same_account_supersession_and_cross_account_isolation(env):
    m,r=env
    old=r.read(SCOPE,authority=AUTH)
    second=r.read(ACCOUNT2,authority=AUTH)
    assert r.current(SCOPE,authority=AUTH) is old
    m.now=101;m.response=FixtureHttpResponse(200,wire(overquotaUsed=0.1))
    new=r.read(OTHER,authority=AUTH)
    assert new.generation==old.generation+1 and new.reason=="OVERQUOTA"
    assert r.current(SCOPE,authority=AUTH) is None
    assert r.current(OTHER,authority=AUTH) is new
    assert r.current(ACCOUNT2,authority=AUTH) is second
    assert not new.live_allowed


def test_unauthorized_cannot_revoke_or_probe(env):
    m,r=env
    old=r.read(SCOPE,authority=AUTH)
    for scope,auth in [(SCOPE,object()),(replace(SCOPE,resource_ref="unknown"),AUTH),
                       (replace(SCOPE,backend=Backend.JOBS),AUTH)]:
        with pytest.raises(ReadError,match="UNAUTHORIZED_OBSERVATION"):
            r.read(scope,authority=auth)
    assert len(m.requests)==1 and r.current(SCOPE,authority=AUTH) is old


def test_repeated_timestamp_and_invalid_clock_revoke(env):
    m,r=env
    r.read(SCOPE,authority=AUTH)
    assert r.read(SCOPE,authority=AUTH).reason=="OBSERVATION_INVALID_OR_REPLAY"
    assert r.current(SCOPE,authority=AUTH) is None
    m.now=101
    assert r.read(SCOPE,authority=AUTH).quota is not None
    m.now=True
    assert r.read(SCOPE,authority=AUTH).reason=="CLOCK_INVALID"
    m.now=100
    assert r.read(SCOPE,authority=AUTH).reason=="CLOCK_REGRESSION"
    m.now=101
    assert r.read(SCOPE,authority=AUTH).reason=="OBSERVATION_INVALID_OR_REPLAY"
    m.now=102
    assert r.read(SCOPE,authority=AUTH).quota is not None


def test_freshness_and_earliest_reset_boundary(env):
    m,r=env
    assert r.read(SCOPE,authority=AUTH).quota is not None
    m.now=130
    assert r.current(SCOPE,authority=AUTH) is not None
    m.now=131
    assert r.current(SCOPE,authority=AUTH) is None
    m.now=132
    m.response=FixtureHttpResponse(200,wire(resetsAt="1970-01-01T00:02:20Z",
        runs={"used":0,"limit":8,"remaining":8,"resetsAt":"1970-01-01T00:02:15Z"}))
    assert r.read(SCOPE,authority=AUTH).quota is not None
    m.now=135
    assert r.current(SCOPE,authority=AUTH) is None
    m.now=136
    assert r.read(SCOPE,authority=AUTH).reason=="RESET_BOUNDARY"


def test_late_response_rejected_and_no_retry(env):
    m,r=env
    m.delay=11
    a=r.read(SCOPE,authority=AUTH)
    assert a.reason=="READ_TIMEOUT" and a.quota is None
    assert len(m.requests)==1
    m.delay=0
    assert r.read(SCOPE,authority=AUTH).quota is None
    m.now+=1
    assert r.read(SCOPE,authority=AUTH).quota is not None


@pytest.mark.parametrize("body,reason",[
    (wire(current=0),"TIME_EXHAUSTED"),
    (wire(runs={"used":8,"limit":8,"remaining":0,"resetsAt":None}),"RUNS_EXHAUSTED"),
    (wire(overquotaUsed=0.01),"OVERQUOTA"),
])
def test_independent_negative_budgets_are_observed_but_hold(env,body,reason):
    m,r=env;m.response=FixtureHttpResponse(200,body)
    a=r.read(SCOPE,authority=AUTH)
    assert a.reason==reason and a.quota is not None and not a.live_allowed
