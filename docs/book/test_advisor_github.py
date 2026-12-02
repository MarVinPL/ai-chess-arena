import json
import unittest
from unittest.mock import patch
import advisor
import advisor_github as gh
import test_advisor

SHA="a"*40
DIGEST="b"*64
KEY=advisor.PREFIX+"test-domain"

def issue(number=1, key=KEY, fingerprint=DIGEST, state="open", reason=None, labels=("docs-proposal",), title="Docs proposal: Test documentation"):
    return {"number":number,"title":title,"body":f"<!-- docs-advisor-key: {key}; fingerprint: {fingerprint} -->",
            "state":state,"state_reason":reason,"labels":[{"name":x} for x in labels]}

def ordinary(n):
    return {"number":n,"title":"Other issue","body":"PRIVATE_DO_NOT_EMIT","state":"closed","state_reason":"completed","labels":[]}

def link(page, rel="next"):
    return f'<https://api.github.com/repositories/123/issues?state=all&sort=created&direction=asc&per_page=100&page={page}>; rel="{rel}"'


class FakeAPI:
    def __init__(self,sha=SHA,rows=()):
        self.sha=sha
        self.rows=list(rows)
        self.writes=[]
        self.page_calls=[]
        self.labels_ok=True
    def main(self): return self.sha
    def labels(self):
        if not self.labels_ok: raise ValueError("missing label")
    def page(self,n,after=None):
        self.page_calls.append(n)
        start=(n-1)*100
        return self.rows[start:start+100],link(n+1) if start+100<len(self.rows) else ""
    def create(self,payload):
        self.writes.append(payload)
        n=max((r["number"] for r in self.rows),default=0)+1
        self.rows.append({"number":n,"state":"open","state_reason":None,"title":payload["title"],
                          "body":payload["body"],"labels":[{"name":x} for x in payload["labels"]]})
        return n


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.rules=advisor.load_rules(json.dumps({"schema":1,"domains":[test_advisor.rule()]}))
    def history(self,rows,aliases=None):
        return gh.history(FakeAPI(rows=rows),self.rules,aliases or {})
    def test_all_pages_closed_and_pr_excluded(self):
        rows=[ordinary(n) for n in range(1,201)]
        rows[10]={"number":11,"pull_request":{}}
        rows[149]=issue(150,state="closed",reason="not_planned",labels=())
        hist,stats,numbers=self.history(rows)
        self.assertEqual(hist[KEY]["number"],150)
        self.assertEqual(hist[KEY]["state_reason"],"not_planned")
        self.assertEqual(stats,{"pages":3,"records":200,"issues":199})
        self.assertEqual(len(numbers),200)
        self.assertNotIn("PRIVATE_DO_NOT_EMIT",json.dumps(hist))
    def test_manual_title_and_alias(self):
        row=ordinary(12);row["title"]="Test documentation"
        hist,_,_=self.history([row])
        self.assertEqual(hist[KEY]["decision"],"ambiguous")
        hist,_,_=self.history([ordinary(13)],{13:KEY})
        self.assertEqual(hist[KEY]["number"],13)
        with self.assertRaises(ValueError):self.history([],{13:KEY})
    def test_rejected_and_conflicting_labels(self):
        for labels,decision in [(("docs-rejected",),"rejected"),(("docs-approved","docs-rejected"),"ambiguous")]:
            hist,_,_=self.history([issue(labels=labels)])
            self.assertEqual(hist[KEY]["decision"],decision)
    def test_bad_history(self):
        malformed=issue();malformed["body"]="<!-- docs-advisor-key: invalid -->"
        duplicate=issue();duplicate["body"]+="\n"+duplicate["body"]
        unlabeled=ordinary(1);unlabeled["labels"]=[{"name":"docs-proposal"}]
        for rows in ([issue(1),issue(2)], [issue(1),ordinary(1)], [malformed], [duplicate], [unlabeled]):
            with self.subTest(rows=len(rows)),self.assertRaises(ValueError):self.history(rows)
        with self.assertRaises(ValueError):self.history([issue()],{1:advisor.PREFIX+"other"})
    def test_bad_pagination(self):
        for value in (link(3),link(2).replace("api.github.com","example.invalid"),
                      link(2).replace("state=all","state=open"),link(4,"last"),
                      link(2)+", "+link(2)):
            with self.subTest(value=value),self.assertRaises(ValueError):gh.next_page(value,1)
        api=FakeAPI(rows=[ordinary(n) for n in range(1,102)])
        original=api.page
        api.page=lambda n,after=None:(original(n,after)[0],"")
        with self.assertRaises(ValueError):gh.history(api,self.rules,{})
    def test_cursor_pagination(self):
        rows=[ordinary(n) for n in range(1,202)]
        api=FakeAPI(rows=rows)
        original=api.page
        seen=[]
        def cursor_page(n,after=None):
            seen.append((n,after))
            data,header=original(n,after)
            if header:
                header=header.replace('>;','&after=cursor-'+str(n)+'>;')
            if n>1:
                previous=link(n-1,"prev").replace('>;','&before=previous-'+str(n)+'>;')
                header=header+", "+previous if header else previous
            return data,header
        api.page=cursor_page
        _,stats,_=gh.history(api,self.rules,{})
        self.assertEqual(stats["records"],201)
        self.assertEqual(seen,[(1,None),(2,"cursor-1"),(3,"cursor-2")])
        for bad in (link(2).replace('>;','&after=a%26state%3Dopen>;'),
                    link(2).replace('>;','&before=bad>;'),
                    link(2).replace('>;','&after=a&after=b>;')):
            with self.assertRaises(ValueError):gh.next_page(bad,1)
        api.page=lambda n,after=None:(original(n,after)[0],link(n+1).replace('>;','&after=repeated>;'))
        with self.assertRaises(ValueError):gh.history(api,self.rules,{})
    def test_incomplete_or_changing_history(self):
        api=FakeAPI(rows=[ordinary(1)])
        old=api.page
        def changing(n,after=None):
            result=old(n,after)
            api.rows.append(ordinary(2))
            return result
        api.page=changing
        with self.assertRaises(ValueError):gh.stable_history(api,self.rules,{})
        with patch.object(api,"page",side_effect=OSError("private body")):
            with self.assertRaises(OSError):gh.history(api,self.rules,{})
    def test_alias_schema(self):
        self.assertEqual(gh.load_aliases('{"schema":1,"aliases":[]}',self.rules),{})
        with self.assertRaises(ValueError):
            gh.load_aliases(json.dumps({"schema":1,"aliases":[{"number":1,"key":"bad"}]}),self.rules)
    def test_transport_read_only_and_fixed_routes(self):
        api=gh.GitHub("mock",allow_write=False)
        with self.assertRaises(ValueError):api.request("/issues",{})
        with self.assertRaises(ValueError):api.request("/other")
        with self.assertRaises(ValueError):gh.NoRedirect().redirect_request(None,None,302,None,None,"https://example.invalid")


