"""Static workflow contracts; actionlint separately validates YAML and expressions."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/python-tests.yml").read_text()
DOCS = (ROOT / ".github/workflows/docs-check.yml").read_text()


class PythonCIContract(unittest.TestCase):
    def test_runner_policy(self):
        self.assertIn("    runs-on: ubuntu-latest\n", WORKFLOW)
        self.assertNotIn("self-hosted", WORKFLOW)
        self.assertNotIn("select-runner:", WORKFLOW)

    def test_dispatch_input(self):
        self.assertIn("  workflow_dispatch:\n    inputs:\n      isolated:", WORKFLOW)
        self.assertIn("        type: boolean\n        default: false", WORKFLOW)

    def test_setup_modes(self):
        standard = WORKFLOW.split("      - name: Set up Python (standard)\n")[1].split("      - name:")[0]
        isolated = WORKFLOW.split("      - name: Set up Python (isolated)\n")[1].split("      - name:")[0]
        self.assertIn("if: github.event_name != 'workflow_dispatch' || !inputs.isolated", standard)
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.isolated", isolated)
        self.assertIn("cache: pip", standard)
        self.assertNotIn("cache:", isolated)
        self.assertNotIn("cache-dependency-path:", isolated)
        for step in (standard, isolated):
            self.assertIn("python-version: '3.13'", step)

    def test_no_local_cache_before_install(self):
        disable = WORKFLOW.split("      - name: Disable pip local cache in isolated mode\n")[1].split("      - name:")[0]
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.isolated", disable)
        self.assertIn('PIP_NO_CACHE_DIR=1', disable)
        self.assertLess(WORKFLOW.index("PIP_NO_CACHE_DIR=1"), WORKFLOW.index("python -m pip install"))
        self.assertIn("requirements.txt -r tools/android_release_registry_service.requirements.txt pytest", WORKFLOW)

    def test_required_jobs_and_permissions(self):
        self.assertIn("\njobs:\n  tests:\n", WORKFLOW)
        self.assertIn("\njobs:\n  docs:\n", DOCS)
        self.assertIn("\npermissions:\n  contents: read\n  actions: read\n", WORKFLOW)
        self.assertIn("      - name: Run complete test suite\n        run: python -m pytest -q tests\n", WORKFLOW)
        self.assertNotIn("continue-on-error:", WORKFLOW)
        self.assertNotIn("actions/cache@", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
