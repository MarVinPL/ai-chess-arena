"""Tests for Issue #677: Full tournament export bundle (JSON with standings, H2H, and AI PGNs)."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import threading

import pytest

import server
import web_panel_assets
import web_panel_read_api
from remote_worker_tokens import WorkerTokenStore

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://arena.example.test"
JS_PATH = ROOT / "web/js/tournament-bundle.js"
CSS_PATH = ROOT / "web/css/arena.css"
HTML_PATH = ROOT / "index.html"
ASSETS_PATH = ROOT / "web_panel_assets.py"

E2E_ALLOWLIST_FILES = (
    "tests/e2e/panel-interaction.cjs",
    "tests/e2e/panel-reflow.cjs",
    "tests/e2e/visual-preview.cjs",
    "tests/e2e/tournament-events.cjs",
    "tests/e2e/piece-inventory.cjs",
    "tests/e2e/piece-styles.cjs",
    "tests/e2e/tournament-statistics.cjs",
    "tests/e2e/tournament-control.cjs",
)


def _create_full_tournament_db(db_path: Path):
    with sqlite3.connect(db_path) as c:
        c.executescript("""
            CREATE TABLE league_models(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
            INSERT INTO league_models VALUES (1, 'Alpha'), (2, 'Beta'), (3, 'Gamma');

            CREATE TABLE tournaments(
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                format TEXT NOT NULL DEFAULT 'PURE_AI',
                status TEXT NOT NULL DEFAULT 'completed',
                created_at TEXT NOT NULL,
                rules_version TEXT NOT NULL DEFAULT '2',
                qualification_percent INTEGER NOT NULL DEFAULT 80,
                initial_entrant_count INTEGER,
                late_admission_limit INTEGER,
                late_admission_used INTEGER NOT NULL DEFAULT 0,
                parent_tournament_id INTEGER,
                admission_batch_id INTEGER
            );
            INSERT INTO tournaments VALUES
                (1, 'Puchar Zimy', 'PURE_AI', 'completed', '2026-12-14T00:00:00Z', '2', 80, 3, 0, 0, NULL, NULL),
                (2, 'Inny Turniej', 'PURE_AI', 'planned', '2026-12-15T00:00:00Z', '2', 80, 2, 0, 0, NULL, NULL);

            CREATE TABLE tournament_entries(tournament_id INTEGER NOT NULL, model_id INTEGER NOT NULL);
            INSERT INTO tournament_entries VALUES (1, 1), (1, 2), (1, 3), (2, 1), (2, 2);

            CREATE TABLE tournament_pairings(
                id INTEGER PRIMARY KEY,
                tournament_id INTEGER NOT NULL,
                white_model_id INTEGER NOT NULL,
                black_model_id INTEGER NOT NULL,
                leg INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL,
                stage TEXT NOT NULL DEFAULT 'league',
                round_no INTEGER,
                match_no INTEGER,
                game_id INTEGER
            );
            INSERT INTO tournament_pairings VALUES
                (11, 1, 1, 2, 1, 'completed', 'league', 1, 1, 101),
                (12, 1, 2, 1, 2, 'completed', 'league', 2, 1, 102),
                (13, 1, 1, 3, 1, 'completed', 'league', 1, 2, 103),
                (21, 2, 1, 2, 1, 'completed', 'league', 1, 1, 201);

            CREATE TABLE games(
                id INTEGER PRIMARY KEY,
                started_at TEXT,
                ended_at TEXT,
                white_model TEXT,
                black_model TEXT,
                result TEXT,
                pgn TEXT,
                move_count INTEGER,
                illegal_attempts INTEGER,
                avg_move_seconds REAL,
                tournament_id INTEGER,
                pairing_id INTEGER,
                adjudication_status TEXT,
                adjudication_json TEXT,
                inference_metadata_json TEXT,
                failure_reason TEXT,
                failure_fen TEXT
            );
        """)
        g1_moves = [
            {
                "ply": 1, "color": "white", "model_id": 1, "model": "Alpha",
                "seconds": 1.25, "worker_id": "android-pixel-1", "runtime": "llama.cpp",
                "budget_observations": [
                    {"attempt": 1, "valid_move": False, "completion_tokens": 5},
                    {"attempt": 2, "valid_move": True, "completion_tokens": 4},
                ],
            },
            {
                "ply": 2, "color": "black", "model_id": 2, "model": "Beta",
                "seconds": 0.80, "worker_id": "linux-gpu-2", "runtime": "llamafile",
                "budget_observations": [{"attempt": 1, "valid_move": True, "completion_tokens": 4}],
                "arbiter_intervention": True,
            },
        ]
        g2_moves = [
            {"ply": 1, "color": "white", "model_id": 2, "model": "Beta", "seconds": 2.0, "illegal_attempts": 1},
            {"ply": 2, "color": "black", "model_id": 1, "model": "Alpha", "seconds": 1.5, "retries": 0},
        ]
        c.executemany(
            "INSERT INTO games VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    101, "2026-12-14T01:00:00Z", "2026-12-14T01:01:00Z",
                    "Alpha", "Beta", "1-0",
                    '[Event "Puchar Zimy"]\n[White "Alpha"]\n[Black "Beta"]\n[Result "1-0"]\n\n1. e4 e5 2. Nf3 Nc6 1-0',
                    4, 1, 1.025, 1, 11, "not_applicable", "{}", json.dumps(g1_moves), None, None,
                ),
                (
                    102, "2026-12-14T02:00:00Z", "2026-12-14T02:01:00Z",
                    "Beta", "Alpha", "1/2-1/2",
                    '[Event "Puchar Zimy"]\n[White "Beta"]\n[Black "Alpha"]\n[Result "1/2-1/2"]\n\n1. d4 d5 1/2-1/2',
                    2, 1, 1.75, 1, 12, "adjudicated", "{}", json.dumps(g2_moves), None, None,
                ),
                (
                    103, "2026-12-14T03:00:00Z", "2026-12-14T03:01:00Z",
                    "Alpha", "Gamma", "0-1",
                    '[Event "Puchar Zimy"]\n[White "Alpha"]\n[Black "Gamma"]\n[Result "0-1"]\n\n1. c4 e5 0-1',
                    2, 0, 0.9, 1, 13, "not_applicable", "{}", "[]", None, None,
                ),
                (
                    201, "2026-12-15T01:00:00Z", "2026-12-15T01:01:00Z",
                    "Alpha", "Beta", "1-0",
                    '[Event "Inny Turniej"]\n\n1. e4 c5 1-0',
                    2, 0, 0.5, 2, 21, "not_applicable", "{}", "[]", None, None,
                ),
            ],
        )


@pytest.fixture
def live_http(tmp_path, monkeypatch):
    auth = server.arena_auth
    password_hash = auth.hash_password("bundle-test-only-password")
    session_secret = auth._b64e(b"bundle-test-only-session-secret-677")
    monkeypatch.setenv("ARENA_AUTH_USERNAME", "arena")
    monkeypatch.setenv("ARENA_AUTH_PASSWORD_HASH", password_hash)
    monkeypatch.setenv("ARENA_AUTH_SESSION_SECRET", session_secret)
    monkeypatch.setenv("ARENA_AUTH_ORIGIN", ORIGIN)
    monkeypatch.setenv("ARENA_PHONE_INFERENCE_ENABLED", "0")

    db_path = tmp_path / "arena.sqlite3"
    _create_full_tournament_db(db_path)
    worker_token = WorkerTokenStore(db_path).issue("worker_secret_677")

    monkeypatch.setattr(server, "DB", db_path)
    cookie = auth.session_cookie(auth.create_session_token("arena")).split(";", 1)[0]

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def call(path, *, session=False, cookie_header=None, bearer=None):
        headers = {"Origin": ORIGIN}
        if session:
            headers["Cookie"] = cookie
        elif cookie_header:
            headers["Cookie"] = cookie_header
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        conn = HTTPConnection("127.0.0.1", httpd.server_port, timeout=4)
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read(), dict(resp.getheaders())
        finally:
            conn.close()

    try:
        yield {
            "call": call,
            "db_path": db_path,
            "worker_token": worker_token,
            "password_hash": password_hash,
            "session_secret": session_secret,
            "cookie": cookie,
        }
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=4)


def test_bundle_requires_panel_session_and_rejects_machine_tokens(live_http):
    call = live_http["call"]
    token = live_http["worker_token"]

    assert call("/api/tournaments/1/bundle")[0] == 401
    assert call("/api/tournaments/1/bundle", bearer=token)[0] == 401
    assert call("/api/tournaments/1/bundle", cookie_header=f"worker_token={token}")[0] == 401


def test_bundle_http_200_headers_structure_pgns_h2h_and_no_secrets(live_http):
    call = live_http["call"]
    status, body, headers = call("/api/tournaments/1/bundle", session=True)

    assert status == 200
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    assert headers["Content-Disposition"] == 'attachment; filename="tournament-1-bundle.json"'
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Content-Length"] == str(len(body))

    # No secrets, tokens, or auth cookies may ever appear in the bundle
    for secret in (
        live_http["worker_token"],
        live_http["password_hash"],
        live_http["session_secret"],
        live_http["cookie"],
        "worker_secret_677",
    ):
        assert secret.encode("utf-8") not in body

    bundle = json.loads(body.decode("utf-8"))
    assert bundle["schema_version"] == 1
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", bundle["exported_at"])

    assert bundle["tournament"]["id"] == 1
    assert bundle["tournament"]["name"] == "Puchar Zimy"
    assert bundle["tournament"]["format"] == "PURE_AI"
    assert bundle["tournament"]["status"] == "completed"

    # Standings: Alpha 4 pts (1W 1D 1L), Gamma 3 pts (1W 0D 0L), Beta 1 pt (0W 1D 1L)
    standings = bundle["standings"]
    assert [(s["rank"], s["name"], s["points"], s["wins"], s["draws"], s["losses"]) for s in standings] == [
        (1, "Alpha", 4, 1, 1, 1),
        (2, "Gamma", 3, 1, 0, 0),
        (3, "Beta", 1, 0, 1, 1),
    ]

    # H2H matrix symmetry and per-model AI stats reused from #648
    h2h = bundle["h2h_matrix"]
    assert [m["name"] for m in h2h["models"]] == ["Alpha", "Beta", "Gamma"]
    alpha_stats = h2h["models"][0]
    assert alpha_stats["move_count"] == 2
    assert alpha_stats["illegal_attempts"] == 1
    assert alpha_stats["total_attempts"] == 3
    assert alpha_stats["illegal_move_rate"] == 0.3333
    assert alpha_stats["avg_move_seconds"] == 1.375

    matrix = {row["name"]: row["cells"] for row in h2h["matrix"]}
    assert matrix["Alpha"][0] is None
    assert matrix["Alpha"][1]["wins"] == 1 and matrix["Alpha"][1]["draws"] == 1 and matrix["Alpha"][1]["losses"] == 0
    assert matrix["Beta"][0]["wins"] == 0 and matrix["Beta"][0]["draws"] == 1 and matrix["Beta"][0]["losses"] == 1
    assert matrix["Gamma"][0]["wins"] == 1 and matrix["Alpha"][2]["losses"] == 1

    # Games: strictly tournament 1 only (IDs 101, 102, 103; NOT 201)
    games = bundle["games"]
    assert [g["id"] for g in games] == [101, 102, 103]

    g1 = games[0]
    assert g1["white_model"] == "Alpha"
    assert g1["black_model"] == "Beta"
    assert g1["result"] == "1-0"
    assert g1["moves_count"] == 4
    assert g1["illegal_attempts"] == 1
    assert g1["avg_move_seconds"] == 1.025
    assert g1["arbiter_interventions"] == 1
    assert g1["stage"] == "league"
    assert g1["lichess_url"].startswith("https://lichess.org/analysis/pgn/")
    assert '[GameId "101"]' in g1["pgn"]
    assert '[TournamentId "1"]' in g1["pgn"]
    assert '[WhiteModel "Alpha"]' in g1["pgn"]
    assert '[BlackModel "Beta"]' in g1["pgn"]
    assert '[WhiteWorker "android-pixel-1"]' in g1["pgn"]
    assert '[BlackWorker "linux-gpu-2"]' in g1["pgn"]
    assert '[WhiteRuntime "llama.cpp"]' in g1["pgn"]
    assert '[BlackRuntime "llamafile"]' in g1["pgn"]
    assert "1. e4 { 1.25s, retries=1, worker=android-pixel-1 } e5 { 0.80s, worker=linux-gpu-2, arbiter=1 }" in g1["pgn"]


def test_bundle_404_for_missing_or_malformed_tournament_id(live_http):
    call = live_http["call"]
    assert call("/api/tournaments/999/bundle", session=True)[0] == 404
    assert call("/api/tournaments/0/bundle", session=True)[0] == 404
    assert call("/api/tournaments/abc/bundle", session=True)[0] == 404
    assert call("/api/tournaments/1/extra/bundle", session=True)[0] == 404


def test_bundle_opens_sqlite_in_strict_read_only_mode(tmp_path):
    ro_dir = tmp_path / "readonly"
    ro_dir.mkdir()
    db_path = ro_dir / "arena.sqlite3"
    _create_full_tournament_db(db_path)

    os.chmod(db_path, 0o444)
    os.chmod(ro_dir, 0o555)
    try:
        class FakeHandler:
            def __init__(self):
                self.status = None
                self.headers = {}
                self.body = b""
                self.wfile = self

            def send_json(self, payload, status=200):
                self.status = status
                self.body = json.dumps(payload).encode("utf-8")

            def send_response(self, status):
                self.status = status

            def send_header(self, k, v):
                self.headers[k] = v

            def end_headers(self):
                pass

            def write(self, data):
                self.body += data

        handler = FakeHandler()
        web_panel_read_api.dispatch_panel_read(
            handler, "/api/tournaments/1/bundle", "/api/tournaments/1/bundle", "tester",
            DB=str(db_path), lock=None, state=lambda: {}, get_live=lambda: {},
            search_hf_models=lambda q: [], _read_tournament_events=lambda: [],
            _event_journal=lambda q: {}, tournament_preflight=lambda tid: {},
        )
        assert handler.status == 200
        payload = json.loads(handler.body.decode("utf-8"))
        assert payload["tournament"]["id"] == 1
        assert len(payload["games"]) == 3
    finally:
        os.chmod(ro_dir, 0o755)
        os.chmod(db_path, 0o644)


def test_bundle_legacy_games_schema_without_tournament_id(tmp_path):
    """Legacy DB where games table lacks tournament_id, pairing_id, and inference_metadata_json."""
    db_path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db_path) as c:
        c.executescript("""
            CREATE TABLE league_models(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            INSERT INTO league_models VALUES (1, 'Alpha'), (2, 'Beta');

            CREATE TABLE tournaments(id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL);
            INSERT INTO tournaments VALUES (5, 'Turniej Legacy', 'completed');

            CREATE TABLE tournament_entries(tournament_id INTEGER, model_id INTEGER);
            INSERT INTO tournament_entries VALUES (5, 1), (5, 2);

            CREATE TABLE tournament_pairings(
                id INTEGER PRIMARY KEY, tournament_id INTEGER,
                white_model_id INTEGER, black_model_id INTEGER,
                status TEXT, stage TEXT, game_id INTEGER
            );
            INSERT INTO tournament_pairings VALUES (1, 5, 1, 2, 'completed', 'league', 10);

            CREATE TABLE games(
                id INTEGER PRIMARY KEY, started_at TEXT, ended_at TEXT,
                white_model TEXT, black_model TEXT, result TEXT,
                move_count INTEGER, illegal_attempts INTEGER, avg_move_seconds REAL, pgn TEXT
            );
            INSERT INTO games VALUES (
                10, '2026-01-01T10:00:00Z', '2026-01-01T10:02:00Z',
                'Alpha', 'Beta', '1-0', 2, 0, 0.5,
                '[Event "Legacy"]\n[White "Alpha"]\n[Black "Beta"]\n[Result "1-0"]\n\n1. e4 e5 1-0'
            );
        """)

    class FakeHandler:
        def __init__(self):
            self.status = None
            self.headers = {}
            self.body = b""
            self.wfile = self

        def send_json(self, payload, status=200):
            self.status = status
            self.body = json.dumps(payload).encode("utf-8")

        def send_response(self, status):
            self.status = status

        def send_header(self, k, v):
            self.headers[k] = v

        def end_headers(self):
            pass

        def write(self, data):
            self.body += data

    h = FakeHandler()
    web_panel_read_api.dispatch_panel_read(
        h, "/api/tournaments/5/bundle", "/api/tournaments/5/bundle", "tester",
        DB=str(db_path), lock=None, state=lambda: {}, get_live=lambda: {},
        search_hf_models=lambda q: [], _read_tournament_events=lambda: [],
        _event_journal=lambda q: {}, tournament_preflight=lambda tid: {},
    )
    assert h.status == 200
    assert h.headers["Content-Disposition"] == 'attachment; filename="tournament-5-bundle.json"'
    assert h.headers["Cache-Control"] == "no-store"
    assert h.headers["X-Content-Type-Options"] == "nosniff"

    data = json.loads(h.body.decode("utf-8"))
    assert data["schema_version"] == 1
    assert data["tournament"] == {"id": 5, "name": "Turniej Legacy", "status": "completed"}
    assert [(s["rank"], s["name"], s["points"], s["wins"]) for s in data["standings"]] == [
        (1, "Alpha", 3, 1),
        (2, "Beta", 0, 0),
    ]
    assert data["h2h_matrix"]["matrix"][0]["cells"][1]["wins"] == 1
    assert data["h2h_matrix"]["matrix"][1]["cells"][0]["losses"] == 1
    assert len(data["games"]) == 1
    assert data["games"][0]["id"] == 10
    assert data["games"][0]["moves_count"] == 2
    assert '[WhiteModel "Alpha"]' in data["games"][0]["pgn"]
    assert '[TournamentId "5"]' in data["games"][0]["pgn"]
    assert "1. e4 e5 1-0" in data["games"][0]["pgn"]


def test_bundle_missing_db_returns_404(tmp_path):
    class FakeHandler:
        def __init__(self):
            self.status = None
            self.json_payload = None

        def send_json(self, payload, status=200):
            self.status = status
            self.json_payload = payload

    h = FakeHandler()
    web_panel_read_api.dispatch_panel_read(
        h, "/api/tournaments/1/bundle", "/api/tournaments/1/bundle", "tester",
        DB=str(tmp_path / "does-not-exist.sqlite3"), lock=None, state=lambda: {}, get_live=lambda: {},
        search_hf_models=lambda q: [], _read_tournament_events=lambda: [],
        _event_journal=lambda q: {}, tournament_preflight=lambda tid: {},
    )
    assert h.status == 404


def test_frontend_asset_registration_html_css_and_e2e_allowlists(live_http):
    # Static asset served behind session gate with security headers
    call = live_http["call"]
    assert call("/assets/tournament-bundle.js")[0] == 401
    assert call("/assets/tournament-bundle.js", bearer=live_http["worker_token"])[0] == 401
    status, body, headers = call("/assets/tournament-bundle.js", session=True)
    assert status == 200
    assert body == JS_PATH.read_bytes()
    assert headers["Content-Type"] == "text/javascript; charset=utf-8"
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"

    # HTML wiring: container, link, and script before arena.js
    html = HTML_PATH.read_text(encoding="utf-8")
    assert 'id="tournament-bundle-actions"' in html
    assert 'id="tournament-bundle-export"' in html
    assert 'Eksportuj paczkę turnieju (JSON)' in html
    assert '<script src="/assets/tournament-bundle.js"></script>' in html
    assert html.index("/assets/tournament-bundle.js") < html.index("/assets/arena.js")

    # CSS touch-target sizing & hidden rule
    css = CSS_PATH.read_text(encoding="utf-8")
    assert ".tournament-bundle-actions[hidden]{display:none!important}" in css
    assert "min-height:44px" in css[css.index(".tournament-bundle-link"):]

    # Security: JS never uses innerHTML/outerHTML/insertAdjacentHTML
    js_src = JS_PATH.read_text(encoding="utf-8")
    assert "innerHTML" not in js_src
    assert "outerHTML" not in js_src
    assert "insertAdjacentHTML" not in js_src

    # All 8 E2E allowlists register tournament-bundle
    for rel in E2E_ALLOWLIST_FILES:
        content = (ROOT / rel).read_text(encoding="utf-8")
        assert "tournament-bundle" in content, f"{rel} missing tournament-bundle allowlist"


def test_tournament_bundle_js_behavior_in_node():
    script = """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function makeElement(id) {
  const attrs = new Map();
  return {
    id,
    hidden: true,
    textContent: 'Eksportuj paczkę turnieju (JSON)',
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
  };
}

const actionsEl = makeElement('tournament-bundle-actions');
const linkEl = makeElement('tournament-bundle-export');
const byId = { 'tournament-bundle-actions': actionsEl, 'tournament-bundle-export': linkEl };

const pendingResponses = [];
const windowObj = {
  location: { origin: 'https://arena.example.test' },
  fetch(url) {
    return new Promise((resolve) => {
      pendingResponses.push({ url, resolve });
    });
  },
};

const sandbox = {
  window: windowObj,
  document: { getElementById(id) { return byId[id] || null; } },
  URL,
};
vm.runInNewContext(fs.readFileSync('web/js/tournament-bundle.js', 'utf8'), sandbox);
const api = windowObj.ArenaTournamentBundle;

assert.equal(api.parseTournamentId(7), 7);
assert.equal(api.parseTournamentId('42'), 42);
assert.equal(api.parseTournamentId(0), null);
assert.equal(api.parseTournamentId(-5), null);
assert.equal(api.parseTournamentId('abc'), null);

assert.equal(api.parseTournamentViewUrl('/api/tournaments/7/view'), 7);
assert.equal(api.parseTournamentViewUrl('https://arena.example.test/api/tournaments/15/view?ts=1'), 15);
assert.equal(api.parseTournamentViewUrl('/api/tournaments/0/view'), null);
assert.equal(api.parseTournamentViewUrl('/api/tournaments/7/bundle'), null);
assert.equal(api.parseTournamentViewUrl('/api/tournaments/7/view/extra'), null);

assert.equal(api.buildBundleUrl(7), '/api/tournaments/7/bundle');
assert.equal(api.buildBundleFilename(7), 'tournament-7-bundle.json');
assert.equal(api.buildBundleUrl('bad'), null);
assert.equal(api.buildBundleFilename(0), null);

(async () => {
  // Out-of-order fetch test: request 1 (id=7) starts, then request 2 (id=9) resolves first
  const p1 = windowObj.fetch('/api/tournaments/7/view');
  const p2 = windowObj.fetch('/api/tournaments/9/view');
  assert.equal(pendingResponses.length, 2);

  pendingResponses[1].resolve({
    ok: true,
    clone() {
      return { async json() { return { tournament: { id: 9, name: 'Finał' } }; } };
    },
  });
  await p2;
  await new Promise(r => setImmediate(r));

  assert.equal(actionsEl.hidden, false);
  assert.equal(api.getActiveTournamentId(), 9);
  assert.equal(linkEl.getAttribute('href'), '/api/tournaments/9/bundle');
  assert.equal(linkEl.getAttribute('download'), 'tournament-9-bundle.json');
  assert.ok(linkEl.getAttribute('aria-label').includes('#9 Finał'));

  // Stale first response must NOT overwrite active tournament #9
  pendingResponses[0].resolve({
    ok: true,
    clone() {
      return { async json() { return { tournament: { id: 7, name: 'Stary' } }; } };
    },
  });
  await p1;
  await new Promise(r => setImmediate(r));
  assert.equal(api.getActiveTournamentId(), 9);
  assert.equal(linkEl.getAttribute('href'), '/api/tournaments/9/bundle');

  // Failed /view hides export link
  const p3 = windowObj.fetch('/api/tournaments/999/view');
  pendingResponses[2].resolve({ ok: false, status: 404 });
  await p3;
  await new Promise(r => setImmediate(r));
  assert.equal(actionsEl.hidden, true);
  assert.equal(api.getActiveTournamentId(), null);
  assert.equal(linkEl.getAttribute('href'), '#');
})().catch((err) => { console.error(err); process.exit(1); });
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True)
