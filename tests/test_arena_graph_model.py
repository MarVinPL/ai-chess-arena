"""AG-03.3: offline tests for ArenaGraphModelV1 (no network, no files, no clock)."""
import ast
import copy
import json
from pathlib import Path
import tempfile
import os
import unittest

from tools import arena_graph_model as md

TABLE = [[1, "epic"], [2, "kolejka: a"], [3, "kolejka: b"], [4, "bug"], [5, "HOLD"], [6, "BLOCKED"]]


def node(n, kind="ISSUE", state="open", **kw):
    base = {"number": n, "id": 1000 + n, "kind": kind, "state": state, "draft": False if kind == "PR" else None,
            "updated_at": "2026-12-19T00:00:00Z", "parent": None, "sub_total": 0,
            "blocked_by_total": 0 if kind == "ISSUE" else None,
            "blocking_total": 0 if kind == "ISSUE" else None, "label_ids": [],
            "hold": {"value": "UNKNOWN", "markers": []},
            "edges": ({"sub": {"own": [], "foreign": 0}, "blocked_by": {"own": [], "foreign": 0},
                       "blocking": {"own": [], "foreign": 0}} if kind == "ISSUE" else {}),
            "files": None, "files_reason": None}
    base.update(kw)
    return base


def doc(status="COMPLETE"):
    return {"schema": "AG02-LIVE-RESULT-V1", "mode": "LIVE_READONLY", "status": status,
            "label_table": TABLE, "inventory_sha256": "ab" * 32, "window": {"a_start": "x"},
            "repo_id": 7}


def link(nodes, blocker, blocked, both=True):
    """blocker blocks blocked, recorded on both sides unless both=False (blocked side only)."""
    b = next(x for x in nodes if x["number"] == blocked)
    b["edges"]["blocked_by"]["own"] = sorted(b["edges"]["blocked_by"]["own"] + [blocker])
    b["blocked_by_total"] = len(b["edges"]["blocked_by"]["own"])
    if both:
        a = next(x for x in nodes if x["number"] == blocker)
        a["edges"]["blocking"]["own"] = sorted(a["edges"]["blocking"]["own"] + [blocked])
        a["blocking_total"] = len(a["edges"]["blocking"]["own"])


def parent(nodes, p, c, both=True):
    child = next(x for x in nodes if x["number"] == c)
    child["parent"] = p
    if both:
        par = next(x for x in nodes if x["number"] == p)
        par["edges"]["sub"]["own"] = sorted(par["edges"]["sub"]["own"] + [c])
        par["sub_total"] = len(par["edges"]["sub"]["own"])


def get(model, kind):
    return [e for e in model["edges"] if e["type"] == kind]


def by(model):
    return {n["number"]: n for n in model["nodes"]}


