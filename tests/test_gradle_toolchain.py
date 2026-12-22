"""Offline regression fixtures for GradleToolchainV1; never run Gradle."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from scripts import gradle_toolchain as gt

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows"


class ToolchainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pin = self.root / "pin.properties"
        self.pin.write_bytes(gt.PIN_BYTES)
        self.worker = self.root / "worker"
        self.android = self.worker / "src-tauri/gen/android"
        self.android.mkdir(parents=True)
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(ROOT / "remote_worker_gui" / name, self.worker / name)
        self.original = {
            gt.PROPERTIES: b"old wrapper properties\n",
            "gradle/wrapper/gradle-wrapper.jar": b"old jar",
            "gradlew": b"old unix launcher",
            "gradlew.bat": b"old windows launcher",
            "build.gradle.kts": b'classpath("com.android.tools.build:gradle:9.5.2")\n',
            "buildSrc/build.gradle.kts": b'implementation("com.android.tools.build:gradle:9.5.2")\n',
        }
        self.flags = b"android.builtInKotlin=false\nandroid.newDsl=false\n"
        self.target_wrapper = {
            "gradle-wrapper.jar": b"verified new jar",
            "gradlew": b"verified new unix launcher",
            "gradlew.bat": b"verified new windows launcher",
        }
        source_hashes = {k: gt.digest(v) for k, v in self.original.items()
                         if k not in gt.AGP_FILES}
        agp_hashes = {k: (gt.digest(self.original[k]),
                         gt.digest(self.migrated(k)))
                      for k in gt.AGP_FILES}
        wrapper_files = {k: (path, gt.digest(self.target_wrapper[k]))
                         for k, (path, _) in gt.WRAPPER_FILES.items()}
        for name, value in (("SOURCE_HASHES", source_hashes), ("AGP_FILES", agp_hashes),
                            ("WRAPPER_FILES", wrapper_files), ("FLAGS_SHA256", gt.digest(self.flags))):
            patch = mock.patch.object(gt, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.regenerate(self.android)
        self.stage = self.root / "stage"
        self.stage.mkdir()
        (self.stage / "gradle-wrapper.properties").write_bytes(gt.PIN_BYTES)
        for name, data in self.target_wrapper.items():
            (self.stage / name).write_bytes(data)

    def migrated(self, name):
        data = self.original[name].replace(b":9.5.2", b":9.5.3")
        return data + gt.BUILD_SRC_TARGET if name == gt.BUILD_SRC else data

    def regenerate(self, android):
        for name, data in self.original.items():
            p = android / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        (android / "gradlew").chmod(0o755)
        (android / "gradle.properties").write_bytes(self.flags)
        (android / "app").mkdir(exist_ok=True)
        (android / "app/AndroidManifest.xml").write_bytes(b"untouched")
        (android / gt.APP_GRADLE).write_bytes(
            b'android {\n' + gt.APP_SDK_OLD +
            b'    namespace = "pl.marvin.aichessarena.worker"\n'
            b'    defaultConfig {\n'
            b'        applicationId = "pl.marvin.aichessarena.worker"\n'
            b'        minSdk = 24\n        targetSdk = 37\n'
            b'    }\n}\n')


    def snapshot(self):
        return {p.relative_to(self.android).as_posix(): (p.read_bytes(), p.stat().st_mode)
                for p in self.android.rglob("*") if p.is_file()}

    def prepare(self):
        gt.prepare(self.worker, self.pin, self.stage)

    def test_exact_repository_pin(self):
        self.assertEqual((ROOT / ".github/gradle-cache/gradle-wrapper.properties").read_bytes(),
                         gt.PIN_BYTES)

    def test_two_regenerations_and_idempotence_offline(self):
        with mock.patch.object(gt, "fetch_wrapper", side_effect=AssertionError("network denied")):
            self.prepare()
            gt.verify(self.worker, self.pin)
            first = self.snapshot()
            self.assertEqual(first["gradle.properties"][0], self.flags)
            self.assertEqual(first["app/AndroidManifest.xml"][0], b"untouched")
            self.assertEqual(first[gt.PROPERTIES][0], gt.PIN_BYTES)
            self.assertIn(gt.APP_SDK_NEW, first[gt.APP_GRADLE][0])
            self.assertIn(b"minSdk = 24", first[gt.APP_GRADLE][0])
            self.assertIn(b"targetSdk = 37", first[gt.APP_GRADLE][0])

            self.assertEqual(first["gradlew"][1] & 0o777, 0o755)
            for name in gt.AGP_FILES:
                self.assertEqual(first[name][0], self.migrated(name))
            with mock.patch.object(gt, "replace_file", side_effect=AssertionError("unexpected write")):
                self.prepare()
            self.regenerate(self.android)
            self.prepare()
            self.assertEqual(self.snapshot(), first)

    def test_sdk_transform_preserves_other_app_changes(self):
        p = self.android / gt.APP_GRADLE
        original = p.read_bytes().replace(b"android {\n",
            b"android {\n    packaging {\n        jniLibs.useLegacyPackaging = true\n    }\n")
        p.write_bytes(original)
        self.prepare()
        self.assertEqual(p.read_bytes(), original.replace(gt.APP_SDK_OLD, gt.APP_SDK_NEW))
        p.write_bytes(p.read_bytes() + b"\n// fingerprint-change-test\n")
        gt.verify(self.worker, self.pin)

    def test_unknown_app_sdk_refused_before_any_write(self):
        p = self.android / gt.APP_GRADLE
        for old, new in ((b"compileSdk = 37", b"compileSdk = 36"),
                         (b"targetSdk = 37", b"targetSdk = 38"),
                         (gt.APP_SDK_OLD, gt.APP_SDK_NEW),
                         (gt.APP_SDK_OLD, gt.APP_SDK_OLD * 2)):
            with self.subTest(new=new):
                self.regenerate(self.android)
                p.write_bytes(p.read_bytes().replace(old, new))
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(before, self.snapshot())

    def test_exact_migrated_root_and_flags_pair(self):
        self.prepare()
        root = self.android / "build.gradle.kts"
        flags = self.android / "gradle.properties"
        old_root, old_flags = root.read_bytes(), flags.read_bytes()
        new_root, new_flags = old_root + b"// migrated fixture\n", b"migrated flags\n"
        with mock.patch.object(gt, "MIGRATED_ROOT_SHA256", gt.digest(new_root)), \
                mock.patch.object(gt, "MIGRATED_FLAGS_SHA256", gt.digest(new_flags)):
            root.write_bytes(new_root)
            with self.assertRaises(ValueError):
                gt.verify(self.worker, self.pin)
            flags.write_bytes(new_flags)
            gt.verify(self.worker, self.pin)
            before = self.snapshot()
            self.prepare()
            self.assertEqual(self.snapshot(), before)
            root.write_bytes(old_root)
            with self.assertRaisesRegex(ValueError, "partial Kotlin migration"):
                gt.verify(self.worker, self.pin)
            flags.write_bytes(old_flags)
            gt.verify(self.worker, self.pin)

    def test_verify_refuses_unprepared(self):
        with self.assertRaisesRegex(ValueError, "not prepared"):
            gt.verify(self.worker, self.pin)

    def test_unknown_or_mixed_input_does_not_write(self):
        for name, data in (
            ("build.gradle.kts", self.original["build.gradle.kts"] * 2),
            ("buildSrc/build.gradle.kts", b"unrecognized"),
            ("gradle.properties", b"android.builtInKotlin=true"),
            (gt.PROPERTIES, gt.PIN_BYTES),
            ("gradle/wrapper/gradle-wrapper.jar", b"untrusted bytes"),
        ):
            with self.subTest(name=name):
                self.regenerate(self.android)
                (self.android / name).write_bytes(data)
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(self.snapshot(), before)

    def test_bad_stage_or_pin_does_not_write(self):
        before = self.snapshot()
        for name in ("gradle-wrapper.jar", "gradlew", "gradlew.bat", "gradle-wrapper.properties"):
            with self.subTest(name=name):
                p = self.stage / name
                original = p.read_bytes()
                p.write_bytes(b"wrong")
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(self.snapshot(), before)
                p.write_bytes(original)
        self.pin.write_bytes(gt.PIN_BYTES + b"\n")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.snapshot(), before)

    def test_source_lock_must_match_exact_qualified_cli(self):
        path = self.worker / "package-lock.json"
        original = path.read_bytes()
        before = self.snapshot()
        for field, value in (("version", "2.12.6"), ("integrity", "sha512-wrong"),
                             ("resolved", "https://example.invalid/cli.tgz")):
            with self.subTest(field=field):
                lock = json.loads(original)
                lock["packages"]["node_modules/@tauri-apps/cli-linux-x64-gnu"][field] = value
                path.write_text(json.dumps(lock))
                with self.assertRaisesRegex(ValueError, "unqualified CLI package"):
                    self.prepare()
                self.assertEqual(self.snapshot(), before)

    def test_symlink_and_hardlink_rejected(self):
        p = self.android / "build.gradle.kts"
        original = p.read_bytes()
        other = self.root / "other"
        other.write_bytes(original)
        p.unlink()
        p.symlink_to(other)
        with self.assertRaisesRegex(ValueError, "linked toolchain path"):
            self.prepare()
        self.assertEqual(other.read_bytes(), original)
        p.unlink()
        import os
        os.link(other, p)
        with self.assertRaisesRegex(ValueError, "unsafe toolchain file"):
            self.prepare()
        self.assertEqual(other.read_bytes(), original)

    def test_nonexecutable_launcher_refused(self):
        (self.android / "gradlew").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "non-executable"):
            self.prepare()

    def test_stage_once_and_verified_download(self):
        directory = self.root / "fresh"
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"corrupt"
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(gt.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                gt.stage(self.pin, directory)
        self.assertFalse(directory.exists())
        source = {path: self.target_wrapper[name] for name, (path, _) in gt.WRAPPER_FILES.items()}
        with mock.patch.object(gt, "fetch_wrapper", side_effect=lambda path, sha: source[path]) as fetch:
            gt.stage(self.pin, directory)
            self.assertEqual(fetch.call_count, 3)
            self.assertEqual(gt.staged_files(self.pin, directory)[gt.PROPERTIES], gt.PIN_BYTES)
            with self.assertRaisesRegex(ValueError, "fresh"):
                gt.stage(self.pin, directory)
            self.assertEqual(fetch.call_count, 3)

    def test_resolved_archive_check_diagnostic_only(self):
        home = self.root / "home"
        cache = home / "caches/modules-2/files-2.1"
        data = b"publisher agp jar"
        path = cache / "com.android.tools.build/gradle" / gt.AGP / "digest" / f"gradle-{gt.AGP}.jar"
        path.parent.mkdir(parents=True)
        (cache / "org.jetbrains.kotlin/kotlin-gradle-plugin/2.2.10").mkdir(parents=True)
        with mock.patch.object(gt, "AGP_JAR_SHA256", hashlib.sha256(data).hexdigest()):
            with self.assertRaisesRegex(ValueError, "missing resolved"):
                gt.verify_resolved(home)
            path.write_bytes(data)
            gt.verify_resolved(home)
            path.write_bytes(b"corrupted")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                gt.verify_resolved(home)


class WorkflowTests(unittest.TestCase):
    def test_active_init_paths(self):
        for name, count in (("android-worker-apk.yml", 1), ("gradle-dependencies-warmup.yml", 2),
                            ("worker-android-trusted-release.yml", 1)):
            source = (WF / name).read_text()
            with self.subTest(workflow=name):
                lines = source.splitlines()
                positions = [i for i, line in enumerate(lines) if
                             "npx tauri android init --ci --skip-targets-install" in line]
                self.assertEqual(len(positions), count)
                for i in positions:
                    self.assertIn("gradle_toolchain.py", lines[i-1])
                    self.assertIn(" stage ", lines[i-1])
                    self.assertIn(" prepare --worker . ", lines[i+1])
                self.assertEqual(source.count(" verify-resolved --worker . "), 1 if count == 1 else 3)

    def test_fingerprint_after_verified_transform(self):
        for name, count in (("android-worker-apk.yml", 1), ("gradle-dependencies-warmup.yml", 3)):
            lines = (WF / name).read_text().splitlines()
            positions = [i for i, line in enumerate(lines) if
                         "python3 scripts/gradle_dependency_cache_key.py --android-platform 37.2" in line]
            self.assertEqual(len(positions), count)
            for i in positions:
                self.assertIn("gradle_toolchain.py verify", lines[i-1])
        self.assertIn("v[23]", (ROOT / "scripts/worker_build_measurements.py").read_text())

    def test_trusted_release_policy_is_from_workflow_sha(self):
        source = (WF / "worker-android-trusted-release.yml").read_text()
        build, tail = source.split("\n  build:", 1)[1].split("\n  attest:", 1)
        self.assertIn("for file in scripts/gradle_toolchain.py scripts/tauri_android_module.py scripts/native_android_toolchain.py scripts/verify_android_native.py .github/gradle-cache/gradle-wrapper.properties; do", build)
        self.assertIn("contents/$file?ref=$GITHUB_SHA", build)
        calls = [line for line in build.splitlines()
                 if 'python3 -I "$RUNNER_TEMP/gradle_toolchain.py"' in line]
        self.assertEqual(len(calls), 6)
        commands = [line.split('gradle_toolchain.py" ', 1)[1].split()[0] for line in calls]
        self.assertEqual(commands, ["stage", "prepare", "verify", "verify-resolved", "verify", "verify"])
        self.assertNotIn("../scripts/gradle_toolchain.py", build)
        self.assertNotIn("gradle_toolchain.py", tail)
        self.assertNotIn("secrets.", build)

    def test_wrapper_warmup_and_local_offline(self):
        warmup = (WF / "gradle-wrapper-warmup.yml").read_text()
        self.assertIn('stage --pin "$pin" --staging "$work/verified"', warmup)
        self.assertIn('version --pin "$pin"', warmup)
        self.assertNotIn("9.6.1", warmup)
        local = (ROOT / "scripts/gradle_local_cold_warm.sh").read_text()
        self.assertEqual(local.count('stage --pin "$pin"'), 1)
        self.assertLess(local.index('stage --pin "$pin"'), local.index("prepare()"))
        self.assertLess(local.index("export CARGO_NET_OFFLINE=true"), local.index("prepare --offline"))
        self.assertNotIn('stage --pin', local.split("export CARGO_NET_OFFLINE=true", 1)[1])
        self.assertNotIn("actions/cache", local)
        self.assertIn('test "$cold_key" = "$warm_key"', local)

    def test_policy_paths_and_historical_guards(self):
        source = (WF / "worker-multiplatform.yml").read_text()
        self.assertEqual(source.count("'scripts/gradle_toolchain.py'"), 3)
        self.assertEqual(source.count("'.github/gradle-cache/gradle-wrapper.properties'"), 3)
        self.assertIn("false && needs.detect.outputs.linux", source)
        self.assertNotIn("false && needs.detect.outputs.windows", source)
        self.assertIn("if: needs.detect.outputs.worker_source == 'true' && needs.detect.outputs.windows == 'true'", source)
        self.assertIn("github.event.pull_request.number == 577", source)
        windows = source.split("\n  windows:\n", 1)[1].split("\n  android:\n", 1)[0]
        self.assertIn("needs: detect", windows)
        self.assertNotIn("always()", windows)
        for name in ("worker-android-channels-test2-release.yml",
                     "worker-android-original-key-test-release.yml",
                     "worker-android-pr197-original-key-012-prerelease.yml",
                     "worker-android-pr197-original-key-prerelease.yml"):
            self.assertIn("if: false &&", (WF / name).read_text())


if __name__ == "__main__":
    unittest.main()
