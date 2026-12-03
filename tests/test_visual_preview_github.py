"""Offline GitHub adapter tests; fake API data is never accepted as live evidence."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_github as gh
from tools import visual_preview_workflows as wf
import test_visual_preview_gallery as fixtures
from test_visual_preview import NOW

REPO_ID=42
WF_ID=wf.LEGACY_ID
MAIN="d"*40
BASE="e"*40
TREE="f"*40
BLOB="1"*40


class FakeAPI:
    def __init__(self,row,archive):
        c,s=row["capture"],row["source"]
        aid,rid,attempt,jid=row["artifact_id"],c["run_id"],c["run_attempt"],c["job_id"]
        stamp=c["created_at"]
        self.archive_bytes=archive
        self.downloads=[]
        self.list_calls=0
        self.changing=False
        self.artifact=dict(id=aid,name=row["artifact_name"],digest="sha256:"+row["archive_sha256"],
                           expired=False,created_at=stamp,expires_at=row["artifact_expires_at"],
                           size_in_bytes=row["archive_size"],workflow_run=dict(id=rid,repository_id=REPO_ID,
                           head_repository_id=REPO_ID,head_sha=c["source_sha"]))
        self.listing=[self.artifact]
        self.run=dict(id=rid,run_attempt=attempt,head_sha=c["source_sha"],path=wf.LEGACY_PATH,
                      workflow_id=WF_ID,repository={"id":REPO_ID},head_repository={"id":REPO_ID},
                      status="completed",conclusion="success",event="pull_request")
        self.job=dict(id=jid,run_id=rid,run_attempt=attempt,head_sha=c["source_sha"],status="completed",
                      conclusion="success",labels=["ubuntu-24.04"],runner_group_name="GitHub Actions",
                      name="Browser E2E",started_at=stamp,completed_at=stamp,
                      steps=[dict(name=n,status="completed",conclusion="success",started_at=stamp,completed_at=stamp)
                             for n in gh.STEPS])
        self.jobs=dict(total_count=1,jobs=[self.job])
        self.routes={
            "":dict(id=REPO_ID,full_name=gh.REPO,private=False,default_branch="main"),
            "branches/main":{"protected":True,"commit":{"sha":MAIN}},
            "actions/workflows/"+str(wf.LEGACY_ID):dict(id=WF_ID,path=wf.LEGACY_PATH,state="active"),
            f"actions/artifacts/{aid}":self.artifact,
            f"actions/runs/{rid}/attempts/{attempt}":self.run,
            f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100":self.jobs,
            f"pulls/{c['pr']}":dict(number=c["pr"],merged=True,merge_commit_sha=MAIN,
                                  head=dict(sha=c["source_sha"],repo={"id":REPO_ID}),
                                  base=dict(ref="main",repo={"id":REPO_ID})),
            "git/commits/"+c["source_sha"]:dict(sha=c["source_sha"],tree={"sha":TREE},parents=[{"sha":BASE}]),
            "git/commits/"+s["workflow_sha"]:dict(sha=s["workflow_sha"],tree={"sha":TREE},
                                                parents=[{"sha":BASE},{"sha":c["source_sha"]}]),
            "git/commits/"+MAIN:dict(sha=MAIN,tree={"sha":TREE},parents=[{"sha":BASE}]),
            f"compare/{MAIN}...{MAIN}":dict(status="identical",behind_by=0,merge_base_commit={"sha":MAIN}),
            "contents/"+wf.LEGACY_PATH+"?ref="+c["source_sha"]:dict(path=wf.LEGACY_PATH,type="file",sha=BLOB),
            "contents/"+wf.LEGACY_PATH+"?ref="+s["workflow_sha"]:dict(path=wf.LEGACY_PATH,type="file",sha=BLOB),
        }
        pin=row["manifest_sha256"];digest=row["archive_sha256"]
        self.log="\n".join(stamp+" "+line for line in [
            "Image: "+c["runner_image"].replace("-"," ",1),
            "Sandbox PASS; Chromium "+c["runtime_version"],
            "  PREVIEW_HEAD_SHA: "+c["source_sha"],
            "Visual Preview WWW: 12/12 PNG; manifest SHA-256 "+pin,
            "SHA256 digest of uploaded artifact is "+digest,
            f"Artifact {row['artifact_name']} successfully finalized. Artifact ID {aid}",
            f"  ARTIFACT_ID: {aid}",f"  ARTIFACT_DIGEST: {digest}",
            f"  ARTIFACT_URL: {gh.link(aid,rid)}",f"  MANIFEST_DIGEST: {pin}",
        ])

    def get(self,route):
        if route.startswith("actions/artifacts?"):
            self.list_calls+=1
            rows=copy.deepcopy(self.listing)
            if self.changing and self.list_calls>1:rows=[]
            return dict(total_count=len(rows),artifacts=rows)
        return copy.deepcopy(self.routes[route])

    def logs(self,job):
        assert job==self.job["id"]
        return self.log

    def archive(self,aid,size):
        self.downloads.append(aid)
        return self.archive_bytes


class GitHubGalleryTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.GalleryTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.row,_=self.fx.fixture()
        self.row["capture"]["runner_image"]="ubuntu24-20261202.1"
        # Build valid ZIP with the modified independently known capture identity.
        path=self.fx.archives/"1.zip"
        import zipfile
        with zipfile.ZipFile(path) as z:data={n:z.read(n) for n in z.namelist()}
        manifest=json.loads(data["manifest.json"])
        manifest["capture"]=self.row["capture"]
        data["manifest.json"]=json.dumps(manifest,sort_keys=True).encode()
        self.row["manifest_sha256"]=gallery.digest(data["manifest.json"])
        del data["SHA256SUMS"]
        data["SHA256SUMS"]="".join(f"{gallery.digest(b)}  {n}\n" for n,b in sorted(data.items())).encode()
        self.fx.write_zip(self.row,data)
        self.api=FakeAPI(self.row,path.read_bytes())
        pin=patch.object(wf,"LEGACY_RECEIPTS",frozenset({wf.receipt_key(self.row,self.api.artifact)}))
        pin.start()
        self.addCleanup(pin.stop)
        self.catalog=dict(schema=1,approved=[{k:self.row[k] for k in gh.TRUST_FIELDS}],
                          protected_artifact_ids=[1],replacement_artifact_id=None)
        self.output=self.fx.root/"remote-gallery"

    def collect(self):
        return gh.collect(self.api,self.catalog,self.output,NOW)

    def test_disabled_legacy_read_and_unknown_legacy_rejected(self):
        self.api.routes["actions/workflows/"+str(wf.LEGACY_ID)]["state"]="disabled_manually"
        plan,_=self.collect()
        self.assertEqual(plan["keep_artifact_ids"],[1])
        self.output=self.fx.root/"reject"
        with patch.object(wf,"LEGACY_RECEIPTS",frozenset()):
            with self.assertRaises(vp.PreviewError):self.collect()
        self.assertFalse(self.output.exists())

    def test_legacy_wrong_id_or_path_rejected(self):
        old=self.api.routes["actions/workflows/"+str(wf.LEGACY_ID)]
        for field,value in (("id",99),("path",wf.SUCCESSOR_PATH)):
            before=old[field];old[field]=value
            with self.assertRaises(vp.PreviewError):self.collect()
            old[field]=before

    def test_successor_receipt_and_identity(self):
        import zipfile
        row=copy.deepcopy(self.row)
        c,src=row["capture"],row["source"]
        c["pr"]=src["pr"]=None
        src["workflow_sha"]=c["source_sha"]
        path=self.fx.archives/"1.zip"
        with zipfile.ZipFile(path) as z:data={n:z.read(n) for n in z.namelist()}
        manifest=json.loads(data["manifest.json"])
        manifest.update(capture=c,source=src)
        data["manifest.json"]=json.dumps(manifest,sort_keys=True).encode()
        row["manifest_sha256"]=gallery.digest(data["manifest.json"])
        del data["SHA256SUMS"]
        data["SHA256SUMS"]="".join(f"{gallery.digest(b)}  {n}\n" for n,b in sorted(data.items())).encode()
        self.fx.write_zip(row,data)
        api=FakeAPI(row,path.read_bytes())
        api.run.update(workflow_id=43,path=wf.SUCCESSOR_PATH,event="workflow_dispatch",head_branch="main")
        api.routes["actions/workflows/"+str(wf.LEGACY_ID)]["state"]="disabled_manually"
        api.routes["actions/workflows/"+wf.SUCCESSOR_NAME]=dict(id=43,path=wf.SUCCESSOR_PATH,state="active")
        api.routes["compare/"+c["source_sha"]+"..."+MAIN]=dict(status="ahead",behind_by=0,merge_base_commit={"sha":c["source_sha"]})
        api.routes["contents/"+wf.SUCCESSOR_PATH+"?ref="+c["source_sha"]]=dict(path=wf.SUCCESSOR_PATH,type="file",sha=BLOB)
        stamp=c["created_at"]
        api.job["steps"].append(dict(name="Verify global storage capacity before WWW upload",status="completed",conclusion="success",started_at=stamp,completed_at=stamp))
        receipt=dict(schema=1,group="visual-preview-storage-v1",successor_workflow_id=43,
                     source_sha=c["source_sha"],run_id=c["run_id"],manifest_sha256=row["manifest_sha256"],
                     verified_count=4,deletion_authorized=False,observation_sha256="b"*64,catalog_sha256="c"*64)
        api.log+="\n"+stamp+" Visual Preview capacity gate PASS: "+json.dumps(receipt)
        self.api=api
        self.catalog.update(successor_workflow_id=43,approved=[{k:row[k] for k in gh.TRUST_FIELDS}])
        plan,_=self.collect()
        self.assertEqual(plan["keep_artifact_ids"],[1])
        self.output=self.fx.root/"reject-successor"
        for field,value in (("workflow_id",44),("path",wf.LEGACY_PATH),("run_attempt",2),("event","pull_request")):
            before=api.run[field];api.run[field]=value
            with self.assertRaises(vp.PreviewError):self.collect()
            api.run[field]=before
        original=api.log
        api.log=original.replace('"verified_count": 4','"verified_count": 5')
        with self.assertRaises(vp.PreviewError):self.collect()
        api.log=original
        self.catalog.pop("successor_workflow_id")
        with self.assertRaises(vp.PreviewError):self.collect()
        self.assertFalse(self.output.exists())

    def test_registry_state_changes_abort(self):
        original=self.api.get
        calls=0
        def get(route):
            nonlocal calls
            result=original(route)
            if route=="actions/workflows/"+str(wf.LEGACY_ID):
                calls+=1
                if calls>1:result["state"]="disabled_manually"
            return result
        with patch.object(self.api,"get",side_effect=get):
            with self.assertRaises(vp.PreviewError):self.collect()
        self.assertFalse(self.output.exists())

    def test_exact_run_job_logs_and_download(self):
        plan,report=self.collect()
        self.assertEqual(self.api.downloads,[1])
        self.assertEqual(plan["keep_artifact_ids"],[1])
        self.assertTrue(plan["inventory_complete"])
        self.assertEqual(plan["candidate_artifact_ids"],[])
        self.assertFalse(plan["deletion_authorized"])
        self.assertEqual(report["source_links"],[gh.link(1,self.row["capture"]["run_id"])])
        self.assertTrue((self.output/"index.html").is_file())
        self.assertIn("github-receipts.json",(self.output/"index.html").read_text())
        self.assertEqual(len(list((self.output/"series/1").iterdir())),14)

    def test_unapproved_and_expired_not_downloaded(self):
        self.catalog["approved"]=[]
        self.api.listing.append(dict(id=2,name="visual-preview-android-future",expired=True))
        plan,report=self.collect()
        self.assertEqual(self.api.downloads,[])
        self.assertFalse(plan["inventory_complete"])
        self.assertEqual([x["reason"] for x in report["unavailable"]],["UNAPPROVED","EXPIRED"])
        self.assertIn("UNAPPROVED",(self.output/"index.html").read_text())

    def test_missing_approved_capture_is_explicit(self):
        self.api.listing=[]
        plan,report=self.collect()
        self.assertFalse(plan["inventory_complete"])
        self.assertEqual(report["missing_approved_names"],[self.row["artifact_name"]])
        self.assertIn("UNAVAILABLE",(self.output/"index.html").read_text())

    def test_run_failure_attempt_and_job_identity(self):
        for obj,key,value in [(self.api.run,"conclusion","failure"),(self.api.run,"run_attempt",2),
                              (self.api.run,"head_repository",{"id":99}),
                              (self.api.job,"id",999),(self.api.job,"labels",["self-hosted"]),
                              (self.api.job["steps"][-1],"conclusion","skipped")]:
            old=obj[key];obj[key]=value
            with self.assertRaises(vp.PreviewError):self.collect()
            obj[key]=old
        self.assertFalse(self.output.exists())
        self.assertEqual(self.api.downloads,[])

    def test_trust_merge_tree_workflow_and_ancestry(self):
        pr=self.api.routes[f"pulls/{self.row['capture']['pr']}"]
        merge=self.api.routes["git/commits/"+MAIN]
        workflow_blob=self.api.routes["contents/"+wf.LEGACY_PATH+"?ref="+self.row["source"]["workflow_sha"]]
        compare=self.api.routes[f"compare/{MAIN}...{MAIN}"]
        for obj,key,value in [(pr,"merged",False),(merge,"tree",{"sha":"9"*40}),
                              (workflow_blob,"sha","2"*40),(compare,"behind_by",1)]:
            old=obj[key];obj[key]=value
            with self.assertRaises(vp.PreviewError):self.collect()
            obj[key]=old
        self.assertFalse(self.output.exists())

    def test_independent_log_pin_duplicate_and_bad_archive(self):
        old=self.api.log
        self.api.log=old.replace(self.row["manifest_sha256"],"9"*64)
        with self.assertRaises(vp.PreviewError):self.collect()
        self.api.log=old.replace("  PREVIEW_HEAD_SHA: "+self.row["capture"]["source_sha"],
                                 "  PREVIEW_HEAD_SHA: "+"9"*40)
        with self.assertRaises(vp.PreviewError):self.collect()
        self.api.log=old+"\n"+old
        with self.assertRaises(vp.PreviewError):self.collect()
        self.api.log=old
        self.api.archive_bytes=b"not the approved ZIP"
        with self.assertRaises(vp.PreviewError):self.collect()
        self.assertFalse(self.output.exists())

    def test_wrong_artifact_run_or_digest(self):
        for obj,key,value in [(self.api.artifact["workflow_run"],"head_sha","9"*40),
                              (self.api.artifact,"digest","sha256:"+"9"*64)]:
            old=obj[key];obj[key]=value
            with self.assertRaises(vp.PreviewError):self.collect()
            obj[key]=old
        self.assertFalse(self.output.exists())

    def test_concurrent_list_change_fails_closed(self):
        self.api.changing=True
        with self.assertRaises(vp.PreviewError):self.collect()
        self.assertFalse(self.output.exists())

    def test_pagination_refuses_duplicates_and_incomplete(self):
        self.api.listing=[self.api.artifact,self.api.artifact]
        with self.assertRaises(vp.PreviewError):gh.list_previews(self.api)
        class Pages:
            def get(self,route):
                return {"total_count":2,"artifacts":[dict(id=1,name="visual-preview-test")]}
        with self.assertRaises(vp.PreviewError):gh.list_previews(Pages())

    def test_expired_before_artifact_ttl(self):
        self.api.artifact["expires_at"]=gallery.iso(NOW)
        plan,_=self.collect()
        self.assertEqual(plan["unavailable"],[dict(artifact_id=1,reason="EXPIRED")])
        self.assertEqual(self.api.downloads,[])

    def test_catalog_rejects_duplicate_and_unapproved_android(self):
        self.catalog["approved"]*=2
        with self.assertRaises(vp.PreviewError):self.collect()
        android,_=self.fx.fixture(2,platform="android")
        self.catalog["approved"]=[{k:android[k] for k in gh.TRUST_FIELDS}]
        with self.assertRaises(vp.PreviewError):self.collect()

    def test_readonly_transport(self):
        with patch.object(gh.subprocess,"run") as run:
            def fake(args,**kw):
                self.assertEqual(args[:4],["gh","api","--method","GET"])
                self.assertEqual(args[4],"repos/"+gh.REPO+"/actions/artifacts/1")
                self.assertNotIn("token"," ".join(args))
                kw["stdout"].write(b"{}")
            run.side_effect=fake
            self.assertEqual(gh.bounded_get("actions/artifacts/1",100),b"{}")
        for route in ("https://evil.invalid","../secrets","/actions/artifacts/1"):
            with self.assertRaises(vp.PreviewError):gh.bounded_get(route,100)


if __name__=="__main__":
    unittest.main()
