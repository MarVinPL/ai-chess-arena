import json
import pathlib
import sqlite3
import subprocess

import pytest

import tournament_statistics
import web_panel_read_api

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _make_move(ply, color, model_id, seconds, **extra):
    return dict(ply=ply, color=color, model_id=model_id, seconds=seconds, **extra)


def _create_stats_db():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE tournaments(id INTEGER PRIMARY KEY);
        INSERT INTO tournaments VALUES (1);
        CREATE TABLE tournament_entries(tournament_id INTEGER, model_id INTEGER);
        INSERT INTO tournament_entries VALUES (1, 1), (1, 2), (1, 3);
        CREATE TABLE league_models(id INTEGER PRIMARY KEY, name TEXT);
        INSERT INTO league_models VALUES (1, 'Alpha'), (2, 'Beta'), (3, 'Gamma');
        CREATE TABLE tournament_pairings(
            id INTEGER PRIMARY KEY, tournament_id INTEGER,
            white_model_id INTEGER, black_model_id INTEGER,
            status TEXT, stage TEXT, game_id INTEGER
        );
        CREATE TABLE games(
            id INTEGER PRIMARY KEY, tournament_id INTEGER, pairing_id INTEGER,
            result TEXT, started_at TEXT, ended_at TEXT,
            adjudication_status TEXT, inference_metadata_json TEXT
        );
    """)
    return db


def test_h2h_matrix_wdl_symmetry_illegal_rate_and_avg_move_time():
    with _create_stats_db() as db:
        db.executemany(
            'INSERT INTO tournament_pairings VALUES (?,?,?,?,?,?,?)',
            [
                (1, 1, 1, 2, 'completed', 'league', 101),  # Alpha beats Beta
                (2, 1, 2, 1, 'completed', 'league', 102),  # Draw
                (3, 1, 1, 3, 'completed', 'league', 103),  # Gamma beats Alpha
                (4, 1, 2, 3, 'failed', 'league', 104),     # Failed pairing
                (5, 1, 1, 2, 'completed', 'draft', 105),   # Draft stage (excluded from league)
            ],
        )
        g1_moves = [
            _make_move(1, 'white', 1, 1.5, budget_observations=[
                {'attempt': 1, 'completion_tokens': 5, 'valid_move': False},
                {'attempt': 2, 'completion_tokens': 4, 'valid_move': True},
            ]),
            _make_move(1, 'white', 1, 9.9, budget_observations=[  # duplicate ply ignored
                {'attempt': 1, 'completion_tokens': 5, 'valid_move': False},
            ]),
            _make_move(2, 'black', 2, 2.5, budget_observations=[
                {'attempt': 1, 'completion_tokens': 4, 'valid_move': True},
            ]),
            _make_move(3, 'white', 1, 2.5, budget_observations=[
                {'attempt': 1, 'completion_tokens': 6, 'valid_move': True},
            ]),
        ]
        g2_moves = [
            _make_move(1, 'white', 2, 3.5, illegal_attempts=1),  # fallback illegal_attempts
            _make_move(2, 'black', 1, 2.0, retries=0),
        ]
        ts = ('2026-12-14T01:00:00Z', '2026-12-14T01:01:00Z')
        db.executemany(
            'INSERT INTO games VALUES (?,?,?,?,?,?,?,?)',
            [
                (101, 1, 1, '1-0', *ts, 'not_applicable', json.dumps(g1_moves)),
                (102, 1, 2, '1/2-1/2', *ts, 'not_applicable', json.dumps(g2_moves)),
                (103, 1, 3, '0-1', *ts, 'not_applicable', '[]'),
                (104, 1, 4, 'failed', *ts, 'unresolved', '[]'),
                (105, 1, 5, '0-1', *ts, 'not_applicable', '[]'),
            ],
        )

        stats = tournament_statistics.read_statistics(db, 1, 'league')
        h2h = stats['head_to_head']
        assert [m['name'] for m in h2h['models']] == ['Alpha', 'Beta', 'Gamma']

        # Per-model metrics:
        # Alpha: 3 moves (1.5, 2.5, 2.0 -> avg 2.0), attempts: 2 (1 illegal) + 1 (0) + 1 (0) = 1/4 = 0.25
        alpha_m, beta_m, gamma_m = h2h['models']
        assert alpha_m['move_count'] == 3
        assert alpha_m['illegal_attempts'] == 1
        assert alpha_m['total_attempts'] == 4
        assert alpha_m['illegal_move_rate'] == 0.25
        assert alpha_m['avg_move_seconds'] == 2.0

        # Beta: 2 moves (2.5, 3.5 -> avg 3.0), attempts: 1 (0) + 2 (1 illegal) = 1/3 = 0.3333
        assert beta_m['move_count'] == 2
        assert beta_m['illegal_attempts'] == 1
        assert beta_m['total_attempts'] == 3
        assert beta_m['illegal_move_rate'] == 0.3333
        assert beta_m['avg_move_seconds'] == 3.0

        # Gamma: 0 moves recorded
        assert gamma_m['move_count'] == 0
        assert gamma_m['illegal_move_rate'] is None
        assert gamma_m['avg_move_seconds'] is None

        # Matrix cells & symmetry:
        matrix = {row['name']: row['cells'] for row in h2h['matrix']}
        # Diagonal is None
        assert matrix['Alpha'][0] is None
        assert matrix['Beta'][1] is None
        assert matrix['Gamma'][2] is None

        # Alpha vs Beta: 1W 1D 0L; Beta vs Alpha: 0W 1D 1L
        assert matrix['Alpha'][1] == {
            'opponent_id': 2, 'opponent_name': 'Beta',
            'wins': 1, 'draws': 1, 'losses': 0, 'failed': 0, 'played': 2,
        }
        assert matrix['Beta'][0] == {
            'opponent_id': 1, 'opponent_name': 'Alpha',
            'wins': 0, 'draws': 1, 'losses': 1, 'failed': 0, 'played': 2,
        }
        # Alpha vs Gamma: 0W 0D 1L; Gamma vs Alpha: 1W 0D 0L
        assert matrix['Alpha'][2]['losses'] == 1
        assert matrix['Gamma'][0]['wins'] == 1
        # Beta vs Gamma: 0 played, 1 failed
        assert matrix['Beta'][2]['played'] == 0
        assert matrix['Beta'][2]['failed'] == 1
        assert matrix['Gamma'][1]['failed'] == 1


def test_enrich_pgn_with_ai_metadata_and_move_comments():
    raw_pgn = (
        '[Event "Local AI Chess Arena"]\n'
        '[White "Qwen-7B"]\n'
        '[Black "Llama-8B"]\n'
        '[Result "1-0"]\n\n'
        '1. e4 e5 2. Nf3 Nc6 1-0\n'
    )
    move_meta = [
        {
            'ply': 1, 'color': 'white', 'model': 'Qwen-7B', 'seconds': 1.25,
            'worker_id': 'android-pixel-1', 'runtime': 'llama.cpp',
            'budget_observations': [
                {'attempt': 1, 'valid_move': False, 'completion_tokens': 4},
                {'attempt': 2, 'valid_move': True, 'completion_tokens': 4},
            ],
        },
        {
            'ply': 2, 'color': 'black', 'model': 'Llama-8B', 'seconds': 0.8,
            'worker_id': 'linux-gpu-2', 'runtime': 'llamafile',
            'budget_observations': [{'attempt': 1, 'valid_move': True, 'completion_tokens': 4}],
            'arbiter_intervention': True,
        },
    ]
    game_row = {
        'id': 42,
        'tournament_id': 7,
        'started_at': '2026-12-14T05:30:00Z',
        'white_model': 'Qwen-7B',
        'black_model': 'Llama-8B',
        'result': '1-0',
        'avg_move_seconds': 1.025,
        'illegal_attempts': 1,
        'adjudication_status': 'adjudicated',
        'inference_metadata_json': json.dumps(move_meta),
    }

    enriched = tournament_statistics.enrich_pgn_with_metadata(raw_pgn, game_row)
    assert '[Event "Local AI Chess Arena"]' in enriched
    assert '[GameId "42"]' in enriched
    assert '[TournamentId "7"]' in enriched
    assert '[WhiteModel "Qwen-7B"]' in enriched
    assert '[BlackModel "Llama-8B"]' in enriched
    assert '[WhiteWorker "android-pixel-1"]' in enriched
    assert '[BlackWorker "linux-gpu-2"]' in enriched
    assert '[WhiteRuntime "llama.cpp"]' in enriched
    assert '[BlackRuntime "llamafile"]' in enriched
    assert '[WhiteAvgMoveSeconds "1.250"]' in enriched
    assert '[BlackAvgMoveSeconds "0.800"]' in enriched
    assert '[WhiteIllegalAttempts "1"]' in enriched
    assert '[BlackIllegalAttempts "0"]' in enriched
    assert '[AvgMoveSeconds "1.025"]' in enriched
    assert '[IllegalAttempts "1"]' in enriched
    assert '[AdjudicationStatus "adjudicated"]' in enriched
    assert '[UTCDate "2026.12.14"]' in enriched
    assert '[UTCTime "05:30:00"]' in enriched
    assert '1. e4 { 1.25s, retries=1, worker=android-pixel-1 } e5 { 0.80s, worker=linux-gpu-2, arbiter=1 } 2. Nf3 Nc6 1-0' in enriched


def test_enrich_pgn_sanitizes_headers_and_preserves_plain_movetext_without_metadata():
    raw_pgn = '[Event "Test"]\n\n1. e4 e5 1-0'
    enriched = tournament_statistics.enrich_pgn_with_metadata(
        raw_pgn,
        {'id': 9, 'white_model': 'Model "A"\nX', 'black_model': 'Model B', 'inference_metadata_json': '{}'},
    )
    assert '[WhiteModel "Model \\"A\\" X"]' in enriched
    assert '1. e4 e5 1-0' in enriched


def test_build_lichess_analysis_url_movetext_and_fallbacks():
    pgn = '[Event "Arena"]\n[White "A"]\n\n1. e4 { 1.2s } e5 { 0.8s } 1-0'
    url = tournament_statistics.build_lichess_analysis_url(pgn)
    assert url.startswith('https://lichess.org/analysis/pgn/')
    assert '1.%20e4%20e5%201-0' in url
    assert '1.2s' not in url

    fen_url = tournament_statistics.build_lichess_analysis_url(
        '', fen='rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1'
    )
    assert fen_url.startswith('https://lichess.org/analysis/standard/rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR_b_KQkq_-_0_1')

    assert tournament_statistics.build_lichess_analysis_url('') == 'https://lichess.org/paste'


def test_web_panel_read_api_games_and_pgn_endpoints(tmp_path):
    db_path = tmp_path / 'arena.db'
    with sqlite3.connect(db_path) as c:
        c.executescript("""
            CREATE TABLE games(
                id INTEGER PRIMARY KEY, started_at TEXT, ended_at TEXT,
                white_model TEXT, black_model TEXT, result TEXT, pgn TEXT,
                move_count INTEGER, illegal_attempts INTEGER, avg_move_seconds REAL,
                tournament_id INTEGER, pairing_id INTEGER,
                adjudication_status TEXT, adjudication_json TEXT,
                inference_metadata_json TEXT, failure_reason TEXT,
                failure_fen TEXT, failure_color TEXT, failure_side_to_move TEXT, failure_model_id INTEGER
            );
        """)
        moves = [{'ply': 1, 'color': 'white', 'model': 'Alpha', 'seconds': 1.1, 'worker_id': 'w-1'}]
        c.execute(
            """INSERT INTO games VALUES (
                1,'2026-12-14T05:00:00Z','2026-12-14T05:01:00Z','Alpha','Beta','1-0',
                '[Event "Demo"]\n\n1. e4 e5 1-0',2,0,1.1,3,4,'not_applicable','{}',
                ?,NULL,NULL,NULL,NULL,NULL
            )""",
            (json.dumps(moves),),
        )

    class FakeHandler:
        def __init__(self):
            self.status = None
            self.headers = {}
            self.body = b''
            self.json_payload = None
            self.wfile = self

        def send_json(self, payload, status=200):
            self.status = status
            self.json_payload = payload

        def send_response(self, status):
            self.status = status

        def send_header(self, k, v):
            self.headers[k] = v

        def end_headers(self):
            pass

        def write(self, data):
            self.body += data

        def send_error(self, code, msg=''):
            self.status = code

    def call(path, raw_path=None):
        h = FakeHandler()
        web_panel_read_api.dispatch_panel_read(
            h, path, raw_path or path, 'tester',
            DB=str(db_path), lock=None, state=lambda: {}, get_live=lambda: {},
            search_hf_models=lambda q: [], _read_tournament_events=lambda: [],
            _event_journal=lambda q: {}, tournament_preflight=lambda tid: {},
        )
        return h

    # /api/games includes pgn_url and lichess_url
    res_list = call('/api/games')
    assert res_list.status == 200
    assert res_list.json_payload[0]['pgn_url'] == '/api/games/1/pgn'
    assert res_list.json_payload[0]['lichess_url'].startswith('https://lichess.org/analysis/pgn/')

    # /api/games/1 includes pgn_with_metadata and lichess_url
    res_detail = call('/api/games/1')
    assert res_detail.status == 200
    assert '[WhiteWorker "w-1"]' in res_detail.json_payload['pgn_with_metadata']
    assert '1. e4 { 1.10s, worker=w-1 }' in res_detail.json_payload['pgn_with_metadata']
    assert res_detail.json_payload['lichess_url'].startswith('https://lichess.org/analysis/pgn/')

    # /api/games/1/pgn inline by default, attachment with ?download=1
    res_pgn = call('/api/games/1/pgn')
    assert res_pgn.status == 200
    assert res_pgn.headers['Content-Disposition'] == 'inline; filename="game-1.pgn"'
    assert '[WhiteModel "Alpha"]' in res_pgn.body.decode('utf-8')

    res_dl = call('/api/games/1/pgn', '/api/games/1/pgn?download=1')
    assert res_dl.status == 200
    assert res_dl.headers['Content-Disposition'] == 'attachment; filename="game-1.pgn"'


def test_frontend_h2h_and_lichess_hooks():
    html = (ROOT / 'index.html').read_text(encoding='utf-8')
    assert 'id="tournament-h2h-matrix"' in html
    assert 'id="game-export-preview"' in html

    js = (ROOT / 'web/js/arena.js').read_text(encoding='utf-8')
    fn = js[js.index('function isSafeLichessUrl('):js.index('function renderGameExportPreview(')]
    subprocess.run(
        ['node', '-e', fn + """
