"""Synthetic archives only; no real download, host clock or dedicated store."""
import copy
from dataclasses import replace
import os
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

from tools import visual_preview as vp
from tools import visual_preview_access as acl
from tools import visual_preview_clock as clock
from tools import visual_preview_gallery as gallery
from tools import visual_preview_historical as historical
from tools import visual_preview_local_store as store
from tools import visual_preview_reader as reader
from tools import visual_preview_relay as relay
from tools import visual_preview_workflows as wf
from tools.visual_preview_access_migration import transition
import test_visual_preview_gallery as gallery_fixtures
import test_visual_preview_local_store as store_fixtures
from test_visual_preview_github import FakeAPI, REPO_ID, MAIN
import test_visual_preview_reader as reader_fixtures

PRODUCTION_RECEIPT = historical.approved_receipt()
PRODUCTION_ALLOWLIST = wf.LEGACY_RECEIPTS


class HistoricalTests(unittest.TestCase):
    def setUp(self):
        store_fixtures.LocalStoreTests.setUp(self)
        self.fx = gallery_fixtures.GalleryTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.row, self.data = self.fx.fixture(aid=321)
        self.archive = self.fx.archives/"321.zip"
        self.pin = dict(schema=3, kind=historical.MODE, capture_id=str(uuid4()),
                        protected=True, original=self.row)
        self.expiry = gallery.validate_receipt(self.row, self.now)
        self.api = FakeAPI(self.row, self.archive.read_bytes())
        self.api.routes[f"actions/workflows/{wf.LEGACY_ID}"]["state"] = "disabled_manually"
        self.tick = 1000*clock.NS
        self.deadline = self.tick+300*clock.NS
        self.boot = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.upper_delta = timedelta(seconds=1)
        self.generation = 1
        self.q = Mock()
        self.q.observe.side_effect = lambda:clock.Observation(
            self.now+self.upper_delta,self.deadline,self.tick,self.now,
            (clock.IMPORT,self.generation,self.boot,1000*clock.NS,1,clock.NS,300*clock.NS,2))
        # Reader fixtures represent a separate serving grant. Actual cross-purpose
        # publication/nonoverlap is tested in the clock protocol suite.
        self.serving_q = Mock()
        self.serving_q.observe.side_effect = lambda: self.serving_observation()
        self.start_patch(historical, "ARTIFACT_ID", 321)
        self.start_patch(historical, "REPO_ID", REPO_ID)
        self.start_patch(historical, "approved_receipt", side_effect=lambda:copy.deepcopy(self.pin))
        self.start_patch(wf, "LEGACY_RECEIPTS", frozenset({wf.receipt_key(self.row,self.api.artifact)}))
        self.start_patch(clock, "LeaseClock", return_value=self.q)
        self.start_patch(historical, "boot_id", side_effect=lambda:self.boot)
        self.start_patch(clock, "boot_tick", side_effect=lambda:self.tick)
        self.start_patch(reader, "boot_tick", side_effect=lambda:self.tick)
        self.start_patch(historical.github, "GitHub", return_value=self.api)
        self.start_patch(historical, "scratch_preflight")
        self.start_patch(historical, "release_sha", return_value=MAIN)
        self.approval = historical.handoff(self.pin,MAIN,Mock(boot=self.boot),self.q.observe())
        self.start_patch(historical,"read_approval",side_effect=lambda:copy.deepcopy(self.approval))
        self.start_patch(acl.os,"getgroups",return_value=[os.getgid()])
        self.access = acl.Access(os.getuid(),os.getgid(),2000592,2000593)
        transition(self.store,self.access)
        self.store = store.Store(self.path,clock=lambda:self.now,access=self.access)
        # Production boundary is fixed to the real mount and root access pin.
        # Mock only that boundary; exercise actual ACL/journal/FD operations.
        with self.assertRaisesRegex(vp.PreviewError,"dedicated split store"):
            self.store._historical_admission()
        self.start_patch(self.store,"_historical_admission",side_effect=historical.Admission)
        self.volume = Mock()
        def capacity(fd,usage,extra,inodes,budget):
            vp.require(max(usage[:2])+extra <= budget
                       and self.disk.f_bavail*self.disk.f_frsize>=extra+store.RESERVE_BYTES
                       and self.disk.f_favail>=inodes+store.RESERVE_INODES,"insufficient fixture capacity")
        self.volume.check.side_effect=capacity
        self.store.volume_policy=self.volume
        self.candidate=self.root/"candidate"
        gallery.extract_bundle(self.archive,self.row,self.candidate,self.now)

    def serving_observation(self):
        value = self.q.observe()
        return replace(value, grant=(clock.SERVING, value.generation+1, *value.grant[2:]))

    def start_patch(self,obj,key,*args,**kwargs):
        p=patch.object(obj,key,*args,**kwargs)
        result=p.start()
        self.addCleanup(p.stop)
        return result

    def snapshot(self):
        return {str(p.relative_to(self.path)):(p.stat().st_ino,p.read_bytes())
                for p in self.path.rglob("*") if p.is_file()}

    def commit(self):
        return self.store.commit_historical(self.candidate)

    def route(self,name="manifest.json"):
        return f"/series/www/{self.pin['capture_id']}/{name}"

    def series(self):
        return self.path/"series/www"/self.pin["capture_id"]

    def test_exact_production_pin_and_fixture_refusal(self):
        with patch.object(historical,"approved_receipt",return_value=PRODUCTION_RECEIPT),patch.object(wf,"LEGACY_RECEIPTS",PRODUCTION_ALLOWLIST):
            actual=PRODUCTION_RECEIPT
            self.assertEqual(historical.validate_receipt(actual,vp.strict_time("2026-12-04T00:00:00Z")),
                             vp.strict_time("2026-12-09T21:29:01Z"))
            self.assertEqual(actual["original"]["artifact_id"],15655962430)
            self.assertEqual(actual["original"]["source"]["input_sha256"],
                             "60bae05d9aae17ccb6232822242a5b82239174d0dda960657347f2556206e7a1")
            with self.assertRaises(vp.PreviewError):historical.validate_receipt(self.pin,self.now)
        for key,value in (("protected",False),("capture_id",str(uuid4())),("schema",3.0)):
            with self.subTest(key=key):
                bad=dict(self.pin,**{key:value})
                with self.assertRaises(vp.PreviewError):historical.validate_receipt(bad,self.now)
        for key,value in (("artifact_id",322),("archive_sha256","f"*64),
                          ("manifest_sha256","f"*64),("retention_days",8),
                          ("artifact_expires_at","2026-12-10T00:00:00Z")):
            bad=copy.deepcopy(self.pin);bad["original"][key]=value
            with self.subTest(key=key),self.assertRaises(vp.PreviewError):
                historical.validate_receipt(bad,self.now)

    def test_prepare_uses_existing_authentication_and_cleans_scratch(self):
        parent=self.root/"prep";parent.mkdir()
        with historical.prepare_candidate(parent) as (candidate,approval):
            self.assertEqual({p.name:p.read_bytes() for p in candidate.iterdir()},self.data)
            self.assertEqual(approval,self.approval)
            self.assertFalse(any(parent.rglob("*.zip")))
            self.assertEqual(self.api.downloads,[321])
        self.assertEqual(list(parent.iterdir()),[])

    def test_prepare_rejects_disabled_state_mismatch_and_changed_metadata(self):
        parent=self.root/"prep";parent.mkdir()
        legacy=self.api.routes[f"actions/workflows/{wf.LEGACY_ID}"]
        legacy["state"]="active"
        with self.assertRaises(vp.PreviewError):
            with historical.prepare_candidate(parent):self.fail("active legacy accepted")
        self.assertEqual(self.api.downloads,[])
        legacy["state"]="disabled_manually"
        original=self.api.archive
        def changed(aid,size):
            data=original(aid,size)
            self.api.artifact["expired"]=True
            return data
        with patch.object(self.api,"archive",side_effect=changed):
            with self.assertRaises(vp.PreviewError):
                with historical.prepare_candidate(parent):self.fail("changed artifact accepted")
        self.assertEqual(list(parent.iterdir()),[])

    def test_final_provider_observation_age_not_refreshed(self):
        parent=self.root/"prep";parent.mkdir()
        original=self.api.get
        count=0
        def delayed(route):
            nonlocal count
            result=original(route)
            if route=="actions/artifacts/321":
                count+=1
                if count==3:self.tick+=61*clock.NS
            return result
        with patch.object(self.api,"get",side_effect=delayed):
            with self.assertRaisesRegex(vp.PreviewError,"observation stale"):
                with historical.prepare_candidate(parent):self.fail("stale metadata accepted")
        self.assertEqual(list(parent.iterdir()),[])

    def test_prepare_refuses_archive_digest_and_source_mismatch(self):
        parent=self.root/"prep";parent.mkdir()
        with patch.object(self.api,"archive",return_value=b"not original"):
            with self.assertRaises(vp.PreviewError):
                with historical.prepare_candidate(parent):self.fail("wrong ZIP accepted")
        self.api.job["head_sha"]="f"*40
        with self.assertRaises(vp.PreviewError):
            with historical.prepare_candidate(parent):self.fail("wrong job accepted")
        self.assertEqual(list(parent.iterdir()),[])

    def test_commit_original_bytes_and_read_only_routes(self):
        before=self.snapshot()
        self.assertEqual(self.commit(),self.pin["capture_id"])
        after=self.snapshot()
        lock=".state/"+store.LOCK_NAME
        self.assertEqual(before[lock],after[lock])
        self.assertEqual({f.name:f.read_bytes() for f in self.series().iterdir()
                          if f.name!="receipt.json"},self.data)
        self.assertEqual(vp.load_manifest((self.path/".state/ledger.json").read_bytes())["mode"],historical.MODE)
        self.assertEqual(vp.load_manifest((self.series()/"receipt.json").read_bytes()),self.pin)
        self.assertFalse(any(self.path.rglob("*.zip")))
        for f in self.path.rglob("*"):
            self.assertEqual(os.getxattr(f,acl.ACCESS),acl.acl_bytes(self.access.reader_uid,f.is_dir()))
        plan=self.store.dry_run()
        self.assertEqual(plan["physical_counts"],{"www":1,"android":0})
        self.assertFalse(any(plan["capacity_available"].values()))
        self.assertFalse(plan["real_capture_authorized"])
        r=reader.Reader(self.store,qualification=self.serving_q)
        html=r.response("/").body
        self.assertIn(b"Historyczny import WWW",html)
        self.assertIn(b"artefakt 321",html)
        self.assertNotIn(b"TEST SYNTETYCZNY",html)
        self.assertIn(self.route().encode()[1:],html)
        for name,data in self.data.items():
            self.assertEqual(r.response(self.route(name)).body,data)
        self.assertIsNone(r.response(self.route("receipt.json")))
        self.assertIsNone(r.response("/.state/ledger.json"))
        for method in ("GET","HEAD"):
            raw=reader_fixtures.request(self.route(),method=method)
            self.assertEqual(relay.request_bytes(raw+b"\r\n\r\n")[0],method)
            out=reader_fixtures.ReaderTests.wire(self,r,raw)
            self.assertTrue(out.startswith(b"HTTP/1.1 200 OK"))
            self.assertEqual(out.partition(b"\r\n\r\n")[2],self.data["manifest.json"] if method=="GET" else b"")
        self.assertEqual(after,self.snapshot())
        with self.assertRaises(vp.PreviewError):self.commit()
        with self.assertRaises(vp.PreviewError):self.store.recover_synthetic()
        with self.assertRaises(vp.PreviewError):transition(self.store,self.access,rollback=True)
        self.assertEqual(after,self.snapshot())

    def test_exact_upper_expiry_refuses_admission_and_serving(self):
        self.commit()
        r=reader.Reader(self.store,qualification=self.serving_q)
        self.assertIsNotNone(r.response(self.route()))
        self.now=self.expiry-timedelta(seconds=1)
        # lower < expiry, upper == expiry, warm cache cannot authorize.
        self.assertIsNone(r.response(self.route()))
        self.assertIn(b"321: EXPIRED",r.response("/").body)
        self.assertNotIn(self.pin["capture_id"].encode(),r.response("/").body)
        self.assertIsNone(reader.Reader(self.store,qualification=self.serving_q).response(self.route()))
        self.assertEqual(self.store.dry_run()["expired_capture_ids"],[self.pin["capture_id"]])
        self.assertFalse(self.store.dry_run()["deletion_authorized"])
        self.assertEqual(self.store.dry_run()["candidate_capture_ids"],[])
        with self.assertRaises(vp.PreviewError):self.commit()
        self.assertTrue(self.series().is_dir())
        self.q.observe.side_effect=vp.PreviewError("lost qualification")
        with self.assertRaises(vp.PreviewError):r.response("/")
        with self.assertRaises(vp.PreviewError):self.store.dry_run()

    def test_approval_stale_mismatched_and_replaced(self):
        original=copy.deepcopy(self.approval)
        before=self.snapshot()
        for key,value in (("artifact_id",1),("boot_id","b"*36),("main_sha","e"*40),
                          ("checked_tick",self.tick+1),("checked_tick",self.tick-60*clock.NS-1),
                          ("lease_deadline_tick",self.deadline+1),("schema",True),("schema",1),("purpose",clock.SERVING),("lease_generation",2),("lease_generation",True)):
            with self.subTest(key=key,value=value):
                self.approval=original|{key:value}
                with self.assertRaises(vp.PreviewError):self.commit()
                self.assertEqual(before,self.snapshot())
        self.approval=original
        self.now=self.expiry-timedelta(seconds=1)
        with self.assertRaises(vp.PreviewError):self.commit()
        self.assertEqual(before,self.snapshot())

    def test_lease_change_and_missing_approval_refuse(self):
        before=self.snapshot()
        with patch.object(historical,"read_approval",side_effect=FileNotFoundError):
            with self.assertRaises(OSError):self.commit()
        a=historical.Admission()
        self.deadline+=clock.NS
        with self.assertRaises(vp.PreviewError):a.observe()
        self.deadline-=clock.NS
        self.boot="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        with self.assertRaises(vp.PreviewError):a.observe()
        self.assertEqual(before,self.snapshot())

    def test_changed_approval_or_release_during_operation(self):
        admission=historical.Admission()
        original=copy.deepcopy(self.approval)
        self.approval["checked_tick"]-=1
        with self.assertRaises(vp.PreviewError):admission.observe()
        self.approval=original
        admission=historical.Admission()
        with patch.object(historical,"release_sha",return_value="f"*40):
            with self.assertRaises(vp.PreviewError):admission.observe()

    def test_observation_delay_and_monotonic_rollback(self):
        ob=self.q.observe()
        self.tick=ob.sample_tick-1
        with self.assertRaises(vp.PreviewError):historical.check_current(ob,self.expiry)
        self.tick=ob.deadline_tick
        with self.assertRaises(vp.PreviewError):historical.check_current(ob,self.expiry)
        self.tick=ob.sample_tick+clock.NS
        with self.assertRaises(vp.PreviewError):
            historical.check_current(ob,ob.now+timedelta(seconds=1))

    def test_revocation_at_finalization_keeps_journal_and_no_reader(self):
        original=self.store._finish_journal
        def revoke(*args,**kwargs):
            self.q.observe.side_effect=vp.PreviewError("revoked")
            return original(*args,**kwargs)
        with patch.object(self.store,"_finish_journal",side_effect=revoke):
            with self.assertRaises(vp.PreviewError):self.commit()
        self.assertTrue((self.path/".state"/store.JOURNAL).exists())
        before=self.snapshot()
        with self.assertRaises(vp.PreviewError):self.store.recover_historical()
        self.assertEqual(before,self.snapshot())

    def test_ledger_and_receipt_types_are_strict_even_when_expired(self):
        self.commit()
        self.now=self.expiry+timedelta(seconds=1)
        p=self.series()/"receipt.json"
        raw=p.read_bytes()
        bad=copy.deepcopy(self.pin)
        bad["original"]["schema"]=True
        p.write_bytes(store.encode(bad))
        with self.assertRaises(vp.PreviewError):
            reader.Reader(self.store,qualification=self.serving_q).response("/")
        p.write_bytes(raw)
        self.assertIn(b"EXPIRED",reader.Reader(self.store,qualification=self.serving_q).response("/").body)

    def test_wrong_bytes_and_capacity_refuse_before_journal(self):
        before=self.snapshot()
        image=next(self.candidate.glob("*.png"));raw=image.read_bytes()
        image.write_bytes(raw+b"x")
        with self.assertRaises(vp.PreviewError):self.commit()
        image.write_bytes(raw)
        self.disk.f_bavail=1
        with self.assertRaises(vp.PreviewError):self.commit()
        self.assertEqual(before,self.snapshot())

    def test_nonempty_synthetic_store_not_reclassified(self):
        path,receipt=store_fixtures.LocalStoreTests.fixture(self)
        self.store.commit_synthetic(path,receipt)
        before=self.snapshot()
        with self.assertRaisesRegex(vp.PreviewError,"nonempty"):self.commit()
        with self.assertRaises(vp.PreviewError):self.store.commit_synthetic(self.candidate,self.pin)
        self.assertEqual(before,self.snapshot())

    rehash=store_fixtures.LocalStoreTests.rehash

    def test_recover_complete_staging(self):
        with patch.object(store.os,"rename",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.commit()
        with self.assertRaises(vp.PreviewError):self.store.recover_synthetic()
        with self.assertRaises(vp.PreviewError):reader.Reader(self.store,qualification=self.serving_q).response("/")
        self.assertEqual(self.store.recover_historical()["status"],"recovered")
        self.assertEqual((self.series()/"manifest.json").read_bytes(),self.data["manifest.json"])

    def test_recover_ledger_temporary(self):
        original=self.store.replace
        def fail(fd,name,data):
            if name=="ledger.json":
                self.store.write(fd,name+".next",data)
                raise OSError("interruption")
            original(fd,name,data)
        with patch.object(self.store,"replace",side_effect=fail):
            with self.assertRaises(OSError):self.commit()
        self.assertEqual(self.store.recover_historical()["status"],"recovered")

    def test_recover_index_temporary(self):
        original=self.store.replace
        def fail(fd,name,data):
            if name=="index.html":
                self.store.write(fd,name+".next",data)
                raise OSError("interruption")
            original(fd,name,data)
        with patch.object(self.store,"replace",side_effect=fail):
            with self.assertRaises(OSError):self.commit()
        self.assertEqual(self.store.recover_historical()["status"],"recovered")

    def test_interrupted_finalization_expiry_keeps_journal(self):
        original=self.store._finish_journal
        def expire(*args,**kwargs):
            self.now=self.expiry-timedelta(seconds=1)
            return original(*args,**kwargs)
        with patch.object(self.store,"_finish_journal",side_effect=expire):
            with self.assertRaises(vp.PreviewError):self.commit()
        before=self.snapshot()
        self.assertTrue((self.path/".state"/store.JOURNAL).exists())
        with self.assertRaises(vp.PreviewError):self.store.recover_historical()
        with self.assertRaises(vp.PreviewError):reader.Reader(self.store,qualification=self.serving_q).response("/")
        self.assertEqual(before,self.snapshot())

    def test_partial_staging_never_recovered(self):
        original=self.store.write
        def fail(fd,name,data):
            if name=="receipt.json":raise OSError("partial stage")
            original(fd,name,data)
        with patch.object(self.store,"write",side_effect=fail):
            with self.assertRaises(OSError):self.commit()
        before=self.snapshot()
        with self.assertRaises((vp.PreviewError,OSError)):self.store.recover_historical()
        self.assertEqual(before,self.snapshot())

    def test_serving_scope_denies_preparation_commit_and_recovery(self):
        before=self.snapshot()
        parent=self.root/"wrong-scope";parent.mkdir()
        serving=self.serving_observation()
        with patch.object(self.q,"observe",return_value=serving):
            with self.assertRaises(vp.PreviewError):
                with historical.prepare_candidate(parent):self.fail("wrong purpose")
            self.assertEqual(self.api.downloads,[])
            with self.assertRaises(vp.PreviewError):self.commit()
            with self.assertRaises(vp.PreviewError):self.store.recover_historical()
        self.assertEqual(before,self.snapshot())
        self.assertEqual(list(parent.iterdir()),[])

    def test_handoff_generation_and_inflight_grant_identity(self):
        admission=historical.Admission()
        self.generation+=1
        before=self.snapshot()
        with self.assertRaisesRegex(vp.PreviewError,"lease changed"):admission.observe()
        with self.assertRaises(vp.PreviewError):self.commit()
        self.assertEqual(before,self.snapshot())

    def test_import_only_blocks_warm_reader_and_audit_accepts_either(self):
        self.commit()
        before=self.snapshot()
        r=reader.Reader(self.store,qualification=self.serving_q)
        self.assertIsNotNone(r.response(self.route()))
        r.qualification=self.q
        for path in ("/","/index.html",self.route(),self.route(next(n for n in self.data if n.endswith(".png")))):
            with self.assertRaises(vp.PreviewError):r.response(path)
        # Test that audit explicitly requests both scopes and does not mutate.
        for value in (self.q.observe(),self.serving_observation()):
            audit=Mock()
            audit.observe.return_value=value
            with patch.object(clock,"LeaseClock",return_value=audit) as factory:
                self.assertEqual(self.store.dry_run()["physical_counts"],{"www":1,"android":0})
                factory.assert_called_once_with(purposes=clock.PURPOSES)
        audit.observe.side_effect=[self.q.observe(),self.serving_observation()]
        with patch.object(clock,"LeaseClock",return_value=audit):
            with self.assertRaisesRegex(vp.PreviewError,"qualification changed"):self.store.dry_run()
        self.assertEqual(before,self.snapshot())

    def test_interrupted_recovery_denied_under_serving_grant(self):
        with patch.object(store.os,"rename",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.commit()
        before=self.snapshot()
        serving=self.serving_observation()
        with patch.object(self.q,"observe",return_value=serving):
            with self.assertRaises(vp.PreviewError):self.store.recover_historical()
        self.assertEqual(before,self.snapshot())
        self.assertEqual(self.store.recover_historical()["status"],"recovered")

    def test_warm_cache_cannot_hide_acl_or_content_tamper(self):
        self.commit()
        r=reader.Reader(self.store,qualification=self.serving_q)
        r.response("/")
        f=next(self.series().glob("*.png"));raw=f.read_bytes()
        os.setxattr(f,acl.ACCESS,acl.acl_bytes(self.access.reader_uid+1,False))
        with self.assertRaises(vp.PreviewError):r.response("/")
        os.setxattr(f,acl.ACCESS,acl.acl_bytes(self.access.reader_uid,False))
        f.write_bytes(raw+b"x")
        with self.assertRaises(vp.PreviewError):r.response("/")
        f.write_bytes(raw)
        self.assertIsNotNone(r.response(self.route()))
        # No unqualified access even if a caller constructs a generic scratch Store.
        with self.assertRaises(vp.PreviewError):
            reader.Reader(store.Store(self.path,clock=lambda:self.now,access=self.access)).response("/")


if __name__=="__main__":
    unittest.main()
