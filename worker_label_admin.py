"""Admin-only HTTP adapter that sets a Worker's display label (#691). Reached only through the V2 gate
(Admin role, exact Origin and CSRF already established). No step-up: the label is cosmetic."""
from remote_worker_http_validation import WorkerRequestError, read_worker_json
import worker_labels

SET_PATH = '/api/admin/worker-labels/set'
HIDE_PATH = '/api/admin/worker-labels/hide'
_STATUS = {'invalid': 400, 'unknown_worker': 404}


def handle_set(handler, db_path, actor):
    try:
        payload = read_worker_json(handler, SET_PATH)
    except WorkerRequestError as exc:
        handler.send_json({'error': 'invalid', 'reason_code': 'invalid'}, exc.status)
        return
    if set(payload) != {'worker_id', 'label'}:
        handler.send_json({'error': 'invalid', 'reason_code': 'invalid'}, 400)
        return
    try:
        label = worker_labels.set_label(db_path, payload['worker_id'], payload['label'], actor)
    except worker_labels.WorkerLabelRefused as exc:
        code = exc.reason_code
        handler.send_json({'error': code, 'reason_code': code}, _STATUS.get(code, 503))
        return
    except Exception:
        handler.send_json({'error': 'unavailable', 'reason_code': 'unavailable'}, 503)
        return
    handler.send_json({'ok': True, 'worker_id': payload['worker_id'], 'label': label}, 200)


def handle_hide(handler, db_path, actor):
    """Hide or show one Worker in the panel list (cosmetic, reversible, no step-up)."""
    try:
        payload = read_worker_json(handler, HIDE_PATH)
    except WorkerRequestError as exc:
        handler.send_json({'error': 'invalid', 'reason_code': 'invalid'}, exc.status)
        return
    if set(payload) != {'worker_id', 'hidden'}:
        handler.send_json({'error': 'invalid', 'reason_code': 'invalid'}, 400)
        return
    try:
        hidden = worker_labels.set_hidden(db_path, payload['worker_id'], payload['hidden'], actor)
    except worker_labels.WorkerLabelRefused as exc:
        code = exc.reason_code
        handler.send_json({'error': code, 'reason_code': code}, _STATUS.get(code, 503))
        return
    except Exception:
        handler.send_json({'error': 'unavailable', 'reason_code': 'unavailable'}, 503)
        return
    handler.send_json({'ok': True, 'worker_id': payload['worker_id'], 'hidden': hidden}, 200)
