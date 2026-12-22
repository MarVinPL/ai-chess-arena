"""Fallback page with Worker downloads on the Arena server (#949).

The apps point here when their usual source of release information is gone. It
is built only from the copies on this server (scripts/worker_release_mirror.py),
so it works without GitHub, and it never downloads anything.

GET /aktualizacje               page for a person: public, no scripts
GET /aktualizacje/windows.json  second updater endpoint of the Windows Worker
"""
import base64
import functools
import hashlib
import html
import json
import os
import re
import time
from pathlib import Path

import android_release_feed

PAGE = "/aktualizacje"
WINDOWS = "/aktualizacje/windows.json"
ROOT = Path("/var/www/arena-releases")
WINDOWS_MANIFEST = "windows-latest.json"
FILES = "https://apk.148-113-182-137.sslip.io/"
GITHUB = "https://github.com/MarVinPL/ai-chess-arena/releases/download/"
MAX_JSON = 256 * 1024
# Path of the private Qwen4 test index on this server; its address is not public.
TEST_INDEX_ENV = "ARENA_QWEN4_TEST_INDEX"
TEST_APP = "worker-android-qwen4-test"
UNREADABLE = (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError,
              android_release_feed.registry.RegistryError)

STYLE = """
:root{color-scheme:light dark;--bg:#f3f5f7;--card:#fff;--text:#17212b;--muted:#52616f;--line:#d5dde4;--accent:#0b6b61;--on:#fff}
@media(prefers-color-scheme:dark){:root{--bg:#0b1117;--card:#121b24;--text:#e8eef3;--muted:#a3b1bd;--line:#2a3845;--accent:#5fd6c6;--on:#06201d}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,sans-serif}
main{max-width:680px;margin:0 auto;padding:24px 16px 48px}h1{font-size:1.6rem;line-height:1.2;margin:0 0 8px}h2{font-size:1.15rem;margin:0}
p{margin:8px 0}.muted{color:var(--muted);font-size:.92rem}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-top:16px}
.get{display:block;text-align:center;background:var(--accent);color:var(--on);font-weight:600;text-decoration:none;border-radius:10px;padding:13px 16px;margin:12px 0}
.get:focus-visible{outline:3px solid var(--text);outline-offset:2px}code{font-size:.8rem;overflow-wrap:anywhere}a{color:var(--accent)}
"""
CSP = ("default-src 'none'; style-src 'sha256-"
       + base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()
       + "'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _require(condition):
    if not condition:
        raise ValueError("invalid release copy")


def _read(path):
    with path.open("rb") as source:
        data = source.read(MAX_JSON + 1)
    _require(len(data) <= MAX_JSON)
    return data


def android_releases(root):
    """Newest copy of each channel; a pre-release older than Latest is left out."""
    newest = {}
    for row in android_release_feed.parse_candidates(_read(root / android_release_feed.MIRROR_FILE.name)):
        copy = root / row["release_tag"] / row["asset_name"]
        if copy.is_file() and copy.stat().st_size == row["asset_size"]:
            newest[row["channel"]] = {
                "version": row["version_name"], "code": row["version_code"], "size": row["asset_size"],
                "sha256": row["signed_apk_sha256"],
                "url": f"{FILES}releases/{row['release_tag']}/{row['asset_name']}"}
    latest, test = newest.get("Latest"), newest.get("Pre-release")
    if latest and test and test["code"] < latest["code"]:
        test = None
    return latest, test


def windows_manifest(root):
    """The published updater manifest with the address of the copy on this server.

    The app checks the signature of the installer with its own key, so a changed
    address cannot make it accept a different file.
    """
    data = json.loads(_read(root / WINDOWS_MANIFEST))
    version, platform = data["version"], data["platforms"]["windows-x86_64"]
    _require(re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,9}){2}", version) is not None)
    path = f"worker-windows-v{version}/AI.Chess.Arena.Worker_{version}_x64-setup.exe"
    _require(platform["url"] == GITHUB + path and isinstance(platform["signature"], str))
    _require((root / path).is_file())
    return {"version": version, "notes": str(data.get("notes") or ""), "pub_date": data["pub_date"],
            "platforms": {"windows-x86_64": {"signature": platform["signature"],
                                             "url": f"{FILES}releases/{path}"}}}


