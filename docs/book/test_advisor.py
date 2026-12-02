import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import advisor

def rule(domain="test-domain",**changes):
    r={"domain":domain,"revision":1,"kind":"subchapter","disposition":"propose","title":"Test documentation",
       "parent":"wprowadzenie.md","target":domain+".md","aliases":[],"reason":"Independent contracts","scope":["Test scope"],
       "evidence":[{"path":"a.py","symbol":"alpha"},{"path":"b.py","symbol":"Beta"},{"path":"tests/test_a.py","symbol":"test_alpha"}],
       "impact":["a.py","b.py"],"limit":"Not runtime proof"}
    r.update(changes)
    return r

class AdvisorTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.git("init","-q")
        self.git("config","user.name","Advisor test")
        self.git("config","user.email","advisor-test@example.invalid")
        self.put("a.py",'def alpha():\n    return "DO_NOT_COPY_PRIVATE_LITERAL"\n')
        self.put("b.py","class Beta: pass\n")
        self.put("tests/test_a.py","class TestA:\n    def test_alpha(self): pass\n")
        self.put("docs/book/src/wprowadzenie.md","# Intro\n")
        self.put("docs/book/src/SUMMARY.md","# Contents\n- [Intro](./wprowadzenie.md)\n")
        self.put("docs/book/public-scope.json",json.dumps({"schema":1,"files":["SUMMARY.md","wprowadzenie.md"]}))
        self.put("docs/book/impact-map.json",json.dumps({"schema":1,"exempt":["docs/**","tests/**"],"rules":[{"paths":["a.py","b.py"],"chapters":["wprowadzenie.md"]}]}))
        self.sha=self.commit()
    def git(self,*a):
        return subprocess.check_output(["git","-C",str(self.root),*a],text=True).strip()
    def put(self,p,s):
        f=self.root/p
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_text(s,encoding="utf-8")
    def commit(self):
        self.git("add",".")
        self.git("commit","-qm","fixture")
        return self.git("rev-parse","HEAD")
    def rules(self,*rs):
        return advisor.load_rules(json.dumps({"schema":1,"domains":list(rs or [rule()])}))
    def history(self,*rows,complete=True):
        return advisor.load_history(json.dumps({"schema":1,"complete":complete,"issues":list(rows)}))
    def report(self,rs=None,h=None):
        return advisor.analyze(advisor.Snapshot(self.root,self.sha),rs or self.rules(),h)
    def test_timestamp(self):
        self.assertEqual(advisor.timestamp("2026-12-02T00:00:00Z"),"2026-12-02T00:00:00+00:00")
        self.assertEqual(advisor.timestamp("2026-12-02T01:00:00+01:00"),"2026-12-02T01:00:00+01:00")
        with self.assertRaises(ValueError): advisor.timestamp("2026-12-02T00:00:00")
    def test_determinism_and_privacy(self):
        a=self.report(h={})
        self.assertEqual(a,self.report(h={}))
        c=a["candidates"][0]
        self.assertEqual(c["status"],"would-propose")
        self.assertEqual(len(c["verified_evidence"]),3)
        self.assertIn(self.sha,c["verified_evidence"][0]["url"])
        self.assertNotIn("DO_NOT_COPY_PRIVATE_LITERAL",advisor.summary(a))
        self.assertEqual(self.report()["candidates"][0]["status"],"candidate-history-unverified")
        self.assertEqual(self.git("status","--porcelain"),"")
    def test_committed_only(self):
        self.put("a.py","def broken(")
        self.put("untracked.py","secret")
        self.assertEqual(self.report(h={})["candidates"][0]["status"],"would-propose")
    def test_missing_ambiguous_evidence(self):
        for source in ("def other(): pass\n","def alpha(): pass\ndef alpha(): pass\n","def outer():\n    def alpha(): pass\n","def broken("):
            self.put("a.py",source)
            self.sha=self.commit()
            c=self.report(h={})["candidates"][0]
            self.assertEqual((c["status"],c["missing_evidence"]),("review-evidence",1))
    def test_symlink_unknown(self):
        (self.root/"a.py").unlink()
        (self.root/"a.py").symlink_to("b.py")
        self.put("private-unclassified-name.txt","PRIVATE")
        self.sha=self.commit()
        a=self.report(h={})
        self.assertEqual(a["candidates"][0]["status"],"review-evidence")
        self.assertEqual(a["unclassified_review_count"],1)
        self.assertNotIn("private-unclassified-name",json.dumps(a))
    def test_history_dedup(self):
        c=self.report(h={})["candidates"][0]
        row={"key":c["key"],"number":17,"fingerprint":c["fingerprint"],"state":"open","state_reason":None,"decision":"approved"}
        hist=self.history(row)
        self.assertEqual(self.report(h=hist)["candidates"][0]["status"],"suppressed-existing")
        self.put("unrelated.txt","x")
        self.sha=self.commit()
        self.assertFalse(self.report(h=hist)["candidates"][0]["changed_evidence"])
        self.put("a.py","def alpha(): return 42\n")
        self.sha=self.commit()
        row.update(state="closed",state_reason="not_planned",decision="rejected")
        now=self.report(h=self.history(row))["candidates"][0]
        self.assertTrue(now["changed_evidence"])
        self.assertEqual(now["status"],"suppressed-rejected")
        row.update(state_reason="completed",decision="approved")
        self.assertEqual(self.report(h=self.history(row))["candidates"][0]["status"],"suppressed-closed")
        row.update(decision="ambiguous")
        self.assertEqual(self.report(h=self.history(row))["candidates"][0]["status"],"review-existing")
        with self.assertRaises(ValueError): self.history(row,row)
        with self.assertRaises(ValueError): self.history(row,complete=False)
    def test_limit_key_review(self):
        rs=self.rules(*(rule("domain-"+x) for x in "edcba"))
        self.assertEqual([x["status"] for x in self.report(rs,h={})["candidates"]],["would-propose"]*3+["review-limit"]*2)
        c=self.report(self.rules(rule(title="Changed",kind="extend",target="wprowadzenie.md",disposition="review")),h={})["candidates"][0]
        self.assertEqual((c["key"],c["status"]),(advisor.PREFIX+"test-domain","review"))
        self.assertEqual(self.report(self.rules(rule(disposition="deferred")),h={})["candidates"][0]["status"],"deferred")
    def test_coverage_alias(self):
        self.put("docs/book/src/old-topic.md","# Existing\n")
        self.put("docs/book/src/SUMMARY.md","# Contents\n- [Intro](./wprowadzenie.md)\n    - [Old](./old-topic.md)\n")
        self.put("docs/book/public-scope.json",json.dumps({"schema":1,"files":["SUMMARY.md","wprowadzenie.md","old-topic.md"]}))
        self.sha=self.commit()
        c=self.report(self.rules(rule(aliases=["old-topic.md"])),h={})["candidates"][0]
        self.assertEqual((c["status"],c["covered_by"]),("covered-review","old-topic.md"))
        self.put("docs/book/src/wprowadzenie.md","# Intro\n<!-- docs-advisor-covered: docs-advisor:v1:test-domain -->\n")
        self.sha=self.commit()
        self.assertEqual(self.report(self.rules(rule(kind="extend",target="wprowadzenie.md")),h={})["candidates"][0]["status"],"covered-review")
    def test_bad_book(self):
        for p,v in (("docs/book/src/SUMMARY.md","# Contents\n- [Wrong](./wrong.md)\n"),
                    ("docs/book/public-scope.json",'{"schema":1,"files":["SUMMARY.md","wprowadzenie.md","extra.md"]}'),
                    ("docs/book/impact-map.json",json.dumps({"schema":1,"exempt":[],"rules":[{"paths":["a.py"],"chapters":["absent.md"]}]}))):
            old=(self.root/p).read_text()
            self.put(p,v);self.sha=self.commit()
            with self.assertRaises(ValueError): self.report()
            self.put(p,old);self.sha=self.commit()
    def test_bad_catalog(self):
        for changes in ({"title":"<script>bad</script>"},{"title":"x\n::warning::bad"},{"reason":"api_key = "+"x"*30},
                        {"limit":"x"*501},{"evidence":[{"path":"../private.py","symbol":"x"}]*3},{"evidence":[{"path":"docs/private.py","symbol":"x"}]*3}):
            with self.subTest(changes=changes), self.assertRaises(ValueError): self.rules(rule(**changes))
        with self.assertRaises(ValueError): self.rules(rule(),rule())
        with self.assertRaises(ValueError): advisor.strict_json('{"schema":1,"schema":1}')
        with self.assertRaises(ValueError): advisor.Snapshot(self.root,"HEAD")
    def test_catalog(self):
        rules=advisor.load_rules(advisor.CATALOG.read_bytes())
        self.assertEqual(len(rules),5)
        self.assertEqual(sum(r["disposition"]=="propose" for r in rules),3)
