"""Static contracts for the pinned, source-only CI toolchain update."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows"
RUST = "rustup toolchain install 1.100.1 --profile minimal --no-self-update"
NODE_WORKFLOWS = {
    "android-worker-apk.yml": 1,
    "browser-e2e-v2.yml": 1,
    "gradle-dependencies-warmup.yml": 3,
    "setup-node-source-cache.yml": 3,
    "worker-android-trusted-release.yml": 1,
    "worker-multiplatform.yml": 2,
}
RUST_WORKFLOWS = {
    "android-worker-apk.yml": 1,
    "gradle-dependencies-warmup.yml": 3,
    "worker-android-trusted-release.yml": 1,
    "worker-multiplatform.yml": 2,
    "worker-rust-tests.yml": 1,
    "setup-node-source-cache.yml": 1,
}


class CiToolchainContractTests(unittest.TestCase):
    def test_exact_node_npm_before_work(self):
        for name, count in NODE_WORKFLOWS.items():
            source = (WF / name).read_text()
            with self.subTest(workflow=name):
                self.assertEqual(source.count("node-version: '26.15.1'"), count)
                self.assertEqual(source.count("Install verified npm 12.2.3"), count)
                self.assertEqual(source.count('test "$(npm --version)" = 12.2.3'), count)
                self.assertEqual(source.count('test "$(npx --version)" = 12.2.3'), count)
                self.assertEqual(len(re.findall(r"node-version:\s*", source)), count)

    def test_exact_temurin_archive_and_guard(self):
        for name, count in (("android-worker-apk.yml", 1),
                            ("gradle-dependencies-warmup.yml", 3),
                            ("gradle-wrapper-warmup.yml", 1),
                            ("worker-android-trusted-release.yml", 3)):
            source = (WF / name).read_text()
            with self.subTest(workflow=name):
                self.assertEqual(source.count("java-version: '27.0.1.1+4'"), count)
                self.assertEqual(source.count("distribution: jdkfile"), count)
                self.assertEqual(source.count("force-download: true"), count)
                self.assertEqual(source.count("cache-jdk: false"), count)
                self.assertEqual(source.count("005e57ee860978acfeeff1be2b30f770664fe2b941e9b803c61c76992086d107"), count)
                self.assertEqual(source.count("Verify selected Temurin runtime and remove archive"), count)
                self.assertNotIn("java-version: '21'", source)
                for block in source.split("      - name: Fetch and verify exact Temurin JDK archive")[1:]:
                    self.assertLess(block.index("sha256sum --check -"), block.index("distribution: jdkfile"))
                    self.assertLess(block.index("distribution: jdkfile"), block.index("Verify selected Temurin runtime"))
                if name == "worker-android-trusted-release.yml":
                    self.assertEqual(source.count("uses: actions/setup-java@d1374f8ac74474200d16ef8ecee22c7ae7a51880"), 3)
                    self.assertNotIn("uses: actions/setup-java@v5", source)
        warm = (WF / "gradle-dependencies-warmup.yml").read_text()
        local = warm.rsplit("      - name: Fetch and verify exact Temurin JDK archive", 1)[1]
        local = local.split("      - name: Recheck hosted disk reserve", 1)[0]
        self.assertEqual(local.count("if: ${{ inputs.hosted_mode != 'synthetic' }}"), 3)

    def test_exact_rust_cargo_and_action_source(self):
        for name, count in RUST_WORKFLOWS.items():
            source = (WF / name).read_text()
            with self.subTest(workflow=name):
                self.assertEqual(source.count(RUST), count)
                self.assertEqual(source.count("RUSTUP_TOOLCHAIN=1.100.1"), count)
                self.assertEqual(source.count("Verify active Rust and Cargo"), count)
                self.assertNotIn("dtolnay/rust-toolchain@", source)

    def test_release_bootstrap_is_from_trusted_workflow_sha(self):
        source = (WF / "worker-android-trusted-release.yml").read_text()
        build, tail = source.split("\n  build:", 1)[1].split("\n  attest:", 1)
        self.assertIn("scripts/ci_npm_toolchain.cjs scripts/ci_npm_cache_key.cjs; do", build)
        self.assertIn('node "$RUNNER_TEMP/ci_npm_cache_key.cjs"', build)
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
        self.assertIn("gradle_dependency_cache_key.py --android-platform 37.2", apk)
        self.assertEqual(warm.count("gradle_dependency_cache_key.py --android-platform 37.2"), 3)
        self.assertIn("platforms/android-37.2", apk)
        self.assertIn("platforms/android-37.2", warm)
        self.assertNotIn("Fetch pinned Worker fixture", warm)
        self.assertEqual(warm.count('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"'), 2)
        for step in ("android/inject_package_installer.py", "android/force_extracted_native_libs.py", "android/build_embedded_llama.sh"):
            self.assertEqual(warm.count(step), 2)
        self.assertNotIn("restore-keys: arena-gradle-modules", warm)


    def test_gradle_request_measurement_precedes_mandatory_compile(self):
        apk = (WF / "android-worker-apk.yml").read_text()
        steps = re.split(r"(?m)^      - ", apk)[1:]
        markers = (
            "name: Initialize Android Worker",
            "name: Build and bundle pinned embedded llama.cpp for ARM64",
            "name: Fingerprint generated Gradle dependency inputs",
            "id: modules-cache",
            "name: Install branded Android pawn launcher resources",
            "name: Measure generated inputs for build evidence",
            "name: Compile Android Worker",
            "name: Verify signature and SHA-256",
        )
        positions = []
        for marker in markers:
            matching = [i for i, step in enumerate(steps) if marker in step]
            self.assertEqual(len(matching), 1, marker)
            positions.append(matching[0])
        self.assertEqual(positions, sorted(set(positions)))
        producer, restore, measurement, compile_step = (
            steps[positions[i]] for i in (2, 3, 5, 6)
        )
        self.assertIn("id: modules", producer)
        self.assertIn("gradle_dependency_cache_key.py --android-platform 37.2", producer)
        self.assertIn("path: ~/.gradle/caches/modules-2", restore)
        self.assertIn("key: ${{ steps.modules.outputs.key }}", restore)
        self.assertIn(
            "restore-keys: arena-gradle-modules-v2-${{ runner.os }}-${{ runner.arch }}-539db62dc9d6da7ffd8946e06402c4d7834abc4e92fca1325106b2cd9a701148",
            restore,
        )
        self.assertIn("GRADLE_KEY: ${{ steps.modules.outputs.key }}", measurement)
        self.assertIn('python3 -m scripts.worker_build_measurements "$GRADLE_KEY"', measurement)
        self.assertIn("tauri android build --apk --target aarch64 --ci --debug", compile_step)
        self.assertNotRegex(compile_step, r"(?m)^        (?:if|continue-on-error):")

    def test_toolchain_only_isolated(self):
        source = (WF / "setup-node-source-cache.yml").read_text()
        normal, light = source.split("\n  toolchain-only:", 1)
        self.assertEqual(normal.count("(github.event_name != 'workflow_dispatch' || !inputs.toolchain_only) && !("), 2)
        self.assertIn("(github.event_name == 'workflow_dispatch' && inputs.toolchain_only) && !(", light)
        self.assertIn("os: [ubuntu-24.04, windows-2022]", light)
        self.assertIn('test "$EXPECTED_SHA" = "$GITHUB_SHA"', light)
        self.assertIn('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"', light)
        self.assertIn("package-manager-cache: false", light)
        self.assertIn("persist-credentials: false", light)
        for forbidden in ("actions/cache", "upload-artifact", "tauri android", "cargo build", "cargo test", "self-hosted", "npm ci", "secrets."):
            self.assertNotIn(forbidden, light)

    def test_npm_cache_exact_scope(self):
        for name in ("android-worker-apk.yml", "gradle-dependencies-warmup.yml",
                     "setup-node-source-cache.yml", "worker-multiplatform.yml",
                     "worker-android-trusted-release.yml"):
            source = (WF / name).read_text()
            self.assertNotIn("cache: npm", source)
            self.assertIn("steps.npm-cache-key.outputs.key", source)
            self.assertNotIn("restore-keys: arena-npm", source)
        apk = (WF / "android-worker-apk.yml").read_text()
        self.assertNotIn("Save versioned npm dependency cache", apk)


if __name__ == "__main__":
    unittest.main()
