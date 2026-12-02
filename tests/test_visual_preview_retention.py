"""Synthetic and dry-run-only tests for storage policy; no remote mutation."""
import copy
import json
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_retention as retention
from test_visual_preview import NOW
import test_visual_preview_gallery as gallery_fixtures
import test_visual_preview_github as github_fixtures


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.fx = gallery_fixtures.GalleryTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.root = self.fx.root
        self.lock = self.root / "operator"
        self.lock.mkdir(mode=0o700)
        self.catalog = self.root / "catalog.json"
        self.catalog.write_text(json.dumps({"schema":1,"approved":[],
                                            "protected_artifact_ids":[],
                                            "replacement_artifact_id":None}))
        self.rows = [self.fx.fixture(i, age=8-i)[0] for i in range(1,8)]
        self.main = "a"*40

    def obs(self, rows, *, replacement=None, protected=(), complete=True,
            unavailable=(), missing=()):
        return dict(schema=1,repository=vp.REPOSITORY,observed_main=self.main,
                    receipt_inventory=dict(schema=1,complete=complete,receipts=copy.deepcopy(rows),
                                           protected_artifact_ids=list(protected),
                                           replacement_artifact_id=replacement),
                    missing_approved_names=list(missing),unavailable=list(unavailable))

    def test_capacity_zero_through_five(self):
        for count in range(6):
            with self.subTest(count=count):
                p=retention.assess(self.obs(self.rows[:count]),NOW)
                self.assertEqual(p["known_counts"]["www"],count)
                self.assertEqual(p["admission"]["www"]["capacity_available"],count<5)
                self.assertFalse(p["admission"]["www"]["upload_authorized"])
                self.assertEqual(p["candidate_artifact_ids"],[])
                self.assertFalse(p["deletion_authorized"])

    def test_capacity_gate_rejects_full_changed_and_deferred_platform(self):
        four=self.obs(self.rows[:4])
        five=self.obs(self.rows[:5])
        proof=retention.require_capacity(four,copy.deepcopy(four),"www",NOW)
        self.assertTrue(proof["would_admit"])
        self.assertFalse(proof["upload_authorized"])
        for initial,fresh,platform in ((five,five,"www"),(four,five,"www"),
                                       (four,four,"android"),(four,four,"macos")):
            with self.assertRaises(vp.PreviewError):
                retention.require_capacity(initial,fresh,platform,NOW)

    def test_verified_sixth_and_exact_candidate_recheck(self):
        o=self.obs(self.rows[:6],replacement=6)
        p=retention.assess(o,NOW)
        self.assertEqual(p["keep_artifact_ids"],[6,5,4,3,2])
        self.assertEqual(p["candidate_artifact_ids"],[1])
        self.assertFalse(p["admission"]["www"]["capacity_available"])
        self.assertFalse(p["admission"]["android"]["capacity_available"])
        action=retention.revalidate(o,copy.deepcopy(o),1,NOW)
        self.assertEqual(action["archive_sha256"],self.rows[0]["archive_sha256"])
        self.assertTrue(action["would_delete"])
        self.assertFalse(action["deletion_authorized"])

    def test_failed_or_unapproved_replacement_cannot_rotate(self):
        for replacement in (None,1,7):
            p=retention.assess(self.obs(self.rows[:6],replacement=replacement),NOW)
            self.assertEqual(p["candidate_artifact_ids"],[])
        o=self.obs(self.rows[:5],replacement=6,unavailable=[{"artifact_id":6,"reason":"UNAPPROVED"}])
        p=retention.assess(o,NOW)
        self.assertFalse(p["inventory_complete"])
        self.assertEqual(p["candidate_artifact_ids"],[])
        self.assertFalse(p["admission"]["www"]["capacity_available"])

    def test_platform_isolation(self):
        android=self.fx.fixture(20,platform="android")[0]
        o=self.obs(self.rows[:6]+[android],replacement=6)
        p=retention.assess(o,NOW)
        self.assertEqual(p["known_counts"],{"www":6,"android":1})
        self.assertIn(20,p["keep_artifact_ids"])
        self.assertEqual(p["candidate_artifact_ids"],[1])
        self.assertEqual(retention.assess(self.obs(self.rows[:6]+[android],replacement=20),NOW)
                         ["candidate_artifact_ids"],[])

    def test_evidence_protection_and_no_cross_type_candidate(self):
        o=self.obs(self.rows[:6],replacement=6,protected=[1,991])
        p=retention.assess(o,NOW)
        self.assertIn(1,p["protected_artifact_ids"])
        self.assertEqual(p["candidate_artifact_ids"],[])
        invalid=self.obs(self.rows[:6],replacement=6)
        invalid["receipt_inventory"]["receipts"][0]["artifact_name"]="worker-linux-unsigned"
        with self.assertRaises(vp.PreviewError):retention.assess(invalid,NOW)

    def test_expiry_ttl_and_missing_records(self):
        row=self.fx.fixture(30,age=7*24)[0]
        p=retention.assess(self.obs([row]),NOW)
        self.assertFalse(p["inventory_complete"])
        self.assertEqual(p["candidate_artifact_ids"],[])
        self.assertFalse(p["admission"]["www"]["capacity_available"])
        bad=self.obs(self.rows[:1])
        bad["receipt_inventory"]["receipts"][0]["artifact_expires_at"]=gallery.iso(NOW+timedelta(days=8))
        with self.assertRaises(vp.PreviewError):retention.assess(bad,NOW)
        for o in (self.obs([],complete=False),self.obs([],missing=[self.rows[0]["artifact_name"]])):
            self.assertFalse(retention.assess(o,NOW)["admission"]["www"]["capacity_available"])

    def test_recheck_all_identity_protection_and_main_changes(self):
        original=self.obs(self.rows[:6],replacement=6)
        for mutate in (
            lambda o:o.update(observed_main="b"*40),
            lambda o:o["receipt_inventory"]["protected_artifact_ids"].append(1),
            lambda o:o["receipt_inventory"]["receipts"][0].update(archive_sha256="b"*64),
            lambda o:o["receipt_inventory"]["receipts"].pop(),
            lambda o:o["receipt_inventory"]["receipts"].append(copy.deepcopy(self.rows[6])),
            lambda o:o["receipt_inventory"].update(complete=False),
            lambda o:o["receipt_inventory"].update(replacement_artifact_id=None),
        ):
            fresh=copy.deepcopy(original); mutate(fresh)
            with self.assertRaises(vp.PreviewError):retention.revalidate(original,fresh,1,NOW)
        with self.assertRaises(vp.PreviewError):
            retention.revalidate(original,original,2,NOW)
        with self.assertRaises(vp.PreviewError):
            retention.revalidate(original,original,1,NOW+timedelta(days=7))

    def test_local_lock_contention_and_stable_inode(self):
        with retention.local_lock(self.lock):
            inode=(self.lock/retention.LOCK_NAME).stat().st_ino
            with self.assertRaises(vp.PreviewError):
                with retention.local_lock(self.lock):self.fail("second lock granted")
        with retention.local_lock(self.lock):
            self.assertEqual((self.lock/retention.LOCK_NAME).stat().st_ino,inode)

    def test_lock_reject_symlink_and_insecure_directory(self):
        self.lock.chmod(0o755)
        with self.assertRaises(vp.PreviewError):
            with retention.local_lock(self.lock):self.fail("insecure directory")
        self.lock.chmod(0o700)
        (self.lock/retention.LOCK_NAME).symlink_to(self.catalog)
        with self.assertRaises(OSError):
            with retention.local_lock(self.lock):self.fail("symlink lock granted")

    def test_dry_run_rechecks_every_candidate_without_mutating(self):
        o=self.obs(self.rows,replacement=7)
        with patch.object(retention,"observe",return_value=o) as observe:
            p=retention.dry_run(object(),self.catalog,self.lock,clock=lambda:NOW)
        self.assertEqual(observe.call_count,4) # initial, two targets, final
        self.assertEqual(p["candidate_artifact_ids"],[2,1])
        self.assertEqual([x["artifact_id"] for x in p["revalidated_candidates"]],[2,1])
        self.assertFalse(p["physical_limit_enforced"])
        self.assertFalse(p["global_writer_serialization_verified"])
        self.assertFalse(p["deletion_authorized"])
        self.assertEqual(len(list(self.fx.archives.iterdir())),7)

    def test_changed_observation_aborts_before_returning_any_candidate(self):
        o=self.obs(self.rows,replacement=7)
        changed=copy.deepcopy(o)
        changed["receipt_inventory"]["protected_artifact_ids"]=[1]
        with patch.object(retention,"observe",side_effect=[o,o,changed]):
            with self.assertRaises(vp.PreviewError):
                retention.dry_run(object(),self.catalog,self.lock,clock=lambda:NOW)
        self.assertEqual(len(list(self.fx.archives.iterdir())),7)

    def test_changed_catalog_aborts_and_lock_is_released(self):
        o=self.obs(self.rows[:6],replacement=6)
        def change(*args):
            self.catalog.write_text('{"schema":1,"approved":[],"protected_artifact_ids":[1],"replacement_artifact_id":null}')
            return o
        with patch.object(retention,"observe",side_effect=change):
            with self.assertRaises(vp.PreviewError):
                retention.dry_run(object(),self.catalog,self.lock,clock=lambda:NOW)
        with retention.local_lock(self.lock):pass

    def test_zero_candidate_still_rechecks_capacity(self):
        o=self.obs(self.rows[:1])
        changed=self.obs(self.rows[:2])
        with patch.object(retention,"observe",side_effect=[o,changed]):
            with self.assertRaises(vp.PreviewError):
                retention.dry_run(object(),self.catalog,self.lock,clock=lambda:NOW)

    def test_full_adapter_synthetic_observation(self):
        fixture=github_fixtures.GitHubGalleryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.catalog.write_text(json.dumps(fixture.catalog))
        p=retention.dry_run(fixture.api,self.catalog,self.lock,clock=lambda:NOW)
        self.assertEqual(p["known_counts"]["www"],1)
        self.assertEqual(fixture.api.downloads,[1,1])
        self.assertTrue(p["local_serialization"])
        self.assertFalse(p["deletion_authorized"])
        self.assertFalse(p["physical_limit_enforced"])
        self.assertEqual(list(self.lock.iterdir()),[self.lock/retention.LOCK_NAME])


if __name__=="__main__":
    unittest.main()
