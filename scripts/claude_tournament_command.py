#!/usr/bin/env python3
"""Start a tournament from the Arena host, without the panel password.

The server must run with ARENA_HOST_TOURNAMENT_START=1. It applies the same
checks as the Start button and waits up to 20 minutes for ready phones.

  claude_tournament_command.py --db PATH start TOURNAMENT_ID
  claude_tournament_command.py --db PATH cancel
  claude_tournament_command.py --db PATH status
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tournament_start_requests import AGENT, RequestRefused, TournamentStartRequests  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--db', required=True)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('start').add_argument('tournament_id', type=int)
    actions.add_parser('cancel')
    actions.add_parser('status')
    args = parser.parse_args(argv)
    if not Path(args.db).is_file():
        parser.error('database not found')
    requests = TournamentStartRequests(args.db)
    if args.action == 'status':
        print(json.dumps(requests.history(), ensure_ascii=False, indent=1))
        return 0
    if args.action == 'cancel':
        print(json.dumps({'ok': requests.close_open('cancelled')}))
        return 0
    try:
        result = requests.send(args.tournament_id, actor=AGENT)
    except (RequestRefused, ValueError) as error:
        print(json.dumps({'ok': False, 'reason': str(error)}))
        return 1
    print(json.dumps({'ok': True, **result}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
