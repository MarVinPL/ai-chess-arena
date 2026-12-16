import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import impact
import contracts

POLICY = impact.load_map((Path(__file__).parent / "impact-map.json").read_text())


def analyze(changes, updated=(), body="", old=POLICY, new=POLICY):
    return impact.analyze(changes, old, new, body, set(updated))


class ImpactTests(unittest.TestCase):
    def test_314_backend_modules_explicitly_mapped(self):
        for path in ("web_panel_backend.py", "web_panel_assets.py",
                     "web_panel_read_api.py", "web_panel_write_api.py"):
            with self.subTest(path=path):
                r = analyze([("A", (path,))])
                self.assertEqual(set(r["required"]), {
                    "architektura.md", "api.md", "panel.md", "bezpieczenstwo.md"})
                self.assertEqual(r["unclassified"], [])
        r = analyze([("A", ("worker_backend.py",))])
        self.assertEqual(set(r["required"]), {
            "architektura.md", "api.md", "bezpieczenstwo.md", "workery-wspolne.md"})
        self.assertEqual(r["unclassified"], [])

    def test_agents_requires_maintenance_chapter(self):
        changes = [("M", ("AGENTS.md",))]
        r = analyze(changes)
        self.assertEqual(r["required"], ["utrzymanie.md"])
        self.assertEqual(r["missing"], ["utrzymanie.md"])
        self.assertEqual(r["unclassified"], [])
        self.assertFalse(r["passed"])
        self.assertTrue(analyze(changes, updated=["utrzymanie.md"])["passed"])

    def test_api_missing(self):
        r = analyze([("M", ("remote_worker_protocol.py",))])
        self.assertEqual(set(r["missing"]), {"api.md", "workery.md", "bezpieczenstwo.md", "workery-wspolne.md"})

    def test_docs_only(self):
        r = analyze([("M", ("docs/book/src/api.md",))], ["api.md"])
        self.assertTrue(r["passed"] and r["build"])

    def test_unrelated_markdown_not_enough(self):
        r = analyze([("M", ("league.py",)), ("M", ("docs/book/src/api.md",))], ["api.md"])
        self.assertFalse(r["passed"])
        self.assertEqual(set(r["missing"]), {"architektura.md", "modele-turnieje.md"})

    def test_tests_only(self):
        r = analyze([("M", ("tests/test_protocol.py",))])
        self.assertTrue(r["passed"])
        self.assertFalse(r["build"])

    def test_unknown(self):
        r = analyze([("A", ("new_component.py",))])
        self.assertEqual(r["unclassified"], ["new_component.py"])
        r = analyze([("A", ("new_component.py",))], body="Docs-unclassified: new_component.py | Private refactoring tool without runtime impact.")
        self.assertTrue(r["passed"])
        self.assertIn("new_component.py", r["review_justifications"]["path"])

    def test_path_justification_exact(self):
        r = analyze([("A", ("new_component.py",))], body="Docs-unclassified: *.py | Private refactoring tool without runtime impact.")
        self.assertFalse(r["passed"])

    def test_chapter_justification(self):
        r = analyze([("M", ("index.html",))], body="Docs-no-impact: panel.md | Only whitespace changed, without changes in behavior.")
        self.assertTrue(r["passed"])
        self.assertIn("panel.md", r["review_justifications"]["chapter"])

    def test_short_and_duplicate_reason_rejected(self):
        for body in ["Docs-no-impact: panel.md | none", "\n".join(["Docs-no-impact: panel.md | Only whitespace changed and no behavior change."] * 2)]:
            with self.assertRaises(ValueError):
                analyze([("M", ("index.html",))], body=body)

    def test_rename_both_domains_and_delete(self):
        r = analyze([("R100", ("index.html", "caddy/renamed.conf")), ("D", ("league.py",))])
        self.assertEqual(set(r["missing"]), {"panel.md", "infrastruktura.md", "architektura.md", "modele-turnieje.md"})

    def test_old_policy_cannot_be_removed_to_skip(self):
        new = {"schema": 1, "rules": [], "exempt": ["index.html"]}
        r = analyze([("M", ("index.html",))], new=new)
        self.assertEqual(r["missing"], ["panel.md"])

    def test_new_mapping_classifies_unknown(self):
        new = {"schema": 1, "rules": [{"paths": ["new_component.py"], "chapters": ["api.md"]}], "exempt": []}
        r = analyze([("A", ("new_component.py",))], new=new, updated=["api.md"])
        self.assertTrue(r["passed"])

    def test_parse_nul(self):
        self.assertEqual(impact.parse_diff(b"R100\0old name\0new\nname\0D\0delete\0"), [("R100", ("old name", "new\nname")), ("D", ("delete",))])
        with self.assertRaises(ValueError):
            impact.parse_diff(b"R100\0old\0")

    def test_globs(self):
        self.assertTrue(impact.match("remote_worker_gui/src-tauri/Cargo.toml", "remote_worker_gui/**/Cargo.toml"))
        self.assertTrue(impact.match("remote_worker_gui/Cargo.toml", "remote_worker_gui/**/Cargo.toml"))
        self.assertFalse(impact.match("x/remote_worker_protocol.py", "remote_worker_*.py"))

    def test_workflow_build(self):
        r = analyze([("M", (impact.WORKFLOW,))], ["ci-cd.md"])
        self.assertTrue(r["passed"] and r["build"])

    def test_contract_fragment(self):
        self.assertIn("**16384 bajtów**", contracts.fragment("MAX_MESSAGE_BYTES = 16384"))
        self.assertIn("**42 bajtów**", contracts.fragment("MAX_MESSAGE_BYTES = 42"))
        for source in ["MAX_MESSAGE_BYTES = True", "MAX_MESSAGE_BYTES = f()", "MAX_MESSAGE_BYTES = 1\nMAX_MESSAGE_BYTES = 2"]:
            with self.assertRaises(ValueError):
                contracts.fragment(source)

    def test_real_git_three_dot_and_content_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], stderr=subprocess.DEVNULL).decode().strip()
            def put(path, content):
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            git("init", "-q")
            git("config", "user.name", "Docs test")
            git("config", "user.email", "docs-test@example.invalid")
            put(impact.MAP, json.dumps(POLICY))
            for chapter in {c for r in POLICY["rules"] for c in r["chapters"]}:
                put(impact.SRC + chapter, "# " + chapter)
            put("index.html", "before")
            git("add", ".")
            git("commit", "-qm", "base")
            ancestor = git("rev-parse", "HEAD")
            git("checkout", "-qb", "base-advanced")
            put("league.py", "base-only")
            git("add", ".")
            git("commit", "-qm", "advance base")
            base = git("rev-parse", "HEAD")
            git("checkout", "-qb", "feature", ancestor)
            put("index.html", "after")
            git("add", ".")
            git("commit", "-qm", "feature")
            head = git("rev-parse", "HEAD")
            def actual(*args):
                return subprocess.check_output(["git", "-C", tmp, *args])
            def actual_blob(rev, path):
                p = subprocess.run(["git", "-C", tmp, "show", f"{rev}:{path}"], capture_output=True)
                return p.stdout if p.returncode == 0 else None
            with patch.object(impact, "git", actual), patch.object(impact, "blob", actual_blob):
                self.assertEqual(impact.run_gate(base, head, "")["missing"], ["panel.md"])
                put(impact.SRC + "panel.md", "# Changed panel behavior")
                git("add", ".")
                git("commit", "-qm", "docs")
                head = git("rev-parse", "HEAD")
                self.assertTrue(impact.run_gate(base, head, "")["passed"])


if __name__ == "__main__":
    unittest.main()
