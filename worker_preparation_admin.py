"""Admin-only release of an EXPIRED phone GGUF preparation hold (#830).

Used only when the phone never reported the outcome (lost network, app
killed). Reached through the V2 gate (Admin role, exact Origin and CSRF
already established). The Admin repeats the Worker id; the release is logged
in worker_resource_worker_reports with the actor. A hold that has not expired
yet, or any other outstanding Worker state, is refused.
"""
import re
import time

from remote_worker_http_validation import WorkerRequestError, read_worker_json

RELEASE_PATH = '/api/admin/worker-preparation/release'
_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')


def _refuse(handler, status, reason):
    handler.send_json({'error': reason, 'reason_code': reason}, status)


def handle_release(handler, db_path, actor, *, clock=time.time):
    try:
        payload = read_worker_json(handler, RELEASE_PATH)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    if set(payload) != {'worker_id', 'confirm_worker_id'}:
        return _refuse(handler, 400, 'invalid')
    worker_id = payload['worker_id']
    if not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id) or payload['confirm_worker_id'] != worker_id:
        return _refuse(handler, 400, 'invalid')
    from remote_worker_resource_reservations import WorkerPreparationRequests
    try:
        result = WorkerPreparationRequests(db_path, clock=clock).admin_release_expired(
            worker_id, actor=str(actor)[:120] or 'admin')
    except ValueError as exc:
        reason = 'not_expired' if 'not expired' in str(exc) else (
            'no_reservation' if 'No preparation' in str(exc) else 'conflict')
        return _refuse(handler, 409, reason)
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    handler.send_json({'ok': True, 'worker_id': worker_id, **result}, 200)
