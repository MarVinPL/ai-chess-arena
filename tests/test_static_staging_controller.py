"""Isolated static model regressions; no archive extraction or runner writes."""
from collections import Counter
import hashlib
import io
import json
import unittest
from unittest import mock
from scripts import static_staging_controller as s
from scripts import hosted_disk_admission as h

def raw(rows):
    return b"".join(json.dumps(r, sort_keys=True, separators=(",", ":")).encode()+b"\n" for r in rows)

def file(path, size=1, mode=0o644):
    return dict(path=path, kind="file", mode=mode, size=size)

def directory(path, mode=0o755):
    return dict(path=path, kind="dir", mode=mode, size=0)

def link(path, target):
    return dict(path=path, kind="symlink", mode=0o777, size=0, target=target)

def fixture(item="fixture", rows=None, blob=b"test", fmt="sized", counts=None):
    rows = [directory("root"), file("root/data", 7), link("root/link", "data")] if rows is None else rows
    data = raw(rows)
    counts = Counter(r["kind"] for r in rows) if counts is None else counts
    pin = s.Pin(item, len(blob), hashlib.sha256(blob).hexdigest(),
        hashlib.sha256(data).hexdigest(), fmt, "https://example.invalid/fixture.zip",
        sum(counts.values()), sum(r["size"] for r in rows if r["kind"] == "file" and s.integer(r["size"])),
        sum(s.rounded(r["size"], 4096) for r in rows if r["kind"] == "file" and s.integer(r["size"])),
        tuple(sorted(counts.items())))
    return pin, data

