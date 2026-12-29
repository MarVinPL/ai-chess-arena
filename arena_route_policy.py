"""Fixed role policy for the browser-facing Arena routes (RBAC V2, inactive).

Pure data and a pure function: no I/O, no server state, no import of the
HTTP handlers. A route that is not listed here is DENIED (deny by default);
the table is a policy matrix, not an execution allowlist: a listed route is
still dispatched by the existing handlers and their own validation.
"""
import re

from arena_auth import WebRole

VIEWER, OPERATOR, ADMIN = WebRole.VIEWER, WebRole.OPERATOR, WebRole.ADMIN

_ID = r'[A-Za-z0-9._-]{1,128}'
_TID = r'[1-9][0-9]{0,17}'

# (method, exact path) -> minimum role
_EXACT = {}
# (method, compiled fullmatch pattern, minimum role)
_PATTERNS = []


def _exact(method, role, *paths):
    for path in paths:
        _EXACT[(method, path)] = role


def _pattern(method, role, regex):
    _PATTERNS.append((method, re.compile(regex), role))


# --- GET --------------------------------------------------------------
_exact('GET', VIEWER, '/', '/api/state', '/api/live', '/api/tournament-notifications',
       '/api/tournament-events', '/api/games', '/api/models', '/api/league',
       '/api/league/engine', '/api/tournaments')
_pattern('GET', VIEWER, r'/assets/[A-Za-z0-9._/-]{1,200}')
_pattern('GET', VIEWER, rf'/api/games/{_ID}')
_pattern('GET', VIEWER, rf'/api/games/{_ID}/pgn')
_pattern('GET', VIEWER, rf'/api/tournaments/{_TID}/statistics')
_pattern('GET', VIEWER, rf'/api/tournaments/{_TID}/view')

_exact('GET', OPERATOR, '/remote-workers', '/api/model-permissions',
       '/api/model-review-submissions', '/api/model-admission',
       '/api/remote-workers/metrics', '/api/remote-workers/registry',
       '/api/remote-workers/versions', '/api/remote-workers/update-history',
       '/api/remote-workers/commands', '/api/remote-workers/limit-proposals',
       '/graph', '/api/arena-graph/model')
_pattern('GET', OPERATOR, rf'/api/tournaments/{_TID}/preflight')

_exact('GET', ADMIN, '/api/storage', '/api/export/pgn', '/api/export/csv',
       '/api/models/search', '/api/hf-candidates', '/api/hf-candidates/review',
       '/api/hf-candidates/review-queue', '/api/hf-candidates/audit-queue',
       '/api/hf-candidates/hardware', '/api/hf-candidates/runtime-preflight',
       '/api/hf-candidates/runtime-jobs', '/api/hf-candidates/download-plan',
       '/api/hf-candidates/download-history', '/api/hf-candidates/download-events',
       '/api/hf-candidates/download-files', '/api/hf-candidates/download-jobs',
       '/api/hf-candidates/audit', '/api/passkey-tests')
_pattern('GET', ADMIN, rf'/api/tournaments/{_TID}/bundle')
_pattern('GET', ADMIN, r'/api/passkey-tests/[A-Za-z0-9._/-]{1,200}')

_exact('GET', ADMIN, '/api/admin/worker-credentials/operation')

# Read-only Workers/graph pages and their data are Operator-level, like /remote-workers.

# --- POST -------------------------------------------------------------
_exact('POST', VIEWER, '/api/tournament-notifications/read')
_exact('POST', OPERATOR, '/api/tournaments/start', '/api/tournaments/stop',
       '/api/tournaments/entries', '/api/step', '/api/run', '/api/stop',
       '/api/model-permissions/request', '/api/model-review-submissions')
_exact('POST', ADMIN, '/api/admin/worker-credentials/create', '/api/admin/worker-credentials/rotate', '/api/admin/worker-update-window/open', '/api/admin/worker-labels/set', '/api/admin/worker-labels/hide', '/api/admin/worker-preparation/release', '/api/admin/worker-recovery/confirm-idle', '/api/admin/worker-commands/send', '/api/admin/worker-commands/agent', '/api/admin/worker-limits/propose', '/api/admin/worker-limits/withdraw', '/api/remote-workers/smoke-test', '/api/reset', '/api/tournaments',
       '/api/tournaments/admissions', '/api/models/register', '/api/models/license-evidence',
       '/api/models/verify-license', '/api/models/download', '/api/models/cleanup',
       '/api/model-admission/admit', '/api/model-admission/revoke',
       '/api/model-review-submissions/action', '/api/model-permissions/decision',
       '/api/hf-candidates/audit', '/api/hf-candidates/review',
       '/api/hf-candidates/review-action', '/api/hf-candidates/download-start',
       '/api/hf-candidates/download-cancel', '/api/hf-candidates/download-resume',
       '/api/hf-candidates/download-plan/refresh', '/api/hf-candidates/runtime-enqueue',
       '/api/hf-candidates/runtime-cancel', '/api/hf-candidates/runtime-enable',
       '/api/hf-candidates/runtime-batch-create', '/api/hf-candidates/runtime-batch-approve',
       '/api/hf-candidates/runtime-batch-revoke')

_METHODS = frozenset(('GET', 'POST'))


def required_role(method, path):
    """Minimum WebRole for (method, path), or None = denied (unqualified)."""
    if method not in _METHODS or not isinstance(path, str) or not path.startswith('/') \
            or len(path) > 512 or '\x00' in path or '//' in path or '..' in path.split('/'):
        return None
    role = _EXACT.get((method, path))
    if role is not None:
        return role
    for pattern_method, regex, pattern_role in _PATTERNS:
        if pattern_method == method and regex.fullmatch(path):
            return pattern_role
    return None


def decide(method, path, role):
    """True only when the route is qualified and `role` meets its minimum."""
    minimum = required_role(method, path)
    if minimum is None or type(role) is not WebRole:
        return False
    rank = {VIEWER: 0, OPERATOR: 1, ADMIN: 2}
    return rank[role] >= rank[minimum]


def all_routes():
    """Concrete exact routes, for tests and documentation."""
    return sorted(_EXACT)
