"""Admin route that queues one panel -> phone command (closed list).

Reached only through the V2 gate (Admin role, exact Origin and CSRF already
established) and only with ``ARENA_WORKER_REMOTE_COMMANDS=1``.
"""
import os
import re

from remote_worker_http_validation import WorkerRequestError, read_worker_json

SEND_PATH = '/api/admin/worker-commands/send'
LIST_PATH = '/api/remote-workers/commands'
ENV_SWITCH = 'ARENA_WORKER_REMOTE_COMMANDS'
_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')


def enabled():
    return os.environ.get(ENV_SWITCH) == '1'


def _refuse(handler, status, reason):
    handler.send_json({'error': reason, 'reason_code': reason}, status)


def handle_send(handler, db_path, actor, *, commands_factory=None):
    if not enabled():
        return _refuse(handler, 503, 'disabled')
    from remote_worker_commands import KINDS, CommandRefused, WorkerCommands
    try:
        payload = read_worker_json(handler, SEND_PATH)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    if set(payload) != {'worker_id', 'kind'}:
        return _refuse(handler, 400, 'invalid')
    worker_id, kind = payload['worker_id'], payload['kind']
    if not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id) or kind not in KINDS:
        return _refuse(handler, 400, 'invalid')
    try:
        commands = (commands_factory or WorkerCommands)(db_path)
        result = commands.send(
            worker_id, kind, actor=str(actor)[:120] or 'admin')
    except CommandRefused as exc:
        return _refuse(handler, 409, str(exc))
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    handler.send_json({'ok': True, 'worker_id': worker_id, **result}, 200)
    from worker_push import notify_in_background
    notify_in_background(commands, result['command_id'])
