"""Admin-only HTTP adapter for creating a NEW Worker credential (#691, inactive).

Reached only from the RBAC V2 gate (``web_panel_backend``), so it is
unreachable while no V2 authority is injected, and it additionally needs the
explicit ``ARENA_WORKER_CREDENTIAL_ADMIN=1`` switch. It authorizes nothing by
itself: the caller has already established an ADMIN principal with exact
Origin and CSRF; this module adds the step-up password check, a strict parser
and the single ``WorkerTokenStore.create_new`` mutation. REVOKE stays
absent; ROTATE (new token for an existing id) has its own switch ARENA_WORKER_CREDENTIAL_ROTATE. Responses are no-store, never echo request data and
carry the token only in the one committed response.
"""
import os
import re

from remote_worker_http_validation import WorkerRequestError, read_worker_json
from remote_worker_tokens import WorkerCredentialRefused, WorkerTokenStore

CREATE_PATH = '/api/admin/worker-credentials/create'
OPERATION_PATH = '/api/admin/worker-credentials/operation'
ROTATE_PATH = '/api/admin/worker-credentials/rotate'
ENV_SWITCH = 'ARENA_WORKER_CREDENTIAL_ADMIN'
ROTATE_ENV_SWITCH = 'ARENA_WORKER_CREDENTIAL_ROTATE'
_FIELDS = frozenset(('operation_id', 'worker_id', 'ttl_seconds', 'confirm_worker_id', 'step_up_password'))
_OPERATION = re.compile(r'[0-9a-f]{32}\Z')
_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')
MIN_TTL, MAX_TTL = 60, 90 * 86400
_STATUS = {'invalid': 400, 'unauthorized': 401, 'identity_exists': 409, 'operation_conflict': 409,
           'unavailable': 503}
_ROTATE_STATUS = {'invalid': 400, 'unknown_worker': 404, 'operation_conflict': 409, 'unavailable': 503}


def enabled():
    return os.environ.get(ENV_SWITCH) == '1'


def rotate_enabled():
    return enabled() and os.environ.get(ROTATE_ENV_SWITCH) == '1'


def _refuse(handler, status, reason):
    # Closed vocabulary only: nothing from the request or an exception.
    handler.send_json({'error': reason, 'reason_code': reason}, status)


def handle_create(handler, path, authority, principal_minimum, db_path, *, cookie, csrf, origin, peer):
    """POST create. ``peer`` is the already-derived rate-limit key."""
    if not enabled():
        return _refuse(handler, 503, 'disabled')
    try:
        payload = read_worker_json(handler, CREATE_PATH)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    if set(payload) != _FIELDS:
        return _refuse(handler, 400, 'invalid')
    operation_id, worker_id = payload['operation_id'], payload['worker_id']
    ttl, confirm, password = payload['ttl_seconds'], payload['confirm_worker_id'], payload['step_up_password']
    if (not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id)
            or not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id) or confirm != worker_id
            or type(ttl) is not int or not MIN_TTL <= ttl <= MAX_TTL or not isinstance(password, str)
            or not 1 <= len(password) <= 1024):
        return _refuse(handler, 400, 'invalid')
    # Step-up only after cheap structural validation, before any store access.
    principal = authority.step_up(cookie, csrf, origin, password, peer, principal_minimum)
    if principal is None:
        return _refuse(handler, 401, 'unauthorized')
    try:
        receipt = WorkerTokenStore(db_path).create_new(
            worker_id, ttl_seconds=ttl, operation_id=operation_id, actor=principal.username)
    except WorkerCredentialRefused as exc:
        return _refuse(handler, _STATUS.get(exc.reason_code, 503), exc.reason_code
                       if exc.reason_code in _STATUS else 'unavailable')
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    body = {'committed': True, 'operation_id': receipt.operation_id, 'worker_id': receipt.worker_id,
            'expires_at': receipt.expires_at, 'credential_revision': receipt.credential_revision,
            'replayed': receipt.replayed}
    if not receipt.replayed:
        body['token'] = receipt.token
    handler.send_json(body, 201 if not receipt.replayed else 200)


def handle_rotate(handler, authority, principal_minimum, db_path, *, cookie, csrf, origin, peer):
    """POST rotate: a NEW token for an EXISTING worker_id; the old token stops working at once."""
    if not rotate_enabled():
        return _refuse(handler, 503, 'disabled')
    try:
        payload = read_worker_json(handler, ROTATE_PATH)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    if set(payload) != _FIELDS:
        return _refuse(handler, 400, 'invalid')
    operation_id, worker_id = payload['operation_id'], payload['worker_id']
    ttl, confirm, password = payload['ttl_seconds'], payload['confirm_worker_id'], payload['step_up_password']
    if (not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id)
            or not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id) or confirm != worker_id
            or type(ttl) is not int or not MIN_TTL <= ttl <= MAX_TTL or not isinstance(password, str)
            or not 1 <= len(password) <= 1024):
        return _refuse(handler, 400, 'invalid')
    principal = authority.step_up(cookie, csrf, origin, password, peer, principal_minimum)
    if principal is None:
        return _refuse(handler, 401, 'unauthorized')
    try:
        receipt = WorkerTokenStore(db_path).rotate(
            worker_id, ttl_seconds=ttl, operation_id=operation_id, actor=principal.username)
    except WorkerCredentialRefused as exc:
        return _refuse(handler, _ROTATE_STATUS.get(exc.reason_code, 503), exc.reason_code
                       if exc.reason_code in _ROTATE_STATUS else 'unavailable')
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    body = {'committed': True, 'operation_id': receipt.operation_id, 'worker_id': receipt.worker_id,
            'expires_at': receipt.expires_at, 'credential_revision': receipt.credential_revision,
            'replayed': receipt.replayed}
    if not receipt.replayed:
        body['token'] = receipt.token
    handler.send_json(body, 201 if not receipt.replayed else 200)


def handle_operation(handler, db_path, raw_path):
    """GET operation status: one exact operation_id, historical receipt only."""
    if not enabled():
        return _refuse(handler, 503, 'disabled')
    prefix = OPERATION_PATH + '?operation_id='
    if not raw_path.startswith(prefix) or not _OPERATION.fullmatch(raw_path[len(prefix):]):
        return _refuse(handler, 400, 'invalid')
    try:
        row = WorkerTokenStore(db_path).read_operation(raw_path[len(prefix):])
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    if row is None:
        return _refuse(handler, 404, 'operation_unknown')
    handler.send_json({k: row[k] for k in ('operation_id', 'action', 'worker_id', 'created_at', 'outcome',
                                           'expires_at', 'credential_revision')}, 200)
