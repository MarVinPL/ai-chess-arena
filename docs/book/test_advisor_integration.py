import json
import unittest
from unittest.mock import patch
import advisor
import advisor_github as gh
import advisor_integration as ai
import advisor_reorganization as ar
import test_advisor
import test_advisor_github as tg
import test_advisor_reorganization as tr


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.f=tr.ReorganizationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.snap=self.f.snap
        self.inventory=(self.f.anchors,self.f.edges)
        self.legacy=self.f.f.rules(test_advisor.rule(parent="wprowadzenie.md",target="new.md"))
        self.reorg=self.f.rules(tr.rule())
        self.key=self.reorg[0]["key"]
        self.env={"GITHUB_ACTIONS":"true","GITHUB_REPOSITORY":gh.REPO,"GITHUB_REF":"refs/heads/main",
                  "GITHUB_EVENT_NAME":"push","GITHUB_SHA":self.snap.sha,"GITHUB_WORKFLOW_REF":gh.WORKFLOW_REF,
                  "GH_TOKEN":"mock","ADVISOR_ISSUES_ENABLED":"true","ADVISOR_REORGANIZATION_ENABLED":"true"}
    def run_api(self,api,write=True,env=None,legacy=None,reorg=None):
        return gh.run(api,self.snap,self.legacy if legacy is None else legacy,{},self.env if env is None else env,write,
                      reorg_rules=self.reorg if reorg is None else reorg,inventory=self.inventory)
    def row(self,n=1,**kw):
        return tg.issue(n,key=self.key,title="Docs proposal: Review example",**kw)
    def test_gate_off_preserves_v1(self):
        for value in ("","false","True","1"):
            api=tg.FakeAPI(self.snap.sha)
            report,created=self.run_api(api,env=dict(self.env,ADVISOR_REORGANIZATION_ENABLED=value))
            self.assertEqual(len(created),1)
            self.assertEqual(gh.MARKER.findall(api.writes[0]["body"])[0][0],tg.KEY)
            self.assertEqual(next(c for c in report["candidates"] if c["key"]==self.key)["status"],"review-disabled")
    def test_read_only_and_enabled_write_dedup(self):
        api=tg.FakeAPI(self.snap.sha)
        report,created=self.run_api(api,False)
        self.assertEqual(created,[])
        self.assertEqual(api.writes,[])
        self.assertEqual(len(self.run_api(api)[1]),2)
        keys=[gh.MARKER.findall(x["body"])[0][0] for x in api.writes]
        self.assertEqual(keys,[tg.KEY,self.key])
        self.assertEqual(self.run_api(api)[1],[])
        self.assertEqual(len(api.writes),2)
        self.assertNotIn("PRIVATE_DO_NOT_EMIT",json.dumps(api.writes))
    def test_closed_rejected_and_manual_v2(self):
        for row in (self.row(state="closed",reason="not_planned",labels=()),self.row(state="closed",reason="completed"),
                    self.row(labels=("docs-rejected",)),dict(tg.ordinary(1),title="Review example")):
            api=tg.FakeAPI(self.snap.sha,[row])
            self.run_api(api)
            self.assertFalse(any(self.key in x["body"] for x in api.writes))
    def test_duplicate_unknown_and_incomplete(self):
        for rows in ([self.row(),self.row(2)], [tg.issue(key="docs-advisor:v2:move:unknown",title="unknown")]):
            api=tg.FakeAPI(self.snap.sha,rows)
            with self.assertRaises(ValueError):self.run_api(api)
            self.assertEqual(api.writes,[])
        api=tg.FakeAPI(self.snap.sha)
        with patch.object(api,"page",side_effect=OSError("read failed")):
            with self.assertRaises(OSError):self.run_api(api)
        self.assertEqual(api.writes,[])
    def test_existing_v2_reserves_even_disabled(self):
        legacy=self.f.f.rules(test_advisor.rule(parent="a.md",target="new.md"))
        api=tg.FakeAPI(self.snap.sha,[self.row()])
        self.assertEqual(self.run_api(api,legacy=legacy,env=dict(self.env,ADVISOR_REORGANIZATION_ENABLED=""))[1],[])
    def test_cross_version_competing_plans(self):
        legacy=self.f.f.rules(test_advisor.rule(parent="a.md",target="new.md"))
        api=tg.FakeAPI(self.snap.sha)
        report,created=self.run_api(api,legacy=legacy)
        self.assertEqual(created,[])
        self.assertTrue(all(c["status"]=="blocked-conflict" for c in report["candidates"]))
    def test_combined_cap(self):
        legacy=self.f.f.rules(*(test_advisor.rule("domain-"+x,parent="wprowadzenie.md",target=x+".md" if x!="a" and x!="b" else x+"-new.md",title="Title "+x) for x in "cba"))
        api=tg.FakeAPI(self.snap.sha)
        self.assertEqual(len(self.run_api(api,legacy=legacy)[1]),3)
        self.assertFalse(any(self.key in x["body"] for x in api.writes))
    def test_v2_uncertain_post_no_retry(self):
        api=tg.FakeAPI(self.snap.sha)
        create=api.create
        def lost(payload):
            create(payload)
            raise OSError("uncertain")
        with patch.object(api,"create",side_effect=lost) as mocked:
            with self.assertRaises(OSError):self.run_api(api,legacy=[])
            self.assertEqual(mocked.call_count,1)
        self.assertEqual(self.run_api(api,legacy=[])[1],[])
    def test_v2_manual_alias_and_malformed_marker(self):
        alias=gh.load_aliases(json.dumps({"schema":1,"aliases":[{"number":7,"key":self.key}]}),self.legacy,self.reorg)
        hist,_,_=gh.history(tg.FakeAPI(rows=[tg.ordinary(7)]),self.legacy,alias,self.reorg)
        self.assertEqual(hist[self.key]["decision"],"ambiguous")
        row=self.row();row["body"]=row["body"].replace("v2:move:","v2:bad:")
        with self.assertRaises(ValueError):gh.history(tg.FakeAPI(rows=[row]),self.legacy,{},self.reorg)
    def test_main_change_and_global_gate(self):
        api=tg.FakeAPI(self.snap.sha)
        with self.assertRaises(ValueError):self.run_api(api,env=dict(self.env,ADVISOR_ISSUES_ENABLED="false"))
        self.assertEqual(api.writes,[])
        api.sha="a"*40
        with self.assertRaises(ValueError):self.run_api(api)
        self.assertEqual(api.writes,[])
    def test_all_operations_payloads(self):
        for op in ("SPLIT","MERGE","MOVE","REMOVE"):
            if op=="SPLIT":
                r=tr.rule(op,targets=["a.md","c.md"],navigation=None,
                          routes=[{"source":"a.md","anchor":"a","target":"a.md","target_anchor":"a"}],
                          map_plan={"a.md":["a.md","c.md"]})
            elif op=="MOVE":
                r=tr.rule()
            else:
                r=self.f.reviewed(op,["b.md"])
            api=tg.FakeAPI(self.snap.sha)
            self.assertEqual(len(self.run_api(api,legacy=[],reorg=self.f.rules(r))[1]),1,op)
            self.assertIn("docs-advisor:v2:"+op.lower()+":",api.writes[0]["body"])
    def test_workflow_both_gates_and_pinned_renderer(self):
        wf=(advisor.ROOT/".github/workflows/docs-advisor.yml").read_text()
        self.assertEqual(wf.count("ADVISOR_REORGANIZATION_ENABLED: $"),2)
        self.assertEqual(wf.count("tool: mdbook@0.5.4"),2)
        self.assertEqual(wf.count("issues: write"),1)
        self.assertNotIn("pull_request_target",wf)

    def test_mixed_cap_two_v1_two_v2(self):
        legacy=self.f.f.rules(*(test_advisor.rule("domain-"+x,parent="wprowadzenie.md",target=x+"-new.md",title="Title "+x) for x in "ab"))
        rules=self.f.rules(tr.rule(),tr.rule(id="second-move",title="Second move",sources=["b.md"],targets=["b.md"],
                          url_plan={"b.md":"retain"},evidence=[{"path":"docs/book/src/b.md","symbol":None}]))
        api=tg.FakeAPI(self.snap.sha)
        report,created=self.run_api(api,legacy=legacy,reorg=rules)
        self.assertEqual(len(created),3)
        keys=[gh.MARKER.findall(x["body"])[0][0] for x in api.writes]
        self.assertEqual(keys,[advisor.PREFIX+"domain-a",advisor.PREFIX+"domain-b",self.key])
        self.assertEqual(sum(c["status"]=="review-limit" for c in report["candidates"]),1)
        self.assertEqual(len(self.run_api(api,legacy=legacy,reorg=rules)[1]),1)
        self.assertEqual(self.run_api(api,legacy=legacy,reorg=rules)[1],[])

    def test_rejected_equivalent_effect_across_operations(self):
        remove=self.f.reviewed("REMOVE",["b.md"])
        merge=self.f.reviewed("MERGE",["b.md"])
        merge.update(id="merge",title="Merge example")
        rules=self.f.rules(remove,merge)
        key=next(r["key"] for r in rules if r["operation"]=="REMOVE")
        row=tg.issue(key=key,title="Docs proposal: Review example",state="closed",reason="not_planned",
                     labels=("docs-rejected",),fingerprint="f"*64)
        api=tg.FakeAPI(self.snap.sha,[row])
        report,created=self.run_api(api,legacy=[],reorg=rules)
        self.assertEqual(created,[])
        c=next(c for c in report["candidates"] if c["operation"]=="MERGE")
        self.assertEqual(c["status"],"blocked-conflict")
        self.assertEqual(c["rejected_effect_issues"],[1])
        self.assertTrue(next(c for c in report["candidates"] if c["operation"]=="REMOVE")["changed_evidence"])

    def test_existing_v2_blocks_v2_after_rule_becomes_invalid(self):
        remove=tr.rule("REMOVE",id="remove",title="Removal example",targets=[],navigation=None,
                       decision="paused",url_plan={})
        rules=self.f.rules(tr.rule(),remove)
        key=next(r["key"] for r in rules if r["operation"]=="REMOVE")
        api=tg.FakeAPI(self.snap.sha,[tg.issue(key=key,title="Docs proposal: Removal example")])
        report,created=self.run_api(api,legacy=[],reorg=rules)
        self.assertEqual(created,[])
        c=next(c for c in report["candidates"] if c["operation"]=="MOVE")
        self.assertEqual(c["status"],"blocked-conflict")
        self.assertEqual(c["conflicting_issues"],[1])
