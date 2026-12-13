"""Synthetic, dependency-free tests of the offline cache contract."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from scripts.cargo_cache_key import fingerprint, NAMESPACE, DOMAINS


def fixture():
    return {
        "action_sha": "d1527c8f67ef9af357290475d4af4b0fab8f12e0",
        "domain": "android-pr", "os": "linux", "arch": "x86_64",
        "rustc": {"version": "1.100.1", "commit": "a" * 40},
        "cargo": {"version": "1.100.1", "commit": "b" * 40},
        "target": "aarch64-linux-android", "profile": "release",
        "lock_sha256": "c" * 64, "config_sha256": "d" * 64,
        "native": {"ndk": "27.2.12479018", "cmake": "3.22.1", "ninja": "1.12.1"},
    }


class CargoCacheKeyTest(unittest.TestCase):
    def test_determinism(self):
        value = fixture()
        self.assertEqual(fingerprint(value), fingerprint(dict(reversed(list(value.items())))))
        self.assertEqual(fingerprint(value), fingerprint(copy.deepcopy(value)))

    def test_format(self):
        result = fingerprint(fixture())
        self.assertRegex(result["fingerprint"], r"^[0-9a-f]{64}$")
        self.assertTrue(result["key"].startswith(NAMESPACE + "-"))
        self.assertEqual(result["key"], result["restore_prefix"] + "exact")

    def test_all_dimensions_isolate_fallback(self):
        base = fixture()
        changes = {
            "action_sha": "e" * 40, "domain": "android-main", "os": "windows",
            "arch": "aarch64", "rustc": {"version": "1.100.2", "commit": "a" * 40},
            "cargo": {"version": "1.100.1", "commit": "f" * 40},
            "target": "x86_64-linux-android", "profile": "dev",
            "lock_sha256": "e" * 64, "config_sha256": "f" * 64,
        }
        baseline = fingerprint(base)
        for field, value in changes.items():
            with self.subTest(field=field):
                changed = fingerprint(dict(base, **{field: value}))
                self.assertNotEqual(baseline["fingerprint"], changed["fingerprint"])
                self.assertFalse(changed["key"].startswith(baseline["restore_prefix"]))
                self.assertFalse(baseline["key"].startswith(changed["restore_prefix"]))
        for tool in base["native"]:
            with self.subTest(tool=tool):
                changed = copy.deepcopy(base)
                changed["native"][tool] = "9.9.9"
                self.assertFalse(fingerprint(changed)["key"].startswith(baseline["restore_prefix"]))

    def test_domains(self):
        results = [fingerprint(dict(fixture(), domain=d)) for d in DOMAINS]
        self.assertEqual(len({r["restore_prefix"] for r in results}), len(DOMAINS))

    def test_missing_fields(self):
        for field in fixture():
            with self.subTest(field=field):
                value = fixture()
                del value[field]
                with self.assertRaises(ValueError):
                    fingerprint(value)

    def test_invalid_fields(self):
        for field, invalid in {
            "action_sha": "v2", "domain": "unknown", "os": [], "arch": "unknown",
            "rustc": {"version": "stable", "commit": "a" * 40},
            "cargo": {"version": "1.2", "commit": "0" * 40},
            "target": "", "profile": "../release", "lock_sha256": "x" * 64,
            "config_sha256": None, "native": [],
        }.items():
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    fingerprint(dict(fixture(), **{field: invalid}))

    def test_native_applicability(self):
        for tool in fixture()["native"]:
            with self.subTest(tool=tool):
                value = fixture()
                value["native"][tool] = None
                with self.assertRaises(ValueError):
                    fingerprint(value)
                del value["native"][tool]
                with self.assertRaises(ValueError):
                    fingerprint(value)
        value = dict(fixture(), target="x86_64-unknown-linux-gnu", domain="rust-tests-pr",
                     native=dict.fromkeys(fixture()["native"]))
        self.assertTrue(fingerprint(value)["key"])

    def test_no_extra_fields(self):
        with self.assertRaises(ValueError):
            fingerprint(dict(fixture(), unexpected="synthetic"))

    def test_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/cargo_cache_key.py"
        for payload, code in [(json.dumps(fixture()), 0), ('{"x":1,"x":2}', 2), ("{}", 2)]:
            with self.subTest(code=code):
                result = subprocess.run([sys.executable, str(script)], input=payload,
                                        text=True, capture_output=True)
                self.assertEqual(result.returncode, code)
                if code == 0:
                    self.assertEqual(json.loads(result.stdout), fingerprint(fixture()))
                else:
                    self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