const assert = require('node:assert/strict');
assert.equal(isSafeLichessUrl('https://lichess.org/analysis/pgn/1.%20e4'), true);
assert.equal(isSafeLichessUrl('https://lichess.org/paste'), true);
assert.equal(isSafeLichessUrl('http://lichess.org/paste'), false);
assert.equal(isSafeLichessUrl('javascript:alert(1)'), false);
assert.equal(isSafeLichessUrl('https://evil.example/lichess.org'), false);
assert.equal(isSafeLichessUrl(null), false);
"""],
        check=True,
    )


def test_legacy_games_schema_without_tournament_id(tmp_path):
    """Legacy/E2E games table without tournament_id or inference_metadata_json must work."""
    db_path = tmp_path / 'legacy.db'
    pgn = '[Event "Łódź"]\n[White "Model A"]\n[Black "Model B"]\n[Result "1-0"]\n\n1. e4 e5 1-0'
    with sqlite3.connect(db_path) as c:
        c.execute(
            'CREATE TABLE games (id INTEGER PRIMARY KEY, started_at TEXT, ended_at TEXT, '
            'white_model TEXT, black_model TEXT, result TEXT, move_count INTEGER, '
            'illegal_attempts INTEGER, avg_move_seconds REAL, pgn TEXT)'
        )
        c.execute(
            'INSERT INTO games VALUES (?,?,?,?,?,?,?,?,?,?)',
            (3, '2026-01-01', '2026-01-02', 'Model A', 'Model B', '1-0', 2, 0, 0.42, pgn),
        )

    class FakeHandler:
        def __init__(self):
            self.status = None
            self.headers = {}
            self.body = b''
            self.wfile = self

        def send_json(self, payload, status=200):
            self.status = status

        def send_response(self, status):
            self.status = status

        def send_header(self, k, v):
            self.headers[k] = v

        def end_headers(self):
            pass

        def write(self, data):
            self.body += data

        def send_error(self, code, msg=''):
            self.status = code

    def call(path, raw_path=None):
        h = FakeHandler()
        web_panel_read_api.dispatch_panel_read(
            h, path, raw_path or path, 'tester',
            DB=str(db_path), lock=None, state=lambda: {}, get_live=lambda: {},
            search_hf_models=lambda q: [], _read_tournament_events=lambda: [],
            _event_journal=lambda q: {}, tournament_preflight=lambda tid: {},
        )
        return h

    # Default /api/export/pgn stays byte-for-byte raw PGN
    res_raw = call('/api/export/pgn')
    assert res_raw.status == 200
    assert res_raw.body.decode('utf-8') == pgn + '\n'

    # /api/export/pgn?metadata=1 enriches without failing on missing tournament_id
    res_meta = call('/api/export/pgn', '/api/export/pgn?metadata=1')
    assert res_meta.status == 200
    assert '[WhiteModel "Model A"]' in res_meta.body.decode('utf-8')

    # /api/games/3/pgn also works on legacy schema
    res_single = call('/api/games/3/pgn')
    assert res_single.status == 200
    assert '[WhiteModel "Model A"]' in res_single.body.decode('utf-8')
    assert '1. e4 e5 1-0' in res_single.body.decode('utf-8')
