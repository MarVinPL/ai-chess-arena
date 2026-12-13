"""Offline #586 shared-pool review with fabricated mount and reservation facts."""
from copy import deepcopy
from dataclasses import fields, replace
import json
import subprocess

import pytest

from tools import light_anchor_wire as w
from tools import light_anchor_wire_review as wire_review
from tools import light_development_contract as c
from tools import light_development_evidence as v
from tools import light_development_lifecycle as l
from test_light_anchor_wire import ROOT, KEYS, Transaction, canonical, digest
from test_light_anchor_wire_v2 import active_transaction, ordinary_begin, env, raw_req
from test_light_development_contract import fixture
from test_light_development_evidence import OWNER, OBSERVER, build, review
from test_light_development_lifecycle import HOST, Fixture, committed, held

ROOT_FLOOR = 10_000_000_000
POOL = c.PoolIdentity(HOST.mount, 2**63 + 13, 4096)
RESERVATION = c.PoolReservation("1" * 64, 4096, 8, 0, 0, None)


def convert(cls, base, **updates):
    return cls(**({f.name: getattr(base, f.name) for f in fields(base)} | updates))


def expected_pool(expected):
    return convert(c.SharedPoolExpected, expected, shared_pool=POOL, reservation_sha256="2" * 64,
                   data=replace(expected.data, device=expected.root.device,
                                uuid=expected.root.uuid, fs_root=c.SHARED_DATA_SOURCE),
                   sdk=replace(expected.sdk, device=expected.root.device),
                   rustup=replace(expected.rustup, device=expected.root.device),
                   executable=replace(expected.executable, device=expected.root.device))


def pool_snapshot(expected, snapshot, remaining_bytes=ROOT_FLOOR, remaining_inodes=350_000):
    mounts = c.PoolMountSample(POOL, c.SHARED_DATA_SOURCE, expected.root.mount_id, POOL.source_inode, True)
    return convert(c.SharedPoolSnapshot, snapshot,
                   data=expected.data, sdk=expected.sdk, rustup=expected.rustup, executable=expected.executable,
                   root_free_bytes=remaining_bytes + expected.root_growth_bytes
                   + expected.data_growth_bytes + RESERVATION.reserved_bytes,
                   root_free_inodes=remaining_inodes + expected.root_growth_inodes
                   + expected.data_growth_inodes + RESERVATION.reserved_inodes,
                   data_free_bytes=0, data_free_inodes=0, mounts_before=mounts, mounts_after=mounts,
                   root_after=expected.root, data_after=expected.data, reservations=(RESERVATION,),
                   reservations_observed_ns=snapshot.observed_ns, reservation_account_verified=True)


@pytest.mark.parametrize(("remaining", "reasons"), [
    (ROOT_FLOOR - 1, ("root-reserve",)),
    (ROOT_FLOOR, ()),
    (ROOT_FLOOR + 1, ()),
    (6 * c.GIB, ("root-reserve",)),
    (6 * c.GIB - 1, ("root-reserve", "data-reserve")),
])
def test_one_capacity_sample_and_both_byte_floors(remaining, reasons):
    plan, old_expected, old_snapshot = fixture()
    expected = expected_pool(old_expected)
    snap = pool_snapshot(expected, old_snapshot, remaining_bytes=remaining)
    result = c.review_preflight(plan, expected, snap, snap.observed_ns)
    assert result.reasons == reasons
    assert not result.execution_authorized


@pytest.mark.parametrize(("remaining", "reasons"), [
    (350_001, ()), (350_000, ("data-reserve",)), (349_999, ("root-reserve", "data-reserve")),
])
def test_aggregate_inode_debits_and_stricter_floor(remaining, reasons):
    plan, old_expected, old_snapshot = fixture()
    expected = replace(expected_pool(old_expected), data_inode_floor=350_001)
    snap = pool_snapshot(expected, old_snapshot, remaining_inodes=remaining)
    assert c.review_preflight(plan, expected, snap, snap.observed_ns).reasons == reasons


@pytest.mark.parametrize("mutate", [
    lambda s: replace(s, data_free_bytes=s.root_free_bytes),
    lambda s: replace(s, data_free_inodes=s.root_free_inodes),
    lambda s: replace(s, reservations_observed_ns=s.observed_ns-1),
    lambda s: replace(s, reservation_account_verified=False),
    lambda s: replace(s, reservations=None),
    lambda s: replace(s, reservations=(RESERVATION, RESERVATION)),
    lambda s: replace(s, reservations=(replace(RESERVATION, reservation_sha256="2"*64),)),
    lambda s: replace(s, reservations=(replace(RESERVATION, materialized_bytes=1),)),
    lambda s: replace(s, reservations=(replace(RESERVATION, materialized_bytes=4097,
                                               materialization_sha256="3"*64),)),
    lambda s: replace(s, reservations=tuple(
        replace(RESERVATION, reservation_sha256=k*64, materialized_bytes=1,
                materialization_sha256="3"*64) for k in ("1", "4"))),
])
def test_invalid_reservation_account_or_duplicate_capacity(mutate):
    plan, old_expected, old_snapshot = fixture()
    expected = expected_pool(old_expected)
    snap = pool_snapshot(expected, old_snapshot)
    result = c.review_preflight(plan, expected, mutate(snap), snap.observed_ns)
    assert result.reasons == ("shared-pool-accounting",)


