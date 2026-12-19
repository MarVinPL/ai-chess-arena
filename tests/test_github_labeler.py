import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from github_labeler import ALLOWED, STATE_LABELS, api, classify, run, run_state, state_markers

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

def state_event(action="edited", body="", number=17, kind="issues"):
    if kind == "issues":
        return {"action": action, "repository": {"full_name": REPO},
                "issue": {"number": number, "title": "x", "body": body}}
    return {"action": action, "repository": {"full_name": REPO}, "number": number,
            "pull_request": {"number": number, "title": "x", "body": body,
                             "base": {"ref": "main"}}}

def labels(*names):
    return [{"name": n} for n in names]

class FakeGitHub:
    """Minimal stateful API double: issues with state and labels."""
    def __init__(self, issues, search=()):
        self.issues = issues
        self.search = list(search)
        self.calls = []
    def __call__(self, endpoint, *, method="GET", payload=None, paginate=False):
        self.calls.append((method, endpoint, payload))
        if endpoint.startswith("search/issues?"):
            assert method == "GET" and paginate
            return [{"total_count": len(self.search), "items": self.search}]
        parts = endpoint.split("/")
        number = int(parts[4])
        issue = self.issues[number]
        if method == "GET" and len(parts) == 5:
            return {"state": issue["state"], "labels": labels(*issue["labels"])}
        if method == "POST" and parts[5:] == ["labels"]:
            issue["labels"] |= set(payload["labels"])
            return labels(*issue["labels"])
        if method == "DELETE" and parts[5] == "labels":
            issue["labels"].discard(parts[6])
            return labels(*issue["labels"])
        raise AssertionError(f"unexpected call {method} {endpoint}")
    def mutations(self):
        return [c for c in self.calls if c[0] != "GET"]

