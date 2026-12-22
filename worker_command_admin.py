"""Admin route that queues one panel -> phone command (closed list).

Reached only through the V2 gate (Admin role, exact Origin and CSRF already
established) and only with ``ARENA_WORKER_REMOTE_COMMANDS=1``.
"""
import os
import re

from remote_worker_http_validation import WorkerRequestError, read_worker_json

SEND_PATH = '/api/admin/worker-commands/send'
AGENT_PATH = '/api/admin/worker-commands/agent'
LIST_PATH = '/api/remote-workers/commands'
ENV_SWITCH = 'ARENA_WORKER_REMOTE_COMMANDS'
_WORKER = re.compile(r'[A-Za-z0-9_-]{8,96}\Z')
_EXTRA = {'download': {'model_id', 'version_id'}, 'remove': {'sha256'}}


def enabled():
    return os.environ.get(ENV_SWITCH) == '1'


def _refuse(handler, status, reason):
    handler.send_json({'error': reason, 'reason_code': reason}, status)


def handle_send(handler, db_path, actor, *, commands_factory=None):
    if not enabled():
        return _refuse(handler, 503, 'disabled')
    from remote_worker_commands import AGENT, KINDS, CommandRefused, WorkerCommands
    try:
        payload = read_worker_json(handler, SEND_PATH)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    if not {'worker_id', 'kind'} <= set(payload):
        return _refuse(handler, 400, 'invalid')
    worker_id, kind = payload['worker_id'], payload['kind']
    if not isinstance(worker_id, str) or not _WORKER.fullmatch(worker_id) or kind not in KINDS:
        return _refuse(handler, 400, 'invalid')
    extra = {key: payload[key] for key in set(payload) - {'worker_id', 'kind'}}
    if set(extra) != _EXTRA.get(kind, set()):
        return _refuse(handler, 400, 'invalid')
    # The agent's name is reserved: a panel account must not look like Claude in the history.
    actor = str(actor)[:120] or 'admin'
    try:
        commands = (commands_factory or WorkerCommands)(db_path)
        result = commands.send(worker_id, kind, actor='admin' if actor == AGENT else actor, **extra)
    except CommandRefused as exc:
        return _refuse(handler, 409, str(exc))
    except ValueError:
        return _refuse(handler, 400, 'invalid')
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    handler.send_json({'ok': True, 'worker_id': worker_id, **result}, 200)
    from worker_push import notify_in_background
    notify_in_background(commands, result['command_id'])


def handle_agent(handler, db_path, actor, *, commands_factory=None):
    """Admin turns Claude's access to one app on or off."""
    if not enabled():
        return _refuse(handler, 503, 'disabled')
    from remote_worker_commands import CommandRefused, WorkerCommands
    try:
        payload = read_worker_json(handler, AGENT_PATH)
    except WorkerRequestError as exc:
        return _refuse(handler, exc.status, 'invalid')
    worker_id, allowed = payload.get('worker_id'), payload.get('allowed')
    if (set(payload) != {'worker_id', 'allowed'} or not isinstance(worker_id, str)
            or not _WORKER.fullmatch(worker_id) or type(allowed) is not bool):
        return _refuse(handler, 400, 'invalid')
    try:
        (commands_factory or WorkerCommands)(db_path).set_agent(worker_id, allowed, actor=str(actor)[:120] or 'admin')
    except CommandRefused as exc:
        return _refuse(handler, 409, str(exc))
    except Exception:
        return _refuse(handler, 503, 'unavailable')
    handler.send_json({'ok': True, 'worker_id': worker_id, 'agent': allowed}, 200)
