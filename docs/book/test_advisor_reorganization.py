import json
from pathlib import Path
import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import patch
import advisor
import advisor_reorganization as ar
import test_advisor

def rule(op="MOVE", **changes):
    r={"id":"example","revision":1,"operation":op,"title":"Review example","reason":"Reviewed plan",
       "sources":["a.md"],"targets":["a.md"],"navigation":{"parent":None,"position":"first-child"},
       "decision":"review","evidence":[{"path":"docs/book/src/a.md","symbol":None}],
       "reviewed_blobs":{},"routes":[],"url_plan":{"a.md":"retain"},"map_plan":{},"generator_plan":{}}
    r.update(changes)
    return r

class ReorganizationTests(unittest.TestCase):
    def setUp(self):
        f=test_advisor.AdvisorTests();f.setUp();self.addCleanup(f.doCleanups);self.f=f
        for n in ("a","b"):
            f.put("docs/book/src/"+n+".md","# "+n+"\n")
        f.put("docs/book/src/SUMMARY.md","# Contents\n- [Intro](./wprowadzenie.md)\n- [B](./b.md)\n- [A](./a.md)\n")
        f.put("docs/book/public-scope.json",json.dumps({"schema":1,"files":["SUMMARY.md","wprowadzenie.md","a.md","b.md"]}))
        f.put("docs/book/impact-map.json",json.dumps({"schema":1,"exempt":["docs/**","tests/**"],"rules":[{"paths":["a.py"],"chapters":["a.md"]},{"paths":["b.py"],"chapters":["b.md"]}]}))
        f.put("docs/book/decision.md","# Reviewed decision fixture\n")
        self.snap=advisor.Snapshot(f.root,f.commit())
        self.anchors={"wprowadzenie.md":["intro"],"a.md":["a"],"b.md":["b"]}
        self.edges=[("b.md","a.md","a")]
    def rules(self,*rs):
        return ar.load_rules(json.dumps({"schema":1,"rules":list(rs)}))
    def assess(self,r,legacy=(),history=None):
        return ar.assess(self.snap,self.rules(r),self.anchors,self.edges,legacy,history)["candidates"][0]
    def reviewed(self,op,targets):
        ev=[{"path":"a.py","symbol":"alpha"},{"path":"tests/test_a.py","symbol":"test_alpha"},
            {"path":"docs/book/decision.md","symbol":None}]
        src=["a.md","b.md"] if op=="MERGE" else ["a.md"]
        pins={p:self.snap.entries[p][2] for p in [e["path"] for e in ev]+[advisor.SRC+n for n in set(src+targets)]}
        return rule(op,sources=src,targets=targets,navigation=None,decision="replacement",evidence=ev,
                    reviewed_blobs=pins,routes=[{"source":"a.md","anchor":"a","target":"b.md","target_anchor":"b"}],
                    url_plan={"a.md":"legacy-url-review"},map_plan={"a.md":["b.md"]})
    def test_move_review_only_and_deterministic(self):
        r=rule()
        a=self.assess(r)
        self.assertEqual(a,self.assess(r))
        self.assertEqual(a["status"],"review-only")
        self.assertEqual(a["inbound"],[{"source":"b.md","target":"a.md","anchor":"a"}])
        self.assertEqual(a["anchors"],{"a.md":["a"]})
        self.assertEqual(self.f.git("status","--porcelain"),"")
        self.assertNotIn("DO_NOT_COPY_PRIVATE_LITERAL",json.dumps(a))
    def test_split_positive(self):
        plan={"routes":[{"source":"a.md","anchor":"a","target":"a.md","target_anchor":"a"}],
              "map_plan":{"a.md":["a.md","c.md"]}}
        a=self.assess(rule("SPLIT",targets=["c.md","a.md"],navigation=None,**plan))
        self.assertEqual(a["status"],"review-only")
        self.assertEqual(a["public_scope_add"],["c.md"])
        self.assertEqual(a,self.assess(rule("SPLIT",targets=["a.md","c.md"],navigation=None,**plan)))
    def test_merge_and_remove_complete_plan_review_only(self):
        for op in ("MERGE","REMOVE"):
            r=self.reviewed(op,["b.md"])
            a=self.assess(r)
            self.assertEqual(a["status"],"review-only",a["blockers"])
            self.assertIn("separate-legacy-url-policy-and-render-review",a["obligations"])
            self.assertEqual(a["public_scope_remove_review"],["a.md"])
    def test_remove_pause_no_evidence(self):
        a=self.assess(rule("REMOVE",targets=[],navigation=None,decision="paused",url_plan={}))
        self.assertEqual(a["status"],"blocked-evidence")
        self.assertIn("no-retirement-or-replacement-decision",a["blockers"])
    def test_migration_missing_or_bad_anchor(self):
        r=self.reviewed("REMOVE",["b.md"])
        for changes, expected in (({"routes":[]},"incomplete-anchor-migration"),({"url_plan":{}},"missing-legacy-url-plan"),
                                  ({"map_plan":{}},"missing-impact-migration"),({"reviewed_blobs":{}},"missing-or-stale-review-pins"),
                                  ({"routes":[{"source":"a.md","anchor":"a","target":"b.md","target_anchor":"missing"}]},"invalid-anchor-route")):
            with self.subTest(expected=expected):
                self.assertIn(expected,self.assess({**r,**changes})["blockers"])
    def test_move_cycle_and_noop(self):
        a=self.assess(rule(navigation={"parent":"a.md","position":"first-child"}))
        self.assertIn("invalid-navigation-parent",a["blockers"])
        a=self.assess(rule(navigation={"parent":None,"position":"last-child"}))
        self.assertIn("no-navigation-change",a["blockers"])
    def test_legacy_conflict(self):
        legacy=[test_advisor.rule(parent="a.md",target="new.md")]
        history={advisor.PREFIX+"test-domain":{"number":548,"state":"open"}}
        a=self.assess(rule(),legacy,history)
        self.assertEqual((a["status"],a["conflicting_issues"]),("blocked-conflict",[548]))
    def test_conflicting_new_plans(self):
        rs=self.rules(rule(),rule("SPLIT",id="split",targets=["a.md","c.md"],navigation=None,
                                  routes=[{"source":"a.md","anchor":"a","target":"a.md","target_anchor":"a"}],
                                  map_plan={"a.md":["a.md","c.md"]}))
        out=ar.assess(self.snap,rs,self.anchors,self.edges)
        self.assertEqual(out["eligible_for_write"],0)
        self.assertTrue(all(c["status"]=="blocked-conflict" for c in out["candidates"]))
    def test_bad_catalog(self):
        for changes in ({"sources":["../a.md"]},{"operation":"DELETE"},{"targets":["a.md","b.md"]},
                        {"title":"<script>bad</script>"},{"evidence":[{"path":"private.json","symbol":None}]},
                        {"reviewed_blobs":{"private.py":"a"*40}}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                self.rules(rule(**changes))
        with self.assertRaises(ValueError):self.rules(rule(),rule(id="duplicate"))
    def test_missing_or_symlink_evidence(self):
        path=self.f.root/"a.py";path.unlink();path.symlink_to("b.py")
        self.snap=advisor.Snapshot(self.f.root,self.f.commit())
        a=self.assess(rule(evidence=[{"path":"a.py","symbol":"alpha"}]))
        self.assertEqual(a["status"],"blocked-evidence")
    def test_generated_marker_inventory(self):
        self.f.put("docs/book/src/a.md","# A\n<!-- BEGIN generated: unexpected -->\n<!-- END generated: unexpected -->\n")
        self.snap=advisor.Snapshot(self.f.root,self.f.commit())
        with self.assertRaises(ValueError):self.assess(rule())
    def test_rendered_links_and_anchor_forms(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)
            for n in ("index","print","toc","404","wprowadzenie","a","b"):
                content='<main><h1 id="'+n+'">Title</h1></main>'
                if n=="a":
                    content='<main><h1 id="a">A</h1><h2 id="żółć">Section</h2><a href="b.html#b">B</a><a href="https://marvinpl.github.io/ai-chess-arena/b.html#b">B</a></main>'
                (p/(n+".html")).write_text(content)
            (p/"searchindex.js").write_text("{}")
            anchors,edges=ar.rendered_inventory(p,self.anchors)
            self.assertEqual(anchors["a.md"],["a","żółć"])
            self.assertEqual(edges,[("a.md","b.md","b")])
            (p/"unexpected.html").write_text("<main></main>")
            with self.assertRaises(ValueError):ar.rendered_inventory(p,self.anchors)
            (p/"unexpected.html").unlink()
            (p/"a.html").write_text('<main><h1 id="a">A</h1><a href="b.html#absent">B</a></main>')
            with self.assertRaises(ValueError):ar.rendered_inventory(p,self.anchors)
            (p/"a.html").write_text('<main><h1 id="a">A</h1><h2 id="a">Duplicate</h2></main>')
            with self.assertRaises(ValueError):ar.rendered_inventory(p,self.anchors)
        self.assertEqual(ar.local_destination("a.html#%C5%BC%C3%B3%C5%82%C4%87","b.md",self.anchors),("a.md","żółć"))
        for href in ("../a.html","javascript:bad","a.html?x=1","print.html#intro"):
            with self.assertRaises(ValueError):ar.local_destination(href,"b.md",self.anchors)
    def test_catalog_and_stage2_no_writer(self):
        rules=ar.load_rules(ar.CATALOG.read_bytes())
        self.assertEqual({r["operation"] for r in rules},ar.OPS)
        self.assertEqual(len(rules),4)
    def test_split_requires_migration_plan(self):
        a=self.assess(rule("SPLIT",targets=["a.md","c.md"],navigation=None))
        self.assertEqual(a["status"],"blocked-dependency")
        self.assertIn("incomplete-split-anchor-plan",a["blockers"])
        self.assertIn("missing-split-impact-plan",a["blockers"])

    def test_outside_reference_inventory(self):
        for name, content in (
            ("docs/notes-one.md", "[ref]: ../book/src/a.md#a\n[a][ref]\n"),
            ("docs/notes-two.markdown", '<a href="https://marvinpl.github.io/ai-chess-arena/%61.html#a">A</a>\n'),
            ("README.md", "a.md and a.html, a.html again; not-a.md and ab.md\n"),
            ("docs/notes-three.md", "not-a.md and ab.md\n"),
        ):
            self.f.put(name,content)
        self.snap=advisor.Snapshot(self.f.root,self.f.commit())
        self.f.put("untracked.md","a.html")
        self.f.put("README.md","working tree only")
        report=ar.assess(self.snap,self.rules(rule()),self.anchors,self.edges)
        c=report["candidates"][0]
        self.assertEqual(c["outside_markdown_reference_files"],{"a.md":3})
        self.assertEqual(report["outside_markdown"]["scanned_files"],5)
        self.assertEqual(report["outside_markdown"]["skipped_files"],0)
        self.assertIn("review-outside-markdown-references",c["obligations"])
        self.assertNotIn("notes-one.md",json.dumps(report))
        self.assertNotIn("notes-two.markdown",json.dumps(report))
        self.assertNotIn("README.md",json.dumps(report))

    def test_outside_inventory_limits_and_symlink(self):
        self.f.put("docs/other.md","a.md")
        (self.f.root/"docs/linked.md").symlink_to("other.md")
        self.snap=advisor.Snapshot(self.f.root,self.f.commit())
        for limits in ({},{"OUTSIDE_MAX_FILES":1},{"OUTSIDE_MAX_BYTES":1}):
            with self.subTest(limits=limits), (patch.multiple(ar,**limits) if limits else nullcontext()):
                report=ar.assess(self.snap,self.rules(rule()),self.anchors,self.edges)
                self.assertGreater(report["outside_markdown"]["skipped_files"],0)
                c=report["candidates"][0]
                self.assertIn("incomplete-outside-markdown-inventory",c["blockers"])
                self.assertEqual(c["status"],"blocked-dependency")
                self.assertEqual(report["eligible_for_write"],0)
                self.assertNotIn("linked.md",json.dumps(report))

    def test_outside_invalid_utf8(self):
        (self.f.root/"docs"/"invalid.md").write_bytes(b"\xff")
        self.snap=advisor.Snapshot(self.f.root,self.f.commit())
        c=self.assess(rule())
        self.assertIn("incomplete-outside-markdown-inventory",c["blockers"])

    def test_target_pin_missing_and_stale(self):
        r=self.reviewed("REMOVE",["b.md"])
        before=self.assess(r)
        self.assertEqual(before["status"],"review-only")
        missing={**r,"reviewed_blobs":{p:v for p,v in r["reviewed_blobs"].items() if p!=advisor.SRC+"b.md"}}
        self.assertIn("missing-or-stale-review-pins",self.assess(missing)["blockers"])
        self.f.put("docs/book/src/b.md","# b\nChanged replacement content.\n")
        self.snap=advisor.Snapshot(self.f.root,self.f.commit())
        after=self.assess(r)
        self.assertIn("missing-or-stale-review-pins",after["blockers"])
        self.assertNotEqual(before["fingerprint"],after["fingerprint"])
        self.assertNotEqual(before["target_blobs"],after["target_blobs"])

    def test_merge_stale_target(self):
        r=self.reviewed("MERGE",["b.md"])
        self.assertEqual(self.assess(r)["status"],"review-only")
        self.f.put("docs/book/src/b.md","# b\nDifferent text\n")
        self.snap=advisor.Snapshot(self.f.root,self.f.commit())
        self.assertIn("missing-or-stale-review-pins",self.assess(r)["blockers"])

    def test_blocked_plan_does_not_reserve(self):
        rs=self.rules(rule(),rule("REMOVE",id="remove",targets=[],navigation=None,
                                  decision="paused",url_plan={}))
        out=ar.assess(self.snap,rs,self.anchors,self.edges)
        move=next(c for c in out["candidates"] if c["operation"]=="MOVE")
        remove=next(c for c in out["candidates"] if c["operation"]=="REMOVE")
        self.assertEqual(move["status"],"review-only")
        self.assertEqual(move["overlapping_plans"],[remove["key"]])
        self.assertEqual(move["conflicting_plans"],[])
        self.assertEqual(remove["status"],"blocked-evidence")
        self.assertEqual(out["eligible_for_write"],0)