class StateLabelTests(unittest.TestCase):
    def test_markers_require_dedicated_lines(self):
        for body in ("Wszystkie HOLD pozostają, RELEASE NO-GO.", "Status: HOLD / DEFERRED",
                     "**Stan:** PR #296 OPEN", "Zakres nie czeka na #359.",
                     "```\nStan etykiet: HOLD\n```", "> Stan etykiet: HOLD", "", None):
            self.assertIsNone(state_markers(body), body)
    def test_marker_values(self):
        m = state_markers("**Stan etykiet:** DATA HOLD, BLOCKED")
        self.assertTrue(m["hold"] and m["blocked"])
        m = state_markers("- Stan etykiet: NO-GO")
        self.assertTrue(m["hold"] and not m["blocked"])
        m = state_markers("Stan etykiet: brak (decyzja GO/NO-GO później)")
        self.assertFalse(m["hold"] or m["blocked"])
        m = state_markers("Czeka na: #12, #34 oraz https://x/issues/5 &#9;")
        self.assertEqual((m["stan"], m["waits"]), (False, [12, 34]))
        self.assertFalse(state_markers("Stan etykiet: HOLDING, unblocked")["hold"])
    def test_no_marker_never_touches_manual_labels(self):
        gh = FakeGitHub({17: {"state": "open", "labels": {"HOLD", "BLOCKED", "ci"}}})
        self.assertEqual(run_state(state_event(body="IMPLEMENTATION HOLD"), "issues", REPO, gh), set())
        self.assertEqual(gh.calls, [])
    def test_edit_adds_hold_and_keeps_other_labels(self):
        gh = FakeGitHub({17: {"state": "open", "labels": {"ci", "kolejka: A", "P1"}}})
        self.assertEqual(run_state(state_event(body="Stan etykiet: HOLD"), "issues", REPO, gh),
                         {"#17+HOLD"})
        self.assertEqual(gh.issues[17]["labels"], {"ci", "kolejka: A", "P1", "HOLD"})
        self.assertEqual(gh.mutations(), [("POST", ROOT + "/issues/17/labels", {"labels": ["HOLD"]})])
    def test_edit_removes_only_state_labels(self):
        gh = FakeGitHub({17: {"state": "open", "labels": {"HOLD", "BLOCKED", "ci"}}})
        self.assertEqual(run_state(state_event(body="Stan etykiet: aktywne"), "issues", REPO, gh),
                         {"#17-HOLD", "#17-BLOCKED"})
        self.assertEqual(gh.issues[17]["labels"], {"ci"})
    def test_waits_alone_governs_only_blocked(self):
        gh = FakeGitHub({17: {"state": "open", "labels": {"HOLD"}},
                         12: {"state": "open", "labels": set()}, 13: {"state": "closed", "labels": set()}})
        self.assertEqual(run_state(state_event(body="Czeka na: #12, #13"), "issues", REPO, gh),
                         {"#17+BLOCKED"})
        self.assertEqual(gh.issues[17]["labels"], {"HOLD", "BLOCKED"})
        gh.issues[12]["state"] = "closed"
        self.assertEqual(run_state(state_event(body="Czeka na: #12, #13"), "issues", REPO, gh),
                         {"#17-BLOCKED"})
        self.assertEqual(gh.issues[17]["labels"], {"HOLD"})
    def test_self_reference_ignored_and_idempotent(self):
        gh = FakeGitHub({17: {"state": "open", "labels": {"BLOCKED"}}})
        self.assertEqual(run_state(state_event(body="Stan etykiet: BLOCKED\nCzeka na: #17"),
                                   "issues", REPO, gh), set())
        self.assertEqual(gh.mutations(), [])
    def test_pr_edit_and_reopen(self):
        gh = FakeGitHub({18: {"state": "open", "labels": set()}})
        event = state_event("reopened", "Stan etykiet: HOLD", 18, "pr")
        self.assertEqual(run_state(event, "pull_request_target", REPO, gh), {"#18+HOLD"})
        event["pull_request"]["base"]["ref"] = "other"
        self.assertEqual(run_state(event, "pull_request_target", REPO, gh), set())
    def test_closed_refreshes_dependents_only(self):
        gh = FakeGitHub({
            30: {"state": "closed", "labels": set()},
            40: {"state": "open", "labels": {"BLOCKED", "HOLD"}},
            41: {"state": "open", "labels": {"BLOCKED"}},
            42: {"state": "open", "labels": {"BLOCKED"}},
            31: {"state": "open", "labels": set()}},
            search=[{"number": 40, "body": "Czeka na: #30", "labels": labels("BLOCKED", "HOLD")},
                    {"number": 41, "body": "Czeka na: #30, #31", "labels": labels("BLOCKED")},
                    {"number": 42, "body": "Zakres czeka na #30, ale bez znacznika",
                     "labels": labels("BLOCKED")}])
        self.assertEqual(run_state(state_event("closed", number=30), "issues", REPO, gh), {"#40-BLOCKED"})
        self.assertEqual(gh.issues[40]["labels"], {"HOLD"})
        self.assertEqual(gh.issues[41]["labels"], {"BLOCKED"})
        self.assertEqual(gh.issues[42]["labels"], {"BLOCKED"})
        self.assertEqual(gh.issues[30]["labels"], set())
    def test_state_guards_and_limits(self):
        gh = FakeGitHub({})
        self.assertEqual(run_state(state_event("labeled", "Stan etykiet: HOLD"), "issues", REPO, gh), set())
        event = state_event(body="Stan etykiet: HOLD")
        event["repository"]["full_name"] = "other/repo"
        with self.assertRaises(ValueError):
            run_state(event, "issues", REPO, gh)
        many = "Czeka na: " + " ".join(f"#{n}" for n in range(100, 125))
        gh = FakeGitHub({17: {"state": "open", "labels": set()}})
        with self.assertRaises(RuntimeError):
            run_state(state_event(body=many), "issues", REPO, gh)
        self.assertEqual(gh.mutations(), [])
    def test_state_labels_outside_topic_rules(self):
        self.assertFalse(ALLOWED & STATE_LABELS)
        self.assertFalse(classify("HOLD BLOCKED NO-GO") & STATE_LABELS)
        self.assertEqual(run(state_event(body="Stan etykiet: HOLD"), "issues", REPO, Mock()), set())

if __name__ == "__main__":
    unittest.main()
