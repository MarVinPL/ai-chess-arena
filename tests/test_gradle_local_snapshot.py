"""Small synthetic trees; no Gradle, network or remote cache."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("snapshot", ROOT / "scripts/gradle_local_snapshot.py")
snapshot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshot)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cold, self.warm = self.root / "cold", self.root / "warm"
        self.cold.mkdir()
        self.warm.mkdir()
        data = b"fixture"
        self.artifact = self.cold / "caches/modules-2/files-2.1/org.example/lib/1" / hashlib.sha1(data).hexdigest() / "lib.jar"
        self.artifact.parent.mkdir(parents=True)
        self.artifact.write_bytes(data)
        self.wrapper = self.cold / "wrapper/dists/gradle-bin/hash"
        self.wrapper.mkdir(parents=True)
        (self.wrapper / "gradle.zip.ok").touch()
        (self.wrapper / "gradle").write_bytes(b"wrapper")

    def test_exact_transfer_and_scope(self):
        (self.cold / "secret").write_text("not copied")
        (self.wrapper / "gradle.zip.lck").touch()
        (self.artifact.parent / "gc.properties").touch()
        result = snapshot.transfer(self.cold, self.warm)
        self.assertEqual(result, snapshot.inventory(self.warm))
        self.assertEqual(result["bytes"], 14)
        self.assertFalse((self.warm / "secret").exists())
        self.assertFalse((self.warm / "wrapper/dists/gradle-bin/hash/gradle.zip.lck").exists())

    def test_tampered_artifact(self):
        self.artifact.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            snapshot.transfer(self.cold, self.warm)

    def test_limit_counts_logical_bytes(self):
        with patch.object(snapshot, "BUDGET", 13):
            with self.assertRaises(ValueError):
                snapshot.transfer(self.cold, self.warm)
        self.assertEqual(list(self.warm.iterdir()), [])

    def test_combined_two_copy_budget(self):
        with patch.object(snapshot, "BUDGET", 27):
            with self.assertRaisesRegex(ValueError, "combined"):
                snapshot.transfer(self.cold, self.warm)
        self.assertEqual(list(self.warm.iterdir()), [])

    def test_symlink_refused(self):
        (self.wrapper / "link").symlink_to(self.artifact)
        with self.assertRaises(ValueError):
            snapshot.transfer(self.cold, self.warm)

    def test_hardlink_refused(self):
        (self.wrapper / "link").hardlink_to(self.artifact)
        with self.assertRaises(ValueError):
            snapshot.transfer(self.cold, self.warm)

    def test_nonempty_and_same_home_refused(self):
        (self.warm / "foreign").touch()
        for target in (self.cold, self.warm):
            with self.subTest(target=target), self.assertRaises(ValueError):
                snapshot.transfer(self.cold, target)

    def test_missing_wrapper(self):
        (self.wrapper / "gradle.zip.ok").unlink()
        with self.assertRaises(ValueError):
            snapshot.inventory(self.cold)

    def test_metadata_tamper_detected(self):
        original = snapshot.transfer(self.cold, self.warm)
        (self.warm / "wrapper/dists/gradle-bin/hash/gradle").write_bytes(b"tamper!")
        self.assertNotEqual(snapshot.inventory(self.warm), original)


class WorkflowTests(unittest.TestCase):
    def test_local_job_no_remote_cache(self):
        source = (ROOT / ".github/workflows/gradle-dependencies-warmup.yml").read_text()
        normal, local = source.split("\n  local-cold-warm:", 1)
        self.assertIn("!inputs.local_cold_warm", normal)
        self.assertIn("!inputs.controlled_cold_warm", local)
        self.assertIn("cache-mode: none", local)
        self.assertIn("uses: ./.github/actions/gradle-local-cache-gate", local)
        self.assertIn("phase: verify", local)
        self.assertIn("phase: build", local)
        self.assertNotIn("ACTIONS_CACHE_MODE: none", local)
        self.assertIn("runs-on: ubuntu-24.04", local)
        self.assertIn("package-manager-cache: false", local)
        self.assertIn("cache-jdk: false", local)
        self.assertIn("contents: read", local)
        for forbidden in ("actions/cache@", "actions/cache/", "upload-artifact", "download-artifact",
                          "swatinem/rust-cache", "secrets.", "actions: write", "self-hosted", "gh release"):
            self.assertNotIn(forbidden, local)
        self.assertIn("local_synthetic_only:", normal)
        self.assertIn("if: ${{ !inputs.local_synthetic_only }}", local)

    def test_independent_homes_and_offline(self):
        s = (ROOT / "scripts/gradle_local_cold_warm.sh").read_text()
        for marker in ('git -C "$root" worktree add --detach', 'export GRADLE_USER_HOME="$cold"',
                       'export GRADLE_USER_HOME="$warm"', 'test "$cold_key" = "$warm_key"',
                       'gradle.startParameter.offline = true', 'gradle.startParameter.rerunTasks = true',
                       'test ! -e "$apk"', 'ARENA_LOCAL_GRADLE_OFFLINE_ENFORCED=true',
                       'gradle_local_verify_apk.sh'):
            self.assertIn(marker, s)
        self.assertNotIn("actions/cache", s)


if __name__ == "__main__":
    unittest.main()