@functools.lru_cache(maxsize=4)
def _sha256(path, _mtime, _size):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def windows_release(root):
    manifest = windows_manifest(root)
    url = manifest["platforms"]["windows-x86_64"]["url"]
    copy = root / url.removeprefix(f"{FILES}releases/")
    info = copy.stat()
    return {"version": manifest["version"], "size": info.st_size, "url": url,
            "sha256": _sha256(str(copy), info.st_mtime_ns, info.st_size)}


def test_release(index):
    row = json.loads(_read(Path(index)))["apps"][TEST_APP]["prerelease"]
    [file] = row["files"]
    code = row["version_code"]
    _require(type(code) is int and type(file["size"]) is int)
    _require(re.fullmatch(re.escape(FILES) + rf"qwen4-test/[0-9A-Za-z_-]+/worker-qwen4-test-{code}\.apk",
                          file["url"]) is not None)
    return {"version": str(row["version"]), "code": code, "size": file["size"],
            "sha256": str(file["sha256"]), "url": file["url"]}


def _section(title, release, note):
    if release is None:
        return f"<section><h2>{title}</h2><p>Brak kopii na serwerze.</p></section>"
    e = {key: html.escape(str(value), quote=True) for key, value in release.items()}
    code = f", kompilacja {e['code']}" if "code" in e else ""
    return (f"<section><h2>{title}</h2><p>Wersja {e['version']}{code}</p>"
            f"<a class=\"get\" href=\"{e['url']}\">Pobierz ({release['size'] / 1e6:.0f} MB)</a>"
            f"<p class=\"muted\">{note}</p><p class=\"muted\">SHA-256: <code>{e['sha256']}</code></p></section>")


def _safe(load, *args, default=None):
    try:
        return load(*args)
    except UNREADABLE:
        return default


def render(root=ROOT, admin=False):
    latest, test = _safe(android_releases, root, default=(None, None))
    over = "Zainstaluj na obecnej aplikacji. Nie odinstalowuj jej, bo stracisz token i pobrane modele."
    parts = [_section("Worker na Androida", latest, over)]
    if test:
        parts.append(_section("Worker na Androida, wydanie testowe", test, over))
    parts.append(_section("Worker na Windows", _safe(windows_release, root),
                          "Windows może ostrzec przed nieznanym wydawcą. Porównaj wtedy SHA-256 pliku."))
    index = os.environ.get(TEST_INDEX_ENV)
    if index and admin:
        parts.append(_section("Worker Nord test", _safe(test_release, index), over))
    elif index:
        parts.append("<section><h2>Worker Nord test</h2><p>Tę aplikację pobierzesz po zalogowaniu do panelu jako "
                     "administrator.</p><p><a href=\"/login\">Zaloguj się</a>, a potem wróć na tę stronę.</p></section>")
    checked = _safe(lambda: (root / android_release_feed.MIRROR_FILE.name).stat().st_mtime)
    when = (time.strftime("%d.%m.%Y %H:%M UTC", time.gmtime(checked)) if checked else "nieznane")
    return ("<!doctype html><html lang=\"pl\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<meta name=\"robots\" content=\"noindex\"><title>Aktualizacje Workera</title>"
            f"<link rel=\"icon\" href=\"/favicon.svg\"><style>{STYLE}</style></head><body><main>"
            "<h1>Aktualizacje Workera</h1><p>Strona zapasowa. Skorzystaj z niej, gdy aplikacja nie może sama "
            "sprawdzić lub pobrać nowej wersji.</p>"
            f"<p class=\"muted\">Ostatnie sprawdzenie nowych wydań: {when}</p>{''.join(parts)}</main></body></html>")


def _is_admin(handler):
    authority = handler._v2_authority()
    if authority is None:
        return bool(handler.authenticated_user())
    cookies = handler.headers.get_all("Cookie") or []
    principal = authority.principal(cookies[0]) if len(cookies) == 1 else None
    return principal is not None and principal.role.value == "ADMIN"


def send(handler, path):
    """Answer the two public addresses; False for any other path."""
    if path == WINDOWS:
        manifest = _safe(windows_manifest, ROOT)
        handler.send_json(manifest or {"error": "Brak kopii wydania Windows"}, 200 if manifest else 503)
        return True
    if path != PAGE:
        return False
    body = render(ROOT, _is_admin(handler)).encode("utf-8")
    handler.send_response(200)
    for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                        ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                        ("Referrer-Policy", "no-referrer"), ("Content-Security-Policy", CSP)):
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(body)
    return True
