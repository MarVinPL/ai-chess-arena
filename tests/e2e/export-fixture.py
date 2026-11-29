"""Loopback-only fixture: real export handlers, temporary SQLite, no runtime."""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import server

COLUMNS = 'id,started_at,ended_at,white_model,black_model,result,move_count,illegal_attempts,avg_move_seconds,pgn'
PGN1 = '[Event "Łódź"]\n[White "Model Ż"]\n[Black "Model B"]\n[Result "1-0"]\n\n1. e4 e5 1-0'
PGN2 = '[Event "Test 2"]\n[White "Model C"]\n[Black "Model D"]\n[Result "1/2-1/2"]\n\n1. d4 d5 1/2-1/2'

class FixtureHandler(server.Handler):
    def authenticated_user(self):
        return 'fixture'

    def do_GET(self):
        if self.path in ('/api/export/pgn', '/api/export/csv', '/') or self.path.startswith('/assets/'):
            return super().do_GET()
        if self.path.startswith('/api/'):
            return self.send_json({'stage': 'idle', 'moves': [], 'events': []} if self.path == '/api/live' else [])
        self.send_error(404)

    def do_POST(self):
        self.send_error(405)

with tempfile.TemporaryDirectory(prefix='arena-export-') as tmp:
    server.DB = Path(tmp) / 'fixture.sqlite3'
    with sqlite3.connect(server.DB) as db:
        db.execute('CREATE TABLE games (id INTEGER PRIMARY KEY, started_at TEXT, ended_at TEXT, white_model TEXT, black_model TEXT, result TEXT, move_count INTEGER, illegal_attempts INTEGER, avg_move_seconds REAL, pgn TEXT)')
        if '--empty' not in sys.argv:
            db.executemany('INSERT INTO games (' + COLUMNS + ') VALUES (?,?,?,?,?,?,?,?,?,?)', [
                (9, '2026-01-02', '2026-01-03', 'Model C', 'Model D', '1/2-1/2', 2, 1, 1.25, PGN2),
                (3, '2026-01-01', '2026-01-02', 'Model Ż, "A"', 'Model B', '1-0', 2, 0, .42, PGN1),
            ])
    with ThreadingHTTPServer(('127.0.0.1', 0), FixtureHandler) as http:
        print(http.server_port, flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
