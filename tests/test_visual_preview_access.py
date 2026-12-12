"""Linux ACL tests on temporary synthetic evidence, no system users created."""
import os
import stat
import unittest
from unittest.mock import patch
from tools import visual_preview as vp
from tools import visual_preview_access as acl
from tools import visual_preview_local_store as store
from tools.visual_preview_access_migration import transition
from tools.visual_preview_reader import Reader
import test_visual_preview_local_store as fixtures
from test_visual_preview_systemd_graph import ROOT,READER,directives


class AccessTests(unittest.TestCase):
    def setUp(self):
        fixtures.LocalStoreTests.setUp(self)
        p=patch.object(acl.os,'getgroups',return_value=[os.getgid()])
        p.start()
        self.addCleanup(p.stop)
    fixture = fixtures.LocalStoreTests.fixture
    add = fixtures.LocalStoreTests.add
    rehash = fixtures.LocalStoreTests.rehash
    series = fixtures.LocalStoreTests.series

    def policy(self):
        # Numeric synthetic reader identity, never an actual account.
        return acl.Access(os.getuid(),os.getgid(),2000592,2000593)

    def convert(self):
        access=self.policy()
        old=self.store
        transition(old,access)
        self.store=store.Store(self.path,clock=lambda:self.now,access=access)
        return access

    def test_migration_round_trip_preserves_bytes_and_lock_inode(self):
        cid=self.add(protected=True)
        def snapshot():
            return {str(p.relative_to(self.path)):(p.stat().st_ino,p.read_bytes())
                    for p in self.path.rglob("*") if p.is_file()}
        before=snapshot()
        access=self.convert()
        self.assertEqual(snapshot(),before)
        self.assertIn(cid.encode(),Reader(self.store).response("/").body)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o750)
        self.assertEqual(os.getxattr(self.path,acl.ACCESS),acl.acl_bytes(access.reader_uid,True))
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],1)
        transition(self.store,access,rollback=True)
        self.assertEqual(snapshot(),before)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o700)
        self.assertTrue(store.Store(self.path,clock=lambda:self.now).dry_run()["inventory_complete"])

    def test_writer_commit_and_recovery_keep_acl(self):
        access=self.convert()
        first=self.add()
        path,receipt=self.fixture()
        with patch.object(self.store,"replace",side_effect=OSError("interruption")):
            with self.assertRaises(OSError):self.store.commit_synthetic(path,receipt)
        with self.assertRaises(vp.PreviewError):Reader(self.store).response("/")
        self.assertEqual(self.store.recover_synthetic()["status"],"recovered")
        self.assertEqual(self.store.dry_run()["physical_counts"]["www"],2)
        for p in self.path.rglob("*"):
            self.assertEqual(os.getxattr(p,acl.ACCESS),acl.acl_bytes(access.reader_uid,p.is_dir()))
        self.assertIn(first.encode(),Reader(self.store).response("/").body)

    def test_unexpected_acl_default_mode_and_uid_rejected_even_warm(self):
        cid=self.add()
        access=self.convert()
        r=Reader(self.store)
        r.response("/")
        p=next(self.series(cid).glob("*.png"))
        original=os.getxattr(p,acl.ACCESS)
        os.setxattr(p,acl.ACCESS,acl.acl_bytes(access.reader_uid+1,False))
        with self.assertRaises(vp.PreviewError):r.response("/")
        os.setxattr(p,acl.ACCESS,original)
        os.chmod(p,0o660)
        with self.assertRaises(vp.PreviewError):r.response("/")
        os.setxattr(p,acl.ACCESS,original)
        directory=self.path/"series"
        os.setxattr(directory,acl.DEFAULT,acl.acl_bytes(access.reader_uid,True))
        with self.assertRaises(vp.PreviewError):r.response("/")
        os.removexattr(directory,acl.DEFAULT)
        self.assertIsNotNone(r.response("/"))
        self.assertRaises(vp.PreviewError,acl.Access,access.writer_uid,access.writer_gid,access.writer_uid,access.reader_gid)

    def test_migration_rejects_unknown_acl_before_any_change(self):
        self.add()
        access=self.policy()
        p=self.path/"series"
        os.setxattr(p,acl.DEFAULT,acl.acl_bytes(access.reader_uid,True))
        with self.assertRaises(vp.PreviewError):transition(self.store,access)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o700)
        os.removexattr(p,acl.DEFAULT)
        self.assertTrue(self.store.dry_run()["inventory_complete"])

    def test_migration_interruption_restores_private_state(self):
        self.add()
        access=self.policy()
        original=acl.Access.grant_new
        calls=[]
        def fail(actor,fd,dev,*,directory):
            original(actor,fd,dev,directory=directory)
            calls.append(fd)
            if len(calls)==3:raise OSError("after ACL write")
        with patch.object(acl.Access,"grant_new",fail):
            with self.assertRaises(OSError):transition(self.store,access)
        self.assertTrue(self.store.dry_run()["inventory_complete"])
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o700)

    def test_rollback_interruption_after_chmod_restores_split_policy(self):
        self.add()
        access=self.convert()
        original=os.removexattr
        calls=[]
        def fail(fd,name):
            calls.append(fd)
            if len(calls)==2:raise OSError("before ACL removal")
            original(fd,name)
        with patch.object(os,"removexattr",fail):
            with self.assertRaises(OSError):transition(self.store,access,rollback=True)
        self.assertTrue(self.store.dry_run()["inventory_complete"])

    def test_split_init_new_files_and_lock(self):
        access=self.policy()
        p=self.root/"split"
        p.mkdir(mode=0o700)
        os.setxattr(p,acl.ACCESS,acl.acl_bytes(access.reader_uid,True))
        s=store.Store(p,clock=lambda:self.now,access=access)
        s.initialize_synthetic()
        self.assertTrue(s.dry_run()["inventory_complete"])
        for f in p.rglob("*"):
            self.assertEqual(os.getxattr(f,acl.ACCESS),acl.acl_bytes(access.reader_uid,f.is_dir()))

    def test_reader_opened_inode_check_rejects_acl_tamper_after_inventory(self):
        cid=self.add()
        access=self.convert()
        r=Reader(self.store)
        original=self.store._inventory
        p=self.series(cid)/"manifest.json"
        def tamper(*args):
            result=original(*args)
            os.setxattr(p,acl.ACCESS,acl.acl_bytes(access.reader_uid+1,False))
            return result
        with patch.object(self.store,"_inventory",side_effect=tamper):
            with self.assertRaises(vp.PreviewError):r.response(f"/series/www/{cid}/manifest.json")

    def test_reader_cannot_enter_write_transaction(self):
        access=self.convert()
        with patch.object(acl.os,"geteuid",return_value=access.reader_uid),patch.object(acl.os,"getegid",return_value=access.reader_gid),patch.object(acl.os,"getgroups",return_value=[access.reader_gid]):
            with self.assertRaises(vp.PreviewError):self.store.initialize_synthetic()
            with self.assertRaises(vp.PreviewError):self.store.recover_synthetic()
        with patch.object(acl.os,"getgroups",return_value=[access.writer_gid,123]):
            with self.assertRaises(vp.PreviewError):self.store.dry_run()

    def test_reader_service_separate_identity(self):
        u=directives(ROOT/READER)
        self.assertEqual(u["Service"]["User"],[acl.READER])
        self.assertEqual(u["Service"]["Group"],[acl.READER])
        self.assertEqual(u["Service"]["ProtectSystem"],["strict"])


if __name__=="__main__":
    unittest.main()
