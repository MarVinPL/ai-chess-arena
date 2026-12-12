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

    def test_realistic_maven_hash_directory_variants(self):
        # Actual cache inventory includes lengths 37, 38, 39 and 40.
        # Deterministic tiny content produces canonical SHA-1 directory names
        # with precisely one, two or three leading zero nibbles.
        fixtures = {}
        for i in range(100_000):
            payload = f"gradle-maven-fixture-{i}".encode()
            digest = hashlib.sha1(payload).hexdigest()
            compact = digest.lstrip("0") or "0"
            if len(compact) in (37, 38, 39):
                fixtures.setdefault(len(compact), (payload, digest, compact))
            if len(fixtures) == 3:
                break
        self.assertEqual(set(fixtures), {37, 38, 39})
        for length, (data, digest, compact) in fixtures.items():
            for kind, name in (("canonical", compact), ("padded", digest)):
                file = (self.cold / "caches/modules-2/files-2.1/org.jetbrains.kotlin"
                        / f"kotlin-compiler-{kind}-{length}" / "2.3.21" / name
                        / "compiler-2.3.21.jar")
                file.parent.mkdir(parents=True)
                file.write_bytes(data)
        before = snapshot.transfer(self.cold, self.warm)
        self.assertEqual(before, snapshot.inventory(self.warm))
        self.assertEqual(len([k for k in before["files"] if "compiler-2.3.21.jar" in k]), 6)

    def test_partial_or_malformed_hash_not_accepted(self):
        digest = hashlib.sha1(b"fixture").hexdigest()
        for bad in (digest[1:], "f"*40, digest.upper(), "g"*40, "0"*41, "0"+digest[2:]):
            with self.subTest(bad=bad):
                wrong = self.artifact.parent.parent / bad
                wrong.mkdir()
                (wrong / "bad.jar").write_bytes(b"fixture")
                with self.assertRaisesRegex(ValueError, "Gradle artifact|Gradle SHA-1"):
                    snapshot.transfer(self.cold, self.warm)
                self.assertEqual(list(self.warm.iterdir()), [])
                (wrong / "bad.jar").unlink()
                wrong.rmdir()

    def test_noncanonical_intermediate_zero_padding_refused(self):
        for i in range(10_000):
            data = f"padding-{i}".encode()
            digest = hashlib.sha1(data).hexdigest()
            if digest.startswith("00") and not digest.startswith("000"):
                break
        else:
            self.fail("missing deterministic hash fixture")
        path = self.artifact.parent.parent / digest[1:] / "bad.jar"
        path.parent.mkdir()
        path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "noncanonical Gradle SHA-1"):
            snapshot.transfer(self.cold, self.warm)

    def test_unexpected_layout_reports_escaped_relative_path(self):
        path = self.cold / "caches/modules-2/files-2.1" / "bad\n::error::entry"
        path.write_bytes(b"invalid")
        with self.assertRaises(ValueError) as err:
            snapshot.transfer(self.cold, self.warm)
        message = str(err.exception)
        self.assertIn("unexpected Gradle artifact layout", message)
        self.assertIn("files-2.1/bad", message)
        self.assertNotIn(str(self.cold), message)
        self.assertNotIn("\n", message)
        self.assertIn(r"\n", message)
        self.assertEqual(list(self.warm.iterdir()), [])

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
        self.assertIn("phase: configure", local)
        self.assertNotIn("ACTIONS_CACHE_MODE: none", local)
        self.assertIn("runs-on: ubuntu-24.04", local)
        self.assertIn("package-manager-cache: false", local)
        self.assertIn("cache-jdk: false", local)
        self.assertIn("contents: read", local)
        for forbidden in ("actions/cache@", "actions/cache/", "upload-artifact", "download-artifact",
                          "swatinem/rust-cache", "secrets.", "actions: write", "self-hosted", "gh release"):
            self.assertNotIn(forbidden, local)
        self.assertIn("local_synthetic_only:", normal)
        self.assertIn("if: ${{ inputs.hosted_mode != 'synthetic' }}", local)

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
