import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location("ci_impact", pathlib.Path(__file__).with_name("ci-impact.py"))
impact = importlib.util.module_from_spec(spec)
spec.loader.exec_module(impact)

class BrowserImpactTests(unittest.TestCase):
    def test_docs_only(self):
        self.assertFalse(impact.relevant(["docs/book/src/panel.md", "README.md"]))
    def test_relevant_and_unknown(self):
        for path in ["web/js/arena.js", "index.html", "server.py", "unknown", "docs/book/build.py", "tests/e2e/panel-reflow.cjs", ".github/workflows/browser-e2e.yml"]:
            with self.subTest(path=path):
                self.assertTrue(impact.relevant(["README.md", path]))
    def test_deleted_or_renamed_source(self):
        self.assertTrue(impact.relevant(["web/old.js", "docs/old.md"]))
    def test_preview_routing(self):
        for path in ["web/js/arena.js", "index.html", "remote_workers.html",
                     "tests/e2e/visual-preview.cjs", "tools/www_visual_preview.py",
                     ".github/workflows/browser-e2e.yml", ".github/workflows/browser-e2e-v2.yml", "deploy/playwright-tools/package-lock.json"]:
            self.assertTrue(impact.preview_relevant([path]), path)
        for path in ["docs/book/src/ci-cd.md", "server.py", "remote_worker_jobs.py",
                     "tests/test_worker_https_json_limits.py"]:
            self.assertFalse(impact.preview_relevant([path]), path)
        self.assertFalse(impact.preview_relevant([]))

    def test_empty(self):
        self.assertFalse(impact.relevant([]))

if __name__ == "__main__":
    unittest.main()
