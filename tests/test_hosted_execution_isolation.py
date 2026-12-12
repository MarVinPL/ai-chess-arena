"""Source-only HE isolation. Parse actual YAML, reject duplicate keys."""
import re
import unittest
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows"
SCOPE = ("!(github.repository == 'MarVinPL/ai-chess-arena' && "
         "(github.ref == 'refs/heads/feat/issue-508-ci-toolchain' || "
         "(github.event_name == 'pull_request' && (github.event.pull_request.number == 577 || "
         "(github.event.pull_request.head.repo.full_name == 'MarVinPL/ai-chess-arena' && "
         "github.head_ref == 'feat/issue-508-ci-toolchain')))))")


class Strict(yaml.BaseLoader):
    pass


def mapping(loader, node):
    result = {}
    for key, value in node.value:
        key = loader.construct_object(key)
        if key in result:
            raise ValueError("duplicate YAML key: " + key)
        result[key] = loader.construct_object(value)
    return result


Strict.add_constructor("tag:yaml.org,2002:map", mapping)


def load(name):
    return yaml.load((WF / (name + ".yml")).read_text(), Loader=Strict)


class IsolationTests(unittest.TestCase):
    def test_all_workflows_unique(self):
        for p in WF.glob("*.yml"):
            yaml.load(p.read_text(), Loader=Strict)

    def test_automatic_jobs_deny_scoped_event(self):
        targets = {
            "browser-e2e-v2": ["browser-e2e"],
            "gradle-dependencies-warmup": ["warmup", "restore"],
            "gradle-wrapper-warmup": ["warmup"],
            "setup-node-source-cache": ["prepare", "restore", "toolchain-only"],
            "worker-multiplatform": ["detect"],
            "android-worker-apk": ["apk"],
            "worker-rust-tests": ["rust-unit-tests"],
        }
        for name, jobs in targets.items():
            for job in jobs:
                with self.subTest(name=name, job=job):
                    condition = load(name)["jobs"][job]["if"]
                    self.assertTrue(condition.endswith(SCOPE + " }}"))
        worker = load("worker-multiplatform")["jobs"]
        for job in ("android", "android_main"):
            self.assertEqual(worker[job]["needs"], "detect")
            self.assertNotIn("always()", worker[job]["if"])
            self.assertEqual(worker[job]["uses"], "./.github/workflows/android-worker-apk.yml")
        self.assertIn("needs.detect.result == 'success'", worker["prune"]["if"])

    def test_required_jobs_not_skipped(self):
        for name, job, step in (("python-tests", "tests", "Run complete test suite"),
                                ("docs-check", "docs", "Run documentation-only regressions")):
            flow = load(name)
            self.assertIn("pull_request", flow["on"])
            data = flow["jobs"][job]
            self.assertNotIn("if", data)
            self.assertNotIn("continue-on-error", data)
            self.assertEqual(data["cache-mode"], "none")
            test = next(s for s in data["steps"] if s.get("name") == step)
            self.assertIn("run", test)
            self.assertNotIn("if", test)
        docs = load("docs-check")["jobs"]
        for step in docs["docs"]["steps"]:
            if "upload-" in step.get("uses", ""):
                self.assertIn(SCOPE, step["if"])
        self.assertIn("github.ref == 'refs/heads/main'", docs["deploy"]["if"])

    def test_modes_no_remote_storage_and_exact_routing(self):
        flow = load("gradle-dependencies-warmup")
        inp = flow["on"]["workflow_dispatch"]["inputs"]["hosted_mode"]
        self.assertEqual(inp["options"], ["disabled", "synthetic", "configure", "cold-warm"])
        self.assertEqual(inp["default"], "disabled")
        job = flow["jobs"]["local-cold-warm"]
        self.assertEqual(job["cache-mode"], "none")
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertEqual(job["permissions"], {"contents": "read"})
        for marker in ("workflow_dispatch", "github.run_attempt == 1",
                       "!inputs.controlled_cold_warm", "!inputs.local_cold_warm",
                       "inputs.local_synthetic_only", "github.repository == 'MarVinPL/ai-chess-arena'"):
            self.assertIn(marker, job["if"])
        steps = job["steps"]
        names = [s.get("name", "") for s in steps]
        i = names.index("Require qualified image and setup capacity before installation")
        self.assertLess(i, names.index("Read and validate setup-node gitlink"))
        for step in steps[i:-1]:
            self.assertIn("inputs.hosted_mode", step["if"])
            self.assertNotRegex(step.get("uses", ""), r"cache(?:/|@)|upload-artifact|download-artifact")
        for phase, mode in (("configure", "configure"), ("build", "cold-warm")):
            step = next(s for s in steps if s.get("with", {}).get("phase") == phase)
            self.assertEqual(step["if"], "\x24{{ inputs.hosted_mode == '" + mode + "' }}")
        source = (ROOT / "scripts/gradle_local_cold_warm.sh").read_text()
        configure, build = source.split("echo CONFIGURE_ONLY_COMPLETED_NOT_APK_PROOF", 1)
        self.assertNotIn("tauri android build", configure)
        self.assertIn("--generated", configure)
        self.assertIn("exit 0", build.split("fi", 1)[0])
        self.assertEqual(len(re.findall(r"tauri android build --apk", build)), 2)
        self.assertLess(build.index("admit snapshot"), build.index("gradle_local_snapshot.py"))
        self.assertLess(build.index("admit warm"), build.index("prepare --offline"))


if __name__ == "__main__":
    unittest.main()
