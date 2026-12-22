"""Synthetic offline gallery regressions. None of these images are real previews."""
import copy
import json
import stat
import tempfile
import unittest
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from test_visual_preview import NOW, capture, source, png, digest


class GalleryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archives = self.root / "archives"
        self.archives.mkdir()
        self.output = self.root / "output"
        # Tiny fixture images with exact inventory of six views/two sizes.
        self.views = tuple((s, w, h, vp.png_name(s, "dark", w, h))
                           for s in ("live","tournaments","models","history","settings","workers")
                           for w,h in ((4,3),(2,5)))
        p = patch("tools.www_visual_preview.expected_images", return_value=self.views)
        p.start()
        self.addCleanup(p.stop)

    def fixture(self, aid=1, platform="www", age=1, days=7, version="0.1.5"):
        c,s = capture(platform),source(platform)
        created = NOW-timedelta(hours=age)
        c.update(run_id=aid+100, job_id=aid+200, version=version, created_at=gallery.iso(created))
        s.update(run_id=c["run_id"],job_id=c["job_id"],version=version)
        views = self.views if platform=="www" else (("worker",2,3,"worker-dark-2x3.png"),)
        data = {n:png(w,h) for _,w,h,n in views}
        images = [dict(scenario=sc,theme="dark",width=w,height=h,path=n,size=len(data[n]),sha256=digest(data[n]))
                  for sc,w,h,n in views]
        m = dict(schema=1,status="captured",source=s,capture=c,artifact_name=vp.artifact_name(c),
                 created_at=c["created_at"],expires_at=gallery.iso(created+timedelta(days=days)),
                 retention_days=days,images=images)
        data["manifest.json"]=json.dumps(m,sort_keys=True).encode()
        data["SHA256SUMS"]="".join(f"{digest(b)}  {n}\n" for n,b in sorted(data.items())).encode()
        row=dict(schema=1,artifact_id=aid,artifact_name=m["artifact_name"],
                 archive_sha256="",archive_size=0,manifest_sha256=digest(data["manifest.json"]),
                 artifact_created_at=c["created_at"],artifact_expires_at=m["expires_at"],
                 retention_days=days,capture=c,source=s)
        self.write_zip(row,data)
        return row,data

    def write_zip(self,row,data,extra=None):
        path=self.archives/f"{row['artifact_id']}.zip"
        with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_DEFLATED) as z:
            for n,b in data.items():z.writestr(n,b)
            # zipfile warns when it writes a duplicate name itself. Add a placeholder of
            # the same length and rename it in the finished archive.
            duplicate=extra and extra[0] in data
            if extra:z.writestr("~"*len(extra[0]) if duplicate else extra[0],extra[1])
        raw=path.read_bytes()
        if duplicate:
            self.assertEqual(raw.count(b"~"*len(extra[0])),2)
            raw=raw.replace(b"~"*len(extra[0]),extra[0].encode());path.write_bytes(raw)
        row.update(archive_sha256=digest(raw),archive_size=len(raw))

    def inventory(self, rows, **kw):
        return dict(schema=1,complete=True,receipts=rows,protected_artifact_ids=[],
                    replacement_artifact_id=None)|kw

    def generate(self,rows,**kw):
        return gallery.generate(self.inventory(rows,**kw),self.archives,self.output,NOW)

    def test_real_contract_and_portable_html(self):
        row,_=self.fixture()
        plan=self.generate([row])
        self.assertEqual(plan["keep_artifact_ids"],[1])
        self.assertFalse(plan["deletion_authorized"])
        page=(self.output/"index.html").read_text()
        self.assertIn("ODROCZONE",page)
        self.assertIn("data-src=\"series/1/live-dark-4x3.png\"",page)
        self.assertIn("Brak poprzedniej pasującej serii",page)
        for f in ("platform","scenario","theme","version","compare"):
            self.assertIn(f'id="{f}"',page)
        self.assertIn("Content-Security-Policy",page)
        self.assertEqual(len(list((self.output/"series/1").iterdir())),14)
        self.assertTrue((self.archives/"1.zip").exists())
        with self.assertRaises(vp.PreviewError):self.generate([row])

    def test_empty_and_missing(self):
        row,_=self.fixture()
        (self.archives/"1.zip").unlink()
        plan=self.generate([row])
        self.assertEqual(plan["keep_artifact_ids"],[])
        self.assertEqual(plan["unavailable"],[{"artifact_id":1,"reason":"UNAVAILABLE"}])
        self.assertTrue(plan["blocked_reasons"])
        self.assertIn("UNAVAILABLE",(self.output/"index.html").read_text())

    def test_no_series(self):
        plan=self.generate([])
        self.assertEqual(plan["candidate_artifact_ids"],[])
        self.assertEqual(list((self.output/"series").iterdir()),[])

    def test_expired_at_exact_boundary_and_shorter_external_expiry(self):
        row,_=self.fixture(age=24*7)
        other,_=self.fixture(aid=2)
        other["artifact_expires_at"]=gallery.iso(NOW)
        plan=self.generate([row,other])
        self.assertEqual([x["reason"] for x in plan["unavailable"]],["EXPIRED","EXPIRED"])
        self.assertEqual(plan["candidate_artifact_ids"],[])
        self.assertTrue((self.archives/"1.zip").exists())

    def test_five_and_sixth_platform_separation(self):
        rows=[self.fixture(i,age=7-i)[0] for i in range(1,7)]
        rows.append(self.fixture(10,platform="android")[0])
        plan=self.generate(rows,replacement_artifact_id=6)
        self.assertEqual(plan["keep_artifact_ids"],[6,5,4,3,2,10])
        self.assertEqual(plan["candidate_artifact_ids"],[1])
        self.assertFalse(plan["deletion_authorized"])
        self.assertEqual(len(list((self.output/"series").iterdir())),6)
        self.assertTrue((self.archives/"1.zip").exists())
        self.assertIn("ANDROID",(self.output/"index.html").read_text())

    def test_zero_through_five_no_candidates(self):
        rows=[self.fixture(i,age=6-i)[0] for i in range(1,6)]
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            for n in range(6):
                plan=gallery.generate(self.inventory(rows[:n]),self.archives,Path(tmp)/str(n),NOW)
                self.assertEqual(len(plan["keep_artifact_ids"]),n)
                self.assertEqual(plan["candidate_artifact_ids"],[])

    def test_overflow_without_valid_replacement_or_with_protection(self):
        rows=[self.fixture(i,age=7-i)[0] for i in range(1,7)]
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            for n,kw in enumerate(({},{"replacement_artifact_id":1},{"complete":False,"replacement_artifact_id":6},
                                    {"protected_artifact_ids":[1],"replacement_artifact_id":6})):
                plan=gallery.generate(self.inventory(rows,**kw),self.archives,Path(tmp)/str(n),NOW)
                self.assertEqual(plan["overflow_artifact_ids"],[1])
                self.assertEqual(plan["candidate_artifact_ids"],[])
                self.assertTrue(plan["blocked_reasons"])

    def test_equal_timestamps_use_stable_id_tiebreak_and_order_independent(self):
        rows=[self.fixture(i,age=1)[0] for i in range(1,7)]
        plan=self.generate(list(reversed(rows)),replacement_artifact_id=6)
        self.assertEqual(plan["keep_artifact_ids"],[6,5,4,3,2])
        self.assertEqual(plan["candidate_artifact_ids"],[1])
        self.assertFalse(plan["deletion_authorized"])

    def test_inventory_and_staging_budget(self):
        row,_=self.fixture()
        with patch.object(gallery,"MAX_RECEIPTS",0):
            with self.assertRaises(vp.PreviewError):self.generate([row])
        with patch.object(gallery,"MAX_STAGE_BYTES",1):
            with self.assertRaises(vp.PreviewError):self.generate([row])
        self.assertFalse(self.output.exists())
        self.assertTrue((self.archives/"1.zip").exists())

    def test_duplicate_identity_and_bad_receipt(self):
        row,_=self.fixture()
        same=copy.deepcopy(row)
        same["artifact_id"]=2
        for rows in ([row,row],[row,same]):
            with self.assertRaises(vp.PreviewError):self.generate(rows)
        for field,value in (("artifact_name","bad"),("archive_sha256","x"),("retention_days",8),
                            ("artifact_expires_at",gallery.iso(NOW+timedelta(days=8))),
                            ("artifact_created_at",gallery.iso(NOW+timedelta(seconds=1)))):
            bad=copy.deepcopy(row);bad[field]=value
            with self.assertRaises(vp.PreviewError):self.generate([bad])
        self.assertFalse(self.output.exists())

    def test_archive_and_manifest_independent_pins(self):
        row,data=self.fixture()
        bad=copy.deepcopy(row);bad["archive_sha256"]="f"*64
        with self.assertRaises(vp.PreviewError):self.generate([bad])
        bad=copy.deepcopy(row);bad["manifest_sha256"]="f"*64
        with self.assertRaises(vp.PreviewError):self.generate([bad])
        data["SHA256SUMS"]=b"bogus"
        self.write_zip(row,data)
        with self.assertRaises(vp.PreviewError):self.generate([row])
        self.assertFalse(self.output.exists())

    def test_zip_paths_duplicates_symlink_and_other_files(self):
        row,data=self.fixture()
        for name in ("../escape.png","/absolute.png","x/y.png","evil.apk","x\\y.png","live-dark-4x3.png","x.txt"):
            with self.subTest(name=name):
                self.write_zip(row,data,extra=(name,b"bad"))
                with self.assertRaises(vp.PreviewError):self.generate([row])
        info=zipfile.ZipInfo("evil-dark-2x2.png")
        info.create_system=3
        info.external_attr=(stat.S_IFLNK|0o777)<<16
        self.write_zip(row,data,extra=(info,b"/etc/passwd"))
        with self.assertRaises(vp.PreviewError):self.generate([row])
        self.assertFalse(self.output.exists())
        self.assertFalse((self.root/"escape.png").exists())

    def test_zip_expansion_limit_and_incomplete_www(self):
        row,data=self.fixture()
        huge=dict(data)
        huge[self.views[0][3]]=b"x"*(vp.MAX_PNG+1)
        self.write_zip(row,huge)
        with self.assertRaises(vp.PreviewError):self.generate([row])
        m=json.loads(data["manifest.json"])
        del data[m["images"].pop()["path"]]
        data["manifest.json"]=json.dumps(m).encode()
        row["manifest_sha256"]=digest(data["manifest.json"])
        del data["SHA256SUMS"]
        data["SHA256SUMS"]="".join(f"{digest(b)}  {n}\n" for n,b in sorted(data.items())).encode()
        self.write_zip(row,data)
        with self.assertRaises(vp.PreviewError):self.generate([row])

    def test_archive_symlink_and_nonfinite_or_duplicate_inventory(self):
        row,_=self.fixture()
        path=self.archives/"1.zip";path.rename(self.archives/"real.zip")
        path.symlink_to(self.archives/"real.zip")
        with self.assertRaises((vp.PreviewError,OSError)):self.generate([row])
        p=self.root/"inventory.json"
        for text in ('{"x":1,"x":2}','{"x":NaN}'):
            p.write_text(text)
            with self.assertRaises(vp.PreviewError):gallery.read_inventory(p)

    def test_reject_html_injection_in_receipt(self):
        row,_=self.fixture()
        row["capture"]["version"]='<img src=x onerror=alert(1)>'
        row["source"]["version"]=row["capture"]["version"]
        with self.assertRaises(vp.PreviewError):self.generate([row])

    def test_failed_series_blocks_rotation_without_partial_export(self):
        rows=[self.fixture(i,age=7-i)[0] for i in range(1,7)]
        rows[-1]["archive_sha256"]="f"*64
        with self.assertRaises(vp.PreviewError):self.generate(rows,replacement_artifact_id=6)
        self.assertFalse(self.output.exists())
        self.assertEqual(len(list(self.archives.iterdir())),6)


if __name__=="__main__":
    unittest.main()
