from dataclasses import replace
from hashlib import sha256
import unittest

from scripts.worker_build_fingerprint import AndroidBuildInputs, fingerprint_android_pr
from scripts.worker_build_provenance import BUILD, BuildIdentity


IDENTITY = BuildIdentity("MarVinPL/ai-chess-arena", 12, 34, 2, 56, "a" * 40)


def digest(value):
    return sha256(value.encode()).hexdigest()


def inputs():
    return AndroidBuildInputs(
        IDENTITY.checkout_sha, "b" * 40, "pl.arena.worker", 1005, "1.2.3",
        "arm64-v8a", "debug",
        {key: digest(key) for key in (
            "action_sources", "build_environment", "generated_project", "gitlink_contents",
            "gradle_cache_key", "manifest", "resolved_dependencies",
        )},
        {key: digest(key) for key in (
            "android_build_tools", "android_cmdline_tools", "android_platform",
            "android_platform_tools", "cargo", "gradle", "jdk", "ndk", "node", "npm",
            "rustc", "tauri_cli",
        )},
    )


class WorkerBuildFingerprintTests(unittest.TestCase):
    def test_equal_effective_inputs_across_commits(self):
        first = inputs()
        second = replace(first, checkout_sha="c" * 40,
                         materials=dict(reversed(list(first.materials.items()))))
        result = fingerprint_android_pr(IDENTITY, first)
        self.assertRegex(result, r"^android-pr-v1:[0-9a-f]{64}$")
        self.assertEqual(result, fingerprint_android_pr(
            replace(IDENTITY, checkout_sha=second.checkout_sha), second,
        ))

    def test_changed_materials_and_toolchains_change_fingerprint(self):
        original = inputs()
        baseline = fingerprint_android_pr(IDENTITY, original)
        for group in ("materials", "toolchains"):
            values = getattr(original, group)
            for key in values:
                with self.subTest(group=group, key=key):
                    changed = replace(original, **{group: {**values, key: digest("changed")}})
                    result = fingerprint_android_pr(IDENTITY, changed)
                    self.assertNotEqual(result, BUILD)
                    self.assertNotEqual(result, baseline)

    def test_source_and_effective_package_changes_change_fingerprint(self):
        original = inputs()
        baseline = fingerprint_android_pr(IDENTITY, original)
        for change in (
            {"source_tree": "d" * 40}, {"package_id": "pl.arena.other"},
            {"version_code": 1006}, {"version_name": "1.2.4"},
        ):
            with self.subTest(change=change):
                result = fingerprint_android_pr(IDENTITY, replace(original, **change))
                self.assertNotEqual(result, BUILD)
                self.assertNotEqual(result, baseline)

    def test_missing_unknown_and_foreign_inputs_require_build(self):
        original = inputs()
        self.assertEqual(fingerprint_android_pr(BUILD, original), BUILD)
        self.assertEqual(fingerprint_android_pr(IDENTITY, None), BUILD)
        for change in (
            {"checkout_sha": "d" * 40}, {"abi": "x86_64"}, {"mode": "release"},
            {"version_code": True}, {"version_name": "unknown"}, {"source_tree": "0" * 40},
            {"materials": {"gradle_cache_key": digest("cache hit")}},
            {"materials": {**original.materials, "unexpected": digest("new input")}},
            {"toolchains": {**original.toolchains, "node": "22"}},
        ):
            with self.subTest(change=change):
                self.assertEqual(fingerprint_android_pr(IDENTITY, replace(original, **change)), BUILD)
