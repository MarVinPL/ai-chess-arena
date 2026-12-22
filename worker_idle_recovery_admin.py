"""Admin-only confirmation of Worker idle state after restart/crash (#899).

Reached only through the V2 gate (Admin role, exact Origin and CSRF already
established). The Admin repeats the Worker id; transitions an eligible
('unknown', None, None) row to 'idle_confirmed' via BoundWorkerResults.
Refuses when the Worker has an active job, pending result, hold or fence.
"""
import re
import time

from remote_worker_http_validation import WorkerRequestError, read_worker_json

CONFIRM_IDLE_PATH = '/api/admin/worker-recovery/confirm-idle'
_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')


def _refuse(handler, status, reason):
    handler.send_json({'error': reason, 'reason_code': reason}, status)


def handle_confirm_idle(handler, db_path, actor, *, clock=time.time):
    try:
        payload = read_worker_json(handler, CONFIRM_IDLE_PATH)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    if set(payload) != {'worker_id', 'confirm_worker_id'}:
        return _refuse(handler, 400, 'invalid')
    worker_id = payload['worker_id']
    if (not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id)
            or payload['confirm_worker_id'] != worker_id):
        return _refuse(handler, 400, 'invalid')
    from remote_worker_job_binding import BoundWorkerResults
    try:
        BoundWorkerResults(db_path, clock=clock).confirm_idle_after_restart(
            worker_id, operator_confirmed=True, worker_reconnected=True,
        )
    except ValueError as exc:
        msg = str(exc)
        reason = 'not_eligible' if 'not eligible' in msg else 'conflict'
        return _refuse(handler, 409, reason)
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    handler.send_json({'ok': True, 'worker_id': worker_id, 'state': 'idle_confirmed'}, 200)
