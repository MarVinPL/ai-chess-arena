import tempfile
from pathlib import Path
import unittest

import generated_facts as facts
import contracts
import worker_facts


WORKFLOW_FIXTURE = "jobs:\n  detect:\n    runs-on: ubuntu-24.04\n  linux:\n    if: ${{ false && needs.detect.outputs.linux == 'true' }}\n  windows:\n    if: ${{ false && needs.detect.outputs.windows == 'true' }}\n  android:\n    if: needs.detect.outputs.worker_source == 'true' && needs.detect.outputs.android == 'true' && github.event_name == 'pull_request'\n  android_main:\n    if: needs.detect.outputs.worker_source == 'true' && needs.detect.outputs.android == 'true' && github.event_name == 'push' && github.ref == 'refs/heads/main'\n  prune:\n    runs-on: ubuntu-24.04\n"
NATIVE_FIXTURE = "pub(crate) const NATIVE_DISPATCH_ENABLED: bool = false;\n"


class GeneratedFactsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.put(worker_facts.WORKFLOW, WORKFLOW_FIXTURE)
        self.put(worker_facts.NATIVE, NATIVE_FIXTURE)
        self.put("docs/book/src/workery-platformy.md", "Manual\n" + facts.marked("worker-ci-gates", worker_facts.fragment(WORKFLOW_FIXTURE, NATIVE_FIXTURE)) + "\nTail\n")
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

    def test_worker_gate_proposal(self):
        for path, (_, after) in facts.proposals(self.root).items():
            self.put(path, after)
        self.put(worker_facts.WORKFLOW, WORKFLOW_FIXTURE.replace("false && needs.detect.outputs.windows", "needs.detect.outputs.worker_source == 'true' && needs.detect.outputs.windows"))
        self.put(worker_facts.NATIVE, NATIVE_FIXTURE.replace("false", "true"))
        changes = facts.proposals(self.root)
        self.assertEqual(set(changes), {"docs/book/src/workery-platformy.md"})
        self.assertIn("| Windows | Warunkowa selekcja |", changes["docs/book/src/workery-platformy.md"][1])
        self.assertIn("**true**", changes["docs/book/src/workery-platformy.md"][1])
        self.assertTrue(changes["docs/book/src/workery-platformy.md"][1].endswith("\nTail\n"))

    def test_reviewed_exact_main_manual_gate(self):
        manual = WORKFLOW_FIXTURE.replace(
            "github.event_name == 'push' && github.ref == 'refs/heads/main'",
            "(github.event_name == 'push' || github.event_name == 'workflow_dispatch') && github.ref == 'refs/heads/main'",
        )
        self.assertIn(("Android — main", "Warunkowa selekcja (push / ręczna kwalifikacja)"),
                      worker_facts.gate_rows(manual))
        with self.assertRaises(ValueError):
            worker_facts.gate_rows(manual.replace(" && github.ref == 'refs/heads/main'", ""))

    def test_unknown_workflow_fails_closed(self):
        for source in (WORKFLOW_FIXTURE.replace("false && needs.detect.outputs.windows", "always() || needs.detect.outputs.windows"),
                       WORKFLOW_FIXTURE.replace("  windows:", "  windows:\n    if: false"),
                       WORKFLOW_FIXTURE + "  macos:\n    if: false\n",
                       WORKFLOW_FIXTURE.replace("  windows:", "  'windows':"),
                       WORKFLOW_FIXTURE.replace("    if: ", "    if: >-\n      ", 1),
                       WORKFLOW_FIXTURE.replace("jobs:", "jobs: &jobs"),
                       WORKFLOW_FIXTURE.replace("  windows:\n", "  windows:\n    name: Windows\n      ambiguous continuation\n"),
                       WORKFLOW_FIXTURE.replace("  linux:", "  linux:\n    <<: *inherited"),
                       WORKFLOW_FIXTURE.replace("  linux:", "  linux:\n    \"if\": false")):
            with self.subTest(source=source), self.assertRaises(ValueError):
                worker_facts.gate_rows(source)

    def test_native_gate_literal_only(self):
        for source in (NATIVE_FIXTURE.replace("false", "cfg!(feature = \"native\")"),
                       NATIVE_FIXTURE + NATIVE_FIXTURE,
                       "#[cfg(target_os = \"android\")]\n" + NATIVE_FIXTURE,
                       "/*\n" + NATIVE_FIXTURE + "*/\n",
                       "// missing declaration\n"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                worker_facts.native_dispatch(source)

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
