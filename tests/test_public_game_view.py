"""Issue #1047: public read-only live view behind a secret link."""
import json
import sqlite3
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

import public_game_view as view
import server
import tournament_checkpoint

ROOT = Path(__file__).resolve().parents[1]
KEY = b"k" * 64
START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
MOVE = {"ply": 1, "san": "e4", "uci": "e2e4", "fen": AFTER_E4, "seconds": 12.5, "worker_id": "SECRET-worker",
        "job_id": "SECRET-job", "response": "SECRET-answer", "model_sha256": "SECRET-sha"}


def set_checkpoint(db, moves=(MOVE,), fen=AFTER_E4):
    tournament_checkpoint.save(db, 10, {
        "schema_version": 1, "tournament_id": 10, "moves": list(moves), "fen": fen, "game_started": "SECRET-time",
        "white": {"name": "Llama", "model_sha256": "SECRET-sha", "inference": "SECRET-settings"},
        "black": {"name": "Qwen4"}})


def set_status(db, status):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE tournaments SET status=? WHERE id=10", (status,))


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "arena.sqlite3"
    with sqlite3.connect(path) as c:
        c.executescript("""
            CREATE TABLE tournaments(id INTEGER PRIMARY KEY,name TEXT,status TEXT);
            CREATE TABLE tournament_pairings(id INTEGER PRIMARY KEY,tournament_id INTEGER,status TEXT,game_id INTEGER);
            CREATE TABLE games(id INTEGER PRIMARY KEY,tournament_id INTEGER,pairing_id INTEGER,white_model TEXT,
                black_model TEXT,result TEXT,move_count INTEGER,inference_metadata_json TEXT,failure_fen TEXT,
                failure_reason TEXT);
            INSERT INTO tournaments VALUES(10,'Test telefonów','running'),(11,'SECRET-other','running');
            INSERT INTO tournament_pairings VALUES(1,10,'completed',5),(2,10,'running',NULL);""")
        c.execute("INSERT INTO games VALUES(5,10,1,'Qwen4','Llama','1-0',1,?,NULL,'SECRET-reason')", (json.dumps([MOVE]),))
    tournament_checkpoint.ensure_schema(path)
    set_checkpoint(path)
    key = tmp_path / "view.key"
    key.write_bytes(KEY + b"\n")
    monkeypatch.setenv(view.KEY_ENV, str(key))
    monkeypatch.setattr(server, "DB", path)
    monkeypatch.setattr(view, "_limiter", view.RateLimiter(limit=1000, window=60))
    monkeypatch.setattr(view, "CACHE_SECONDS", 0)
    view._cache.clear()
    return path


