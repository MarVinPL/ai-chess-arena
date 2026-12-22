"""AG-06 (#710): cross-module security regressions of the Arena Graph adapter and /graph.

Complements the per-stage suites (H/N/L/M/panel) with checks that span modules:
XSS sinks and CSP of the graph page, no mutating or shell surface in any graph module,
no stored model, inventory or key in the repository, and the HOLD label reaching the panel.
"""
import ast
import re
import subprocess
import unittest
from pathlib import Path

import arena_graph_panel
import web_panel_assets
from tools import arena_graph_model as md

ROOT = Path(__file__).resolve().parents[1]
GRAPH_MODULES = sorted((ROOT / "tools").glob("arena_graph_*.py")) + [ROOT / "arena_graph_panel.py"]


class FakeHandler:
    def __init__(self):
        self.headers, self.body, self.code = {}, b"", None

    def send_response(self, code):
        self.code = code

    def send_header(self, name, value):
        self.headers[name] = value

    def end_headers(self):
        pass

    @property
    def wfile(self):
        return self

    def write(self, data):
        self.body += data


def imports(path):
    names = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            names |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            names.add(n.module.split(".")[0])
    return names


class GraphSecurity(unittest.TestCase):
    def test_S01_graph_js_has_no_html_or_code_sinks(self):
        js = (ROOT / "web/js/arena-graph.js").read_text(encoding="utf-8")
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                     "new Function", "localStorage", "sessionStorage", "postMessage", "import("):
            self.assertNotIn(sink, js, sink)
        self.assertNotRegex(js, r"setTimeout\(\s*['\"]")
        # links are built only from the fixed repository prefix and a number
        self.assertEqual(re.findall(r"\.href\s*=\s*([^;]+);", js), ["REPO + String(n)"])
        self.assertIn("var REPO = 'https://github.com/MarVinPL/ai-chess-arena/issues/';", js)
        self.assertIn("a.rel = 'noopener noreferrer';", js)
        # the only network call is the same-origin model endpoint
        self.assertEqual(re.findall(r"fetch\('([^']+)'", js), ["/api/arena-graph/model"])
        self.assertNotIn("XMLHttpRequest", js)

    def test_S02_graph_page_sends_strict_csp_others_unchanged(self):
        handler = FakeHandler()
        web_panel_assets.send_html_file(handler, ROOT, "graph.html")
        csp = handler.headers.get("Content-Security-Policy", "")
        for directive in ("default-src 'none'", "script-src 'self'", "style-src 'self'",
                          "connect-src 'self'", "base-uri 'none'", "frame-ancestors 'none'"):
            self.assertIn(directive, csp)
        self.assertNotIn("unsafe", csp)
        self.assertEqual(handler.headers["X-Content-Type-Options"], "nosniff")
        html = (ROOT / "graph.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"<script(?![^>]*\ssrc=)")
        self.assertNotRegex(html, r"\sstyle=|\son[a-z]+=")
        other = FakeHandler()
        web_panel_assets.send_html_file(other, ROOT, "index.html")
        self.assertNotIn("Content-Security-Policy", other.headers)

    def test_S03_no_shell_raw_socket_or_third_party_http(self):
        allowed_net = {ROOT / "tools/arena_graph_https.py": {"http", "ssl"}}
        for path in GRAPH_MODULES:
            names = imports(path)
            self.assertFalse(names & {"subprocess", "socket", "requests", "urllib3", "httpx", "asyncio",
                                      "ctypes", "pickle", "shelve", "sqlite3"}, path.name)
            self.assertFalse(names & ({"http", "ssl", "urllib"} - allowed_net.get(path, set())), path.name)
            source = path.read_text(encoding="utf-8")
            self.assertNotRegex(source, r"os\.(system|popen|exec|spawn)", path.name)

    def test_S04_only_get_reaches_the_wire(self):
        source = (ROOT / "tools/arena_graph_https.py").read_text(encoding="utf-8")
        calls = re.findall(r"\.request\(\s*['\"]([A-Z]+)['\"],\s*(f?['\"][^'\"]*['\"]|\w+)", source)
        # repository reads are GET; the single POST mints a short-lived App installation token
        self.assertEqual(sorted(calls), [("GET", "path"),
                                         ("POST", 'f"/app/installations/{self._installation_id}/access_tokens"')])
        for path in GRAPH_MODULES:
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?i)graphql\s*=\s*True|mutation\s*\{", path.name)

    def test_S05_no_model_inventory_or_key_committed(self):
        try:
            files = subprocess.run(["git", "ls-files"], cwd=ROOT, check=True, capture_output=True,
                                   text=True).stdout.splitlines()
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git not available")
        bad = [f for f in files if re.search(r"(^|/)(ag0[23]-[a-z-]+\.json|.*\.pem|.*\.key)$", f)]
        self.assertEqual(bad, [])
        token = re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|BEGIN [A-Z ]*PRIVATE KEY")
        for path in GRAPH_MODULES + [ROOT / "web/js/arena-graph.js", ROOT / "graph.html"]:
            self.assertIsNone(token.search(path.read_bytes()), path.name)

    def test_S06_hold_label_reaches_panel_and_hostile_text_stays_data(self):
        doc = {"schema": "AG02-LIVE-RESULT-V1", "mode": "LIVE_READONLY", "status": "COMPLETE",
               "label_table": [[1, "HOLD"], [2, "<img src=x onerror=alert(1)>"]],
               "inventory_sha256": "ab" * 32, "window": {}, "repo_id": 1}
        node = {"number": 7, "id": 70, "kind": "ISSUE", "state": "open", "draft": None, "parent": None,
                "label_ids": [1, 2], "hold": {"value": "UNKNOWN", "markers": []},
                "edges": {"sub": {"own": [], "foreign": 0}, "blocked_by": {"own": [], "foreign": 0},
                          "blocking": {"own": [], "foreign": 0}},
                "sub_total": 0, "blocked_by_total": 0, "blocking_total": 0,
                "title": "ghs_" + "x" * 36, "body": "secret"}
        model, data, _ = md.build(doc, [node])
        self.assertNotIn(b"ghs_", data)
        self.assertNotIn(b"secret", data)
        projected = arena_graph_panel.project(model)
        n = projected["nodes"][0]
        self.assertEqual(n["hold"], {"value": "HOLD", "markers": ["LABEL HOLD"]})
        self.assertIn("<img src=x onerror=alert(1)>", n["labels"])  # rendered via textContent only
        self.assertEqual(n["title"], "[usunięto]")
        self.assertEqual(set(n), {"number", "title", "kind", "classification", "state", "draft", "hold",
                                  "blocked", "labels", "queues", "open_blockers"})


if __name__ == "__main__":
    unittest.main()
