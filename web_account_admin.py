"""Admin-only accounts and roles of the web panel (#692).

Reached only from the RBAC V2 gate (session, exact Origin, CSRF, ADMIN) and only
with ``ARENA_WEB_ACCOUNT_ADMIN=1``. Every change also needs the Admin's current
password. ``ArenaAuthV2.change_account`` does the work in one transaction and
protects the ``arena`` account. Closed reason vocabulary: responses never echo a
password, a hash or an exception text.
"""
import os
import sqlite3

from arena_auth import AccountRefused, V2Unavailable, WebRole
from remote_worker_http_validation import WorkerRequestError, read_worker_json

LIST_PATH = '/api/admin/users'
ENV_SWITCH = 'ARENA_WEB_ACCOUNT_ADMIN'
_TARGET = frozenset(('account_id', 'generation', 'step_up_password'))
# path -> (action, exact body fields)
CHANGES = {
    LIST_PATH + '/create': ('create', frozenset(('username', 'role', 'password', 'step_up_password'))),
    LIST_PATH + '/role': ('role', _TARGET | {'role'}),
    LIST_PATH + '/status': ('status', _TARGET | {'active'}),
    LIST_PATH + '/password': ('password', _TARGET | {'password'}),
    LIST_PATH + '/revoke': ('revoke', _TARGET),
}
# 403, not 401: the panel treats a 401 as an expired session and leaves the page.
_STATUS = {'unauthorized': 403, 'protected': 403, 'not_found': 404, 'exists': 409,
           'conflict': 409, 'unchanged': 409, 'limit': 409}


def enabled():
    return os.environ.get(ENV_SWITCH) == '1'


def _refuse(handler, status, reason):
    handler.send_json({'error': reason, 'reason_code': reason}, status)


def handle_list(handler, authority):
    if not enabled():
        return _refuse(handler, 503, 'disabled')
    try:
        handler.send_json(authority.list_accounts())
    except (V2Unavailable, sqlite3.Error, OSError):
        _refuse(handler, 503, 'unavailable')


def handle_change(handler, path, authority, principal_minimum, *, cookie, csrf, origin, peer):
    """POST one change. ``peer`` is the already-derived rate-limit key."""
    if not enabled():
        return _refuse(handler, 503, 'disabled')
    action, fields = CHANGES[path]
    try:
        payload = read_worker_json(handler, path)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    if set(payload) != fields:
        return _refuse(handler, 400, 'invalid')
    step_up = payload.pop('step_up_password')
    if not isinstance(step_up, str) or not 1 <= len(step_up) <= 1024:
        return _refuse(handler, 400, 'invalid')
    if 'role' in payload:
        role = payload['role']
        if not isinstance(role, str) or role not in WebRole.__members__:
            return _refuse(handler, 400, 'invalid')
        payload['role'] = WebRole[role]
    principal = authority.step_up(cookie, csrf, origin, step_up, peer, principal_minimum)
    if principal is None:
        return _refuse(handler, 403, 'unauthorized')
    try:
        result = authority.change_account(principal, cookie, action, **payload)
    except AccountRefused as exc:
        return _refuse(handler, _STATUS.get(exc.reason, 400), exc.reason)
    except (V2Unavailable, sqlite3.Error, OSError):
        return _refuse(handler, 503, 'unavailable')
    handler.send_json({'ok': True, **result}, 201 if action == 'create' else 200)
