"""Contract: panel HTML assets, server allowlist and Browser E2E fixtures agree (Issue #689).

Every ``/assets/...`` stylesheet or script referenced by ``index.html`` and
``remote_workers.html`` must be served by the exact allowlist in
``web_panel_assets.py`` from an existing file under ``web/``, and every Browser
E2E fixture that loads a page must allow all of that page's assets. The E2E
fixtures use four different allowlist notations; each is parsed explicitly, and
a fixture whose notation is not recognised fails instead of passing silently.
"""
import io
import pathlib
import re
import shutil
import subprocess
import unittest

import server


ROOT = pathlib.Path(__file__).resolve().parents[1]
E2E = ROOT / "tests" / "e2e"

PAGE_FIXTURES = {
    "index.html": (
        "panel-interaction.cjs",
        "panel-reflow.cjs",
        "piece-inventory.cjs",
        "piece-styles.cjs",
        "tournament-control.cjs",
        "tournament-events.cjs",
        "tournament-statistics.cjs",
        "visual-preview.cjs",
    ),
    "remote_workers.html": (
        "remote-workers.cjs",
        "visual-preview.cjs",
    ),
    "graph.html": (
        "arena-graph.cjs",
    ),
    # web-accounts.cjs runs against the real server, so it has no allowlist of its own.
    "users.html": (),
}

_LINK_RE = re.compile(r'<link\b[^>]*\brel="stylesheet"[^>]*\bhref="(/assets/[^"]+)"')
_SCRIPT_RE = re.compile(r'<script\b[^>]*\bsrc="(/assets/[^"]+)"')
_ANY_ASSET_RE = re.compile(r'(?:href|src)="(/assets/[^"]*)"')

# Notation 1: literal URL keys, e.g. '/assets/arena.css':'web/css/arena.css'.
_LITERAL_URL_RE = re.compile(r"""['"](/assets/[A-Za-z0-9._/-]+\.(?:css|js))['"]""")
# Notation 2: Map entries of a file name and its folder, e.g. ['arena.css', 'css'].
_NAME_FOLDER_RE = re.compile(r"""\[\s*['"]([A-Za-z0-9._-]+\.(css|js))['"]\s*,\s*['"](css|js)['"]\s*\]""")
# Notation 3: one regex alternation, e.g. /^\/assets\/(arena|navigation)\.(css|js)$/.
_REGEX_GROUP_RE = re.compile(r"""\\/assets\\/\(([A-Za-z0-9|_-]+)\)\\\.\(((?:css|js)(?:\|(?:css|js))*)\)\$""")
# Notation 4: name arrays mapped to URLs, e.g. ['arena','eval-bar'].map(n=>['/assets/'+n+'.css', ...
_MAPPED_ARRAY_RE = re.compile(
    r"""\[([^\[\]]*)\]\s*\.map\(\s*(\w+)\s*=>\s*\[\s*['"]/assets/['"]\s*\+\s*\2\s*\+\s*['"]\.(css|js)['"]""")
_STRING_RE = re.compile(r"""['"]([A-Za-z0-9._-]+)['"]""")
# A string literal (not a regex) joining names with "|" and ending in an asset suffix.
_JOINED_LITERAL_RE = re.compile(r"""['"][A-Za-z0-9._/-]*\|[A-Za-z0-9._/|-]*\.(?:css|js)['"]""")


def page_assets(page):
    html = (ROOT / page).read_text(encoding="utf-8")
    return set(_LINK_RE.findall(html)) | set(_SCRIPT_RE.findall(html))


def fixture_allowlist(source):
    """Return the /assets/ URLs a fixture serves, using every known notation."""
    allowed = set(_LITERAL_URL_RE.findall(source))
    for name, ext, folder in _NAME_FOLDER_RE.findall(source):
        if ext == folder:
            allowed.add("/assets/" + name)
    for names, exts in _REGEX_GROUP_RE.findall(source):
        allowed.update(f"/assets/{n}.{e}" for n in names.split("|") for e in exts.split("|"))
    for array, _, ext in _MAPPED_ARRAY_RE.findall(source):
        allowed.update(f"/assets/{n}.{ext}" for n in _STRING_RE.findall(array))
    return allowed


class ResponseCapture:
    def __init__(self):
        self.wfile = io.BytesIO()
        self.status = None
        self.headers = {}
        self.error = None

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.headers[name] = value

    def end_headers(self):
        pass

    def send_error(self, status):
        self.error = status


