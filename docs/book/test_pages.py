import json
from pathlib import Path
import tempfile
import unittest

import pages_gate
import public_scope


class PagesGateTests(unittest.TestCase):
    def test_explicit_main_push_or_manual(self):
        for event in ("push", "workflow_dispatch"):
            self.assertTrue(pages_gate.publication_allowed(event, "refs/heads/main", "true", "MarVinPL/ai-chess-arena"))

    def test_default_closed_and_exact_opt_in(self):
        for value in ("", "false", "TRUE", "1", " true"):
            self.assertFalse(pages_gate.publication_allowed("push", "refs/heads/main", value, "MarVinPL/ai-chess-arena"))

    def test_no_pr_forks_tags_or_other_branches(self):
        for event, ref, repo in (
            ("pull_request", "refs/heads/main", "MarVinPL/ai-chess-arena"),
            ("pull_request_target", "refs/heads/main", "MarVinPL/ai-chess-arena"),
            ("push", "refs/heads/docs/issue-530-mdbook", "MarVinPL/ai-chess-arena"),
            ("workflow_dispatch", "refs/heads/other", "MarVinPL/ai-chess-arena"),
            ("push", "refs/tags/main", "MarVinPL/ai-chess-arena"),
            ("push", "refs/heads/main", "fork/ai-chess-arena"),
        ):
            self.assertFalse(pages_gate.publication_allowed(event, ref, "true", repo))


class PublicScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        (self.src / "SUMMARY.md").write_text("# Spis treści", encoding="utf-8")
        (self.src / "wprowadzenie.md").write_text("# Wprowadzenie", encoding="utf-8")
        (self.root / "public-scope.json").write_text(json.dumps({"schema":1,"files":["SUMMARY.md","wprowadzenie.md"]}))
        (self.root / "book.toml").write_text('[book]\ntitle="Test"\nlanguage="pl"\nsrc="src"\n[build]\nbuild-dir="book"\ncreate-missing=false\n')

    def test_reviewed_sources(self):
        public_scope.validate_sources(self.root)

    def test_unlisted_file_rejected(self):
        (self.src / "extra.md").write_text("extra")
        with self.assertRaisesRegex(ValueError, "explicit reviewed"):
            public_scope.validate_sources(self.root)

    def test_external_include_and_active_html_rejected(self):
        p = self.src / "wprowadzenie.md"
        for text in ("{{#include ../../outside.md}}", "<iframe src='https://example.com'></iframe>"):
            p.write_text(text)
            with self.assertRaisesRegex(ValueError, "inclusion or active"):
                public_scope.validate_sources(self.root)

    def test_sensitive_marker_rejected(self):
        (self.src / "wprowadzenie.md").write_text("-----BEGIN PRIVATE KEY-----")
        with self.assertRaisesRegex(ValueError, "Potential sensitive"):
            public_scope.validate_sources(self.root)

    def test_symlink_rejected(self):
        (self.src / "wprowadzenie.md").unlink()
        (self.src / "wprowadzenie.md").symlink_to(self.src / "SUMMARY.md")
        with self.assertRaisesRegex(ValueError, "Symlink"):
            public_scope.validate_sources(self.root)

    def test_custom_preprocessor_rejected(self):
        with (self.root / "book.toml").open("a") as f:
            f.write('\n[preprocessor.external]\ncommand="external"\n')
        with self.assertRaisesRegex(ValueError, "Unexpected mdBook"):
            public_scope.validate_sources(self.root)

    def test_output_scope(self):
        site = self.root / "site"
        site.mkdir()
        (site / "index.html").write_text("test")
        (site / ".nojekyll").write_bytes(public_scope.NOJEKYLL)
        public_scope.validate_site(site)
        (site / "secret.pem").write_text("test")
        with self.assertRaisesRegex(ValueError, "non-static"):
            public_scope.validate_site(site)

    def test_arbitrary_hidden_marker_rejected(self):
        site = self.root / "site"
        site.mkdir()
        (site / ".nojekyll").write_text("unexpected content")
        with self.assertRaisesRegex(ValueError, "hidden"):
            public_scope.validate_site(site)

    def test_linked_output_rejected(self):
        site = self.root / "site"
        site.mkdir()
        (site / "link.html").symlink_to(self.src / "SUMMARY.md")
        with self.assertRaisesRegex(ValueError, "Linked output"):
            public_scope.validate_site(site)


if __name__ == "__main__":
    unittest.main()
