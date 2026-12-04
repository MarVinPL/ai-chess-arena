"""Synthetic kernel/mount observations. No device, mount or real store changes."""
import contextlib
import io
import os
import stat
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import visual_preview as vp
from tools import visual_preview_local_audit as audit
from tools import visual_preview_local_store as store
from tools import visual_preview_volume as vol


def disk(size=vol.GIB, free=700*1024**2, inodes=4000, free_inodes=3000):
    return SimpleNamespace(f_blocks=size//4096, f_frsize=4096,
                           f_bavail=free//4096, f_files=inodes, f_favail=free_inodes, f_fsid=123456)


class VolumeTests(unittest.TestCase):
    def setUp(self):
        self.host = disk(40*vol.GIB, 14*vol.GIB, 2_000_000, 1_000_000)
        self.data = disk(50*vol.GIB, 42*vol.GIB, 3_000_000, 2_000_000)
        self.volume = disk()
        self.devices = [os.makedev(8,1),os.makedev(8,17),os.makedev(7,0)]
        h,d,v = self.devices
        self.fds = {Path("/"):10,vol.DATA:11,vol.VOLUME:12,vol.STORE:13}
        def info(dev,ino):
            return SimpleNamespace(st_dev=dev,st_ino=ino,st_uid=0,
                                   st_mode=stat.S_IFDIR|0o755)
        self.stats = {10:info(h,2),11:info(d,2),12:info(v,2),13:info(v,5),99:info(v,5)}
        self.config = dict(schema=1,backing_inode=123,data_device="8:17",
                           filesystem_uuid="11111111-2222-4333-8444-555555555555", filesystem_fsid=123456)
        self.backing = SimpleNamespace(st_dev=d,st_ino=123,st_uid=0,st_mode=stat.S_IFREG|0o600,
                                       st_size=vol.GIB,st_blocks=vol.GIB//512,st_nlink=1)
        self.table = (
            "11 1 8:1 / / ro,relatime - ext4 /dev/sda1 rw\n"
            "12 11 8:17 / /data ro,relatime - ext4 /dev/sdb1 rw\n"
            "13 11 7:0 / /var/lib/arena-visual-preview ro,nosuid,nodev,noexec - ext4 /dev/loop0 rw\n"
        )
        self.ids = {10:11,11:12,12:13,13:13,99:13}
        sys = Path("/sys/dev/block/7:0")
        self.sysfiles = {sys/"loop/backing_file":str(vol.BACKING)+"\n",
                         sys/"loop/offset":"0\n",sys/"loop/sizelimit":"0\n",
                         sys/"size":str(vol.GIB//512)+"\n"}

    def verify(self):
        def read(path):
            if path == Path("/proc/self/mountinfo"):
                return self.table
            return self.sysfiles[path]
        with contextlib.ExitStack() as stack:
            for obj,name,side in (
                (vol,"load_config",lambda:self.config),
                (vol,"mount_id",lambda fd:self.ids[fd]),
                (vol,"root_owned",lambda p,**kw:self.backing if p==vol.BACKING else None),
                (vol.os,"open",lambda p,*a,**kw:self.fds[p]),
                (vol.os,"close",lambda fd:None),
                (vol.os,"fstat",lambda fd:self.stats[fd]),
                (vol.os,"fstatvfs",lambda fd:{10:self.host,11:self.data,99:self.volume}[fd]),
            ):
                stack.enter_context(patch.object(obj,name,side_effect=side))
            stack.enter_context(patch.object(Path,"read_text",autospec=True,side_effect=read))
            return vol.DedicatedVolume().verify(99)

    def test_mountinfo_escapes_and_duplicate(self):
        table=vol.mounts("4 1 7:0 / /path\\040name ro,nosuid,nodev,noexec - ext4 /dev/loop0 rw\n")
        self.assertEqual(table[4][2],"/path name")
        with self.assertRaises(vp.PreviewError):vol.mounts(self.table+self.table)

    def test_readonly_namespace_realistic_mount_layout(self):
        self.assertIs(self.verify(),self.volume)
        vol.capacity(self.verify(),(0,0,0),store.TRANSACTION_BYTES,32,store.BUDGET)

    def test_missing_mount_and_wrong_store(self):
        old=self.stats[99]
        self.stats[99]=self.stats[11]
        with self.assertRaises(vp.PreviewError):self.verify()
        self.stats[99]=old
        self.ids[99]=12
        with self.assertRaises(vp.PreviewError):self.verify()

    def test_mount_type_options_and_subdirectory_bind(self):
        original=self.table
        for bad in (original.replace("nosuid,nodev,noexec","nosuid,nodev"),
                    original.replace("ext4 /dev/loop0","tmpfs /dev/loop0"),
                    original.replace("7:0 / /var/lib","7:0 /sub /var/lib"),
                    original.replace("/dev/loop0","/dev/sdb1")):
            with self.subTest(bad=bad):
                self.table=bad
                with self.assertRaises(vp.PreviewError):self.verify()

    def test_backing_identity_preallocation_and_loop(self):
        for key,bad in (("st_ino",999),("st_blocks",1),("st_size",vol.GIB+1),
                        ("st_mode",stat.S_IFREG|0o644)):
            with self.subTest(key=key):
                old=getattr(self.backing,key);setattr(self.backing,key,bad)
                with self.assertRaises(vp.PreviewError):self.verify()
                setattr(self.backing,key,old)
        for path in self.sysfiles:
            with self.subTest(path=path):
                old=self.sysfiles[path];self.sysfiles[path]="1\n" if path.name!="sizelimit" else "17\n"
                with self.assertRaises(vp.PreviewError):self.verify()
                self.sysfiles[path]=old

    def test_host_reserves_independent(self):
        for d in (self.host,self.data):
            original=d.f_bavail;d.f_bavail=1
            with self.assertRaisesRegex(vp.PreviewError,"VPS reserve"):self.verify()
            d.f_bavail=original
            original=d.f_favail;d.f_favail=1
            with self.assertRaisesRegex(vp.PreviewError,"VPS reserve"):self.verify()
            d.f_favail=original

    def test_volume_free_bytes_inode_size_and_budget(self):
        for d in (disk(free=1),disk(free_inodes=2),disk(size=2*vol.GIB),
                  disk(inodes=vol.MAX_VOLUME_INODES+1)):
            with self.assertRaises(vp.PreviewError):
                vol.capacity(d,(0,0,0),store.TRANSACTION_BYTES,32,store.BUDGET)
        with self.assertRaises(vp.PreviewError):
            vol.capacity(self.volume,(vol.GIB-1,0,0),store.TRANSACTION_BYTES,32,store.BUDGET)

    def test_filesystem_id_changed(self):
        self.volume.f_fsid=12
        with self.assertRaisesRegex(vp.PreviewError,"filesystem ID"):self.verify()

    def test_data_identity_changed(self):
        self.config["data_device"]="8:18"
        with self.assertRaises(vp.PreviewError):self.verify()

    def test_store_routes_both_resource_checks(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            policy=unittest.mock.Mock()
            s=store.Store(d,volume_policy=policy)
            with s._root() as (fd,dev):
                s._resources(fd,(10,20,1))
                s._metadata_reserve(fd,dev)
            policy.verify.assert_called_once()
            calls=policy.check.call_args_list
            self.assertEqual(len(calls),2)
            self.assertEqual(calls[0].args[2:],(store.TRANSACTION_BYTES,store.TRANSACTION_INODES,store.BUDGET))
            self.assertEqual(calls[1].args[2:],(store.METADATA_BYTES,4,store.BUDGET))

    def test_audit_cli_no_mutation_and_exit_codes(self):
        for args,expected in ((["audit","--recover"],2),(["audit","--dry-run"],0)):
            with patch.object(audit.sys,"argv",args), patch.object(audit,"Store") as cls, patch.object(audit,"load_access"):
                with contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()):
                    cls.return_value.dry_run.return_value={"blocked_reasons":[]}
                    self.assertEqual(audit.main(),expected)
                if expected==0:
                    self.assertIn('"physical_retention_enforced": false',out.getvalue())
                    cls.return_value.dry_run.assert_called_once_with()
                    cls.return_value.commit_synthetic.assert_not_called()
                    cls.return_value.recover_synthetic.assert_not_called()
                else:cls.assert_not_called()
        with patch.object(audit.sys,"argv",["audit","--dry-run"]),patch.object(audit,"Store") as cls, patch.object(audit,"load_access"):
            cls.return_value.dry_run.side_effect=vp.PreviewError("mount mismatch")
            with contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(audit.main(),1)
                self.assertEqual(out.getvalue(),"")

    def test_audit_missing_access_pin_fails_closed(self):
        with patch.object(audit.sys,"argv",["audit","--dry-run"]),patch.object(audit,"Store") as cls,patch.object(audit,"load_access",side_effect=FileNotFoundError):
            with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(audit.main(),1)
            cls.assert_not_called()

    def test_units_are_audit_only(self):
        root=Path(__file__).resolve().parents[1]/"deploy/visual-preview/systemd"
        service=(root/"arena-visual-preview-audit.service").read_text()
        self.assertIn("Requisite=",service)
        self.assertNotIn("RequiresMountsFor=",service)
        for value in ("ProtectSystem=strict","PrivateDevices=true","PrivateNetwork=true",
                      "NoNewPrivileges=true","MemoryMax=256M","CPUQuota=25%","TasksMax=32",
                      "tools.visual_preview_local_audit --dry-run"):
            self.assertIn(value,service)
        self.assertNotIn("ReadWritePaths",service)
        self.assertNotIn("ExecStartPre",service)
        mount=next(root.glob("*.mount")).read_text()
        self.assertIn("Options=loop,nodev,nosuid,noexec",mount)
        self.assertIn("ConditionPathIsMountPoint=/data",mount)
        self.assertIn("OnCalendar=*:0/5",(root/"arena-visual-preview-audit.timer").read_text())


if __name__=="__main__":
    unittest.main()