class AllowlistParserTests(unittest.TestCase):
    """The parser itself must recognise each notation and nothing more."""

    def test_each_notation_is_recognised(self):
        cases = {
            "{'/assets/a.css':'web/css/a.css'}": {"/assets/a.css"},
            "new Map([['a.js', 'js'], ['b.css', 'css']])": {"/assets/a.js", "/assets/b.css"},
            r"/^\/assets\/(a|b-c)\.(css|js)$/": {
                "/assets/a.css", "/assets/a.js", "/assets/b-c.css", "/assets/b-c.js"},
            "...['a','b'].map(n=>['/assets/'+n+'.css',['web/css/'+n+'.css','text/css']])": {
                "/assets/a.css", "/assets/b.css"},
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(fixture_allowlist(source), expected)

    def test_mismatched_folder_and_joined_names_are_not_allowed(self):
        self.assertEqual(fixture_allowlist("[['a.css', 'js']]"), set())
        self.assertNotIn("/assets/a|b.css", fixture_allowlist("['/assets/a|b.css']"))
        self.assertTrue(_JOINED_LITERAL_RE.search("['move-telemetry|replay-player.css', 'css']"))
        self.assertIsNone(_JOINED_LITERAL_RE.search(r"/^\/assets\/(a|b)\.(css|js)$/"))


class PanelAssetParityTests(unittest.TestCase):
    def test_pages_reference_assets_only_through_link_or_script(self):
        for page in PAGE_FIXTURES:
            with self.subTest(page=page):
                html = (ROOT / page).read_text(encoding="utf-8")
                referenced = set(_ANY_ASSET_RE.findall(html))
                self.assertTrue(referenced, page)
                self.assertEqual(referenced, page_assets(page))

    def test_every_page_asset_is_served_by_the_exact_allowlist(self):
        for page in PAGE_FIXTURES:
            for url in sorted(page_assets(page)):
                with self.subTest(page=page, url=url):
                    response = ResponseCapture()
                    server.Handler.send_panel_asset(response, url)
                    self.assertIsNone(response.error, f"{url} missing from web_panel_assets.py")
                    self.assertEqual(response.status, 200)
                    expected = "text/css" if url.endswith(".css") else "text/javascript"
                    self.assertTrue(response.headers["Content-Type"].startswith(expected))
                    folder = "css" if url.endswith(".css") else "js"
                    source = ROOT / "web" / folder / url.removeprefix("/assets/")
                    self.assertTrue(source.is_file(), source)
                    self.assertEqual(response.wfile.getvalue(), source.read_bytes())

    def test_every_e2e_fixture_allows_all_assets_of_its_page(self):
        for page, fixtures in PAGE_FIXTURES.items():
            required = page_assets(page)
            for name in fixtures:
                with self.subTest(page=page, fixture=name):
                    allowed = fixture_allowlist((E2E / name).read_text(encoding="utf-8"))
                    self.assertTrue(allowed, f"{name}: no recognised asset allowlist notation")
                    missing = sorted(required - allowed)
                    self.assertEqual(missing, [], f"{name} does not allow {missing} used by {page}")

    def test_e2e_fixture_files_map_to_the_served_files(self):
        pair = re.compile(r"""['"](/assets/[A-Za-z0-9._-]+\.(?:css|js))['"]\s*:\s*\[?\s*['"](web/[^'"]+)['"]""")
        for name in sorted({n for names in PAGE_FIXTURES.values() for n in names}):
            for url, target in pair.findall((E2E / name).read_text(encoding="utf-8")):
                with self.subTest(fixture=name, url=url):
                    folder = "css" if url.endswith(".css") else "js"
                    self.assertEqual(target, f"web/{folder}/{url.removeprefix('/assets/')}")
                    self.assertTrue((ROOT / target).is_file(), target)

    def test_no_joined_asset_names_outside_regex_literals(self):
        for script in sorted(E2E.glob("*.cjs")):
            with self.subTest(script=script.name):
                found = _JOINED_LITERAL_RE.findall(script.read_text(encoding="utf-8"))
                self.assertEqual(found, [], f"{script.name}: joined asset entry {found}")

    def test_all_e2e_scripts_pass_node_syntax_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        for script in sorted(E2E.glob("*.cjs")):
            with self.subTest(script=script.name):
                result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
