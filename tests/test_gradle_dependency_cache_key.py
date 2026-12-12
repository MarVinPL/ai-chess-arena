"""Regression tests for the Gradle dependency cache fingerprint."""
import os
import json
from pathlib import Path
import contextlib
import importlib.util
import io
from unittest import mock
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/gradle_dependency_cache_key.py"

SPEC = importlib.util.spec_from_file_location("gradle_cache_key", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
TOOLS = {"node": "v26.15.0", "npm": "12.2.3",
         "rustc": "rustc 1.100.1 (fixture 2026-11-25)",
         "cargo": "cargo 1.100.1 (fixture 2026-11-05)",
         "java": 'openjdk version "27.0.1.1" 2026-11-18\nOpenJDK Runtime Environment Temurin-27.0.1.1+4 (build 27.0.1.1+4)'}


class GradleDependencyCacheKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.inputs = (
            "remote_worker_gui/src-tauri/gen/android/app/build.gradle.kts",
            "remote_worker_gui/src-tauri/gen/android/settings.gradle.kts",
            "remote_worker_gui/src-tauri/gen/android/gradle.properties",
            "remote_worker_gui/src-tauri/gen/android/gradle/gradle-wrapper.properties",
            "remote_worker_gui/src-tauri/gen/android/gradle/libs.versions.toml",
            "remote_worker_gui/src-tauri/gen/android/app/gradle.lockfile",
        )
        for path in self.inputs:
            self.write(path, "fixture\n")
        self.npm_path = "remote_worker_gui/package-lock.json"
        self.cargo_path = "remote_worker_gui/src-tauri/Cargo.lock"
        self.npm = {"packages": {"": {"version": "0.1.0"}, "node_modules/@tauri-apps/cli": {"version": "2.12.6", "integrity": "sha512-fixture"}}}
        self.cargo = """[[package]]
name = "tauri"
version = "2.12.7"
[[package]]
name = "unrelated"
version = "1.0.0"
"""
        self.write(self.npm_path, json.dumps(self.npm))
        self.write(self.cargo_path, self.cargo)

    def write(self, path, content):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    def key(self, runner_os="Linux", arch="X64", toolchain=None):
        output = self.root / "output"
        output.write_text("", encoding="utf-8")
        env = dict(RUNNER_OS=runner_os, RUNNER_ARCH=arch, GITHUB_OUTPUT=str(output))
        if toolchain is None:
            toolchain = dict(TOOLS, android_platform="37.2", platform_revision="2",
                             build_tools="37.0.0", ndk="30.0.16248370")
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", [str(SCRIPT), "--android-platform", "37.2"]), \
                mock.patch.object(MODULE, "observe_toolchain", return_value=toolchain), \
                mock.patch.object(MODULE.isolated, "verify"), \
                mock.patch.object(MODULE, "Path", side_effect=lambda _: self.root), \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            MODULE.main()
        key = stdout.getvalue().strip()
        self.assertEqual(output.read_text().strip(), "key=" + key)
        return key

    def test_observed_toolchain_and_drift(self):
        def observe(values):
            with mock.patch.object(MODULE.subprocess, "check_output",
                                   side_effect=lambda args, **kw: values[args[0]]), \
                    mock.patch.object(MODULE.native, "observe", return_value={"native_tools_sha256": "a" * 64}), \
                    mock.patch.dict(os.environ, {"ANDROID_HOME": str(self.root / "sdk")}):
                return MODULE.observe_toolchain("37.2")
        self.write_sdk_metadata()
        expected = observe(TOOLS)
        self.assertEqual(expected["android_platform"], "37.2")
        self.assertEqual(expected["node"], "v26.15.0")
        for tool, old in (("node", "v24.23.0"), ("node", "v22.23.5"), ("npm", "10.9.9"),
                          ("rustc", "rustc 1.100.0 (fixture)"),
                          ("cargo", "cargo 1.100.0 (fixture)"),
                          ("java", 'openjdk version "17.0.1"'),
                          ("java", 'openjdk version "21.0.13"'),
                          ("java", TOOLS["java"].replace("+4", "+5")),
                          ("java", TOOLS["java"].replace("Temurin", "Other")),
                          ("java", "")):
            with self.subTest(tool=tool), self.assertRaises(SystemExit):
                observe(dict(TOOLS, **{tool: old}))

    def write_sdk_metadata(self):
        for path, revision in {
            "platforms/android-37.2": "2",
            "platforms/android-36": "2",
            "build-tools/37.0.0": "37.0.0",
            "build-tools/36.0.0": "36.0.0",
            "ndk/30.0.16248370": "30.0.16248370",
            "cmdline-tools/24.0": "24.0",
            "platform-tools": "37.0.3",
        }.items():
            self.write("sdk/" + path + "/source.properties", "Pkg.Revision = " + revision + "\n")
        self.write("sdk/platforms/android-37.2/source.properties",
                   "Pkg.Revision=2\nAndroidVersion.ApiLevel=37.2\n"
                   "AndroidVersion.ExtensionLevel=24\nAndroidVersion.PreviewSdkInt=0\n")

    def test_sdk_metadata_drift_refused(self):
        self.write_sdk_metadata()
        self.assertEqual(MODULE.sdk_revisions(self.root / "sdk", "37.2")["platform_revision"], "2")
        for path, text in (
            ("platforms/android-37.2", "Pkg.Revision=2\nAndroidVersion.ApiLevel=37.0\n"),
            ("platforms/android-37.2", "Pkg.Revision=2\nAndroidVersion.ApiLevel=37.2\nAndroidVersion.ExtensionLevel=24\nAndroidVersion.PreviewSdkInt=1\n"),
            ("platform-tools", "Pkg.Revision=37.0.4\n"),
            ("cmdline-tools/24.0", "Pkg.Revision=22.0\n"),
            ("build-tools/37.0.0", "Pkg.Revision=36.0.0\n"),
            ("platforms/android-36", "Pkg.Revision=1\n"),
            ("ndk/30.0.16248370", "Pkg.Revision=28.0\n"),
            ("build-tools/36.0.0", "Pkg.Revision=36.0.0\nPkg.Revision=36.0.0\n"),
        ):
            with self.subTest(path=path):
                self.write_sdk_metadata()
                self.write("sdk/" + path + "/source.properties", text)
                with self.assertRaises(SystemExit):
                    MODULE.sdk_revisions(self.root / "sdk", "37.2")
        self.write_sdk_metadata()
        with self.assertRaises(SystemExit):
            MODULE.sdk_revisions(self.root / "sdk", "37.0")

    def test_toolchain_and_android_platform_invalidate(self):
        tools = dict(TOOLS, android_platform="37.2", platform_revision="2", build_tools="37.0.0", ndk="30.0.16248370")
        key = self.key(toolchain=tools)
        self.assertTrue(key.startswith("arena-gradle-modules-v3-"))
        legacy_tools = dict(tools, node="v24.23.0", ndk="27.2.12479018")
        self.assertNotEqual(key, self.key(toolchain=legacy_tools))
        self.assertEqual(self.key(toolchain=legacy_tools), self.key(toolchain=legacy_tools))

        for field in tools:
            with self.subTest(field=field):
                self.assertNotEqual(key, self.key(toolchain=dict(tools, **{field: tools[field] + "-changed"})))

    def test_stability_and_source_exclusion(self):
        key = self.key()
        self.assertEqual(key, self.key())
        for path in ("remote_worker_gui/src-tauri/src/lib.rs",
                     "remote_worker_gui/public/index.html",
                     "remote_worker_gui/src-tauri/gen/android/.gradle/ignored.gradle",
                     "remote_worker_gui/src-tauri/gen/android/app/build/ignored.gradle"):
            self.write(path, "changed\n")
        self.assertEqual(key, self.key())

    def test_each_dependency_input_changes_key(self):
        key = self.key()
        for path in self.inputs:
            with self.subTest(path=path):
                self.write(path, "changed\n")
                self.assertNotEqual(key, self.key())
                self.write(path, "fixture\n")
                self.assertEqual(key, self.key())

    def test_unrelated_lock_changes_do_not_invalidate(self):
        key = self.key()
        self.npm["packages"][""]["version"] = "0.2.0"
        self.npm["packages"]["node_modules/unrelated"] = {"version": "9.0.0"}
        self.write(self.npm_path, json.dumps(self.npm))
        self.write(self.cargo_path, self.cargo.replace("1.0.0", "1.1.0"))
        self.assertEqual(key, self.key())

    def test_generator_versions_invalidate(self):
        key = self.key()
        self.npm["packages"]["node_modules/@tauri-apps/cli"]["version"] = "2.12.8"
        self.write(self.npm_path, json.dumps(self.npm))
        self.assertNotEqual(key, self.key())
        self.npm["packages"]["node_modules/@tauri-apps/cli"]["version"] = "2.12.6"
        self.write(self.npm_path, json.dumps(self.npm))
        self.assertEqual(key, self.key())
        self.write(self.cargo_path, self.cargo.replace("2.12.7", "2.12.8"))
        self.assertNotEqual(key, self.key())

    def test_buildsrc_and_verification_metadata_invalidate(self):
        key = self.key()
        self.write("remote_worker_gui/src-tauri/gen/android/buildSrc/src/main/kotlin/Plugin.kt", "plugin")
        self.assertNotEqual(key, self.key())
        key = self.key()
        self.write("remote_worker_gui/src-tauri/gen/android/gradle/verification-metadata.xml", "<verification/>")
        self.assertNotEqual(key, self.key())

    def test_platform_separation(self):
        key = self.key()
        self.assertNotEqual(key, self.key("Windows"))
        self.assertNotEqual(key, self.key(arch="ARM64"))

    def test_active_cli_refuses_unprepared_module(self):
        output = self.root / "output"
        output.write_text("")
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}), \
                mock.patch.object(sys, "argv", [str(SCRIPT), "--android-platform", "37.2"]), \
                mock.patch.object(MODULE, "Path", side_effect=lambda _: self.root), \
                mock.patch.object(MODULE, "observe_toolchain") as observe:
            with self.assertRaises((ValueError, OSError)):
                MODULE.main()
            observe.assert_not_called()
        self.assertEqual(output.read_text(), "")

    def test_missing_generated_project_fails(self):
        (self.root / self.inputs[0]).unlink()
        with self.assertRaises(SystemExit):
            self.key()


if __name__ == "__main__":
    unittest.main()
