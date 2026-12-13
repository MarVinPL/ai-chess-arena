import unittest
from copy import deepcopy
from scripts.cargo_cache_key import fingerprint


class TestRustCacheB23(unittest.TestCase):
    def setUp(self):
        self.identity = {
            "action_sha": "d1527c8f67ef9af357290475d4af4b0fab8f12e0",
            "domain": "rust-tests-pr",
            "os": "linux", "arch": "x86_64",
            "rustc": {"version": "1.100.1", "commit": "a" * 40},
            "cargo": {"version": "1.100.1", "commit": "b" * 40},
            "target": "x86_64-unknown-linux-gnu", "profile": "test",
            "lock_sha256": "c" * 64, "config_sha256": "d" * 64,
            "native": {"ndk": None, "cmake": None, "ninja": None},
        }

    def test_determinism(self):
        self.assertEqual(fingerprint(self.identity), fingerprint(deepcopy(self.identity)))
        self.assertEqual(fingerprint(self.identity), fingerprint(dict(reversed(list(self.identity.items())))))

    def test_identity_changes(self):
        for field, value in {"profile": "release", "lock_sha256": "e" * 64,
                             "config_sha256": "f" * 64}.items():
            with self.subTest(field=field):
                changed = dict(self.identity, **{field: value})
                self.assertNotEqual(fingerprint(self.identity), fingerprint(changed))

    def test_missing_fields(self):
        for field in self.identity:
            with self.subTest(field=field):
                changed = deepcopy(self.identity)
                del changed[field]
                with self.assertRaises(ValueError):
                    fingerprint(changed)


if __name__ == "__main__":
    unittest.main()
