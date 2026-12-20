"""Offline installer for the RBAC V2 tables (#692). Never imported by the server.

Dry-run by default. ``--apply`` installs the V2 schema and the ``arena`` Admin
(with the EXACT existing PBKDF2 hash, so the password does not change) into
the given database. It needs the coordinator lock, so a running server on the
same database makes it refuse. Run it on a COPY first; the production
database path is never a default.

    ARENA_AUTH_USERNAME=arena ARENA_AUTH_PASSWORD_HASH=... ARENA_AUTH_ORIGIN=https://... \
        python arena_auth_v2_install.py --db /path/to/copy.sqlite3 [--apply]
"""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

import arena_auth


def run(db_path, apply, environ):
    path = Path(db_path)
    if not path.is_file():
        return 'refuse: database file does not exist'
    if environ.get('ARENA_AUTH_USERNAME') != 'arena':
        return 'refuse: ARENA_AUTH_USERNAME must be exactly arena'
    legacy_hash = environ.get('ARENA_AUTH_PASSWORD_HASH', '')
    if arena_auth._v2_password_parts(legacy_hash) is None:
        return 'refuse: existing password hash is not accepted by V2 (iterations 300000-2000000, 16-64 B salt)'
    origin = environ.get('ARENA_AUTH_ORIGIN', '')
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%\\_v2' ESCAPE '\\' LIMIT 1").fetchone():
            return 'refuse: V2 objects already exist'
    if not apply:
        return 'dry-run ok: would install V2 schema and arena Admin with the existing hash'
    from remote_worker_coordinator_lock import CoordinatorAlreadyRunning, CoordinatorLock
    try:
        with CoordinatorLock(path) as lock:
            arena_auth.ArenaAuthV2(path, lock, origin=origin).install_schema(legacy_hash)
    except (arena_auth.V2Unavailable, CoordinatorAlreadyRunning, OSError, sqlite3.Error) as exc:
        return f'refuse: {type(exc).__name__}'
    return 'installed'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--db', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    result = run(args.db, args.apply, os.environ)
    print(result)
    return 0 if result.startswith(('installed', 'dry-run ok')) else 1


if __name__ == '__main__':
    sys.exit(main())
