"""Admin-only "allow update now" for one idle phone Worker (#473 physical test).

A phone receives no jobs while remote dispatch is off, so the coordinator
never observes a just-finished job and ``update-safety`` stays ``unknown``:
the in-app APK installer then always refuses. This adapter lets an ADMIN
attest, with a step-up password, that the Worker is idle right now. It only
writes the same fresh ``idle_confirmed`` row that a committed terminal result
writes (valid 30 seconds); ``update-safety``, the atomic ``update-reserve``
transaction, APK signature checks and Android's own consent still decide.

Reached only from the RBAC V2 gate (exact Origin, CSRF, ADMIN) and only with
``ARENA_WORKER_UPDATE_WINDOW_ADMIN=1``. Closed reason vocabulary; responses
never echo the password or exception text.
"""
import os
import re

from remote_worker_http_validation import WorkerRequestError, read_worker_json

OPEN_PATH = '/api/admin/worker-update-window/open'
ENV_SWITCH = 'ARENA_WORKER_UPDATE_WINDOW_ADMIN'
WINDOW_SECONDS = 30
_FIELDS = frozenset(('worker_id', 'confirm_worker_id', 'step_up_password'))
_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')


def enabled():
    return os.environ.get(ENV_SWITCH) == '1'


def _refuse(handler, status, reason):
    handler.send_json({'error': reason, 'reason_code': reason}, status)


def handle_open(handler, authority, principal_minimum, db_path, *, cookie, csrf, origin, peer,
                registry_factory=None):
    """POST open. ``peer`` is the already-derived rate-limit key."""
    if not enabled():
        return _refuse(handler, 503, 'disabled')
    try:
        payload = read_worker_json(handler, OPEN_PATH)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    if set(payload) != _FIELDS:
        return _refuse(handler, 400, 'invalid')
    worker_id, confirm, password = payload['worker_id'], payload['confirm_worker_id'], payload['step_up_password']
    if (not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id) or confirm != worker_id
            or not isinstance(password, str) or not 1 <= len(password) <= 1024):
        return _refuse(handler, 400, 'invalid')
    principal = authority.step_up(cookie, csrf, origin, password, peer, principal_minimum)
    if principal is None:
        return _refuse(handler, 401, 'unauthorized')
    if registry_factory is None:
        from remote_worker_job_registry import WorkerJobRegistry as registry_factory
    try:
        opened_at = registry_factory(db_path).attest_idle_for_update(worker_id, operator_confirmed=True)
    except ValueError:
        # Busy, unknown credential or outstanding state: one closed reason.
        return _refuse(handler, 409, 'not_idle')
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    handler.send_json({'opened': True, 'worker_id': worker_id,
                       'expires_at': int(opened_at) + WINDOW_SECONDS,
                       'window_seconds': WINDOW_SECONDS, 'install_allowed': False}, 200)
