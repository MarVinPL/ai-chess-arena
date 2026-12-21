"""Read-only HS/NQ source fixtures. Never scan the real host image."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from scripts import hosted_disk_admission as h
from scripts import hosted_synthetic_inventory as s
from scripts import native_android_toolchain as native


class SyntheticInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.sdk = self.root / "sdk"
        self.sdk.mkdir()
        self.tree = self.root / "tree"
        self.tree.mkdir()

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def scan(self, root=None, **kw):
        return s.tree_inventory(self.tree if root is None else root, set(), s.Budget(), **kw)

    def test_physical_blocks_unique_inode_and_sparse(self):
        f = self.write(self.tree / "one", b"fixture")
        os.link(f, self.tree / "two")
        sparse = self.tree / "sparse"
        with sparse.open("wb") as stream:
            stream.truncate(8_000_000)
        (self.tree / "link").symlink_to("one")
        before = {p.name: p.lstat() for p in self.tree.iterdir()}
        result = self.scan()
        unique = {st.st_ino: st for st in (self.tree.lstat(), *before.values())}
        self.assertEqual(result["status"], "OBSERVED")
        self.assertEqual(result["observed_allocated_bytes"], sum(st.st_blocks * 512 for st in unique.values()))
        self.assertEqual(result["unique_inodes"], len(unique))
        self.assertEqual(result["logical_regular_bytes"], 8_000_014)
        self.assertEqual(result["hardlink_entries"], 2)
        self.assertEqual(result["reclaim_credit"], 0)
        self.assertEqual(result["decision"], "HOLD")
        self.assertEqual(f.read_bytes(), b"fixture")
        self.assertEqual(sparse.stat().st_size, 8_000_000)

    def test_deterministic_digest_and_content_mode_drift(self):
        f = self.write(self.tree / "nested/file", b"abc")
        f.chmod(0o644)
        first = self.scan(hash_content=True, selected={"nested/file"})
        second = self.scan(hash_content=True, selected={"nested/file"})
        self.assertEqual(first["content_manifest_sha256"], second["content_manifest_sha256"])
        self.assertEqual(first["selected"]["nested/file"]["sha256"], hashlib.sha256(b"abc").hexdigest())
        f.write_bytes(b"def")
        changed = self.scan(hash_content=True)
        self.assertNotEqual(first["content_manifest_sha256"], changed["content_manifest_sha256"])
        f.chmod(0o755)
        self.assertNotEqual(changed["content_manifest_sha256"],
                            self.scan(hash_content=True)["content_manifest_sha256"])

    def test_symlink_not_followed_and_dangling_root_not_absent(self):
        outside = self.write(self.root / "outside" / "secret-fixture", b"not scanned")
        (self.tree / "outside").symlink_to(outside.parent, target_is_directory=True)
        result = self.scan(hash_content=True)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["regular"], 0)
        self.assertEqual(result["absolute_or_escaping_links"], 1)
        self.assertIsNone(result["content_manifest_sha256"])
        dangling = self.root / "dangling"
        dangling.symlink_to(self.root / "missing")
        self.assertEqual(self.scan(dangling)["status"], "PARTIAL")
        self.assertEqual(self.scan(self.root / "missing")["status"], "ABSENT")

    def test_nested_mount_same_device_refused(self):
        child = self.tree / "mounted"
        self.write(child / "file", b"not read")
        result = s.tree_inventory(self.tree, {child}, s.Budget(), hash_content=True)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["nested_mounts_skipped"], 1)
        self.assertEqual(result["regular"], 0)
        self.assertIsNone(result["content_manifest_sha256"])

    def test_budget_and_special_file_fail_closed(self):
        self.write(self.tree / "file", b"content")
        with mock.patch.object(s, "MAX_HASH_BYTES", 1):
            result = self.scan(hash_content=True)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertIsNone(result["content_manifest_sha256"])
        with mock.patch.object(s, "MAX_ENTRIES", 1):
            self.assertEqual(self.scan()["status"], "PARTIAL")
        os.mkfifo(self.tree / "fifo")
        result = self.scan(hash_content=True)
        self.assertEqual(result["special_entries"], 1)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertIsNone(result["content_manifest_sha256"])

    def test_sdk_scope_and_metadata(self):
        for family, version in (("ndk", native.NDK), ("ndk", "27.2.12479018"),
                                ("platforms", "android-36"), ("platforms", "android-37.2"),
                                ("platforms", "android-35"), ("build-tools", "37.0.0"), ("build-tools", "36.0.0"),
                                ("cmdline-tools", "24.0"), ("cmake", "4.5.1")):
            self.write(self.sdk / family / version / "source.properties", b"Pkg.Revision=1\n")
        self.write(self.sdk / "platform-tools/source.properties", b"Pkg.Revision=37.0.3\n")
        packages, candidates, issues = s.sdk_inventory(self.sdk, s.Budget(), set())
        self.assertEqual(issues, [])
        self.assertEqual(set(candidates), {self.sdk / "ndk/27.2.12479018",
                                           self.sdk / "platforms/android-35"})
        self.assertTrue(all(p["status"] == "OBSERVED" for p in packages))
        self.assertFalse(next(p for p in packages if p["name"] == "android-37.2")["platform_metadata_matches"])
        self.assertTrue(next(p for p in packages if p["name"] == "platform-tools")["revision_matches"])
        (self.sdk / "platforms/android-36/source.properties").unlink()
        (self.sdk / "platforms/android-36").rmdir()
        packages, _, _ = s.sdk_inventory(self.sdk, s.Budget(), set())
        self.assertEqual(next(p for p in packages if p["name"] == "android-36")["status"], "NOT_OBSERVED")
        source = self.sdk / "platform-tools/source.properties"
        self.assertEqual(s.package_metadata(source.parent, {source}, self.sdk.stat().st_dev)["status"], "UNKNOWN")
        source.unlink()
        source.symlink_to(self.write(self.root / "other", b"Pkg.Revision=999"))
        self.assertEqual(s.package_metadata(source.parent, set(), self.sdk.stat().st_dev)["status"], "UNKNOWN")

    def test_preinstalled_ndk_selected_inputs_never_full_pass(self):
        ndk = self.sdk / "ndk" / native.NDK
        meta = b"Pkg.Revision=30.0.16248370\n"
        self.write(ndk / "source.properties", meta)
        with mock.patch.object(native, "NDK_INPUTS", {"source.properties": hashlib.sha256(meta).hexdigest()}):
            result = s.ndk_inventory(self.sdk, set(), s.Budget(), native)
        self.assertTrue(result["pinned_inputs_match"]["source.properties"])
        self.assertTrue(result["tree"]["content_manifest_sha256"])
        self.assertEqual(result["checks"]["NQ01"], "OBSERVED_PIN_MATCH")
        self.assertEqual(result["checks"]["NQ04"], "HOLD_NO_REFERENCE_TREE")
        self.assertEqual(result["qualification"], "HOLD")
        self.assertIsNone(result["archive_tree_manifest"])
        self.assertEqual(set(result["checks"]), {f"NQ{i:02}" for i in range(1,11)})

    def report_fixture(self, *, free=14_000_000_000, drift=False):
        env = {"ARENA_HOSTED_MODE": "synthetic", "GITHUB_REPOSITORY": h.REPOSITORY,
               "GITHUB_REF": h.REF, "GITHUB_WORKFLOW_REF": h.WORKFLOW_REF,
               "GITHUB_WORKFLOW_SHA": "a"*40, "GITHUB_RUN_ID": "123", "ImageOS": "ubuntu24",
               "ImageVersion": "fixture", "ACTIONS_CACHE_MODE": "none"}
        rows = {k: {"path": str(self.sdk if k == "sdk" else self.root / k),
                    "device": 1, "bytes": free, "inodes": 1000, "block_bytes": 4096,
                    "mount_id": "1", "mountpoint": "/", "mount_root": "/"}
                for k in ("workspace", "temp", "sdk", "home", "toolcache")}
        after = {k: dict(v) for k,v in rows.items()}
        if drift:
            after["sdk"]["mount_id"] = "2"
        with mock.patch.object(h, "mounts", return_value=[]), \
                mock.patch.object(h, "resource_rows", return_value=after), \
                mock.patch.object(h, "CANDIDATES", ()), \
                mock.patch.object(s, "tool_paths", return_value={"git": {"status": "OBSERVED_PATH_ONLY"}}):
            return s.synthetic_report(env, "a"*40, rows, h, native)

    def test_report_hs_complete_mapping_without_authorization(self):
        report, ok = self.report_fixture()
        self.assertTrue(ok)
        self.assertEqual(set(report["checks"]), {f"HS{i:02}" for i in range(1,17)})
        self.assertEqual(report["checks"]["HS13"], "HOLD")
        self.assertEqual(report["capacity_profile"], "HOLD")
        self.assertEqual(report["execution"], "HOLD")
        self.assertEqual(report["reclaim_credit"], 0)
        self.assertEqual(set(h.QUALIFIED_PROFILES), {"20261129.29.1"})
        lines = list(s.report_lines(report))
        rebuilt = json.loads("".join(line.split(" ", 2)[2] for line in lines[1:-1]))
        self.assertEqual(rebuilt, report)
        digest = rebuilt.pop("report_sha256")
        self.assertEqual(digest, hashlib.sha256(s.canonical_json(rebuilt)).hexdigest())

    def test_capacity_observation_is_not_admission_and_drift_refused(self):
        report, ok = self.report_fixture(free=16_000_000_000)
        self.assertTrue(ok)
        self.assertEqual(report["checks"]["HS13"], "OBSERVED_SUFFICIENT")
        self.assertEqual(report["execution"], "HOLD")
        report, ok = self.report_fixture(drift=True)
        self.assertFalse(ok)
        self.assertEqual(report["checks"]["HS16"], "HOLD")
        with mock.patch.object(s, "ndk_inventory", side_effect=AssertionError("must not scan")):
            report, ok = self.report_fixture(free=9_999_999_999)
        self.assertFalse(ok)
        self.assertEqual(report["checks"]["HS07"], "HOLD")
        self.assertEqual(report["ndk"]["checks"]["NQ03"], "HOLD_INITIAL_RESERVE")
        self.assertFalse(report["initial_reserve_ok"])
        self.assertEqual(report["observation_work"], {"entries": 0, "hashed_bytes": 0})


if __name__ == "__main__":
    unittest.main()
