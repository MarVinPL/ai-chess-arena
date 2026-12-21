"""Offline resource contracts, no deletion, setup, network or real build."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from scripts import hosted_disk_admission as h


class HostedDiskTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.env = {
            "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "ACTIONS_CACHE_MODE": "none",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_REPOSITORY": h.REPOSITORY, "GITHUB_REF": h.REF,
            "GITHUB_WORKFLOW_REF": h.WORKFLOW_REF, "GITHUB_WORKFLOW_SHA": self.sha,
            "EXPECTED_SHA": self.sha, "GITHUB_SHA": self.sha,
            "GITHUB_RUN_ID": "123", "ImageOS": "ubuntu24", "ImageVersion": "fixture",
            "ARENA_HOSTED_MODE": "synthetic",
        }

    def rows(self, free, separate=False):
        return {r: {"device": i if separate else 1, "bytes": free, "inodes": 100}
                for i, r in enumerate(("workspace", "temp", "sdk", "home", "toolcache"), 1)}

    def test_identity_fail_closed(self):
        h.verify_context(self.env, self.sha, "x86_64")
        for key in self.env:
            for replacement in ("", "wrong/identity"):
                with self.subTest(key=key, replacement=replacement):
                    with self.assertRaises(ValueError):
                        h.verify_context(dict(self.env, **{key: replacement}), self.sha, "x86_64")
        with self.assertRaises(ValueError):
            h.verify_context(self.env, self.sha, "aarch64")
        with self.assertRaises(ValueError):
            h.verify_context(self.env, "b" * 40, "x86_64")

    def test_exact_reserve_and_bootstrap(self):
        self.assertEqual((h.RESERVE, h.BOOTSTRAP, h.SNAPSHOT),
                         (10_000_000_000, 16_000_000_000, 1_000_000_000))
        h.admit(self.rows(h.RESERVE))
        with self.assertRaises(ValueError):
            h.admit(self.rows(h.RESERVE-1))
        h.admit(self.rows(h.BOOTSTRAP), bootstrap=True)
        with self.assertRaises(ValueError):
            h.admit(self.rows(h.BOOTSTRAP-1), bootstrap=True)

    def test_same_device_not_double_counted(self):
        bounds = {"workspace": (3_000_000_000, 30), "temp": (4_000_000_000, 20)}
        with self.assertRaises(ValueError):
            h.admit(self.rows(16_000_000_000), bounds)
        self.assertEqual(len(h.admit(self.rows(17_000_000_000), bounds)), 1)
        self.assertEqual(len(h.admit(self.rows(14_000_000_000, separate=True), bounds)), 5)

    def test_minimum_across_mounts_and_inodes(self):
        rows = self.rows(h.BOOTSTRAP)
        rows["temp"]["bytes"] = h.RESERVE-1
        with self.assertRaises(ValueError):
            h.admit(rows)
        rows = self.rows(h.BOOTSTRAP)
        with self.assertRaises(ValueError):
            h.admit(rows, {"temp": (1, 50), "home": (1, 50)})
        with self.assertRaises(ValueError):
            h.admit(rows, {"unknown": (0, 0)})
        for bad in ((-1, 1), (1, -1), (True, 1)):
            with self.assertRaises(ValueError):
                h.admit(rows, {"temp": bad})

    def test_no_profile_or_synthetic_allocation(self):
        for mode in h.MODES:
            with self.assertRaises(ValueError):
                h.profile_bounds(dict(self.env, ARENA_HOSTED_MODE=mode), "setup")

    def test_only_owner_approved_staging_profile(self):
        # #631: one exact image, staging phases only; other modes stay HOLD.
        self.assertEqual(h.QUALIFIED_PROFILES, {"20261129.29.1": {
            "setup": {"sdk": (6_000_000_000, 65_000)},
            "bootstrap": {"sdk": (6_000_000_000, 65_000)}}})
        env = dict(self.env, ImageVersion="20261129.29.1")
        for mode in ("configure", "cold-warm"):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                h.profile_bounds(dict(env, ARENA_HOSTED_MODE=mode), "setup")
        with self.assertRaisesRegex(ValueError, "no approved image"):
            h.profile_bounds(dict(env, ImageVersion="20261206.1.1",
                                  ARENA_HOSTED_MODE="configure"), "setup")
        with self.assertRaisesRegex(ValueError, "synthetic"):
            h.profile_bounds(dict(env, ARENA_HOSTED_MODE="synthetic"), "setup")
        with mock.patch.object(h, "QUALIFIED_PROFILES", {"fixture": {"setup": {"temp": (1, 1)}}}):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                h.profile_bounds(dict(self.env, ARENA_HOSTED_MODE="cold-warm"), "setup")

    def test_plan_never_credits_or_deletes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            other = root / "candidate"
            other.mkdir()
            marker = other / "marker"
            marker.write_text("unchanged")
            link = root / "link"
            link.symlink_to(other, target_is_directory=True)
            with mock.patch.object(h, "CANDIDATES", (str(other), str(link), str(root))):
                rows = {"workspace": {"path": str(root)}}
                plan = h.candidate_plan(self.env, rows)
            self.assertEqual([x["reclaim_credit"] for x in plan], [0, 0, 0])
            self.assertTrue(all(x["decision"] == "HOLD" for x in plan))
            self.assertEqual(marker.read_text(), "unchanged")
            with self.assertRaises(ValueError):
                h.safe_directory(link)

    def test_snapshot_logical_and_physical_budget(self):
        import sys
        sys.path.insert(0, str(Path(h.__file__).parent))
        import gradle_local_snapshot as snapshot
        with tempfile.TemporaryDirectory() as td:
            warm = Path(td)
            v = mock.Mock(f_frsize=4096, f_bavail=4_000_000, f_favail=100)
            with mock.patch.object(h.os, "statvfs", return_value=v):
                with mock.patch.object(snapshot, "inventory", return_value={
                    "bytes": 500_000_001, "files": {}}):
                    with self.assertRaisesRegex(ValueError, "combined"):
                        h.snapshot_bound(warm, warm)
                with mock.patch.object(snapshot, "inventory", return_value={
                    "bytes": 1, "files": {"a/b": {"size": 1}}}):
                    self.assertEqual(h.snapshot_bound(warm, warm)["logical_bytes"], 2)
                    v.f_bavail = 1
                    with self.assertRaisesRegex(ValueError, "disk"):
                        h.snapshot_bound(warm, warm)


if __name__ == "__main__":
    unittest.main()
