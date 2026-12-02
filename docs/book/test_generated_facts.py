import tempfile
from pathlib import Path
import unittest

import generated_facts as facts
import contracts


class GeneratedFactsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.put("remote_worker_protocol.py", "MAX_MESSAGE_BYTES = 16384\n")
        self.put("tournament_checkpoint.py", "SCHEMA_VERSION = 1\n")
        self.put("remote_worker_gui/package.json", '{"version":"0.1.5"}')
        self.put("remote_worker_gui/src-tauri/Cargo.toml", '[package]\nversion="0.1.5"\n')
        self.put("remote_worker_gui/src-tauri/tauri.conf.json", '{"version":"0.1.5"}')
        self.put("docs/book/src/api.md", "Manual\n" + contracts.fragment("MAX_MESSAGE_BYTES = 16384") + "\nTail\n")
        self.put("docs/book/src/architektura.md", "Manual\n" + facts.marked("checkpoint-schema", "old") + "\nTail\n")
        self.put("docs/book/src/workery.md", "Manual\n" + facts.marked("worker-manifest-versions", "old") + "\nTail\n")

    def put(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def test_only_allowlisted_blocks_and_idempotence(self):
        changes = facts.proposals(self.root)
        self.assertEqual(len(changes), 2)
        for path, (_, after) in changes.items():
            self.assertTrue(after.startswith("Manual\n"))
            self.assertTrue(after.endswith("\nTail\n"))
            self.put(path, after)
        self.assertEqual(facts.proposals(self.root), {})
        self.put("remote_worker_gui/package.json", '{"version":"0.1.6"}')
        changes = facts.proposals(self.root)
        self.assertEqual(set(changes), {"docs/book/src/workery.md"})
        self.assertIn("| package.json | 0.1.6 |", changes["docs/book/src/workery.md"][1])

    def test_unsafe_versions_rejected(self):
        for value in ("<script>", "1.0.0|bad", "../../secret", 1, "1.0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                facts.safe_version(value)

    def test_literal_not_code(self):
        for source in ("SCHEMA_VERSION = True", "SCHEMA_VERSION = 0", "SCHEMA_VERSION = f()", "SCHEMA_VERSION = 1\nSCHEMA_VERSION = 2"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                facts.positive_literal(source, "SCHEMA_VERSION")

    def test_bad_markers(self):
        good = facts.marked("checkpoint-schema", "old")
        for value in ("missing", good + good, good.replace("old", "<!-- BEGIN generated: other -->")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                facts.replace_fragment(value, "checkpoint-schema", good)

    def test_proposal_never_writes(self):
        before = (self.root / "docs/book/src/architektura.md").read_text()
        facts.proposals(self.root)
        self.assertEqual((self.root / "docs/book/src/architektura.md").read_text(), before)


if __name__ == "__main__":
    unittest.main()
