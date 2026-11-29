"""Coordinator-side verification of independently observed terminal cleanup.

The observer is outside the Worker trust boundary. Its key must be provisioned
out of band, scoped to a single Worker, and never shared with Worker software.
This module authenticates the observer's evidence; it does not remotely measure
Android processes or files. No Worker HTTP route may invoke this adapter.
"""
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass, field

_DOMAIN = b'arena-resource-cleanup-v1\x00'
_HEX = re.compile(r'[a-f0-9]{64}\Z')
_MAX_AGE_SECONDS = 60


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


@dataclass(frozen=True)
class TrustedCleanupObserver:
    observer_id: str
    worker_id: str
    key: bytes = field(repr=False)

    def __post_init__(self):
        if (not isinstance(self.observer_id, str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{8,96}', self.observer_id)
                or not isinstance(self.worker_id, str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{8,96}', self.worker_id)
                or type(self.key) is not bytes or len(self.key) != 32):
            raise ValueError('Invalid independent observer configuration')

    def verify(self, envelope, binding, *, clock=time.time):
        if (not isinstance(envelope, dict) or set(envelope) != {'evidence', 'signature'}
                or not isinstance(envelope['signature'], str)
                or not _HEX.fullmatch(envelope['signature'])):
            raise ValueError('Invalid signed cleanup envelope')
        evidence = envelope['evidence']
        if not isinstance(evidence, dict) or set(evidence) != {
            'observer_id', 'observation_id', 'observed_at_ms', 'binding',
            'joined', 'partial_absent', 'terminal_fenced', 'observation_digest',
        }:
            raise ValueError('Invalid signed cleanup evidence')
        try:
            expected = hmac.new(self.key, _DOMAIN + _canonical(evidence), hashlib.sha256).hexdigest()
        except (ValueError, TypeError) as exc:
            raise ValueError('Invalid cleanup evidence encoding') from exc
        if not hmac.compare_digest(expected, envelope['signature']):
            raise ValueError('Independent observer signature mismatch')
        if (evidence['observer_id'] != self.observer_id or binding.get('worker_id') != self.worker_id
                or _canonical(evidence['binding']) != _canonical(binding)):
            raise ValueError('Independent observation binding mismatch')
        for field in ('observation_id', 'observation_digest'):
            if not isinstance(evidence[field], str) or not _HEX.fullmatch(evidence[field]):
                raise ValueError('Invalid observation identity')
        observed_ms = evidence['observed_at_ms']
        now_ms = int(clock() * 1000)
        if (type(observed_ms) is not int
                or not int(binding['created_at'] * 1000) <= observed_ms <= now_ms
                or now_ms - observed_ms > _MAX_AGE_SECONDS * 1000):
            raise ValueError('Independent observation stale or not yet valid')
        if any(evidence[field] is not True for field in ('joined', 'partial_absent', 'terminal_fenced')):
            raise ValueError('Independent terminal cleanup not verified')
        return {field: evidence[field] for field in (
            'observation_id', 'binding', 'joined', 'partial_absent', 'terminal_fenced',
        )}

    def record(self, reservations, worker_id, reservation_id, envelope):
        """Verify against the transaction's actual reservation and persist once."""
        if worker_id != self.worker_id:
            raise ValueError('Observer not authorized for Worker')
        return reservations.record_verified_cleanup(
            worker_id, reservation_id,
            observe_cleanup=lambda _db, binding: self.verify(
                envelope, binding, clock=reservations.clock,
            ),
        )
