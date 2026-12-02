import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from github_labeler import ALLOWED, api, classify, run

REPO = "MarVinPL/ai-chess-arena"
ROOT = f"repos/{REPO}"

def issue(title="EPIC: Android Worker — aktualizacja APK"):
    return {"action": "opened", "repository": {"full_name": REPO},
            "issue": {"number": 17, "title": title}}

def pr(title="Refactor"):
    return {"action": "opened", "repository": {"full_name": REPO}, "number": 18,
            "pull_request": {"number": 18, "title": title, "base": {"ref": "main"},
                             "head": {"sha": "untrusted", "repo": {"full_name": "fork/repo"}}}}

class LabelerTests(unittest.TestCase):
    def test_issue_topics(self):
        self.assertEqual(classify(issue()["issue"]["title"]), {"epic", "worker", "worker-android", "release"})
    def test_epic_explicit_and_issue_only(self):
        self.assertEqual(classify("[EPIC] LoRA"), {"epic", "lora"})
        self.assertEqual(classify("EPIC: LoRA", is_pr=True), {"lora"})
        self.assertNotIn("epic", classify("fix epic title"))
    def test_polish_titles(self):
        self.assertTrue({"chess", "models", "testing"} <= classify("Test modeli w Szachach Eliminacyjnych"))
        self.assertEqual(classify("SEC: audyt RustSec"), {"security", "research"})
    def test_paths(self):
        self.assertEqual(classify("Refactor", [".github/workflows/test.yml", "web/pieces/king.svg",
            "remote_worker_gui/src-tauri/gen/android/foo", "tests/test_foo.py"], is_pr=True),
            {"ci", "ui", "chess", "worker", "worker-android", "testing"})
    def test_governance_not_inferred(self):
        protected = {"priority:P0", "P1", "deferred", "physical-test", "docs-approved",
                     "docs-rejected", "docs-proposal", "safety", "bug", "enhancement"}
        self.assertFalse(ALLOWED & protected)
        self.assertFalse(classify("P0 P1 FUTURE docs-approved physical-test") & protected)
    def test_unknown_title_no_request(self):
        request = Mock()
        self.assertEqual(run(issue("misc"), "issues", REPO, request), set())
        request.assert_not_called()
    def test_additive_existing_priorities(self):
        request = Mock(side_effect=[{"labels": [{"name": "P1"}, {"name": "worker"}]},
                     [{"name": x} for x in ("P1", "worker", "epic", "worker-android", "release")]])
        self.assertEqual(run(issue(), "issues", REPO, request), {"epic", "worker-android", "release"})
        request.assert_called_with(ROOT + "/issues/17/labels", method="POST",
            payload={"labels": ["epic", "release", "worker-android"]})
    def test_idempotent(self):
        request = Mock(return_value={"labels": [{"name": "P1"}, {"name": "lora"}]})
        self.assertEqual(run(issue("LoRA"), "issues", REPO, request), set())
        request.assert_called_once_with(ROOT + "/issues/17")
    def test_pr_paths_read_from_api_only(self):
        request = Mock(side_effect=[[[{"filename": "remote_worker_gui/src-tauri/gen/android/a"}]],
                     {"labels": [{"name": "priority:P0"}]},
                     [{"name": "worker"}, {"name": "worker-android"}, {"name": "priority:P0"}]])
        self.assertEqual(run(pr(), "pull_request_target", REPO, request), {"worker", "worker-android"})
        self.assertEqual(request.call_args_list[0].args, (ROOT + "/pulls/18/files?per_page=100",))
        self.assertEqual(request.call_args_list[0].kwargs, {"paginate": True})
    def test_untrusted_text_is_data(self):
        request = Mock(side_effect=[{"labels": []}, [{"name": "ci"}]])
        self.assertEqual(run(issue("CI: $(touch /tmp/never) \n::error::fake"), "issues", REPO, request), {"ci"})
        self.assertEqual(request.call_args_list[-1].kwargs["payload"], {"labels": ["ci"]})
    def test_event_guards(self):
        request = Mock()
        event = issue()
        event["action"] = "edited"
        self.assertEqual(run(event, "issues", REPO, request), set())
        event = pr()
        event["pull_request"]["base"]["ref"] = "other"
        self.assertEqual(run(event, "pull_request_target", REPO, request), set())
        event = issue()
        event["repository"]["full_name"] = "other/repo"
        with self.assertRaises(ValueError):
            run(event, "issues", REPO, request)
        request.assert_not_called()
    def test_truncated_paths_no_mutation(self):
        request = Mock(return_value=[[{"filename": "foo"}] * 3000])
        with self.assertRaises(RuntimeError):
            run(pr(), "pull_request_target", REPO, request)
        request.assert_called_once()
    def test_api_error_no_mutation(self):
        request = Mock(side_effect=RuntimeError("API error"))
        with self.assertRaises(RuntimeError):
            run(issue(), "issues", REPO, request)
        request.assert_called_once()
    def test_unacknowledged_label_fails(self):
        request = Mock(side_effect=[{"labels": []}, []])
        with self.assertRaises(RuntimeError):
            run(issue("LoRA"), "issues", REPO, request)
    @patch("github_labeler.subprocess.run")
    def test_api_no_shell(self, execute):
        execute.return_value = Mock(returncode=0, stdout="[]")
        api(ROOT + "/issues/17/labels", method="POST", payload={"labels": ["ci"]})
        args, kwargs = execute.call_args
        self.assertEqual(args[0], ["gh", "api", "--method", "POST", ROOT + "/issues/17/labels", "--input", "-"])
        self.assertNotIn("shell", kwargs)
        self.assertEqual(kwargs["input"], '{"labels": ["ci"]}')

if __name__ == "__main__":
    unittest.main()
