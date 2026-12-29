"""Admin routes that propose limits to one phone or take the proposal back (#912).

Reached only through the V2 gate (Admin role, exact Origin and CSRF already
established). No step-up: the phone changes nothing before "Zastosuj".
"""
import re

from remote_worker_http_validation import WorkerRequestError, read_worker_json

PROPOSE_PATH = '/api/admin/worker-limits/propose'
WITHDRAW_PATH = '/api/admin/worker-limits/withdraw'
LIST_PATH = '/api/remote-workers/limit-proposals'
_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')
_STATUS = {'unknown_worker': 404, 'nothing_pending': 409}


def _refuse(handler, status, reason):
    handler.send_json({'error': reason, 'reason_code': reason}, status)


def _handle(handler, path, fields, action):
    from worker_limit_proposals import ProposalRefused
    try:
        payload = read_worker_json(handler, path)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    worker_id = payload.get('worker_id')
    if set(payload) != fields or not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id):
        return _refuse(handler, 400, 'invalid')
    try:
        result = action(payload)
    except ProposalRefused as exc:
        return _refuse(handler, _STATUS[str(exc)], str(exc))
    except ValueError:
        return _refuse(handler, 400, 'invalid')
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    handler.send_json({'ok': True, 'worker_id': worker_id, **result}, 200)


def handle_propose(handler, db_path, actor):
    from worker_limit_proposals import WorkerLimitProposals
    _handle(handler, PROPOSE_PATH, {'worker_id', 'limits'}, lambda payload: WorkerLimitProposals(db_path).propose(
        payload['worker_id'], payload['limits'], actor=str(actor)[:120] or 'admin'))


def handle_withdraw(handler, db_path, actor):
    from worker_limit_proposals import WorkerLimitProposals
    _handle(handler, WITHDRAW_PATH, {'worker_id'},
            lambda payload: WorkerLimitProposals(db_path).withdraw(payload['worker_id']))
