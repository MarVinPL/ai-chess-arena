"""Offline synthetic fixtures only. No real store, browser or GitHub network."""
import copy
import json
import os
import multiprocessing
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_local as local
from tools import visual_preview_local_store as store
from tools import www_visual_preview as www
from tools.visual_preview_retention import LOCK_NAME, local_lock
from test_visual_preview import NOW, SHA, HASH, png


class LocalStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "store"
        self.path.mkdir(mode=0o700)
        self.now = NOW
        # Reproducible tests regardless of CI runner free disk/inode count.
        self.disk = SimpleNamespace(f_bavail=20*1024**3//4096, f_frsize=4096,
                                    f_favail=2_000_000)
        p = patch.object(store.os, "fstatvfs", return_value=self.disk)
        p.start()
        self.addCleanup(p.stop)
        # Exact scenario inventory, small synthetic image dimensions.
        p = patch.object(www, "SIZES", ((8,6),(4,9)))
        p.start()
        self.addCleanup(p.stop)
        self.store = store.Store(self.path, clock=lambda:self.now)
        self.store.initialize_synthetic()

    def fixture(self, platform="www", protected=False, days=7):
        cid, eid = str(uuid4()), str(uuid4())
        c = dict(origin="vps", evidence_class="synthetic-test", repository=vp.REPOSITORY,
                 platform=platform, capture_id=cid, execution_id=eid, source_sha=SHA,
                 build_sha=SHA, input_sha256=HASH, version="fixture-1",
                 runtime="synthetic-fixture", runtime_version="fixture-1",
                 runtime_release_sha256="d"*64, data_profile="synthetic-offline",
                 created_at=gallery.iso(self.now),
                 expires_at=gallery.iso(self.now+timedelta(days=days)))
        path=self.root / cid
        path.mkdir(mode=0o700)
        cases=www.expected_images() if platform=="www" else [("live",8,6,"live-dark-8x6.png")]
        images=[]
        for scenario,w,h,name in cases:
            data=png(w,h)
            (path/name).write_bytes(data)
            images.append(dict(scenario=scenario,theme="dark",width=w,height=h,path=name,
                               size=len(data),sha256=gallery.digest(data)))
        manifest=dict(schema=2,status="synthetic-test",capture=c,images=images)
        (path/"manifest.json").write_bytes(store.encode(manifest))
        self.rehash(path)
        receipt=dict(schema=2,capture=c,manifest_sha256=gallery.digest((path/"manifest.json").read_bytes()),
                     protected=protected)
        return path,receipt

    def rehash(self,path):
        (path/"SHA256SUMS").write_text("".join(
            f"{gallery.digest(p.read_bytes())}  {p.name}\n"
            for p in sorted(path.iterdir()) if p.name!="SHA256SUMS"))

    def add(self,*args,**kw):
        path,r=self.fixture(*args,**kw)
        self.assertEqual(self.store.commit_synthetic(path,r),r["capture"]["capture_id"])
        return r["capture"]["capture_id"]

    def series(self,cid,platform="www"):
        return self.path/"series"/platform/cid

    def test_empty_and_commit_gallery(self):
        before=self.store.dry_run()
        self.assertEqual(before["physical_counts"],{"www":0,"android":0})
        self.assertFalse(before["real_capture_authorized"])
        cid=self.add()
        result=self.store.dry_run()
        self.assertEqual(result["physical_counts"],{"www":1,"android":0})
        self.assertTrue(result["inventory_complete"])
        self.assertFalse(result["deletion_authorized"])
        html=(self.path/"index.html").read_text()
        self.assertIn("TEST SYNTETYCZNY",html)
        self.assertIn("series/www/"+cid+"/manifest.json",html)
        self.assertNotIn("github.com/",html)
        self.assertIn("Content-Security-Policy",html)
        self.assertEqual(len(list(self.series(cid).glob("*.png"))),12)
        self.assertEqual(len(list(self.series(cid).iterdir())),15)
        self.assertFalse(any(self.path.glob("**/*.zip")))
        before=(self.path/".state/ledger.json").read_bytes()
        self.store.dry_run()
        self.assertEqual(before,(self.path/".state/ledger.json").read_bytes())

    def test_five_series_and_platform_isolation(self):
        for i in range(5):
            self.add()
            self.assertEqual(self.store.dry_run()["physical_counts"]["www"],i+1)
        p,r=self.fixture()
        with self.assertRaisesRegex(vp.PreviewError,"capacity"):self.store.commit_synthetic(p,r)
        self.assertEqual(list((self.path/".staging").iterdir()),[])
        result=self.store.dry_run()
        self.assertFalse(result["capacity_available"]["www"])
        self.assertTrue(result["capacity_available"]["android"])
        self.add("android")
        self.assertEqual(self.store.dry_run()["physical_counts"],{"www":5,"android":1})
        self.assertIn("Android: ODROCZONE", (self.path/"index.html").read_text())

    def test_expired_candidates_never_deleted(self):
        cid=self.add(days=1)
        self.now+=timedelta(days=1)
        plan=self.store.dry_run()
        self.assertEqual(plan["candidate_capture_ids"],[cid])
        self.assertFalse(plan["capacity_available"]["www"])
        self.assertFalse(plan["deletion_authorized"])
        self.assertTrue(self.series(cid).exists())
        p,r=self.fixture()
        with self.assertRaises(vp.PreviewError):self.store.commit_synthetic(p,r)

    def test_protected_expired_blocks_all_candidates(self):
        a=self.add(protected=True,days=1)
        b=self.add(days=1)
        self.now+=timedelta(days=1)
        plan=self.store.dry_run()
        self.assertEqual(set(plan["expired_capture_ids"]),{a,b})
        self.assertEqual(plan["candidate_capture_ids"],[])
        self.assertIn("protected evidence expired",plan["blocked_reasons"])

    def test_manifest_independent_pin_and_receipt_context(self):
        p,r=self.fixture()
        wrong=copy.deepcopy(r);wrong["manifest_sha256"]="9"*64
        with self.assertRaisesRegex(vp.PreviewError,"pin"):self.store.commit_synthetic(p,wrong)
        wrong=copy.deepcopy(r);wrong["capture"]["source_sha"]="e"*40
        wrong["capture"]["build_sha"]="e"*40
        with self.assertRaisesRegex(vp.PreviewError,"identity"):self.store.commit_synthetic(p,wrong)
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],0)

    def test_real_capture_and_invalid_ttl_rejected(self):
        p,r=self.fixture()
        for field,value in (("runtime","chromium"),("evidence_class","real-capture"),
                            ("expires_at",gallery.iso(self.now+timedelta(days=8))),
                            ("capture_id","../escape"),("origin","github")):
            wrong=copy.deepcopy(r);wrong["capture"][field]=value
            with self.assertRaises(vp.PreviewError):self.store.commit_synthetic(p,wrong)
        self.assertEqual(list((self.path/".staging").iterdir()),[])

    def test_source_bundle_tamper_and_unknown_entry(self):
        p,r=self.fixture()
        image=next(p.glob("*.png"))
        original=image.read_bytes()
        image.write_bytes(original+b"extra")
        with self.assertRaises(vp.PreviewError):self.store.commit_synthetic(p,r)
        image.write_bytes(original)
        (p/"unexpected").write_bytes(b"x")
        with self.assertRaisesRegex(vp.PreviewError,"unknown"):self.store.commit_synthetic(p,r)
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],0)

    def test_ledger_and_series_tamper(self):
        cid=self.add()
        path=self.series(cid)/"receipt.json"
        raw=path.read_bytes()
        path.write_bytes(raw.replace(b'"protected":false',b'"protected":true'))
        with self.assertRaisesRegex(vp.PreviewError,"receipt"):self.store.dry_run()
        path.write_bytes(raw)
        image=next(self.series(cid).glob("*.png"))
        image.write_bytes(image.read_bytes()+b"x")
        with self.assertRaises(vp.PreviewError):self.store.dry_run()

    def test_unknown_staging_and_links_fail_closed(self):
        unknown=self.path/".staging"/"unknown"
        unknown.mkdir(mode=0o700)
        with self.assertRaisesRegex(vp.PreviewError,"staging"):self.store.dry_run()
        unknown.rmdir()
        cid=self.add()
        img=next(self.series(cid).glob("*.png"))
        link=self.root/"link"
        os.link(img,link)
        with self.assertRaises(vp.PreviewError):self.store.dry_run()
        link.unlink()
        img.unlink()
        img.symlink_to(self.root/"missing")
        with self.assertRaises(vp.PreviewError):self.store.dry_run()

    def test_competing_writer_and_missing_lock(self):
        p,r=self.fixture()
        with local_lock(self.path/".state"):
            with self.assertRaisesRegex(vp.PreviewError,"holds the local lock"):self.store.commit_synthetic(p,r)
        lock=self.path/".state"/LOCK_NAME
        lock.unlink()
        with self.assertRaisesRegex(vp.PreviewError,"missing stable lock"):self.store.dry_run()
        self.assertFalse(lock.exists())

    def test_duplicate_identity(self):
        p,r=self.fixture()
        self.store.commit_synthetic(p,r)
        with self.assertRaisesRegex(vp.PreviewError,"duplicate"):self.store.commit_synthetic(p,r)
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],1)

    def test_disk_inode_and_budget_gates(self):
        p,r=self.fixture()
        original=self.disk.f_bavail
        self.disk.f_bavail=1
        self.assertFalse(self.store.dry_run()["capacity_available"]["www"])
        with self.assertRaisesRegex(vp.PreviewError,"insufficient"):self.store.commit_synthetic(p,r)
        self.disk.f_bavail=original
        self.disk.f_favail=1
        with self.assertRaisesRegex(vp.PreviewError,"insufficient"):self.store.commit_synthetic(p,r)
        self.disk.f_favail=2_000_000
        with patch.object(store,"BUDGET",store.TRANSACTION_BYTES):
            with self.assertRaisesRegex(vp.PreviewError,"insufficient"):self.store.commit_synthetic(p,r)
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],0)

    def test_interrupted_commit_never_claims_complete(self):
        p,r=self.fixture()
        with patch.object(store,"replace_file",side_effect=OSError("simulated failure")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        self.assertTrue(self.series(r["capture"]["capture_id"]).exists())
        with self.assertRaisesRegex(vp.PreviewError,"interrupted commit"):self.store.dry_run()
        self.assertEqual(len(list((self.path/"series/www").iterdir())),1)

    def test_index_tamper_and_clock_rollback(self):
        self.add()
        self.now-=timedelta(seconds=1)
        with self.assertRaisesRegex(vp.PreviewError,"clock"):self.store.dry_run()
        self.now+=timedelta(seconds=1)
        index=self.path/"index.html"
        index.write_bytes(index.read_bytes()+b"x")
        with self.assertRaisesRegex(vp.PreviewError,"index/ledger"):self.store.dry_run()

    def test_existing_untrusted_platform_and_root_mode(self):
        other=self.path/"series/windows"
        other.mkdir(mode=0o700)
        with self.assertRaisesRegex(vp.PreviewError,"platform"):self.store.dry_run()
        other.rmdir()
        self.path.chmod(0o755)
        with self.assertRaises(vp.PreviewError):self.store.dry_run()

    def test_interrupted_staging_and_resource_recheck(self):
        p,r=self.fixture()
        original=store.write_new
        def write(fd,name,data):
            original(fd,name,data)
            if name=="receipt.json":
                self.disk.f_bavail=1
        with patch.object(store,"write_new",side_effect=write):
            with self.assertRaisesRegex(vp.PreviewError,"reserve changed"):
                self.store.commit_synthetic(p,r)
        self.assertFalse(self.series(r["capture"]["capture_id"]).exists())
        self.assertTrue((self.path/".staging"/r["capture"]["capture_id"]).exists())
        with self.assertRaisesRegex(vp.PreviewError,"interrupted commit"):self.store.dry_run()

    def test_incomplete_index_transaction_blocks(self):
        p,r=self.fixture()
        original=store.replace_file
        def replace(fd,name,data):
            if name=="index.html":raise OSError("simulated index write failure")
            original(fd,name,data)
        with patch.object(store,"replace_file",side_effect=replace):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        with self.assertRaisesRegex(vp.PreviewError,"interrupted commit"):self.store.dry_run()

    def test_missing_series_is_not_empty_store(self):
        cid=self.add()
        os.rename(self.series(cid),self.root/"removed-fixture")
        with self.assertRaisesRegex(vp.PreviewError,"missing trusted"):self.store.dry_run()

    def test_recover_after_rename_preserves_protected_series(self):
        old=self.add(protected=True)
        p,r=self.fixture(protected=True)
        cid=r["capture"]["capture_id"]
        with patch.object(store,"replace_file",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        before={x.name:x.read_bytes() for x in self.series(old).iterdir()}
        self.now+=timedelta(seconds=30)
        result=self.store.recover_synthetic()
        self.assertEqual(result,{"status":"recovered","capture_id":cid,"deletion_authorized":False})
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],2)
        self.assertEqual(before,{x.name:x.read_bytes() for x in self.series(old).iterdir()})
        self.assertEqual(vp.load_manifest((self.series(cid)/"receipt.json").read_bytes()),r)
        self.assertFalse((self.path/".state"/store.JOURNAL).exists())
        self.assertEqual(self.store.recover_synthetic()["status"],"clean")

    def test_recover_complete_staging(self):
        p,r=self.fixture()
        with patch.object(store.os,"rename",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        cid=r["capture"]["capture_id"]
        self.assertTrue((self.path/".staging"/cid).is_dir())
        self.assertEqual(self.store.recover_synthetic()["capture_id"],cid)
        self.assertTrue(self.series(cid).is_dir())
        self.assertFalse((self.path/".staging"/cid).exists())
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],1)

    def test_recover_index_and_exact_temporaries(self):
        for failure_name in ("ledger.json","index.html"):
            with self.subTest(failure_name=failure_name):
                p,r=self.fixture()
                original=store.replace_file
                def fail(fd,name,data):
                    if name==failure_name:
                        store.write_new(fd,name+".next",data)
                        raise OSError("interrupted metadata rename")
                    original(fd,name,data)
                with patch.object(store,"replace_file",side_effect=fail):
                    with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
                self.assertEqual(self.store.recover_synthetic()["capture_id"],r["capture"]["capture_id"])
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],2)

    def test_recovery_rejects_partial_stage_without_deleting(self):
        p,r=self.fixture()
        original=store.write_new
        def fail(fd,name,data):
            if name=="receipt.json":raise OSError("incomplete staging")
            original(fd,name,data)
        with patch.object(store,"write_new",side_effect=fail):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        stage=self.path/".staging"/r["capture"]["capture_id"]
        before=sorted(x.name for x in stage.iterdir())
        with self.assertRaises((vp.PreviewError,OSError)):self.store.recover_synthetic()
        self.assertEqual(before,sorted(x.name for x in stage.iterdir()))
        self.assertTrue((self.path/".state"/store.JOURNAL).exists())

    def test_recovery_rejects_tampered_journal_and_temporary(self):
        p,r=self.fixture()
        original=store.replace_file
        def fail(fd,name,data):
            if name=="index.html":
                store.write_new(fd,name+".next",b"partial")
                raise OSError("partial metadata")
            original(fd,name,data)
        with patch.object(store,"replace_file",side_effect=fail):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        with self.assertRaisesRegex(vp.PreviewError,"altered metadata"):self.store.recover_synthetic()
        journal=self.path/".state"/store.JOURNAL
        j=json.loads(journal.read_bytes())
        j["proposed"]["receipts"][0]["protected"]=True
        journal.write_bytes(store.encode(j))
        with self.assertRaises(vp.PreviewError):self.store.recover_synthetic()
        self.assertEqual((self.path/"index.html.next").read_bytes(),b"partial")
        self.assertTrue(self.series(r["capture"]["capture_id"]).exists())

    def test_recovery_expiry_and_resource_gate(self):
        p,r=self.fixture(days=1,protected=True)
        with patch.object(store.os,"rename",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        self.disk.f_bavail=1
        with self.assertRaisesRegex(vp.PreviewError,"reserve"):self.store.recover_synthetic()
        self.disk.f_bavail=20*1024**3//4096
        self.now+=timedelta(days=1)
        with self.assertRaisesRegex(vp.PreviewError,"expired"):self.store.recover_synthetic()
        self.assertTrue((self.path/".staging"/r["capture"]["capture_id"]).exists())

    def test_process_lock_and_crash_recovery(self):
        ctx=multiprocessing.get_context("fork")
        p,r=self.fixture()
        # Real separate process holds the same stable flock, not a mock.
        ready,release=ctx.Event(),ctx.Event()
        def holder():
            with local_lock(self.path/".state"):
                ready.set()
                if not release.wait(5):os._exit(9)
        proc=ctx.Process(target=holder)
        proc.start()
        try:
            self.assertTrue(ready.wait(5))
            with self.assertRaisesRegex(vp.PreviewError,"holds the local lock"):
                self.store.commit_synthetic(p,r)
        finally:
            release.set()
            proc.join(5)
            if proc.is_alive():proc.terminate();proc.join(5)
        self.assertEqual(proc.exitcode,0)
        def crash():
            original=store.replace_file
            def stop(fd,name,data):
                original(fd,name,data)
                if name=="ledger.json":os._exit(73)
            with patch.object(store,"replace_file",side_effect=stop):
                self.store.commit_synthetic(p,r)
        proc=ctx.Process(target=crash)
        proc.start();proc.join(10)
        if proc.is_alive():proc.terminate();proc.join(5)
        self.assertEqual(proc.exitcode,73)
        with self.assertRaisesRegex(vp.PreviewError,"interrupted commit"):self.store.dry_run()
        self.assertEqual(self.store.recover_synthetic()["capture_id"],r["capture"]["capture_id"])
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],1)

    def test_recover_after_metadata_commit_before_journal_remove(self):
        p,r=self.fixture()
        with patch.object(self.store,"_finish_journal",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        self.assertEqual(self.store.recover_synthetic()["capture_id"],r["capture"]["capture_id"])
        self.assertEqual(self.store.recover_synthetic()["status"],"clean")

    def test_recovery_unknown_entry_and_no_journal_never_adopt(self):
        p,r=self.fixture()
        with patch.object(store.os,"rename",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        extra=self.path/".staging"/"unknown";extra.mkdir(mode=0o700)
        with self.assertRaisesRegex(vp.PreviewError,"unknown recovery staging"):self.store.recover_synthetic()
        extra.rmdir()
        (self.path/".state"/store.JOURNAL).unlink()
        with self.assertRaisesRegex(vp.PreviewError,"staging"):self.store.recover_synthetic()

    def test_recovery_refuses_overflow_and_duplicate_execution(self):
        for _ in range(4):self.add()
        p,r=self.fixture()
        with patch.object(store.os,"rename",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        journal=self.path/".state"/store.JOURNAL
        original=journal.read_bytes()
        j=json.loads(original)
        j["proposed"]["receipts"].append(copy.deepcopy(j["proposed"]["receipts"][0]))
        journal.write_bytes(store.encode(j))
        with self.assertRaisesRegex(vp.PreviewError,"duplicate"):self.store.recover_synthetic()
        journal.write_bytes(original)
        self.store.recover_synthetic()
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],5)
        p,r=self.fixture()
        with self.assertRaisesRegex(vp.PreviewError,"capacity"):self.store.commit_synthetic(p,r)

    def test_recovery_rechecks_resource_floor_and_bounded_inventory(self):
        p,r=self.fixture()
        with patch.object(store.os,"rename",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        stage=self.path/".staging"
        for i in range(65):(stage/str(i)).mkdir(mode=0o700)
        with self.assertRaisesRegex(vp.PreviewError,"too many"):self.store.recover_synthetic()
        self.assertTrue((stage/r["capture"]["capture_id"]).exists())

    def test_recovery_rejects_modified_existing_protected_bytes(self):
        old=self.add(protected=True)
        p,r=self.fixture()
        with patch.object(store.os,"rename",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(p,r)
        img=next(self.series(old).glob("*.png"))
        img.write_bytes(img.read_bytes()+b"changed")
        with self.assertRaises(vp.PreviewError):self.store.recover_synthetic()
        self.assertTrue(img.exists())
        self.assertTrue((self.path/".staging"/r["capture"]["capture_id"]).exists())

    def test_incomplete_www_and_extra_manifest_fields(self):
        p,r=self.fixture()
        m=vp.load_manifest((p/"manifest.json").read_bytes())
        i=m["images"].pop()
        (p/i["path"]).unlink()
        (p/"manifest.json").write_bytes(store.encode(m))
        self.rehash(p)
        r["manifest_sha256"]=gallery.digest((p/"manifest.json").read_bytes())
        with self.assertRaisesRegex(vp.PreviewError,"incomplete"):self.store.commit_synthetic(p,r)
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],0)


if __name__ == "__main__":
    unittest.main()
