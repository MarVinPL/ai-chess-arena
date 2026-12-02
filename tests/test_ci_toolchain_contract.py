"""Static contracts for the pinned, source-only CI toolchain update."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows"
RUST = "dtolnay/rust-toolchain@df2a88e9fe4098bad09cb42c3dec7187f15861fc"
NODE_WORKFLOWS = {
    "android-worker-apk.yml": 1,
    "browser-e2e.yml": 1,
    "gradle-dependencies-warmup.yml": 2,
    "setup-node-source-cache.yml": 2,
    "worker-android-trusted-release.yml": 1,
    "worker-multiplatform.yml": 2,
}
RUST_WORKFLOWS = {
    "android-worker-apk.yml": 1,
    "gradle-dependencies-warmup.yml": 2,
    "worker-android-trusted-release.yml": 1,
    "worker-multiplatform.yml": 2,
    "worker-rust-tests.yml": 1,
}


class CiToolchainContractTests(unittest.TestCase):
    def test_exact_node_npm_before_work(self):
        for name, count in NODE_WORKFLOWS.items():
            source = (WF / name).read_text()
            with self.subTest(workflow=name):
                self.assertEqual(source.count("node-version: '24.23.0'"), count)
                self.assertEqual(source.count("Install verified npm 12.2.3"), count)
                self.assertEqual(source.count('test "$(npm --version)" = 12.2.3'), count)
                self.assertEqual(source.count('test "$(npx --version)" = 12.2.3'), count)
                self.assertEqual(len(re.findall(r"node-version:\s*", source)), count)

    def test_exact_rust_cargo_and_action_source(self):
        for name, count in RUST_WORKFLOWS.items():
            source = (WF / name).read_text()
            with self.subTest(workflow=name):
                self.assertEqual(source.count(RUST), count)
                self.assertEqual(source.count("toolchain: '1.100.1'"), count)
                self.assertEqual(source.count("Verify active Rust and Cargo"), count)
                self.assertNotIn("rust-toolchain@stable", source)

    def test_release_bootstrap_is_from_trusted_workflow_sha(self):
        source = (WF / "worker-android-trusted-release.yml").read_text()
        build, tail = source.split("\n  build:", 1)[1].split("\n  attest:", 1)
        self.assertIn("scripts/ci_npm_toolchain.cjs; do", build)
        self.assertIn("ref=$GITHUB_SHA", build)
        self.assertIn('node "$RUNNER_TEMP/ci_npm_toolchain.cjs"', build)
        self.assertNotIn("run: node scripts/ci_npm_toolchain.cjs", build)
        self.assertNotIn("ci_npm_toolchain", tail)
        self.assertNotIn("secrets.", build)

    def test_bootstrap_scope_and_integrity(self):
        source = (ROOT / "scripts/ci_npm_toolchain.cjs").read_text()
        self.assertIn("https://registry.npmjs.org/npm/-/npm-12.2.3.tgz", source)
        self.assertIn("crypto.createHash('sha512')", source)
        self.assertIn("redirect: 'error'", source)
        self.assertLess(source.index("verifyArchive(bytes);"), source.index("fs.writeFileSync(archive"))
        for flag in ("'--prefix', prefix", "'--offline'", "'--ignore-scripts'", "'--no-audit'", "'--no-fund'"):
            self.assertIn(flag, source)
        self.assertIn("fs.appendFileSync(githubPath, bin", source)

    def test_gradle_platform_is_not_mislabeled(self):
        apk = (WF / "android-worker-apk.yml").read_text()
        warm = (WF / "gradle-dependencies-warmup.yml").read_text()
        self.assertIn("gradle_dependency_cache_key.py --android-platform 37.0", apk)
        self.assertEqual(warm.count("gradle_dependency_cache_key.py --android-platform 36"), 3)
        self.assertIn("platforms/android-37.0", apk)
        self.assertIn("platforms/android-36", warm)
        self.assertNotIn("restore-keys: arena-gradle-modules", warm + apk)


if __name__ == "__main__":
    unittest.main()
