"""Synthetic publication-gate and workflow contract tests; no network or capture."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_github as gh
from tools import visual_preview_publish_gate as publish
from tools import visual_preview_retention as retention
from tools import www_visual_preview as www
from tools import visual_preview_workflows as wf
from tools.android_release_fingerprint import canonical_digest
from test_visual_preview import NOW, SHA, png
import test_www_visual_preview as producer_fixtures
import test_visual_preview_retention as retention_fixtures


class API:
    def __init__(self,run,jobs):
        self.run=run
        self.jobs=jobs
        self.branch={"protected":True,"commit":{"sha":SHA}}
        self.active={s:[] for s in publish.STATUSES}
        self.active["in_progress"]=[{"id":run["id"],"status":"in_progress"}]
        self.incomplete=False
        self.old={"id":wf.LEGACY_ID,"path":wf.LEGACY_PATH,"state":"disabled_manually"}
        self.new={"id":43,"path":wf.SUCCESSOR_PATH,"state":"active"}
        self.old_active={s:[] for s in publish.STATUSES}

    def get(self,route):
        if route=="actions/workflows/"+str(wf.LEGACY_ID):return copy.deepcopy(self.old)
        if route=="actions/workflows/"+wf.SUCCESSOR_NAME:return copy.deepcopy(self.new)
        if route=="branches/main":return copy.deepcopy(self.branch)
        if route=="actions/runs/10/attempts/1":return copy.deepcopy(self.run)
        if route=="actions/runs/10/attempts/1/jobs?per_page=100":return copy.deepcopy(self.jobs)
        for status in publish.STATUSES:
            if route==f"actions/workflows/{wf.LEGACY_ID}/runs?status={status}&per_page=100&page=1":
                rows=copy.deepcopy(self.old_active[status])
                return {"total_count":len(rows),"workflow_runs":rows}
            if route==f"actions/workflows/{gh.WORKFLOW_NAME}/runs?status={status}&per_page=100&page=1":
                rows=copy.deepcopy(self.active[status])
                return {"total_count":len(rows)+int(self.incomplete),"workflow_runs":rows}
        raise AssertionError(route)


class PublishGateTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        env,event,run,jobs=producer_fixtures.ci_fixture()
        env.update(GITHUB_EVENT_NAME="workflow_dispatch",GITHUB_SHA=SHA,GITHUB_WORKFLOW_SHA=SHA,
                   GITHUB_REF="refs/heads/main",PREVIEW_STORAGE_ENABLED="true",
                   GITHUB_WORKFLOW_REF=vp.REPOSITORY+"/"+gh.WORKFLOW+"@refs/heads/main")
        run.update(event="workflow_dispatch",head_branch="main",status="in_progress",
                   head_repository={"full_name":vp.REPOSITORY})
        jobs["jobs"][0]["started_at"]=gallery.iso(NOW)
        self.api=API(run,jobs)
        self.env=env
        self.metadata=self.root/"metadata"
        self.metadata.mkdir()
        (self.metadata/"run.json").write_text(json.dumps(run))
        (self.metadata/"jobs.json").write_text(json.dumps(jobs))
        event_path=self.root/"event.json"
        event_path.write_text("{}")
        env["GITHUB_EVENT_PATH"]=str(event_path)
        self.bundle=self.root/"bundle"
        raw=self.root/"raw"
        raw.mkdir()
        self.fixture=retention_fixtures.RetentionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.main=SHA
        # The retention fixture has its own synthetic scenario inventory;
        # use its exact expected_images() result consistently here as well.
        self.sizes=patch.object(www,"SIZES",((8,6),(4,9)))
        self.sizes.start()
        self.addCleanup(self.sizes.stop)
        c,w=www.identity(env,{},run,jobs)
        c.update(created_at=gallery.iso(NOW),runtime_version="158.0.8127.88")
        self.checkout="d"*64
        s=dict.fromkeys(vp.SOURCE_FIELDS)
        s.update({k:c[k] for k in ("repository","platform","source_sha","version","run_id",
                                    "run_attempt","job_id","pr")})
        s.update(kind="web-checkout",build_sha=SHA,workflow_sha=w,
                 input_sha256=canonical_digest({"checkout":self.checkout,"runner_image":c["runner_image"],
                                               "chromium":c["runtime_version"]}))
        (raw/"runtime.json").write_text(json.dumps({"version":c["runtime_version"]}))
        for _,w,h,n in www.expected_images():(raw/n).write_bytes(png(w,h))
        name,pin=www.assemble(raw,self.bundle,c,s,NOW)
        env.update(PREVIEW_MANIFEST_SHA256=pin,PREVIEW_ARTIFACT_NAME=name)
        self.catalog={"schema":1,"successor_workflow_id":43,"approved":[],"protected_artifact_ids":[],"replacement_artifact_id":None}

    def obs(self,count=0,**kw):
        return self.fixture.obs(self.fixture.rows[:count],**kw)

    def invoke(self,observations):
        with patch.object(retention,"observe",side_effect=observations) as read, \
             patch.object(www,"snapshot",return_value=self.checkout):
            result=publish.gate(self.api,self.catalog,self.root,self.bundle,self.metadata,
                                self.root,self.env,clock=lambda:NOW)
            self.assertEqual(read.call_count,2)
            return result

    def test_legacy_active_or_running_and_unpinned_successor(self):
        obs=self.obs()
        self.api.old["state"]="active"
        with self.assertRaises(vp.PreviewError):self.invoke([obs,obs])
        self.api.old["state"]="disabled_manually"
        self.api.old_active["queued"]=[{"id":99,"status":"queued"}]
        with self.assertRaises(vp.PreviewError):self.invoke([obs,obs])
        self.api.old_active["queued"]=[]
        self.api.new["id"]=44
        with self.assertRaises(vp.PreviewError):self.invoke([obs,obs])
        self.api.new["id"]=43
        self.catalog["successor_workflow_id"]=44
        with self.assertRaises(vp.PreviewError):self.invoke([obs,obs])

    def test_legacy_reenabled_during_observation(self):
        obs=self.obs()
        calls=0
        def read(*args):
            nonlocal calls
            calls+=1
            if calls==2:self.api.old["state"]="active"
            return obs
        with patch.object(retention,"observe",side_effect=read),patch.object(www,"snapshot",return_value=self.checkout):
            with self.assertRaises(vp.PreviewError):
                publish.gate(self.api,self.catalog,self.root,self.bundle,self.metadata,
                             self.root,self.env,clock=lambda:NOW)

    def test_candidate_exact_inventory_pin_and_capacity(self):
        obs=self.obs(4)
        result=self.invoke([obs,obs])
        self.assertEqual(result["verified_count"],4)
        self.assertEqual(result["group"],publish.GROUP)
        self.assertFalse(result["deletion_authorized"])
        self.assertEqual(result["manifest_sha256"],self.env["PREVIEW_MANIFEST_SHA256"])

    def test_refuse_disabled_pr_branch_rerun_wrong_sha(self):
        for key,value in (("PREVIEW_STORAGE_ENABLED",""),("GITHUB_EVENT_NAME","pull_request"),
                          ("GITHUB_REF","refs/heads/feature"),("GITHUB_RUN_ATTEMPT","2"),
                          ("GITHUB_WORKFLOW_SHA","b"*40),("PREVIEW_HEAD_SHA","b"*40),
                          ("GITHUB_REPOSITORY","other/repo")):
            with self.subTest(key=key):
                env=dict(self.env);env[key]=value
                with self.assertRaises(vp.PreviewError):publish.context(self.api,env)
        self.api.branch["protected"]=False
        with self.assertRaises(vp.PreviewError):publish.context(self.api,self.env)

    def test_refuse_full_incomplete_unknown_and_expired(self):
        for obs in (self.obs(5),self.obs(0,complete=False),
                    self.obs(0,unavailable=[{"artifact_id":99,"reason":"UNAPPROVED"}]),
                    self.obs(0,unavailable=[{"artifact_id":99,"reason":"EXPIRED"}])):
            with self.assertRaises(vp.PreviewError):self.invoke([obs,obs])

    def test_concurrent_or_changed_inventory(self):
        with self.assertRaises(vp.PreviewError):self.invoke([self.obs(3),self.obs(4)])
        self.api.active["queued"]=[{"id":99,"status":"queued"}]
        with self.assertRaises(vp.PreviewError):self.invoke([self.obs(),self.obs()])
        self.api.active["queued"]=[]
        self.api.incomplete=True
        with self.assertRaises(vp.PreviewError):self.invoke([self.obs(),self.obs()])

    def test_run_identity_and_post_observation_legacy_race(self):
        self.api.run["head_sha"]="b"*40
        with self.assertRaises(vp.PreviewError):publish.context(self.api,self.env)
        self.api.run["head_sha"]=SHA
        obs=self.obs()
        calls=0
        def read(*args):
            nonlocal calls
            calls+=1
            if calls==2:self.api.active["in_progress"].append({"id":99,"status":"in_progress"})
            return obs
        with patch.object(retention,"observe",side_effect=read),patch.object(www,"snapshot",return_value=self.checkout):
            with self.assertRaises(vp.PreviewError):
                publish.gate(self.api,self.catalog,self.root,self.bundle,self.metadata,
                             self.root,self.env,clock=lambda:NOW)

    def test_tampered_png_extra_file_and_wrong_pin(self):
        obs=self.obs()
        path=self.bundle/www.expected_images()[0][3]
        original=path.read_bytes()
        path.write_bytes(b"bad")
        with self.assertRaises(vp.PreviewError):self.invoke([obs,obs])
        path.write_bytes(original)
        (self.bundle/"unexpected.apk").write_bytes(b"synthetic")
        with self.assertRaises(vp.PreviewError):self.invoke([obs,obs])
        (self.bundle/"unexpected.apk").unlink()
        self.env["PREVIEW_MANIFEST_SHA256"]="b"*64
        with self.assertRaises(vp.PreviewError):self.invoke([obs,obs])

    def test_candidate_changed_between_observations(self):
        obs=self.obs()
        calls=0
        def read(*args):
            nonlocal calls
            calls+=1
            if calls==2:
                (self.bundle/www.expected_images()[0][3]).write_bytes(b"bad")
            return obs
        with patch.object(retention,"observe",side_effect=read),patch.object(www,"snapshot",return_value=self.checkout):
            with self.assertRaises(vp.PreviewError):
                publish.gate(self.api,self.catalog,self.root,self.bundle,self.metadata,
                             self.root,self.env,clock=lambda:NOW)

    def test_live_job_identity_must_match_candidate(self):
        self.api.jobs["jobs"][0]["id"]=999
        with self.assertRaises(vp.PreviewError):self.invoke([self.obs(),self.obs()])

    def test_unknown_or_missing_current_run_and_bad_routes(self):
        self.api.active["in_progress"]=[]
        with self.assertRaises(vp.PreviewError):publish.refuse_other_runs(self.api,10)
        for status in publish.STATUSES:
            self.assertTrue(gh.ROUTE.fullmatch(f"actions/workflows/browser-e2e-v2.yml/runs?status={status}&per_page=100&page=1"))
        self.assertFalse(gh.ROUTE.fullmatch("actions/workflows/browser-e2e-v2.yml/runs?status=completed&per_page=100&page=1"))


class WorkflowContractTests(unittest.TestCase):
    def test_protected_main_dispatch_only_and_gate_before_upload(self):
        # Keep tests stdlib-only; parse relevant blocks by indentation.
        root=Path(__file__).resolve().parents[1]
        text=(root/gh.WORKFLOW).read_text()
        self.assertIn("default: false",text)
        self.assertIn("visual-preview-storage-v1",text)
        self.assertIn("cancel-in-progress: "+chr(36)+"{{ !(github.event_name == 'workflow_dispatch' && inputs.visual_preview) }}",text)
        self.assertIn("permissions:\n  contents: read\n  actions: read",text)
        self.assertNotIn("actions: write",text)
        identity=text.split("id: preview-identity",1)[1].split("        env:",1)[0]
        self.assertIn("github.event_name == 'workflow_dispatch'",identity)
        self.assertIn("github.ref == 'refs/heads/main'",identity)
        self.assertIn("github.run_attempt == 1",identity)
        self.assertIn("vars.ARENA_VISUAL_PREVIEW_STORAGE_ENABLED == 'true'",identity)
        self.assertNotIn("pull_request",identity)
        self.assertLess(text.index("id: preview-capacity"),text.index("id: preview-upload"))
        upload=text.split("id: preview-upload",1)[1].split("      - name:",1)[0]
        self.assertIn("steps.preview-capacity.outcome == 'success'",upload)
        self.assertIn("retention-days: 7",upload)
        self.assertEqual(text.count("uses: actions/upload-artifact@"),1)
        self.assertNotIn("pull_request_target",text)
        self.assertIn("ARENA_VISUAL_PREVIEW_WORKFLOW_ID",identity)
        self.assertIn("visual_preview_publish_gate --preflight",text)
        old=(root/wf.LEGACY_PATH).read_text()
        self.assertNotIn("pull_request:",old)
        self.assertNotIn("upload-artifact",old)
        self.assertNotIn("www_visual_preview",old)
        self.assertNotIn("gh api --method DELETE",text)


if __name__=="__main__":
    unittest.main()
