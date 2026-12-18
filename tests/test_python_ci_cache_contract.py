"""Static workflow contracts; actionlint separately validates YAML and expressions."""
from pathlib import Path
import unittest
import ast

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/python-tests.yml").read_text()
DOCS = (ROOT / ".github/workflows/docs-check.yml").read_text()
BOOTSTRAP = (ROOT / "tools/bootstrap_python.py").read_text()
BOOTSTRAP_COMMAND = 'python -I tools/bootstrap_python.py --profile dev --venv "$RUNNER_TEMP/arena-python-venv"'
TEST_COMMAND = '"$RUNNER_TEMP/arena-python-venv/bin/python" -m pytest -q tests'


class PythonCIContract(unittest.TestCase):
    def test_runner_policy(self):
        self.assertIn("    runs-on: ubuntu-latest\n", WORKFLOW)
        self.assertNotIn("self-hosted", WORKFLOW)
        self.assertNotIn("select-runner:", WORKFLOW)

    def test_bounded_job_timeout(self):
        self.assertEqual([line.strip() for line in WORKFLOW.splitlines()
                          if line.strip().startswith("timeout-minutes:")],
                         ["timeout-minutes: 20"])

    def test_dispatch_input(self):
        self.assertIn("  workflow_dispatch:\n    inputs:\n      isolated:", WORKFLOW)
        self.assertIn("        type: boolean\n        default: false", WORKFLOW)

    def test_setup_modes(self):
        standard = WORKFLOW.split("      - name: Set up Python (standard)\n")[1].split("      - name:")[0]
        isolated = WORKFLOW.split("      - name: Set up Python (isolated)\n")[1].split("      - name:")[0]
        self.assertIn("if: github.event_name != 'workflow_dispatch' || !inputs.isolated", standard)
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.isolated", isolated)
        # Current main forbids remote pip cache in BOTH modes.
        for step in (standard, isolated):
            self.assertNotIn("cache:", step)
            self.assertNotIn("cache-dependency-path:", step)
            self.assertIn("uses: actions/setup-python@v7", step)
            self.assertIn("python-version: '3.13'", step)

    def test_no_local_cache_before_install(self):
        disable = WORKFLOW.split("      - name: Disable pip local cache in isolated mode\n")[1].split("      - name:")[0]
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.isolated", disable)
        self.assertIn('PIP_NO_CACHE_DIR=1', disable)
        self.assertLess(WORKFLOW.index("PIP_NO_CACHE_DIR=1"), WORKFLOW.index(BOOTSTRAP_COMMAND))
        self.assertIn(BOOTSTRAP_COMMAND, WORKFLOW)
        self.assertNotIn("python -m pip install", WORKFLOW)
        # The bootstrap sanitizes PIP_* variables; its explicit flags enforce
        # no local pip cache regardless of the dispatch input.
        common = next(node.value for node in ast.parse(BOOTSTRAP).body
                      if isinstance(node, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == "COMMON" for t in node.targets))
        self.assertIn("--no-cache-dir", ast.literal_eval(common))
        self.assertIn("--isolated", ast.literal_eval(common))

    def test_required_jobs_and_permissions(self):
        self.assertIn("\njobs:\n  tests:\n", WORKFLOW)
        self.assertIn("\njobs:\n  docs:\n", DOCS)
        self.assertIn("\npermissions:\n  contents: read\n  actions: read\n", WORKFLOW)
        self.assertIn("      - name: Run complete test suite\n        run: '" + TEST_COMMAND + "'\n", WORKFLOW)
        self.assertLess(WORKFLOW.index(BOOTSTRAP_COMMAND), WORKFLOW.index(TEST_COMMAND))
        self.assertNotIn("cache: pip", WORKFLOW)
        self.assertNotIn("cache-dependency-path:", WORKFLOW)
        self.assertNotIn("continue-on-error:", WORKFLOW)
        self.assertNotIn("actions/cache@", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
