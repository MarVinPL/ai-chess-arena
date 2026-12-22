"""AG-05 (#709): read-only panel loader, routes and allowlist for the Arena Graph dashboard."""
import copy
import json
import pathlib
import tempfile
import unittest

import arena_graph_panel as panel
import web_panel_backend
import web_panel_read_api

ROOT = pathlib.Path(__file__).resolve().parents[1]


def node(number, **extra):
    base = {"number": number, "kind": "ISSUE", "classification": "ISSUE", "state": "OPEN", "draft": None,
            "hold": {"value": "UNKNOWN", "markers": []}, "blocked": "NO", "labels": ["alpha"],
            "queues": [], "open_blockers": []}
    base.update(extra)
    return base


def document():
    return {"schema": "AG03-MODEL-V1", "status": "COMPLETE", "counts": {"nodes": 3, "x": "text"},
            "nodes": [node(1, classification="EPIC"), node(2), node(3, queues=["q1"])],
            "edges": [{"type": "PARENT_OF", "from": 1, "to": 2, "evidence": ["E10:sub_issues"]},
                      {"type": "QUEUE_NEXT", "from": 2, "to": 3, "evidence": ["BLOCKS"], "queue": "q1"}],
            "reasons": [], "unknowns": [], "contradictions": [], "closing_references": "PARTIAL/UNKNOWN"}


class FakeHandler:
    def __init__(self, user="admin"):
        self.sent = []
        self.user = user

    def authenticated_user(self):
        return self.user

    def send_json(self, obj, code=200, extra_headers=()):
        self.sent.append(("json", code, obj))

    def send_html_file(self, filename, code=200):
        self.sent.append(("html", code, filename))

    def send_panel_asset(self, url_path):
        self.sent.append(("asset", 200, url_path))

    def send_response(self, code):
        self._redirect = [code, None]

    def send_header(self, name, value):
        if name == "Location":
            self._redirect[1] = value

    def end_headers(self):
        self.sent.append(("redirect", self._redirect[0], self._redirect[1]))


class LoaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = pathlib.Path(self.tmp.name) / "arena.sqlite3"
        self.dir = pathlib.Path(self.tmp.name) / "arena-graph"

    def write(self, doc, name="ag03-model-complete.json"):
        self.dir.mkdir(exist_ok=True)
        (self.dir / name).write_text(json.dumps(doc), encoding="utf-8")

    def test_missing_file_is_empty_state(self):
        self.assertEqual(panel.load(self.db, {}), {"state": "EMPTY"})

    def test_valid_model_is_projected_with_hash(self):
        self.write(document())
        result = panel.load(self.db, {})
        self.assertEqual(result["state"], "OK")
        self.assertEqual(len(result["sha256"]), 64)
        model = result["model"]
        self.assertEqual((len(model["nodes"]), len(model["edges"])), (3, 2))
        self.assertEqual(model["counts"], {"nodes": 3})  # non-int counts dropped
        self.assertEqual(model["edges"][1]["queue"], "q1")

    def test_unknown_fields_never_reach_the_browser(self):
        doc = document()
        doc["nodes"][0]["body"] = "SECRET BODY"
        doc["edges"][0]["token"] = "ghs_secret"
        doc["secret"] = "x"
        self.write(doc)
        text = json.dumps(panel.load(self.db, {}))
        for word in ("SECRET", "ghs_secret", '"secret"', "title", "body", "token"):
            self.assertNotIn(word, text)

    def test_optional_title_is_projected_and_sanitized(self):
        doc = document()
        doc["nodes"][0]["title"] = "Graf EPIC-ów i zadań"
        doc["nodes"][1]["title"] = "a\nb " + "gh" + "s_" + "x" * 36 + " " + "y" * 300
        self.write(doc)
        nodes = panel.load(self.db, {})["model"]["nodes"]
        self.assertEqual(nodes[0]["title"], "Graf EPIC-ów i zadań")
        self.assertTrue(nodes[1]["title"].startswith("a b [usunięto] yyy"))
        self.assertEqual(len(nodes[1]["title"]), 256)
        self.assertNotIn("title", nodes[2])  # model files older than #843

    def test_invalid_documents_give_fixed_reason_codes(self):
        cases = {
            "SCHEMA_MISMATCH": lambda d: d.update(schema="OTHER"),
            "INVALID_VALUE": lambda d: d["nodes"][0].update(state="MERGED"),
            "INVALID_NUMBER": lambda d: d["nodes"][0].update(number=True),
            "DUPLICATE_NODE": lambda d: d["nodes"].append(copy.deepcopy(d["nodes"][0])),
            "DANGLING_EDGE": lambda d: d["edges"][0].update(to=99),
            "INVALID_SHAPE": lambda d: d.update(nodes="x"),
            "INVALID_TITLE": lambda d: d["nodes"][1].update(title={"x": 1}),
            "INVALID_TEXT": lambda d: d["nodes"][1].update(labels=["a\nb"]),
        }
        for reason, mutate in cases.items():
            with self.subTest(reason=reason):
                doc = document()
                mutate(doc)
                self.write(doc)
                self.assertEqual(panel.load(self.db, {}), {"state": "INVALID", "reason": reason})

    def test_not_json_and_too_large(self):
        self.dir.mkdir()
        (self.dir / "ag03-model-complete.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(panel.load(self.db, {}), {"state": "INVALID", "reason": "NOT_JSON"})
        (self.dir / "ag03-model-complete.json").write_bytes(b" " * (panel.MAX_BYTES + 1))
        self.assertEqual(panel.load(self.db, {}), {"state": "INVALID", "reason": "TOO_LARGE"})

    def test_limits(self):
        doc = document()
        doc["nodes"] = [node(i) for i in range(1, panel.MAX_NODES + 2)]
        doc["edges"] = []
        self.write(doc)
        self.assertEqual(panel.load(self.db, {}), {"state": "INVALID", "reason": "LIMIT"})

    def test_environment_override_and_error_never_leaks_path(self):
        other = pathlib.Path(self.tmp.name) / "elsewhere.json"
        other.write_text(json.dumps(document()), encoding="utf-8")
        self.assertEqual(panel.load(self.db, {"ARENA_GRAPH_MODEL_FILE": str(other)})["state"], "OK")
        self.assertNotIn(self.tmp.name, json.dumps(panel.load(self.db, {})))

    def test_module_imports_no_network_or_subprocess(self):
        source = (ROOT / "arena_graph_panel.py").read_text(encoding="utf-8")
        for forbidden in ("import socket", "import urllib", "import http", "subprocess", "requests"):
            self.assertNotIn(forbidden, source)


class RouteTests(unittest.TestCase):
    def dispatch(self, path, user="admin"):
        handler = FakeHandler(user)
        with tempfile.TemporaryDirectory() as tmp:
            kwargs = dict(DB=pathlib.Path(tmp) / "a.sqlite3", lock=None, state=None, get_live=None,
                          search_hf_models=None, _read_tournament_events=None, _event_journal=None,
                          tournament_preflight=None)
            web_panel_backend.dispatch_panel_get(handler, path, path, **kwargs)
        return handler.sent

    def test_routes_serve_page_and_model_for_logged_in_user(self):
        self.assertEqual(self.dispatch("/graph"), [("html", 200, "graph.html")])
        self.assertEqual(self.dispatch("/api/arena-graph/model"), [("json", 200, {"state": "EMPTY"})])

    def test_routes_require_login(self):
        self.assertEqual(self.dispatch("/graph", user=None), [("redirect", 303, "/login?expired=1")])
        self.assertEqual(self.dispatch("/api/arena-graph/model", user=None)[0][1], 401)

    def test_only_get_routes_exist(self):
        source = (ROOT / "web_panel_write_api.py").read_text(encoding="utf-8")
        self.assertNotIn("arena-graph", source)
        self.assertIn("arena_graph_panel.load(DB)", (ROOT / "web_panel_read_api.py").read_text(encoding="utf-8"))

    def test_page_has_no_inline_script_or_external_reference(self):
        page = (ROOT / "graph.html").read_text(encoding="utf-8")
        self.assertNotIn("<style>", page)
        self.assertNotRegex(page, r"<script(?![^>]*\bsrc=)")
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)
        script = (ROOT / "web/js/arena-graph.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("eval(", script)
        self.assertNotIn("localStorage", script)

    def test_view_controls_present_issue_727(self):
        page = (ROOT / "graph.html").read_text(encoding="utf-8")
        for control in ("ag-closed", "ag-force", "ag-tree", "ag-fit"):
            self.assertIn('id="%s"' % control, page)
        script = (ROOT / "web/js/arena-graph.js").read_text(encoding="utf-8")
        for token in ("treeLayout", "pinch", "fit(true)"):
            self.assertIn(token, script)

    def test_assets_are_in_the_exact_allowlist(self):
        import server
        for url in ("/assets/arena-graph.css", "/assets/arena-graph.js"):
            with self.subTest(url=url):
                class R:
                    def __init__(self):
                        import io
                        self.wfile, self.status, self.headers, self.error = io.BytesIO(), None, {}, None
                    def send_response(self, s): self.status = s
                    def send_header(self, k, v): self.headers[k] = v
                    def end_headers(self): pass
                    def send_error(self, s): self.error = s
                r = R()
                server.Handler.send_panel_asset(r, url)
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")


if __name__ == "__main__":
    unittest.main()
