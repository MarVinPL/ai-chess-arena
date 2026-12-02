import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import bootstrap_inventory as bootstrap


class BootstrapInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Inventory test")
        self.git("config", "user.email", "inventory-test@example.invalid")
        self.put("server.py", 'raise RuntimeError("must not execute")\n')
        self.put("tests/test_api.py", "def test_fixture(): pass\n")
        self.put("docs/book/src/SUMMARY.md", "# Contents\n")
        self.put(".github/workflows/test.yml", "name: test\n")
        self.git("add", ".")
        self.git("commit", "-qm", "snapshot")
        self.sha = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

    def put(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def test_committed_snapshot_not_worktree(self):
        self.put("server.py", "def invalid(")
        self.put("untracked.py", "def invalid(")
        result = bootstrap.inventory(self.root, self.sha)
        self.assertEqual(result["source_sha"], self.sha)
        self.assertEqual(result["tracked_paths"], 4)
        self.assertEqual(result["python_files"], 2)
        self.assertEqual(result["python_parse_errors"], [])
        self.assertEqual(result["group_counts"]["tests_python"], 1)
        self.assertEqual(result["group_counts"]["workflows"], 1)
        self.assertNotIn("must not execute", json.dumps(result))

    def test_bad_python_reported(self):
        self.put("server.py", "def invalid(")
        self.git("add", "server.py")
        self.git("commit", "-qm", "invalid Python")
        result = bootstrap.inventory(self.root, self.git("rev-parse", "HEAD"))
        self.assertEqual(result["python_parse_errors"], [{"path":"server.py", "kind":"SyntaxError"}])

    def test_rejects_symbolic_ref(self):
        with self.assertRaisesRegex(ValueError, "full source commit SHA"):
            bootstrap.inventory(self.root, "HEAD")


if __name__ == "__main__":
    unittest.main()
