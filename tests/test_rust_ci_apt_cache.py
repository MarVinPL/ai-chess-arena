"""Offline regressions for authenticated APT archive cache; no network or sudo."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rust_ci_apt_cache as cache


class CacheTests(unittest.TestCase):
    def setUp(self):
        cache.slow_mirror.clear()
        self.data = b"verified archive"
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.entry = dict(name="libfoo_1.0_amd64.deb", size=len(self.data),
                          sha256=self.digest, pool="pool/main/f/foo/libfoo_1.0_amd64.deb",
                          uri="http://us-west-2.ec2.archive.ubuntu.com/ubuntu/pool/main/f/foo/libfoo_1.0_amd64.deb")

    def test_manifest_uses_index_sha256_not_uri_hash(self):
        e = self.entry
        rows = cache.parse_uris(f"'{e['uri']}' {e['name']} {e['size']} MD5Sum:bad\n")
        records = cache.indexed_records(
            f"Filename: {e['pool']}\nSize: {e['size']}\nSHA256: {self.digest}\n")
        self.assertEqual(cache.make_manifest(rows, records), [e])
        for bad in ([], records + [(e["pool"], e["size"], "0"*64)]):
            with self.assertRaises(RuntimeError):
                cache.make_manifest(rows, bad)

    def test_encoded_mirror_uri(self):
        e = dict(self.entry, pool="pool/main/f/foo/libfoo_1+2_amd64.deb",
                 name="libfoo_1+2_amd64.deb")
        e["uri"] = "mirror+file:/etc/apt/apt-mirrors.txt/" + e["pool"].replace("+", "%2b")
        rows = cache.parse_uris(f"'{e['uri']}' {e['name']} {e['size']} MD5Sum:bad")
        self.assertEqual(cache.make_manifest(rows, [(e["pool"], e["size"], e["sha256"])]), [e])

    def test_manifest_rejects_bad_names_and_budget(self):
        for name, size in (("../x.deb", 1), ("x.deb", cache.MAX_BYTES+1)):
            with self.assertRaises(RuntimeError):
                cache.parse_uris(f"'http://example/x' {name} {size} MD5Sum:x")

    def test_valid_cache_hit_no_network(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / (self.digest+".deb")).write_bytes(self.data)
            with patch.object(cache.apt, "run") as run:
                self.assertTrue(cache.obtain(self.entry, root))
                run.assert_not_called()

    def test_corruption_and_official_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / (self.digest+".deb")
            path.write_bytes(b"x"*len(self.data))
            called = []
            def transfer(args):
                called.append(args[-1])
                target = Path(args[args.index("--output")+1])
                target.write_bytes(b"x"*len(self.data) if len(called)==1 else self.data)
            with patch.object(cache.apt, "run", side_effect=transfer):
                self.assertFalse(cache.obtain(self.entry, root))
            self.assertEqual(len(called), 2)
            self.assertTrue(called[1].startswith("https://archive.ubuntu.com/ubuntu/"))
            self.assertTrue(cache.checked_bytes(path, self.entry))

    def test_all_bad_downloads_fail(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(cache.apt, "run", side_effect=subprocess.CalledProcessError(28, "curl")):
                with self.assertRaises(RuntimeError):
                    cache.obtain(self.entry, Path(d))
            self.assertFalse((Path(d)/(self.digest+".deb")).exists())

    def test_symlinks_are_not_cache_hits(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            real = root/"outside"
            real.write_bytes(self.data)
            symlink = root/(self.digest+".deb")
            symlink.symlink_to(real)
            self.assertFalse(cache.checked_bytes(symlink, self.entry))

    def test_untrusted_primary_not_used(self):
        entry = dict(self.entry, uri="https://evil.example/ubuntu/"+self.entry["pool"])
        self.assertEqual(len(cache.urls(entry)), 2)
        self.assertTrue(all("evil.example" not in url for url in cache.urls(entry)))

    def test_stage_rejects_corruption_before_install(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(cache.apt, "run") as run:
                with self.assertRaises(RuntimeError):
                    cache.stage(Path(d), [self.entry])
                self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