def test_separately_attested_materialization_is_counted_once():
    plan, old_expected, old_snapshot = fixture()
    expected = expected_pool(old_expected)
    snap = pool_snapshot(expected, old_snapshot)
    row = replace(RESERVATION, materialized_bytes=64, materialized_inodes=2,
                  materialization_sha256="3"*64)
    snap = replace(snap, root_free_bytes=snap.root_free_bytes-64,
                   root_free_inodes=snap.root_free_inodes-2)
    assert c.review_preflight(plan, expected, snap, snap.observed_ns).reasons == (
        "root-reserve", "data-reserve",
    )
    credited = replace(snap, reservations=(row,))
    assert c.review_preflight(plan, expected, credited, snap.observed_ns).source_checks_pass


@pytest.mark.parametrize("mutate", [
    lambda s: replace(s, mounts_before=replace(s.mounts_before, source_path="/srv/other")),
    lambda s: replace(s, mounts_before=replace(s.mounts_before, source_mount_id=s.data.mount_id)),
    lambda s: replace(s, mounts_before=replace(s.mounts_before, bind_inode=99)),
    lambda s: replace(s, mounts_before=replace(s.mounts_before, ancestry_verified=False)),
    lambda s: replace(s, mounts_after=replace(s.mounts_after,
        identity=replace(s.mounts_after.identity, mount_namespace=99))),
    lambda s: replace(s, mounts_after=replace(s.mounts_after,
        identity=replace(s.mounts_after.identity, filesystem_id=99))),
    lambda s: replace(s, data_after=replace(s.data_after, mount_id=s.root.mount_id)),
    lambda s: replace(s, data_after=replace(s.data_after, fs_root="/")),
    lambda s: replace(s, data_after=replace(s.data_after, device=(8, 17))),
    lambda s: replace(s, data_after=replace(s.data_after, host_rw=False)),
])
def test_exact_bind_and_stable_mounts(mutate):
    plan, old_expected, old_snapshot = fixture()
    expected = expected_pool(old_expected)
    snap = pool_snapshot(expected, old_snapshot)
    assert c.review_preflight(plan, expected, mutate(snap), snap.observed_ns).reasons == ("mount-identity",)


def pool_pins(pins):
    expected = expected_pool(pins.expected)
    entries = []
    for entry in pins.inputs:
        identity = entry.identity
        if identity.mount_id == expected.data.mount_id:
            inode = POOL.source_inode if identity.path == "/data" else identity.inode
            identity = replace(identity, device=expected.data.device, inode=inode)
        entries.append(replace(entry, identity=identity))
    return convert(v.SharedPoolPins, pins, expected=expected, inputs=tuple(entries))


class PoolFixture(Fixture):
    def __init__(self):
        super().__init__()
        self.plan, self.pins, obs = build(edit_pins=pool_pins)
        self.o = convert(v.SharedPoolObservation, obs, preflight=pool_snapshot(self.pins.expected, obs.preflight))
        self.pin_sig = OWNER.sign(v.SHARED_POOL_PIN_DOMAIN + v._canonical(self.pins))
        self.policy = replace(self.policy, pin_sha256=l.digest(self.pins))
        self.policy_sig = OWNER.sign(l.POLICY_DOMAIN + v._canonical(self.policy))
        self.proc = replace(self.proc, executable=self.pins.expected.executable)

    def sample(self, t, tasks, output=0, **kw):
        s = super().sample(t, tasks, output, **kw)
        return convert(l.SharedPoolSample, s, host=replace(s.host, reservations_observed_ns=s.host.observed_ns))

    def event(self, kind, t, **kw):
        return convert(l.SharedPoolEvent, super().event(kind, t, **kw))

    def proposal(self, event, *, signature=None, **kw):
        if signature is None:
            signature = OBSERVER.sign(l.SHARED_POOL_EVENT_DOMAIN + v._canonical(event))
        return super().proposal(event, signature=signature, **kw)

    def observation_signature(self):
        return OBSERVER.sign(v.SHARED_POOL_OBS_DOMAIN + v._canonical(self.o))


def test_signed_review_and_full_shared_pool_lifecycle():
    f = PoolFixture()
    signature = f.observation_signature()
    assert review(f.plan, f.pins, f.o, ps=f.pin_sig, osig=signature).source_checks_pass
    assert not review(f.plan, f.pins, f.o, osig=signature).source_checks_pass
    assert not review(f.plan, f.pins, f.o, ps=f.pin_sig).source_checks_pass
    legacy = convert(v.Observation, f.o)
    assert not review(f.plan, f.pins, legacy, ps=f.pin_sig).source_checks_pass
    f.quiescent()
    f.take(f.seal())
    final = f.proposal(f.cleaned(), final=f.o, final_sig=signature)
    assert not final.reasons
    assert committed(final).active is None


