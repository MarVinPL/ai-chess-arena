"""No network or real cache mutation: controlled producer admission fixtures."""
import importlib.util
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

P = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gate", P / "scripts/gradle_cold_warm_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
SHA = "a" * 40
ENV = {"GITHUB_REPOSITORY": gate.REPO, "GITHUB_EVENT_NAME": "workflow_dispatch",
       "GITHUB_REF": "refs/heads/" + gate.BRANCH, "GITHUB_RUN_ATTEMPT": "1",
       "GITHUB_SHA": SHA, "EXPECTED_SHA": SHA, "GITHUB_RUN_ID": "42"}
KEY = "arena-gradle-modules-v3-Linux-X64-" + "b" * 64
PROOF = gate.proof_key(KEY, SHA, 42)


class FakeApi:
    def __init__(self):
        self.rows = [{"id": 1, "ref": "refs/heads/main", "key": "protected",
                      "version": "v", "size_in_bytes": 5_519_282_716}]
        self.active = {42: {}}
        self.quota = 10
        self.delta = 0
        self.identity = {"id": 42, "path": gate.WORKFLOW, "event": "workflow_dispatch",
                         "head_branch": gate.BRANCH, "head_sha": SHA,
                         "status": "in_progress", "run_attempt": 1}

    def get(self, path):
        if path == "actions/cache/storage-limit":
            if self.quota is None:
                raise RuntimeError("402")
            return {"max_cache_size_gb": self.quota}
        if path == "actions/runs/42":
            return self.identity
        if path == "actions/cache/usage":
            return {"active_caches_count": len(self.rows),
                    "active_caches_size_in_bytes": sum(r["size_in_bytes"] for r in self.rows) + self.delta}
        raise AssertionError(path)


FIELDS = ("id", "ref", "key", "version", "size_in_bytes")
CONTROLLER = SimpleNamespace(active_runs=lambda api: api.active,
                             inventory=lambda api: api.rows,
                             signature=lambda rows: [tuple(r[k] for k in FIELDS) for r in rows])


class GateTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()

    def admit(self, requested=gate.BUDGET):
        return gate.admit(CONTROLLER, self.api, ENV, requested)

    def test_exact_identity(self):
        self.assertEqual(gate.identity(ENV), (SHA, 42))
        for field in ENV:
            with self.subTest(field=field), self.assertRaises(gate.Refused):
                gate.identity(dict(ENV, **{field: "wrong"}))

    def test_proof_key_is_separate_and_run_bound(self):
        self.assertNotEqual(PROOF, KEY)
        self.assertNotEqual(PROOF, gate.proof_key(KEY, SHA, 43))
        self.assertNotEqual(PROOF, gate.proof_key(KEY, "c"*40, 42))
        self.assertNotEqual(PROOF, gate.proof_key(KEY[:-1]+"c", SHA, 42))
        with self.assertRaises(gate.Refused):
            gate.proof_key("arbitrary", SHA, 42)

    def test_budget_and_lower_quota(self):
        self.assertEqual(self.admit()["reserved_estimate_bytes"], 1_000_000_000)
        for quota in (6, 0, True):
            self.api.quota = quota
            with self.subTest(quota=quota), self.assertRaises(gate.Refused):
                self.admit()
        self.api.quota = 10
        with self.assertRaises(gate.Refused):
            self.admit(gate.BUDGET + 1)

    def test_quota_unavailable(self):
        self.api.quota = None
        with self.assertRaises(RuntimeError):
            self.admit()

    def test_inventory_mismatch(self):
        self.api.delta = 1
        with self.assertRaises(gate.Refused):
            self.admit()

    def test_other_writer_and_missing_current(self):
        for active in ({42: {}, 43: {}}, {}):
            self.api.active = active
            with self.subTest(active=active), self.assertRaises(gate.Refused):
                self.admit()

    def test_identity_readback_mismatch(self):
        self.api.identity["run_attempt"] = 2
        with self.assertRaises(gate.Refused):
            self.admit()

    def test_double_sample_detects_change(self):
        orig = CONTROLLER.inventory
        def second(api):
            rows = orig(api)
            if second.calls:
                rows[0]["version"] = "changed"
            second.calls += 1
            return rows
        second.calls = 0
        with patch.object(CONTROLLER, "inventory", second), self.assertRaises(gate.Refused):
            self.admit()

    def test_actual_size_and_exact_scope(self):
        before = self.admit()
        entry = {"id": 2, "ref": ENV["GITHUB_REF"], "key": PROOF, "version": "v", "size_in_bytes": 123}
        self.api.rows.append(entry)
        after = self.admit(0)
        self.assertEqual(gate.verify_saved(before, after, PROOF, 123), 123)
        for bound in (122, gate.BUDGET+1, 0, None):
            with self.subTest(bound=bound), self.assertRaises(gate.Refused):
                gate.checked_proof(after, PROOF, bound)
        self.api.rows[1]["ref"] = "refs/heads/main"
        with self.assertRaises(gate.Refused):
            gate.checked_proof(self.admit(0), PROOF, 123)

    def test_concurrent_change_and_duplicate_rejected(self):
        before = self.admit()
        self.api.rows.append({"id": 2, "ref": ENV["GITHUB_REF"], "key": PROOF,
                              "version": "v", "size_in_bytes": 123})
        self.api.rows[0]["version"] = "changed"
        with self.assertRaises(gate.Refused):
            gate.verify_saved(before, self.admit(0), PROOF, 123)
        self.api.rows.append(dict(self.api.rows[-1], id=3))
        with self.assertRaises(gate.Refused):
            gate.checked_proof(self.admit(0), PROOF, 123)

    def test_bound_counts_logical_size_and_refuses_links(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d) / "modules-2"
            root.mkdir()
            f = root / "file"
            f.write_bytes(b"abc")
            size, count = gate.cache_bound(root)
            self.assertGreater(size, 3)
            self.assertEqual(count, 2)
            (root / "link").symlink_to(f)
            with self.assertRaises(gate.Refused):
                gate.cache_bound(root)
            (root / "link").unlink()
            # Sparse file, no actual large disk allocation.
            with f.open("wb") as stream:
                stream.truncate(gate.BUDGET)
            with self.assertRaises(gate.Refused):
                gate.cache_bound(root)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = (P / gate.WORKFLOW).read_text()
        self.warm, tail = self.text.split("\n  restore:", 1)
        self.restore = tail.split("\n  local-cold-warm:", 1)[0]

    def test_explicit_controlled_mode_and_identity(self):
        self.assertIn("controlled_cold_warm:", self.text)
        self.assertIn("default: false", self.text)
        self.assertIn("github.run_attempt == 1", self.warm)
        self.assertIn("refs/heads/" + gate.BRANCH, self.warm)
        self.assertIn("arena-gradle-controlled-proof-v1", self.text)
        self.assertIn("cancel-in-progress: false", self.text)
        self.assertIn("permissions:\n  contents: read", self.text)
        self.assertNotIn("actions: write", self.text)
        self.assertNotIn("actions: read", self.text)
        self.assertLess(self.warm.index('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"'),
                        self.warm.index("gradle_cold_warm_gate.py preflight"))
        self.assertLess(self.warm.index("gradle_cold_warm_gate.py preflight"),
                        self.warm.index("Install pinned official Android CLI"))

    def test_only_one_controlled_save(self):
        saves = [s for s in self.text.split("      - ")[1:] if "uses: actions/cache/save@" in s]
        allowed = [s for s in saves if "env.CONTROLLED_PROOF != 'true'" not in s]
        self.assertEqual(len(allowed), 1)
        self.assertIn("path: ~/.gradle/caches/modules-2", allowed[0])
        self.assertIn("steps.proof-key.outputs.key", allowed[0])
        self.assertNotIn("steps.modules-cache.outputs.cache-hit != 'true'", self.restore.split("uses: actions/cache/save@", 1)[0])
        self.assertNotIn("upload-artifact", self.text)
        self.assertNotIn("gh release", self.text)
        self.assertNotIn("secrets.", self.text)

    def test_cold_and_independent_restore_order(self):
        self.assertLess(self.warm.index("GRADLE_COLD_DIRECTORY_OK"),
                        self.warm.index("GRADLE_COLD_MISS_OK"))
        self.assertLess(self.warm.index("GRADLE_COLD_MISS_OK"), self.warm.index("Populate dependencies"))
        self.assertLess(self.warm.index("GRADLE_OFFLINE_APK_OK"),
                        self.warm.index("gradle_cold_warm_gate.py presave"))
        self.assertLess(self.warm.index("gradle_cold_warm_gate.py presave"),
                        self.warm.index("gradle_cold_warm_gate.py postsave"))
        self.assertIn("needs: warmup", self.restore)
        self.assertIn("gradle_cold_warm_gate.py restore", self.restore)
        self.assertLess(self.restore.index("GRADLE_FRESH_CACHE_DIRECTORY_OK"),
                        self.restore.index("Compare independent fingerprint and proof key"))
        self.assertIn("fail-on-cache-miss: true", self.restore)
        self.assertIn('test "$ORIGINAL" = "$CANONICAL"', self.restore)
        self.assertIn('test "$ORIGINAL_PROOF" = "$PROOF"', self.restore)
        self.assertIn('test "$MATCHED" = "$PROOF"', self.restore)
        self.assertIn("CHANGED_GRADLE_FINGERPRINT_MISS_OK", self.restore)
        self.assertIn("gradle.startParameter.offline = true", self.restore)
        self.assertIn("GRADLE_OFFLINE_APK_OK", self.restore)
        self.assertNotIn("restore-keys:", self.text)


if __name__ == "__main__":
    unittest.main()