@pytest.fixture
def get():
    listener = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=listener.serve_forever)
    thread.start()

    def request(path):
        try:
            response = urlopen(f"http://127.0.0.1:{listener.server_port}{path}", timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, response.headers, response.read().decode("utf-8")

    yield request
    listener.shutdown()
    thread.join(timeout=5)
    listener.server_close()


LINK = view.link_path(KEY, 10)


def test_running_game_is_public_and_holds_only_listed_fields(db, get):
    status, headers, text = get(LINK + "/stan.json")
    assert status == 200 and headers["Cache-Control"] == "no-store" and "SECRET" not in text
    assert json.loads(text) == {
        "tournament": {"number": 10, "name": "Test telefonów", "status": "running", "games_planned": 2,
                       "games_finished": 1},
        "score": [{"name": "Qwen4", "points": 1}, {"name": "Llama", "points": 0}],
        "game": {"number": 2, "finished": False, "result": None, "white": "Llama", "black": "Qwen4", "fen": AFTER_E4,
                 "moves": [{"uci": "e2e4", "san": "e4"}]},
        "results": [{"number": 1, "white": "Qwen4", "black": "Llama", "result": "1-0", "moves": 1}]}


def test_between_games_the_last_position_stays(db, get):
    tournament_checkpoint.delete(db, 10)
    game = json.loads(get(LINK + "/stan.json")[2])["game"]
    assert (game["number"], game["finished"], game["result"], game["fen"]) == (1, True, "1-0", AFTER_E4)


@pytest.mark.parametrize("status", ["planned", "stopped", "failed", "completed"])
def test_board_is_not_sent_when_the_tournament_is_not_running(db, get, status):
    set_status(db, status)
    code, _, text = get(LINK + "/stan.json")
    data = json.loads(text)
    assert code == 200 and data["game"] is None and AFTER_E4 not in text and len(data["results"]) == 1
    set_status(db, "running")
    assert json.loads(get(LINK + "/stan.json")[2])["game"]["number"] == 2


def test_page_has_strict_headers_and_no_inline_code(db, get):
    status, headers, text = get(LINK)
    assert status == 200 and headers["Content-Security-Policy"] == view.CSP and "unsafe" not in view.CSP
    assert headers["Referrer-Policy"] == "no-referrer" and "noindex" in headers["X-Robots-Tag"]
    assert "<style" not in text and " style=" not in text and "<form" not in text and "<button" not in text


def test_every_file_is_served_without_a_session_and_nothing_else(db, get):
    for name in view.FILES:
        assert get(f"/podglad/plik/{name}")[0] == 200
    for name in ("../../server.py", "arena.js", "", "wK.svg/", "%2e%2e/server.py"):
        assert get(f"/podglad/plik/{name}")[0] == 404


def test_wrong_links_look_the_same(db, get):
    code = LINK.rsplit("-", 1)[1]
    unknown = view.link_path(KEY, 99)
    answers = [get(path) for path in (
        f"/podglad/11-{code}", f"/podglad/10-{'0' * 32}", "/podglad/10", "/podglad/", LINK + "/", f"/podglad/10-{code.upper()}",
        LINK + "/stan.json/x", unknown, view.link_path(b"x" * 64, 10))]
    assert {(status, text) for status, _, text in answers} == {(404, '{"error": "Nie znaleziono podglądu"}')}


@pytest.mark.parametrize("content", [None, b"", b"short"])
def test_view_is_off_without_a_usable_key(db, get, monkeypatch, tmp_path, content):
    if content is None:
        monkeypatch.delenv(view.KEY_ENV)
    else:
        (tmp_path / "view.key").write_bytes(content)
    assert get(LINK)[0] == get("/podglad/plik/live-view.js")[0] == 404


def test_other_panel_data_still_needs_a_session(db, get):
    assert get("/api/live")[0] == get("/assets/arena.js")[0] == 401


def test_limit_counts_only_valid_links(db, get, monkeypatch):
    monkeypatch.setattr(view, "_limiter", view.RateLimiter(limit=2, window=60))
    for _ in range(5):
        assert get(f"/podglad/10-{'0' * 32}")[0] == 404
    assert [get(LINK)[0] for _ in range(3)] == [200, 200, 429]


def test_viewers_share_one_read_and_the_database_is_read_only(db, monkeypatch):
    monkeypatch.setattr(view, "CACHE_SECONDS", 60)
    first = view._cached_snapshot(db, 10)
    set_status(db, "completed")
    assert view._cached_snapshot(db, 10) is first
    missing = db.with_name("missing.sqlite3")
    with pytest.raises(sqlite3.OperationalError):
        view.snapshot(missing, 10)
    assert not missing.exists()


def test_damaged_data_is_left_out(db):
    set_checkpoint(db, [MOVE, {"uci": "<script>", "san": "x"}], fen="<script>")
    game = view.snapshot(db, 10)["game"]
    assert game["fen"] is None and game["moves"] == [{"uci": "e2e4", "san": "e4"}]
    with sqlite3.connect(db) as c:
        c.execute("UPDATE tournament_checkpoints SET sha256='bad'")
    assert view.snapshot(db, 10)["game"]["finished"] is True


def test_script_creates_a_private_key_once_and_prints_a_working_link(db, get, tmp_path, monkeypatch):
    key = tmp_path / "new.key"

    def run(*args):
        return subprocess.run([sys.executable, str(ROOT / "scripts/public_view_link.py"), "--key-file", str(key), *args],
                              capture_output=True, text=True, timeout=30)

    assert run("--create-key").returncode == 0 and key.stat().st_mode & 0o777 == 0o600
    saved = key.read_bytes()
    assert run("--create-key").returncode == 1 and key.read_bytes() == saved
    link = run("--origin", "https://arena.example/", "10").stdout.strip()
    assert link.startswith("https://arena.example/podglad/10-")
    monkeypatch.setenv(view.KEY_ENV, str(key))
    assert get(link.removeprefix("https://arena.example"))[0] == 200 and get(LINK)[0] == 404


@pytest.mark.parametrize("raw,short", [
    ("unsloth/Llama-3.2-3B-Instruct-GGUF [Llama-3.2-3B-Instruct-UD-IQ3_XXS.gguf]", "Llama 3.2 3B"),
    ("SmolLM2-135M-Instruct-Q4_K_M", "SmolLM2 135M"),
    ("Qwen4-35B-A3B (nord)", "Qwen4 35B A3B (nord)"),
])
def test_model_names_are_short(raw, short):
    assert view._short(raw) == short


def test_two_quantizations_of_one_model_keep_their_full_names():
    names = ["Llama-3B-Q4_K_M", "Llama-3B-Q8_0", "Qwen4"]
    assert view._labels(names) == {name: name for name in names}


def test_permanent_link_shows_the_running_or_else_the_newest_tournament(db, get):
    latest = view.link_path(KEY, view.LATEST)
    assert latest.startswith("/podglad/najnowszy-") and get(latest)[0] == 200
    set_status(db, "completed")
    assert json.loads(get(latest + "/stan.json")[2])["tournament"]["number"] == 11
    set_status(db, "running")
    with sqlite3.connect(db) as c:
        c.execute("UPDATE tournaments SET status='completed' WHERE id=11")
    assert json.loads(get(latest + "/stan.json")[2])["tournament"]["number"] == 10
    # Neither code opens the other kind of link.
    assert get(f"/podglad/najnowszy-{LINK.rsplit('-', 1)[1]}")[0] == 404
    assert get(f"/podglad/10-{latest.rsplit('-', 1)[1]}")[0] == 404


def test_script_prints_the_permanent_link(db, tmp_path):
    out = subprocess.run([sys.executable, str(ROOT / "scripts/public_view_link.py"), "--key-file",
                          str(tmp_path / "view.key"), "--latest"], capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == view.link_path(KEY, view.LATEST)
