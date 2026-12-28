"""Public, read-only live view of one tournament behind a secret link (#1047).

Marcin gives the link to anyone; no login is needed. It shows the board, the
moves and the results, and nothing else. The view is OFF until the server has a
key file (ARENA_PUBLIC_VIEW_KEY_FILE). A link carries an HMAC of the tournament
number, so it cannot be guessed or changed to another tournament, and replacing
the key file revokes every link. The board and moves are sent only while the
tournament is running; at other times the link gives just the finished results.

GET /podglad/<id>-<code>            page
GET /podglad/<id>-<code>/stan.json  what the page shows
GET /podglad/plik/<name>            script, style and pieces (fixed list)

/podglad/najnowszy-<code> is one permanent link (#1070): it always shows the
running tournament, or else the newest one, so its holder also sees future ones.

scripts/public_view_link.py makes the key and prints links.
"""
from collections import Counter
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from remote_worker_http_ingest import RateLimiter
import tournament_checkpoint

KEY_ENV = "ARENA_PUBLIC_VIEW_KEY_FILE"
PREFIX = "/podglad/"
MIN_KEY = 32
CACHE_SECONDS = 2
MAX_RESULTS = 50
REQUESTS_PER_MINUTE = 1200
LATEST = "najnowszy"
_LINK = re.compile(r"/podglad/([1-9][0-9]{0,17}|najnowszy)-([0-9a-f]{32})(/stan\.json)?")
_UCI = re.compile(r"[a-h][1-8][a-h][1-8][qrbn]?")
_FEN = re.compile(r"[1-8pnbrqkPNBRQK/]{15,71} [wb] [-A-Za-z0-9 ]{3,40}")
RESULTS = frozenset(("1-0", "0-1", "1/2-1/2"))

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
HEADERS = (("Referrer-Policy", "no-referrer"), ("X-Robots-Tag", "noindex, nofollow"),
           ("Content-Security-Policy", CSP))
FILES = {
    "live-view.js": ("web/js/live-view.js", "text/javascript; charset=utf-8"),
    "live-view.css": ("web/css/live-view.css", "text/css; charset=utf-8"),
    **{f"{color}{piece}.svg": (f"web/pieces/cburnett/{color}{piece}.svg", "image/svg+xml")
       for color in "wb" for piece in "KQRBNP"},
}

# Only holders of a valid link reach the limiter, so a stranger cannot use up its budget.
_limiter = RateLimiter(limit=REQUESTS_PER_MINUTE, window=60)
_cache = {}
_cache_lock = threading.Lock()


def _key():
    """The server's key, or None when the view is off or the file is unusable."""
    path = os.environ.get(KEY_ENV)
    if not path:
        return None
    try:
        with open(path, "rb") as source:
            key = source.read(1024).strip()
    except OSError:
        return None
    return key if len(key) >= MIN_KEY else None


def _target(tournament_id):
    return LATEST if tournament_id == LATEST else int(tournament_id)


def link_code(key, tournament_id):
    message = f"arena-public-view:v1:{_target(tournament_id)}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()[:32]


def link_path(key, tournament_id):
    return f"{PREFIX}{_target(tournament_id)}-{link_code(key, tournament_id)}"


def _text(value, limit=96):
    return value[:limit] if isinstance(value, str) else ""


def _moves(raw):
    """Notation of the moves only: never answers, times or Worker identifiers."""
    moves = []
    for item in raw if isinstance(raw, list) else ():
        uci = item.get("uci") if isinstance(item, dict) else None
        if not isinstance(uci, str) or not _UCI.fullmatch(uci):
            break
        moves.append({"uci": uci, "san": _text(item.get("san"), 16) or uci})
    return moves


def _fen(*candidates):
    return next((fen for fen in candidates if isinstance(fen, str) and _FEN.fullmatch(fen)), None)


def _last_fen(raw):
    last = raw[-1] if isinstance(raw, list) and raw else None
    return last.get("fen") if isinstance(last, dict) else None


def _result(value):
    return value if value in RESULTS else None