class StaticStagingTests(unittest.TestCase):
    def setUp(self):
        self.p, self.a = fixture("first")
        self.q, self.b = fixture("second", [file("ninja", 8)], b"abc")
        self.manifests = {"first": self.a, "second": self.b}
        self.patch = mock.patch.object(s, "pins", return_value=(self.p,self.q))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_exact_pins_and_limits(self):
        self.patch.stop()
        p = s.pins()
        self.assertEqual(len(p),16)
        self.assertEqual(sum(x.archive_bytes for x in p),1589342141)
        self.assertEqual(sum(x.entries for x in p),57613)
        self.assertEqual(sum(x.regular_alloc_4096 for x in p),4758614016)
        self.assertEqual((s.RESERVE,s.BOOTSTRAP,s.SNAPSHOT),(h.RESERVE,h.BOOTSTRAP,h.SNAPSHOT))
        self.assertEqual((s.BYTE_CAP,s.ENTRY_CAP,s.AUX_BYTES,s.AUX_ENTRIES),(6000000000,65000,100000000,2000))
        self.assertEqual(h.QUALIFIED_PROFILES,{"20261129.29.1": {"setup": {"sdk": (6_000_000_000, 65_000)}, "bootstrap": {"sdk": (6_000_000_000, 65_000)}}})
        self.assertEqual([x.archive_bytes for x in p],sorted([x.archive_bytes for x in p],reverse=True))

    def test_model_only_success_and_peaks(self):
        v=s.model(self.manifests)
        self.assertEqual(v["result"],"MODEL_ONLY")
        self.assertEqual(v["execution"],"HOLD")
        self.assertIsNone(v["physical_byte_cap"])
        self.assertIsNone(v["physical_inode_cap"])
        self.assertEqual(v["peak_accounted_bytes"],s.AUX_BYTES+5*4096)
        self.assertEqual(v["peak_accounted_entries"],s.AUX_ENTRIES+5)
        self.assertEqual(v["retained_accounted_bytes"],s.AUX_BYTES+4*4096)
        self.assertEqual(v["retained_accounted_entries"],s.AUX_ENTRIES+4)
        self.assertEqual(v["qualified_profiles"],{})
        self.assertEqual(v["reclaim_credit"],0)
        self.assertEqual(s.model(self.manifests),v)

    def test_missing_extra_or_mutated_manifest(self):
        for m in ({"first":self.a},dict(self.manifests,third=self.a),
                  dict(self.manifests,first=self.a+b"\n")):
            with self.subTest(keys=tuple(m)):
                with self.assertRaises(s.Refused):s.model(m)

    def test_block_sizes(self):
        for n in (False,0,513,131072,-1,"4096"):
            with self.subTest(n=n), self.assertRaises(s.Refused):s.model(self.manifests,n)
        for n in (512,4096,65536):
            self.assertEqual(s.model(self.manifests,n)["peak_accounted_bytes"],s.AUX_BYTES+5*n)

    def test_archive_stream_size_and_digest(self):
        s.verify_archive(self.p,io.BytesIO(b"test"))
        for blob in (b"",b"tes",b"tests",b"xxxx"):
            with self.subTest(blob=blob),self.assertRaises(s.Refused):
                s.verify_archive(self.p,io.BytesIO(blob))

    def test_archive_bad_reader(self):
        for value in (None,"test",b"test!"):
            with self.subTest(value=value),self.assertRaises(s.Refused):
                s.verify_archive(self.p,mock.Mock(read=mock.Mock(return_value=value)))

    def test_reject_unsafe_paths(self):
        for name in ("/root/a","../a","root/../a","root//a","root/./a","root/a\\b",
                     "root/\x00a","root/\na","a"*256,"a/"*64+"b"):
            p,a=fixture(rows=[file(name)])
            with self.subTest(name=name),self.assertRaises(s.Refused):s.validate_tree(p,a)

    def test_reject_type_mode_and_size(self):
        rows=[file("x",mode=0o777),file("x",mode=0o4755),file("x",mode=True),
              file("x",size=-1),file("x",size=True),dict(file("x"),kind="hardlink"),
              dict(file("x"),kind="device"),dict(directory("x"),size=1),
              dict(file("x"),target="y"),dict(file("x"),sha256="no"),
              dict(directory("x"),mode=None)]
        for row in rows:
            p,a=fixture(rows=[row])
            with self.subTest(row=row),self.assertRaises(s.Refused):s.validate_tree(p,a)

    def test_duplicate_and_non_directory_parent(self):
        for rows in ([file("x"),file("x")],[file("x"),file("x/y")],
                     [link("x","y"),file("x/z"),file("y")],[file("x/y")]):
            p,a=fixture(rows=rows)
            with self.subTest(rows=rows),self.assertRaises(s.Refused):s.validate_tree(p,a)

    def test_zip_implicit_directories(self):
        p,a=fixture(rows=[file("a/b/c")],fmt="zip-reference",counts={"file":1,"dir":2})
        e=s.validate_tree(p,a)
        self.assertEqual([x.path for x in e],["a","a/b","a/b/c"])
        self.assertIsNone(e[0].mode)

    def test_link_chains(self):
        for rows in ([directory("a"),file("a/f"),link("a/l","../../f")],
                     [directory("a"),link("a/l","missing")],
                     [link("a","b"),link("b","a")],
                     [link("a","/etc/passwd")],
                     [file("a"),link("b","a/x")]):
            p,a=fixture(rows=rows)
            with self.subTest(rows=rows),self.assertRaises(s.Refused):s.validate_tree(p,a)
        p,a=fixture(rows=[directory("a"),file("a/f"),directory("b"),
                          link("b/l","../a/f"),link("b/m","l")])
        self.assertEqual(len(s.validate_tree(p,a)),5)

    def test_manifest_digest_and_totals(self):
        import dataclasses
        for p in (dataclasses.replace(self.p,entries=8),
                  dataclasses.replace(self.p,logical_bytes=8),
                  dataclasses.replace(self.p,regular_alloc_4096=0),
                  dataclasses.replace(self.p,manifest_sha256="0"*64)):
            with self.subTest(p=p),self.assertRaises(s.Refused):s.validate_tree(p,self.a)
        bad=b'{"path":"x","path":"y","kind":"file","mode":420,"size":1}\n'
        p=dataclasses.replace(self.p,manifest_sha256=hashlib.sha256(bad).hexdigest())
        with self.assertRaises(s.Refused):s.validate_tree(p,bad)

    def test_wrong_order_is_sticky(self):
        m=s.StaticStagingLedger(self.manifests)
        with self.assertRaises(s.Refused):m.begin("second")
        self.assertEqual(m.state,"FAILED")
        with self.assertRaises(s.Refused):m.begin("first")

    def test_incomplete_release_and_duplicate_entry(self):
        for op in ("release","duplicate"):
            m=s.StaticStagingLedger(self.manifests)
            m.begin("first")
            m.next_entry("root")
            before=(m.bytes,m.entries)
            with self.assertRaises(s.Refused):
                if op=="release":m.release_model_archive()
                else:m.next_entry("root")
            self.assertEqual((m.bytes,m.entries),before)
            self.assertEqual(m.state,"FAILED")

    def test_byte_and_entry_limits_refuse_before_charge(self):
        for name,value in (("BYTE_CAP",s.AUX_BYTES+4096),("ENTRY_CAP",s.AUX_ENTRIES+1)):
            m=s.StaticStagingLedger(self.manifests)
            with mock.patch.object(s,name,value):
                m.begin("first")
                before=(m.bytes,m.entries)
                with self.assertRaises(s.Refused):m.next_entry("root")
                self.assertEqual((m.bytes,m.entries),before)
                self.assertEqual(m.state,"FAILED")

    def test_summary_before_completion_refused(self):
        m=s.StaticStagingLedger(self.manifests)
        with self.assertRaises(s.Refused):m.summary()
        self.assertEqual(m.state,"FAILED")

if __name__=="__main__":
    unittest.main()