class Model(unittest.TestCase):
    def test_M01_independent_axes_and_classification(self):
        nodes = [node(1, label_ids=[1]), node(2, kind="PR", draft=True, label_ids=[1]),
                 node(3, state="closed", hold={"value": "HOLD", "markers": ["DATA HOLD", "HOLD"]})]
        m, _, _ = md.build(doc(), nodes)
        n = by(m)
        self.assertEqual(n[1]["classification"], "EPIC")
        self.assertEqual((n[2]["classification"], n[2]["draft"]), ("PR", True))
        self.assertIsNone(n[1]["draft"])
        self.assertEqual((n[3]["state"], n[3]["hold"]["value"], n[3]["blocked"]), ("CLOSED", "HOLD", "NO"))
        self.assertEqual(n[2]["blocked"], "UNKNOWN")  # PR has no dependency data
        self.assertIn({"type": "EPIC_ON_PR", "node": 2}, m["contradictions"])
        self.assertEqual(m["status"], "PARTIAL")

    def test_M02_blocks_directions_deduplicated(self):
        nodes = [node(1), node(2)]
        link(nodes, 1, 2)
        m, _, _ = md.build(doc(), nodes)
        edges = get(m, "BLOCKS")
        self.assertEqual(len(edges), 1)
        self.assertEqual((edges[0]["from"], edges[0]["to"], edges[0]["evidence"]),
                         (1, 2, ["E11:blocked_by", "E12:blocking"]))
        self.assertEqual(by(m)[2]["blocked"], "YES")
        self.assertEqual(by(m)[1]["blocked"], "NO")
        self.assertEqual(m["status"], "COMPLETE")

    def test_M03_one_direction_is_a_contradiction(self):
        nodes = [node(1), node(2)]
        link(nodes, 1, 2, both=False)
        m, _, _ = md.build(doc(), nodes)
        self.assertIn({"type": "BLOCKS_ONE_DIRECTION", "from": 1, "to": 2}, m["contradictions"])
        self.assertTrue(get(m, "BLOCKS")[0]["contradiction"])
        self.assertEqual(m["status"], "PARTIAL")

    def test_M04_unread_other_side_is_one_sided_not_contradiction(self):
        nodes = [node(1), node(2)]
        link(nodes, 1, 2, both=False)
        del nodes[0]["edges"]["blocking"]
        m, _, _ = md.build(doc(), nodes)
        self.assertEqual(m["contradictions"], [])
        self.assertTrue(get(m, "BLOCKS")[0]["one_sided"])

    def test_M05_unknown_is_not_no_blocker(self):
        nodes = [node(1), node(2), node(3)]
        del nodes[0]["edges"]["blocked_by"]            # relation not read
        nodes[1]["edges"]["blocked_by"]["foreign"] = 1  # foreign blocker, state unknown
        nodes[1]["blocked_by_total"] = 1
        nodes[2]["blocked_by_total"] = 5                # counter disagrees with the list
        m, _, _ = md.build(doc(), nodes)
        n = by(m)
        self.assertEqual([n[1]["blocked"], n[2]["blocked"], n[3]["blocked"]], ["UNKNOWN"] * 3)

    def test_M06_closed_blocker_does_not_block(self):
        nodes = [node(1, state="closed"), node(2)]
        link(nodes, 1, 2)
        m, _, _ = md.build(doc(), nodes)
        self.assertEqual(by(m)[2]["blocked"], "NO")
        self.assertEqual(by(m)[2]["open_blockers"], [])

    def test_M07_parent_of_both_sources(self):
        nodes = [node(1), node(2), node(3)]
        parent(nodes, 1, 2)
        parent(nodes, 1, 3)
        m, _, _ = md.build(doc(), nodes)
        edges = get(m, "PARENT_OF")
        self.assertEqual([(e["from"], e["to"]) for e in edges], [(1, 2), (1, 3)])
        self.assertEqual(edges[0]["evidence"], ["E02:parent_issue_url", "E10:sub_issues"])
        self.assertEqual(m["status"], "COMPLETE")

    def test_M08_parent_field_without_sub_list_is_contradiction(self):
        nodes = [node(1), node(2)]
        parent(nodes, 1, 2, both=False)
        m, _, _ = md.build(doc(), nodes)
        self.assertIn({"type": "PARENT_NOT_IN_SUB_ISSUES", "from": 1, "to": 2}, m["contradictions"])

    def test_M09_sub_list_without_parent_field(self):
        nodes = [node(1), node(2)]
        parent(nodes, 1, 2)
        nodes[1]["parent"] = None
        m, _, _ = md.build(doc(), nodes)
        self.assertIn({"type": "SUB_WITHOUT_PARENT_FIELD", "from": 1, "to": 2}, m["contradictions"])

    def test_M10_parent_cycle(self):
        nodes = [node(1), node(2)]
        parent(nodes, 1, 2)
        parent(nodes, 2, 1)
        m, _, _ = md.build(doc(), nodes)
        self.assertTrue(any(c["type"] == "PARENT_CYCLE" for c in m["contradictions"]))
        self.assertEqual(m["status"], "PARTIAL")

    def test_M11_queue_next_only_inside_one_queue(self):
        nodes = [node(1, label_ids=[2]), node(2, label_ids=[2]), node(3, label_ids=[3]), node(4)]
        link(nodes, 1, 2)   # same queue a
        link(nodes, 2, 3)   # different queues
        link(nodes, 3, 4)   # target has no queue
        m, _, _ = md.build(doc(), nodes)
        q = get(m, "QUEUE_NEXT")
        self.assertEqual([(e["from"], e["to"], e["queue"]) for e in q], [(1, 2, "a")])
        self.assertEqual(len(get(m, "BLOCKS")), 3)

    def test_M12_external_edges_are_unknowns_not_nodes(self):
        nodes = [node(1), node(2, parent="FOREIGN")]
        nodes[0]["edges"]["blocking"] = {"own": [99], "foreign": 0}
        m, _, _ = md.build(doc(), nodes)
        self.assertEqual(m["counts"]["external_parents"], 1)
        self.assertIn({"type": "BLOCKED_OUTSIDE_INVENTORY", "node": 1, "target": 99}, m["unknowns"])
        self.assertEqual({n["number"] for n in m["nodes"]}, {1, 2})

    def test_M13_idempotent_bytes_and_order_independent(self):
        nodes = [node(1, label_ids=[2]), node(2, label_ids=[2]), node(3)]
        link(nodes, 1, 2)
        parent(nodes, 3, 1)
        a = md.build(doc(), nodes)
        b = md.build(copy.deepcopy(doc()), list(reversed(copy.deepcopy(nodes))))
        self.assertEqual(a[1], b[1])
        self.assertEqual(a[2], b[2])
        self.assertEqual(len(a[2]), 64)

    def test_M14_partial_input_gives_partial_model(self):
        m, _, _ = md.build(doc("PARTIAL"), [node(1)])
        self.assertEqual((m["status"], m["reasons"]), ("PARTIAL", ["INPUT_NOT_COMPLETE"]))

    def test_M15_unknown_label_id(self):
        m, _, _ = md.build(doc(), [node(1, label_ids=[4, 99])])
        self.assertIn({"type": "LABEL_ID_UNKNOWN", "node": 1}, m["contradictions"])
        self.assertEqual(by(m)[1]["labels"], ["bug"])

    def test_M16_input_validation(self):
        bad = [lambda d, n: d.update(schema="X"), lambda d, n: d.update(mode="FIXTURE_ONLY"),
               lambda d, n: n[0].update(kind="X"), lambda d, n: n[0].update(state="merged"),
               lambda d, n: n.append(copy.deepcopy(n[0])),
               lambda d, n: n[0]["hold"].update(value="MAYBE"),
               lambda d, n: n[0]["edges"]["sub"].update(own=[3, 2]),
               lambda d, n: d.update(label_table="x")]
        for mutate in bad:
            d, n = doc(), [node(1)]
            mutate(d, n)
            with self.assertRaises(md.ModelError):
                md.build(d, n)
        with self.assertRaises(md.ModelError):
            md.build(doc(), [node(i) for i in range(1, md.MAX_NODES + 2)])

    def test_M17_no_text_fields(self):
        nodes = [node(1, label_ids=[4])]
        nodes[0]["body"] = "SECRET"
        nodes[0]["token"] = "SECRET"
        _, data, _ = md.build(doc(), nodes)
        self.assertNotIn(b"SECRET", data)

    def test_M22_optional_title_is_sanitized_and_old_inventory_still_works(self):
        nodes = [node(1, title="Graf\nEPIC-ów"), node(2, title="gh" + "s_" + "x" * 36), node(3, title=None), node(4)]
        m, _, _ = md.build(doc(), nodes)
        self.assertEqual([n.get("title") for n in m["nodes"]], ["Graf EPIC-ów", "[usunięto]", None, None])
        self.assertNotIn("title", by(m)[3])
        self.assertNotIn("title", by(m)[4])
        with self.assertRaises(md.ModelError):
            md.build(doc(), [node(1, title=["x"])])

    def test_M18_counts(self):
        nodes = [node(1, label_ids=[1]), node(2, kind="PR", draft=True), node(3, state="closed")]
        m, _, _ = md.build(doc(), nodes)
        c = m["counts"]
        self.assertEqual((c["nodes"], c["epics"], c["drafts"], c["open"]), (3, 1, 1, 2))

    def test_M19_imports_and_no_print(self):
        tree = ast.parse(Path(md.__file__).read_text())
        names = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                names.add(n.module)
            elif isinstance(n, ast.Call) and getattr(n.func, "id", None) == "print":
                self.fail("print")
        self.assertEqual(names, {"hashlib", "json", "os", "tools.arena_graph_title"})

    def test_M20_main_writes_slots(self):
        nodes = [node(1), node(2)]
        link(nodes, 1, 2)
        stored = {"result": doc(), "nodes": nodes}
        old = os.environ.get("STATE_DIRECTORY")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ag02-live-complete.json").write_text(json.dumps(stored))
            os.environ["STATE_DIRECTORY"] = d
            try:
                self.assertEqual(md.main(), 0)
                self.assertTrue((Path(d) / "ag03-model-complete.json").exists())
                stored["nodes"][0]["edges"]["blocking"]["own"] = []   # contradiction
                (Path(d) / "ag02-live-complete.json").write_text(json.dumps(stored))
                self.assertEqual(md.main(), 3)
                self.assertTrue((Path(d) / "ag03-model-partial.json").exists())
                (Path(d) / "ag02-live-complete.json").write_text("not json")
                self.assertEqual(md.main(), 2)
            finally:
                if old is None:
                    del os.environ["STATE_DIRECTORY"]
                else:
                    os.environ["STATE_DIRECTORY"] = old

    def test_M21_hold_label_sets_hold_axis_blocked_label_does_not(self):
        nodes = [node(1, label_ids=[5]),
                 node(2, label_ids=[5], hold={"value": "HOLD", "markers": ["DATA HOLD"]}),
                 node(3, kind="PR", label_ids=[5]),
                 node(4, label_ids=[6], hold={"value": "NONE", "markers": []}),
                 node(5, hold={"value": "NONE", "markers": []})]
        m, _, _ = md.build(doc(), nodes)
        n = by(m)
        self.assertEqual(n[1]["hold"], {"value": "HOLD", "markers": ["LABEL HOLD"]})
        self.assertEqual(n[2]["hold"], {"value": "HOLD", "markers": ["DATA HOLD", "LABEL HOLD"]})
        self.assertEqual(n[3]["hold"]["value"], "HOLD")  # PR body is never read, the label is
        self.assertEqual((n[4]["hold"]["value"], n[4]["blocked"], n[4]["labels"]), ("NONE", "NO", ["BLOCKED"]))
        self.assertEqual(n[5]["hold"]["value"], "NONE")
        self.assertEqual((m["counts"]["hold_label"], m["counts"]["hold_hold"]), (3, 3))
        self.assertEqual(m["status"], "COMPLETE")


if __name__ == "__main__":
    unittest.main()