def _short(name):
    """"unsloth/Llama-3.2-3B-Instruct-GGUF [file.gguf]" reads as "Llama 3.2 3B"."""
    short = name.split(" [", 1)[0].rsplit("/", 1)[-1]
    short = re.sub(r"(?i)-GGUF$", "", short)
    short = re.sub(r"(?i)-(?:UD-)?I?Q[0-9][A-Za-z0-9_]*$", "", short)
    short = re.sub(r"(?i)-(?:Instruct|Chat)(?=-| |$)", "", short)
    return short.replace("-", " ").strip() or name


def _labels(names):
    """Short names, except where two different models would then look the same."""
    short = {name: _short(name) for name in set(names)}
    clashes = {label for label, count in Counter(short.values()).items() if count > 1}
    return {name: _text(name if label in clashes else label) for name, label in short.items()}


def _score(rows):
    points = {}
    for white, black, result in rows:
        if result not in RESULTS or not isinstance(white, str) or not isinstance(black, str):
            continue
        white_points = {"1-0": 1, "0-1": 0, "1/2-1/2": 0.5}[result]
        points[white] = points.get(white, 0) + white_points
        points[black] = points.get(black, 0) + 1 - white_points
    return sorted(points.items(), key=lambda item: (-item[1], item[0]))


def snapshot(db_path, tournament_id):
    """Everything the page may show, built field by field; None for no such tournament."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        if tournament_id == LATEST:
            newest = db.execute("SELECT id FROM tournaments ORDER BY status='running' DESC,id DESC LIMIT 1").fetchone()
            if newest is None:
                return None
            tournament_id = newest[0]
        row = db.execute("SELECT name,status FROM tournaments WHERE id=?", (tournament_id,)).fetchone()
        if row is None:
            return None
        planned = db.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=?",
                             (tournament_id,)).fetchone()[0]
        joined = ("FROM tournament_pairings p JOIN games g ON g.id=p.game_id AND g.tournament_id=p.tournament_id "
                  "WHERE p.tournament_id=?")
        finished = db.execute(f"SELECT COUNT(*) {joined}", (tournament_id,)).fetchone()[0]
        games = db.execute(f"SELECT g.white_model,g.black_model,g.result,g.move_count {joined} "
                           "ORDER BY g.id DESC LIMIT ?", (tournament_id, MAX_RESULTS)).fetchall()
        outcomes = db.execute(f"SELECT g.white_model,g.black_model,g.result {joined}", (tournament_id,)).fetchall()
        active = row[1] == "running"
        checkpoint = last = None
        if active:
            try:
                checkpoint = tournament_checkpoint.load_from_connection(db, tournament_id)
            except ValueError:
                pass  # damaged: the Arena itself refuses it too
        if active and checkpoint is None and games:
            last = db.execute(f"SELECT g.white_model,g.black_model,g.result,g.inference_metadata_json,g.failure_fen "
                              f"{joined} ORDER BY g.id DESC LIMIT 1", (tournament_id,)).fetchone()
    game = None
    if checkpoint is not None:
        raw = checkpoint.get("moves")
        game = {"number": finished + 1, "finished": False, "result": None,
                "white": _text((checkpoint.get("white") or {}).get("name"), 200),
                "black": _text((checkpoint.get("black") or {}).get("name"), 200),
                "fen": _fen(checkpoint.get("fen"), _last_fen(raw)), "moves": _moves(raw)}
    elif last is not None:
        try:
            raw = json.loads(last[3])
        except (TypeError, ValueError):
            raw = []
        game = {"number": finished, "finished": True, "result": _result(last[2]),
                "white": _text(last[0], 200), "black": _text(last[1], 200),
                "fen": _fen(_last_fen(raw), last[4]), "moves": _moves(raw)}
    score = _score(outcomes)
    names = [name for name, _ in score]
    names += [name for white, black, _, _ in games for name in (white, black) if isinstance(name, str)]
    if game is not None:
        names += [game["white"], game["black"]]
    labels = _labels(names)
    if game is not None:
        game["white"], game["black"] = labels[game["white"]], labels[game["black"]]
    return {"tournament": {"number": tournament_id, "name": _text(row[0]), "status": _text(row[1], 16), "games_planned": planned,
                           "games_finished": finished},
            "game": game,
            "score": [{"name": labels[name], "points": value} for name, value in score],
            "results": [{"number": finished - index, "white": labels.get(white, ""), "black": labels.get(black, ""),
                         "result": _result(result), "moves": count}
                        for index, (white, black, result, count) in enumerate(games)]}


def _cached_snapshot(db_path, tournament_id):
    """At most one database read per tournament every CACHE_SECONDS, for any number of viewers."""
    with _cache_lock:
        key, now = (str(db_path), tournament_id), time.monotonic()
        saved = _cache.get(key)
        if saved is None or now - saved[0] >= CACHE_SECONDS:
            saved = (now, snapshot(db_path, tournament_id))
            if len(_cache) >= 64:
                _cache.clear()
            _cache[key] = saved
        return saved[1]


PAGE = """<!doctype html>
<html lang="pl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><meta name="referrer" content="no-referrer">
<title>Partia na żywo · AI Chess Arena</title>
<link rel="icon" href="/favicon.svg"><link rel="stylesheet" href="/podglad/plik/live-view.css">
</head><body><main>
<header><p class="kicker">AI Chess Arena · podgląd na żywo</p><h1 id="title">Wczytuję partię…</h1>
<p id="status" role="status"></p><p id="score" hidden></p></header>
<div class="layout">
<section id="game" aria-label="Szachownica" hidden>
<p class="player" id="black"></p>
<div id="board" class="board" role="img" aria-label="Szachownica"></div>
<p class="player" id="white"></p>
<ul id="last-moves" aria-label="Ostatnie ruchy" hidden></ul>
</section>
<div class="side">
<section id="moves-box" aria-labelledby="moves-title" hidden><h2 id="moves-title">Ruchy</h2>
<ol id="moves" tabindex="0" aria-labelledby="moves-title"></ol><p id="no-moves">Nie ma jeszcze ruchów.</p></section>
<section id="results-box" aria-labelledby="results-title" hidden><h2 id="results-title">Zakończone partie</h2>
<ul id="results"></ul></section>
</div></div>
<noscript><p>Podgląd wymaga włączonego JavaScriptu.</p></noscript>
</main><script src="/podglad/plik/live-view.js"></script></body></html>
"""


def _send(handler, body, content_type, cache="no-store"):
    handler.send_response(200)
    for name, value in (("Content-Type", content_type), ("Content-Length", str(len(body))),
                        ("Cache-Control", cache), ("X-Content-Type-Options", "nosniff"), *HEADERS):
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(body)


def send(handler, root, path, db_path):
    """Answer the public view addresses; False for any other path.

    Off, a wrong code and an unknown tournament all give the same 404.
    """
    if not path.startswith(PREFIX):
        return False
    key = _key()
    missing = ({"error": "Nie znaleziono podglądu"}, 404, HEADERS)
    if key is None:
        handler.send_json(*missing)
        return True
    entry = FILES.get(path.removeprefix(PREFIX + "plik/"))
    if entry is not None and path.startswith(PREFIX + "plik/"):
        _send(handler, (root / entry[0]).read_bytes(), entry[1], "public, max-age=300")
        return True
    match = _LINK.fullmatch(path)
    if match is None or not hmac.compare_digest(match[2], link_code(key, match[1])):
        handler.send_json(*missing)
        return True
    if not _limiter.allow(match[1]):
        handler.send_json({"error": "Za dużo zapytań. Spróbuj za chwilę."}, 429, (*HEADERS, ("Retry-After", "30")))
        return True
    try:
        data = _cached_snapshot(db_path, _target(match[1]))
    except sqlite3.Error:
        handler.send_json({"error": "Podgląd jest chwilowo niedostępny"}, 503, HEADERS)
        return True
    if data is None:
        handler.send_json(*missing)
    elif match[3]:
        handler.send_json(data, 200, HEADERS)
    else:
        _send(handler, PAGE.encode(), "text/html; charset=utf-8")
    return True
