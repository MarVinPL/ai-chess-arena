"""AG-02.8: offline tests for the live inventory profile AG02-LIVE-V1 (no network, no token)."""
import ast
import copy
import json
from pathlib import Path
import re
import tempfile
import unittest

from tools import arena_graph_live as lv
from tools import arena_graph_https as hx
from tools import arena_graph_offline as ag

TOKEN = "SYNTHETICTOKEN_" + "x" * 24
API = "/repos/MarVinPL/ai-chess-arena"
SECRET = "SECRET-TEXT-NEVER-EXPORTED"
LABELS = {1: "bug", 2: "graph", 3: "docs"}


class FakeResponse:
    def __init__(self, status, body, headers):
        self.status = status
        self._body = body
        self._headers = headers

    def getheader(self, name):
        return self._headers.get(name)

    def read(self, size):
        return self._body[:size]


def node(kind="ISSUE", **kw):
    base = {"kind": kind, "state": "open", "updated_at": "2026-12-19T00:00:00Z", "parent": None,
            "subs": [], "blocked_by": [], "blocking": [], "labels": [1], "files": 2,
            "draft": False}
    base.update(kw)
    return base


class FakeGitHub:
    """Synthetic repository served through the HttpsTransport connection factory."""

    def __init__(self, nodes, *, gaps=None, rate=4000, files_override=None):
        self.nodes = nodes
        self.gaps = gaps or {}
        self.rate = rate
        self.paths = []
        self.methods = set()
        self.list_calls = 0
        self.before_b = None
        self.overrides = {}  # (op, number) -> callable(rows) -> rows
        self.status_override = {}  # path prefix -> status

    def factory(self, host, port, timeout, context):
        gh = self

        class Conn:
            def request(self, method, path, headers, body=None):
                gh.methods.add(method)
                gh.paths.append(path)
                self.path = path

            def getresponse(self):
                return gh.respond(self.path)

            def close(self):
                pass

        assert host == "api.github.com" and port == 443
        return Conn()

    # ---- rows
    def issue_row(self, n):
        d = self.nodes[n]
        row = {"id": 10_000 + n, "number": n, "state": d["state"], "updated_at": d["updated_at"],
               "title": d.get("title", f"Zadanie {n}"), "body": d.get("body", SECRET), "repository_url": ag.ORIGIN + API,
               "labels": [{"id": i, "name": LABELS[i], "color": "fff"} for i in d["labels"]]}
        if d["kind"] == "PR":
            row["pull_request"] = {"url": "x"}
            row["sub_issues_summary"] = None
            row["issue_dependencies_summary"] = None
        else:
            row["sub_issues_summary"] = {"total": d.get("sub_total", len(d["subs"]))}
            row["issue_dependencies_summary"] = {
                "total_blocked_by": d.get("blocked_by_total", len(d["blocked_by"])),
                "total_blocking": d.get("blocking_total", len(d["blocking"]))}
            if d["parent"] is not None:
                row["parent_issue_url"] = ag.ORIGIN + API + f"/issues/{d['parent']}"
        return row

    def pr_row(self, n):
        d = self.nodes[n]
        return {"id": 90_000 + n, "number": n, "state": d.get("pr_state", d["state"]),
                "updated_at": d["updated_at"], "draft": d["draft"], "title": SECRET}

    def ref(self, n):
        return {"id": 10_000 + n, "number": n, "repository_url": ag.ORIGIN + API, "title": SECRET}

    # ---- routing
    def respond(self, path):
        headers = {"X-RateLimit-Remaining": str(self.rate)}
        for prefix, status in self.status_override.items():
            if path.startswith(prefix):
                return FakeResponse(status, b"{}", headers)
        base, _, query = path.partition("?")
        params = dict(p.split("=", 1) for p in query.split("&")) if query else {}
        page, per = int(params.get("page", 1)), int(params.get("per_page", 100))
        rows, listed, op, number = None, True, None, None
        if base == API:
            listed, rows = False, {"id": ag.REPO_ID, "full_name": "MarVinPL/ai-chess-arena"}
        elif base == API + "/issues":
            op = "E02"
            if page == 1:
                self.list_calls += 1
                if self.list_calls == 2 and self.before_b:
                    self.before_b(self)
            rows = [self.issue_row(n) for n in sorted(self.nodes, reverse=True)]
        elif base == API + "/pulls":
            op = "E03"
            rows = [self.pr_row(n) for n in sorted(self.nodes, reverse=True)
                    if self.nodes[n]["kind"] == "PR"]
        elif base == API + "/labels":
            op = "E08"
            rows = [{"id": i, "name": name, "color": "fff"} for i, name in LABELS.items()]
        else:
            m = re.fullmatch(API + r"/(issues|pulls)/(\d+)(?:/(.*))?", base)
            kind, number, tail = m.group(1), int(m.group(2)), m.group(3)
            if number in self.gaps:
                return FakeResponse(self.gaps[number], b'{"message":"x"}', headers)
            d = self.nodes.get(number)
            if d is None:
                return FakeResponse(404, b'{"message":"Not Found"}', headers)
            if kind == "pulls" and tail == "files":
                op = "E13"
                count = d["files"]
                rows = [{"filename": f"f{i}", "status": "added", "sha": "a" * 40, "patch": SECRET}
                        for i in range(count)]
            elif tail is None and kind == "issues":
                listed, op, rows = False, "E04", self.issue_row(number)
            elif tail == "sub_issues":
                op, rows = "E10", [self.ref(c) for c in d["subs"]]
            elif tail == "dependencies/blocked_by":
                op, rows = "E11", [self.ref(c) for c in d["blocked_by"]]
            elif tail == "dependencies/blocking":
                op, rows = "E12", [self.ref(c) for c in d["blocking"]]
            elif tail == "parent":
                if d["parent"] is None:
                    return FakeResponse(404, b'{"message":"No parent issue found"}', headers)
                listed, op, rows = False, "E14", self.ref(d["parent"])
            else:
                raise AssertionError("unexpected path " + path)
        if op and (op, number) in self.overrides:
            rows = self.overrides[(op, number)](rows)
        link = ""
        if listed:
            total = len(rows)
            rows = rows[(page - 1) * per: page * per]
            parts = []
            if page * per < total:
                parts.append(f'<{ag.ORIGIN}{base}?{self._query(params, page + 1)}>; rel="next"')
                if op != "E02":
                    last = -(-total // per)
                    parts.append(f'<{ag.ORIGIN}{base}?{self._query(params, last)}>; rel="last"')
            link = ", ".join(parts)
        if link:
            headers["Link"] = link
        return FakeResponse(200, json.dumps(rows).encode(), headers)

    @staticmethod
    def _query(params, page):
        q = dict(params, page=str(page))
        order = ("page", "per_page", "state")
        return "&".join(f"{k}={q[k]}" for k in order if k in q)


def repo(n_issues=6, n_prs=4):
    nodes = {}
    for n in range(1, n_issues + n_prs + 1):
        nodes[n] = node("PR" if n > n_issues else "ISSUE")
    # relations: 1 parent of 2 and 3; 4 blocked by 5
    nodes[1]["subs"] = [2, 3]
    nodes[2]["parent"] = 1
    nodes[3]["parent"] = 1
    nodes[4]["blocked_by"] = [5]
    nodes[5]["blocking"] = [4]
    return nodes


def run(gh, **kw):
    t = hx.HttpsTransport(TOKEN, connection_factory=gh.factory, clock=lambda: 0.0,
                          sleep=lambda _: None, min_interval=0)
    return lv.observe(t, **kw)


class LiveProfile(unittest.TestCase):
    def test_L01_complete_and_safe(self):
        gh = FakeGitHub(repo())
        doc, nodes = run(gh)
        self.assertEqual(doc["status"], "COMPLETE", doc["reasons"])
        self.assertEqual((doc["counts"]["issues"], doc["counts"]["prs"]), (6, 4))
        self.assertEqual(doc["counts"]["edges_sub"], 2)
        self.assertEqual(doc["counts"]["edges_blocked_by"], 1)
        self.assertEqual(gh.methods, {"GET"})
        dumped = json.dumps([doc, nodes])
        self.assertNotIn(SECRET, dumped)
        self.assertNotIn("bug", json.dumps(nodes))  # label names only in the id->name table
        self.assertEqual(doc["label_table"], [[1, "bug"], [2, "graph"], [3, "docs"]])
        self.assertNotIn("f0", dumped)  # file names are not exported
        for path in gh.paths:
            self.assertNotRegex(path, r"/(comments|timeline)|/pulls/\d+$")  # E05/E06/E07 OFF
        self.assertFalse(any(p.endswith("/sub_issues") and "/issues/2/" in p for p in gh.paths))
        self.assertEqual(doc["mode"], "LIVE_READONLY")
        self.assertEqual(doc["off"], ["E05", "E06", "E07"])

    def test_L02_multi_page_roots_and_e03_page_size(self):
        gh = FakeGitHub(repo(150, 80))
        doc, _ = run(gh)
        self.assertEqual(doc["status"], "COMPLETE", doc["reasons"])
        self.assertEqual(doc["scopes"]["A:E02"]["pages"], 3)
        self.assertEqual(doc["scopes"]["A:E03"]["pages"], 2)
        self.assertTrue(any("/pulls?page=1&per_page=50" in p for p in gh.paths))

    def test_L03_sub_issue_count_mismatch(self):
        nodes = repo()
        nodes[1]["sub_total"] = 3
        doc, _ = run(FakeGitHub(nodes))
        self.assertEqual(doc["status"], "PARTIAL")
        self.assertIn("SUB_ISSUES", doc["reasons"])

    def test_L04_dependency_inverse_mismatch(self):
        nodes = repo()
        nodes[5]["blocking"] = [6]
        doc, _ = run(FakeGitHub(nodes))
        self.assertIn("DEPENDENCY_INVERSE", doc["reasons"])

    def test_L05_pr_missing_in_e03(self):
        gh = FakeGitHub(repo())
        gh.overrides[("E03", None)] = lambda rows: [r for r in rows if r["number"] != 8]
        doc, _ = run(gh)
        self.assertIn("PR_CROSSCHECK", doc["reasons"])

    def test_L06_number_gaps(self):
        nodes = repo()
        del nodes[7]
        gh = FakeGitHub(nodes, gaps={7: 410})
        doc, _ = run(gh)
        self.assertEqual(doc["status"], "COMPLETE", doc["reasons"])
        self.assertEqual(doc["checks"]["NUMBER_SPACE"]["gaps"], 1)
        gh = FakeGitHub(copy.deepcopy(nodes))
        doc, _ = run(gh)
        self.assertIn("NUMBER_SPACE", doc["reasons"])

    def test_L07_label_conflict(self):
        nodes = repo()
        nodes[2]["labels"] = [1, 9]
        LABELS[9] = "ghost"
        gh = FakeGitHub(nodes)
        gh.overrides[("E08", None)] = lambda rows: [r for r in rows if r["id"] != 9]
        try:
            doc, _ = run(gh)
        finally:
            del LABELS[9]
        self.assertIn("LABELS", doc["reasons"])

    def test_L08_drift_reread(self):
        gh = FakeGitHub(repo())

        def mutate(g):
            g.nodes[4]["updated_at"] = "2026-12-19T01:00:00Z"
            g.nodes[4]["blocked_by"] = [5, 6]
            g.nodes[6]["blocking"] = [4]
            g.nodes[11] = node()
        gh.before_b = mutate
        doc, nodes = run(gh)
        drift = doc["checks"]["DRIFT"]
        self.assertEqual((drift["changed"], drift["new_after_a"], drift["missing"]), (1, 1, 0))
        self.assertTrue(doc["checks"]["DRIFT_REREAD"]["ok"])
        self.assertEqual(doc["status"], "COMPLETE", doc["reasons"])
        self.assertEqual([n for n in nodes if n["number"] == 4][0]["blocked_by_total"], 2)

    def test_L09_node_missing_in_b(self):
        gh = FakeGitHub(repo())
        gh.before_b = lambda g: g.nodes.pop(6)
        doc, _ = run(gh)
        self.assertIn("DRIFT", doc["reasons"])

    def test_L10_budget_limit(self):
        doc, _ = run(FakeGitHub(repo()), max_requests=5)
        self.assertEqual(doc["status"], "PARTIAL")
        self.assertIn("BUDGET_LIMIT", doc["reasons"])
        self.assertLessEqual(doc["requests"]["total"], 6)

    def test_L11_files_limit_is_partial(self):
        nodes = repo()
        nodes[9]["files"] = ag.FILES_LIMIT
        doc, inv = run(FakeGitHub(nodes))
        self.assertIn("FILES_LIMIT", doc["reasons"])
        self.assertEqual([n for n in inv if n["number"] == 9][0]["files_reason"], "FILES_LIMIT")

    def test_L12_store_slots(self):
        doc, inv = run(FakeGitHub(repo()))
        with tempfile.TemporaryDirectory() as d:
            complete = lv.store(doc, inv, d)
            before = Path(complete).read_bytes()
            partial_doc = dict(doc, status="PARTIAL", reasons=["DRIFT"])
            partial = lv.store(partial_doc, inv, d)
            self.assertEqual(Path(complete).read_bytes(), before)
            self.assertNotEqual(partial, complete)
            self.assertEqual(Path(complete).stat().st_mode & 0o777, 0o640)
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()),
                             ["ag02-live-complete.json", "ag02-live-partial.json"])

    def test_L13_duplicates(self):
        gh = FakeGitHub(repo())
        gh.overrides[("E02", None)] = lambda rows: rows + [rows[0]]
        doc, _ = run(gh)
        self.assertEqual(doc["checks"]["DEDUP"]["identical_repeats"], 1)
        self.assertEqual(doc["status"], "COMPLETE", doc["reasons"])

        def conflicting(rows):
            twin = dict(rows[1], state="closed")
            return rows + [twin]
        gh = FakeGitHub(repo())
        gh.overrides[("E02", None)] = conflicting
        doc, _ = run(gh)
        self.assertIn("DEDUP", doc["reasons"])

    def test_L14_imports_and_no_print(self):
        tree = ast.parse(Path(lv.__file__).read_text())
        names = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                names.add(n.module)
            elif isinstance(n, ast.Call) and getattr(n.func, "id", None) == "print":
                self.fail("print")
        self.assertEqual(names, {"dataclasses", "datetime", "hashlib", "json", "os", "re",
                                 "time", "tools.arena_graph_https",
                                 "tools.arena_graph_offline", "tools.arena_graph_title"})

    def test_L15_parent_mismatch(self):
        gh = FakeGitHub(repo())
        gh.overrides[("E14", 2)] = lambda row: gh.ref(3)
        doc, _ = run(gh)
        self.assertIn("PARENT", doc["reasons"])

    def test_L16_no_parent_sample(self):
        nodes = repo(30, 2)
        gh = FakeGitHub(nodes)
        gh.status_override[API + "/issues/25/parent"] = 200
        doc, _ = run(gh)
        self.assertIn("NO_PARENT_SAMPLE", doc["reasons"])
        doc, _ = run(FakeGitHub(repo(30, 2)))
        self.assertEqual(doc["checks"]["NO_PARENT_SAMPLE"]["failures"], 0)
        self.assertEqual(doc["checks"]["E04_SAMPLE"]["sampled"], 1)
        self.assertEqual(doc["status"], "COMPLETE", doc["reasons"])

    def test_L17_rate_floor(self):
        doc, _ = run(FakeGitHub(repo(), rate=150))
        self.assertIn("RATE_FLOOR", doc["reasons"])
        self.assertLessEqual(doc["requests"]["total"], 2)

    def test_L18_summary_missing_on_issue(self):
        gh = FakeGitHub(repo())

        def strip(rows):
            for r in rows:
                if r["number"] == 3:
                    r["issue_dependencies_summary"] = None
            return rows
        gh.overrides[("E02", None)] = strip
        doc, _ = run(gh)
        self.assertIn("SUMMARIES", doc["reasons"])

    def test_L19_projection_rejects_foreign_url_shapes(self):
        op = ag.Operation.E02
        row = {"id": 1, "number": 2, "state": "open", "updated_at": "x", "labels": [],
               "parent_issue_url": "https://evil.example/repos/a/b/issues/1"}
        with self.assertRaises(ValueError):
            lv.project_live(op, row, ag.REPO_ID)
        row["parent_issue_url"] = ag.ORIGIN + "/repos/other/repo/issues/5"
        self.assertEqual(lv.project_live(op, row, ag.REPO_ID)["parent"], lv.FOREIGN)
        row["parent_issue_url"] = ag.ORIGIN + f"/repositories/{ag.REPO_ID}/issues/5"
        self.assertEqual(lv.project_live(op, row, ag.REPO_ID)["parent"], 5)

    def test_L20_hold_markers_from_status_section_only(self):
        body = ("Intro text SECURITY HOLD in prose is ignored\n\n## Status\n"
                "IMPLEMENTATION HOLD. " + SECRET + "\n\n## Ograniczenia\nINTEGRATION HOLD, RELEASE NO-GO\n")
        self.assertEqual(lv.extract_hold(body), ("HOLD", ("HOLD", "IMPLEMENTATION HOLD")))
        self.assertEqual(lv.extract_hold("## Status\nGotowe, zamknięte.\n"), ("NONE", ()))
        self.assertEqual(lv.extract_hold("brak sekcji, ale HOLD w tekście"), ("UNKNOWN", ()))
        self.assertEqual(lv.extract_hold(None), ("UNKNOWN", ()))
        self.assertEqual(lv.extract_hold("## Status\nRELEASE NO-GO\n"), ("HOLD", ("RELEASE NO-GO",)))
        far = "## Status\n" + "x" * 400 + " IMPLEMENTATION HOLD\n"
        self.assertEqual(lv.extract_hold(far), ("NONE", ()))

    def test_L21_hold_and_edges_in_inventory_without_text(self):
        nodes = repo()
        nodes[2]["body"] = "## Status\nDATA HOLD. " + SECRET + "\n"
        nodes[3]["body"] = "## Status\nGotowe " + SECRET + "\n"
        doc, inv = run(FakeGitHub(nodes))
        by = {n["number"]: n for n in inv}
        self.assertEqual(by[2]["hold"], {"value": "HOLD", "markers": ["DATA HOLD", "HOLD"]})
        self.assertEqual(by[3]["hold"], {"value": "NONE", "markers": []})
        self.assertEqual(by[4]["hold"]["value"], "UNKNOWN")
        self.assertEqual(by[7]["hold"]["value"], "UNKNOWN")  # PR bodies are never read
        self.assertEqual(by[1]["edges"]["sub"], {"own": [2, 3], "foreign": 0})
        self.assertEqual(by[4]["edges"]["blocked_by"], {"own": [5], "foreign": 0})
        self.assertEqual(by[5]["edges"]["blocking"], {"own": [4], "foreign": 0})
        self.assertEqual(by[6]["edges"]["sub"], {"own": [], "foreign": 0})
        self.assertEqual(by[7]["edges"], {})
        self.assertNotIn(SECRET, json.dumps([doc, inv]))

    def test_L22_edges_follow_drift_reread(self):
        gh = FakeGitHub(repo())

        def mutate(g):
            g.nodes[4]["updated_at"] = "2026-12-19T01:00:00Z"
            g.nodes[4]["blocked_by"] = [5, 6]
            g.nodes[6]["blocking"] = [4]
            g.nodes[6]["updated_at"] = "2026-12-19T01:00:00Z"
        gh.before_b = mutate
        doc, inv = run(gh)
        by = {n["number"]: n for n in inv}
        self.assertEqual(by[4]["edges"]["blocked_by"]["own"], [5, 6])
        self.assertEqual(by[6]["edges"]["blocking"]["own"], [4])

    def test_L23_unread_relation_is_absent_not_empty(self):
        nodes = repo()
        gh = FakeGitHub(nodes)
        gh.status_override[API + "/issues/4/dependencies/blocked_by"] = 403
        doc, inv = run(gh)
        by = {n["number"]: n for n in inv}
        self.assertNotIn("blocked_by", by[4]["edges"])
        self.assertIn("BLOCKED_BY", doc["reasons"])
        self.assertEqual(doc["status"], "PARTIAL")

    def test_L24_titles_are_sanitized_and_kept_out_of_the_emitted_document(self):
        nodes = repo()
        nodes[1]["title"] = "EPIC: graf\n" + "gh" + "s_" + "x" * 36
        nodes[2]["title"] = None
        gh = FakeGitHub(nodes)

        def mutate(g):
            g.nodes[4].update(title="Nowy tytuł", updated_at="2026-12-19T01:00:00Z")
        gh.before_b = mutate
        doc, inv = run(gh)
        by = {n["number"]: n for n in inv}
        self.assertEqual(doc["status"], "COMPLETE", doc["reasons"])
        self.assertEqual(by[1]["title"], "EPIC: graf [usunięto]")
        self.assertIsNone(by[2]["title"])
        self.assertEqual(by[4]["title"], "Nowy tytuł")  # drift re-read wins
        self.assertEqual(by[7]["title"], "Zadanie 7")   # PRs have titles too
        self.assertNotIn("Zadanie", json.dumps(doc, ensure_ascii=False))  # stdout goes to the journal


if __name__ == "__main__":
    unittest.main()