class WriterTests(unittest.TestCase):
    def setUp(self):
        fixture=test_advisor.AdvisorTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture=fixture
        self.snap=advisor.Snapshot(fixture.root,fixture.sha)
        self.rules=fixture.rules()
        self.env={"GITHUB_ACTIONS":"true","GITHUB_REPOSITORY":gh.REPO,"GITHUB_REF":"refs/heads/main",
                  "GITHUB_EVENT_NAME":"push","GITHUB_SHA":self.snap.sha,"GITHUB_WORKFLOW_REF":gh.WORKFLOW_REF,
                  "GH_TOKEN":"mock","ADVISOR_ISSUES_ENABLED":"true"}
    def run_writer(self,api,write=True,rules=None,env=None):
        return gh.run(api,self.snap,rules or self.rules,{},env or self.env,write)
    def test_read_only_and_default_disabled(self):
        api=FakeAPI(self.snap.sha)
        env=dict(self.env,ADVISOR_ISSUES_ENABLED="")
        report,created=self.run_writer(api,False,env=env)
        self.assertEqual(report["history"],"github-api")
        self.assertEqual(report["candidates"][0]["status"],"would-propose")
        self.assertEqual((created,api.writes),([],[]))
        with self.assertRaises(ValueError):self.run_writer(api,env=env)
        self.assertEqual(api.writes,[])
    def test_gate_rejects_context(self):
        for key,value in (("GITHUB_REF","refs/pull/1/merge"),("GITHUB_REPOSITORY","other/repo"),
                          ("GITHUB_EVENT_NAME","pull_request_target"),("GITHUB_SHA",SHA),
                          ("GITHUB_WORKFLOW_REF","other"),("ADVISOR_ISSUES_ENABLED","True"),("GH_TOKEN","")):
            api=FakeAPI(self.snap.sha)
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.run_writer(api,env=dict(self.env,**{key:value}))
            self.assertEqual((api.writes,api.page_calls),([],[]))
    def test_write_once_and_rerun(self):
        api=FakeAPI(self.snap.sha)
        _,created=self.run_writer(api)
        self.assertEqual(created,[1])
        self.assertEqual(len(api.writes),1)
        self.assertIn("docs-advisor-key:",api.writes[0]["body"])
        self.assertNotIn("DO_NOT_COPY_PRIVATE_LITERAL",api.writes[0]["body"])
        self.assertEqual(self.run_writer(api)[1],[])
        self.assertEqual(len(api.writes),1)
    def test_existing_closed_rejected_and_manual(self):
        for row in (issue(state="closed",reason="not_planned",labels=()),
                    issue(state="closed",reason="completed"),issue(labels=("docs-rejected",)),
                    dict(ordinary(1),title="Test documentation")):
            api=FakeAPI(self.snap.sha,[row])
            self.assertEqual(self.run_writer(api)[1],[])
            self.assertEqual(api.writes,[])
    def test_cap_three_and_stable_order(self):
        rules=self.fixture.rules(*(test_advisor.rule("domain-"+x,title="Title "+x) for x in "edcba"))
        api=FakeAPI(self.snap.sha)
        self.assertEqual(len(self.run_writer(api,rules=rules)[1]),3)
        self.assertEqual([x["title"] for x in api.writes],["Docs proposal: Title a","Docs proposal: Title b","Docs proposal: Title c"])
    def test_stale_main_missing_label_and_read_error(self):
        api=FakeAPI(SHA)
        with self.assertRaises(ValueError):self.run_writer(api)
        api.sha=self.snap.sha;api.labels_ok=False
        with self.assertRaises(ValueError):self.run_writer(api)
        self.assertEqual(api.writes,[])
        with patch.object(api,"page",side_effect=OSError("API unavailable")):
            with self.assertRaises(OSError):self.run_writer(api)
        self.assertEqual(api.writes,[])
    def test_lost_post_response_no_retry_then_reconcile(self):
        api=FakeAPI(self.snap.sha)
        create=api.create
        def lost(payload):
            create(payload)
            raise OSError("response lost")
        with patch.object(api,"create",side_effect=lost) as mocked:
            with self.assertRaises(OSError):self.run_writer(api)
            self.assertEqual(mocked.call_count,1)
        self.assertEqual(len(api.writes),1)
        self.assertEqual(self.run_writer(api)[1],[])
    def test_main_change_after_first_write(self):
        rules=self.fixture.rules(*(test_advisor.rule("domain-"+x,title="Title "+x) for x in "ab"))
        api=FakeAPI(self.snap.sha)
        create=api.create
        def changed(payload):
            n=create(payload);api.sha=SHA;return n
        with patch.object(api,"create",side_effect=changed):
            with self.assertRaises(ValueError):self.run_writer(api,rules=rules)
        self.assertEqual(len(api.writes),1)
    def test_workflow_contract(self):
        wf=(advisor.ROOT/".github/workflows/docs-advisor.yml").read_text()
        self.assertEqual(wf.count("issues: write"),1)
        self.assertEqual(wf.count("persist-credentials: false"),2)
        self.assertIn("needs: advisor",wf)
        self.assertIn("vars.ARENA_DOCS_ADVISOR_ISSUES_ENABLED == 'true'",wf)
        self.assertIn("cancel-in-progress: false",wf)
        self.assertNotIn("pull_request_target",wf)
        self.assertNotIn("secrets.",wf)
        self.assertNotIn("contents: write",wf)
        self.assertNotIn("pages: write",wf)
