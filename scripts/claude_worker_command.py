#!/usr/bin/env python3
"""Claude's way to the phone commands: run on the Arena host, no panel password.

Every command is stored with actor ``claude`` and is refused unless an Admin has
switched on access for that app in the panel. The switch is a rule enforced
here and in ``remote_worker_commands``; whoever can write the database can
bypass it, so host access itself stays the real boundary.

  claude_worker_command.py --db PATH status
  claude_worker_command.py --db PATH send WORKER_ID connect|start|stop|update|compare|compare_pause|nord_download|nord_remove
  claude_worker_command.py --db PATH send WORKER_ID compare_model --sha256 DIGEST
  claude_worker_command.py --db PATH send WORKER_ID monitoring_on|monitoring_off|speed|speed_stop|open
  claude_worker_command.py --db PATH send WORKER_ID download --model-id N --version-id N
  claude_worker_command.py --db PATH send WORKER_ID remove --sha256 HEX
"""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from remote_worker_commands import AGENT, KINDS, CommandRefused, WorkerCommands, read_commands  # noqa: E402
import worker_push  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--db', required=True)
    parser.add_argument('--fcm-client', help='google-services.json, to wake the app with a notification')
    parser.add_argument('--fcm-service-account', help='service-account key file')
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('status')
    send = actions.add_parser('send')
    send.add_argument('worker_id')
    send.add_argument('kind', choices=KINDS)
    send.add_argument('--model-id', type=int)
    send.add_argument('--version-id', type=int)
    send.add_argument('--sha256')
    args = parser.parse_args(argv)
    if not Path(args.db).is_file():
        parser.error('database not found')
    if args.action == 'status':
        print(json.dumps(read_commands(args.db), ensure_ascii=False, indent=1))
        return 0
    commands = WorkerCommands(args.db)
    try:
        result = commands.send(args.worker_id, args.kind, actor=AGENT, model_id=args.model_id,
                               version_id=args.version_id, sha256=args.sha256)
    except (CommandRefused, ValueError) as error:
        print(json.dumps({'ok': False, 'reason': str(error)}))
        return 1
    for env, value in ((worker_push.CLIENT_ENV, args.fcm_client), (worker_push.ACCOUNT_ENV, args.fcm_service_account)):
        if value:
            os.environ[env] = value
    worker_push.notify(commands, result['command_id'])
    print(json.dumps({'ok': True, **result}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
