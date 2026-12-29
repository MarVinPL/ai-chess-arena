"""Loopback-only fixture for web-accounts.cjs: the real panel with RBAC V2 on a temporary SQLite file."""
import os
import sys
import tempfile
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ['ARENA_WEB_ACCOUNT_ADMIN'] = '1'
import arena_auth
import league
import server
from remote_worker_coordinator_lock import CoordinatorLock

PASSWORD = 'fixture-only-password'

with tempfile.TemporaryDirectory(prefix='arena-accounts-') as tmp:
    server.DB = league.DB = Path(tmp) / 'fixture.sqlite3'
    server.DB.touch()
    with CoordinatorLock(server.DB) as lock, \
            ThreadingHTTPServer(('127.0.0.1', 0), server.Handler) as http:
        http.handle_error = lambda *_: None  # the browser drops polls when a page closes
        authority = arena_auth.ArenaAuthV2(server.DB, lock, origin='https://arena.example')
        authority.initialize_empty_fixture('arena', arena_auth.hash_password(PASSWORD))
        server.db_init()
        league.register_model('Fixture A')
        league.register_model('Fixture B')
        authority.start_epoch()
        # Production accepts only an https origin; the browser under test uses loopback HTTP.
        authority._origin = f'http://localhost:{http.server_port}'
        server.ARENA_AUTH_V2 = authority
        print(http.server_port, flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