def test_wrong_policy_namespace_refuses_reservation():
    f = PoolFixture()
    f.policy = replace(f.policy, host_namespaces=replace(HOST, mount=99))
    f.policy_sig = OWNER.sign(l.POLICY_DOMAIN + v._canonical(f.policy))
    result = f.reserve()
    assert result.candidate is None
    assert result.reasons == ("HOLD:invalid-pins",)


def test_bad_proof_holds_before_preparation_and_on_checkpoint():
    f = PoolFixture()
    f.j = committed(f.reserve())
    sample = f.sample(0, 0)
    bad = replace(sample, host=replace(sample.host, reservation_account_verified=False))
    held(f.proposal(f.event(l.Kind.PREFLIGHT, 0, sample=bad)))

    f = PoolFixture()
    f.start()
    event = f.checkpoint()
    host = event.sample.host
    drift = replace(event, sample=replace(event.sample, host=replace(
        host, data_after=replace(host.data_after, mount_id=444))))
    held(f.proposal(drift))
    wrong_domain = OBSERVER.sign(l.EVENT_DOMAIN + v._canonical(event))
    held(f.proposal(event, signature=wrong_domain))


def shared_request(tx, ctx, event=None, final=None):
    q, trusted = ordinary_begin(tx, ctx, event, final)
    p = q["payload"]
    p.update(operation="reserve-shared-pool" if event is None else "advance-shared-pool",
             pins=env("SharedPoolPins", tx.f.pins),
             event=None if event is None else env("SharedPoolEvent", event),
             final_observation=None if final is None else env("SharedPoolObservation", final))
    return q, trusted


def test_shared_pool_wire_reference_and_node_parity(tmp_path):
    f = PoolFixture()
    tx = Transaction(f, proposal=f.reserve())
    q, trusted = shared_request(tx, f.ctx())
    assert review_wire(q, trusted) == tx.proposal
    vectors = []

    def add(label, request, accept):
        raw = raw_req(request)
        expected = {"method": "begin", "store_id": tx.old.store_id}
        if accept:
            assert w.verify_request_v2(raw, KEYS, **expected) == request
        else:
            with pytest.raises(w.WireError):
                w.verify_request_v2(raw, KEYS, **expected)
        filename = f"{label}.json"
        (tmp_path / filename).write_bytes(raw)
        vectors.append(dict(label=label, file=filename, mode="request_v2", expected=expected,
                            body_sha256=digest(canonical(request)), accept=accept))

    add("reserve", q, True)
    mixed = deepcopy(q)
    mixed["payload"]["operation"] = "reserve"
    add("downgraded-operation", mixed, False)
    mixed = deepcopy(q)
    mixed["payload"]["pins"] = env("Pins", f.pins)
    add("legacy-pin-domain", mixed, False)
    mixed = deepcopy(q)
    mixed["payload"]["operation"] = "unknown"
    add("unknown-operation", mixed, False)

    f.j = committed(tx.proposal)
    event = f.event(l.Kind.PREFLIGHT, 0, sample=f.sample(0, 0))
    next_tx = active_transaction(f, f.proposal(event))
    q, trusted = shared_request(next_tx, f.ctx(), event)
    add("preflight", q, True)
    assert review_wire(q, trusted) == next_tx.proposal
    mixed = deepcopy(q)
    mixed["payload"]["event"] = env("Event", event)
    add("legacy-event-domain", mixed, False)

    f = PoolFixture()
    f.quiescent()
    event = f.seal()
    sealing_tx = active_transaction(f, f.proposal(event))
    q, trusted = shared_request(sealing_tx, f.ctx(t=12), event)
    add("seal", q, True)
    assert review_wire(q, trusted) == sealing_tx.proposal
    mixed = deepcopy(q)
    bad_seal = mixed["payload"]["event"]["body"]
    bad_seal["seal_signature_hex"] = "0"*128
    mixed["payload"]["event"] = env("SharedPoolEvent", bad_seal)
    add("invalid-embedded-seal-signature", mixed, False)
    f.j = committed(sealing_tx.proposal)
    event = f.cleaned()
    cleaned_tx = active_transaction(f, f.proposal(event, final=f.o, final_sig=f.observation_signature()))
    q, trusted = shared_request(cleaned_tx, f.ctx(t=14), event, f.o)
    add("final-observation", q, True)
    assert review_wire(q, trusted) == cleaned_tx.proposal
    mixed = deepcopy(q)
    mixed["payload"]["final_observation"] = env("Observation", f.o)
    add("legacy-observation-domain", mixed, False)

    (tmp_path / "index.json").write_text(json.dumps(dict(vectors=vectors, keys=KEYS)))
    result = subprocess.run(
        ["node", "--max-old-space-size=128", str(ROOT / "tests/light_anchor_wire_node.mjs"), str(tmp_path)],
        capture_output=True, text=True, timeout=60, check=True,
    )
    counts = json.loads(result.stdout)
    assert counts["accepted"] == 4 and counts["rejected"] == 6


def review_wire(q, trusted):
    return wire_review.review_begin_v2(raw_req(q), KEYS, store_id=q["store_id"], **trusted)
