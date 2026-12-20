import importlib.util
from pathlib import Path
import subprocess
import os
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "cache_maintenance", ROOT / "scripts/github_cache_maintenance.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def entry(i, ref, size=100):
    return dict(id=i, ref=ref, key="v0-rust-test", version="v1",
                size_in_bytes=size, last_accessed_at="2026-12-01T00:00:00Z")


class Fake:
    def __init__(self):
        self.entries = [entry(1, "refs/heads/main"), entry(2, "refs/pull/42/merge"),
                        entry(3, "refs/pull/43/merge"), entry(4, "refs/heads/feature"),
                        entry(5, "refs/tags/v1"), entry(6, "refs/pull/42/head")]
        self.states = {42: "closed", 43: "open"}
        self.active = False
        self.stale = False
        self.change = False
        self.reopen = False
        self.calls = []
        self.inventory_calls = 0

    def pages(self, path, field):
        self.calls.append(path)
        if path.startswith("actions/runs?"):
            return [{"id": 99}] if self.active else []
        self.inventory_calls += 1
        return self.entries + ([entry(7, "refs/pull/42/merge")] if
                               self.change and self.inventory_calls > 1 else [])

    def get(self, path, **params):
        self.calls.append(path)
        if path == "actions/cache/usage":
            return {"active_caches_count": 7 if self.stale else 6,
                    "active_caches_size_in_bytes": 600}
        if path == "actions/runs/99":
            return {"id": 99, "path": ".github/workflows/github-cache-maintenance.yml",
                    "event": "workflow_dispatch", "head_branch": "main",
                    "head_sha": "abc", "status": "in_progress"}
        if path.startswith("pulls/"):
            n = int(path.split("/")[1])
            state = "open" if self.reopen and n == 42 and self.calls.count(path) > 1 else self.states[n]
            return {"number": n, "state": state}
        raise AssertionError(path)


class TestPlan(unittest.TestCase):
    def setUp(self):
        # Synthetic plans must not inherit the enclosing Python CI identity.
        # Explicit identity tests below opt in; cleanup restores the environment.
        self.enterContext(patch.dict(os.environ))
        for name in ("GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITHUB_SHA"):
            os.environ.pop(name, None)

    def test_protection_and_duplicates(self):
        r = mod.report(Fake())
        self.assertEqual([x["id"] for x in r["candidates"]], [2])
        self.assertEqual([x["id"] for x in r["protected"]], [1, 3, 4, 5, 6])
        self.assertEqual(r["candidate_bytes"], 100)
        self.assertEqual(r["families"]["rust"], {"count": 6, "bytes": 600})
        self.assertEqual(r["potential_duplicate_ids"], [[1, 2, 3, 4, 5, 6]])
        self.assertFalse(r["deletion_enabled"])
        self.assertFalse(r["administrative_limit_verified"])

    def test_idempotent_plan(self):
        self.assertEqual(mod.report(Fake()), mod.report(Fake()))

    def test_stale_usage(self):
        f = Fake()
        f.stale = True
        r = mod.report(f)
        self.assertFalse(r["usage_consistent"])
        self.assertIn("usage discrepancy", r["blocked"])

    def test_active_runs(self):
        f = Fake()
        f.active = True
        r = mod.report(f)
        self.assertIn("active workflow runs", r["blocked"])

    def test_verified_self_exclusion(self):
        f = Fake()
        f.active = True
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "99",
                                     "GITHUB_SHA": "abc"}):
            self.assertEqual(mod.report(f)["possible_writer_run_ids"], [])

    def test_other_runs_remain_blocked(self):
        f = Fake()
        original = f.pages
        def pages(path, field):
            if path.startswith("actions/runs?"):
                return [{"id": 99}, {"id": 100}]
            return original(path, field)
        f.pages = pages
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "99",
                                     "GITHUB_SHA": "abc"}):
            self.assertEqual(mod.report(f)["possible_writer_run_ids"], [100])

    def test_unverified_self_fails_closed(self):
        f = Fake()
        f.active = True
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "99",
                                     "GITHUB_SHA": "wrong"}):
            with self.assertRaises(mod.AuditError):
                mod.report(f)

    def test_missing_self_identity_fails_closed(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            with self.assertRaisesRegex(mod.AuditError, "Missing current run identity"):
                mod.report(Fake())

    def test_non_maintenance_identity_fails_closed(self):
        f = Fake()
        original = f.get

        def get(path, **params):
            result = original(path, **params)
            if path == "actions/runs/99":
                result["path"] = ".github/workflows/python-tests.yml"
                result["event"] = "pull_request"
            return result

        with patch.object(f, "get", side_effect=get):
            with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "99",
                                         "GITHUB_SHA": "abc"}):
                with self.assertRaisesRegex(mod.AuditError, "Unverified maintenance run identity"):
                    mod.report(f)

    def test_reopen(self):
        f = Fake()
        f.reopen = True
        with self.assertRaises(mod.AuditError):
            mod.report(f)

    def test_concurrent_save(self):
        f = Fake()
        f.change = True
        with self.assertRaises(mod.AuditError):
            mod.report(f)

    def test_unknown_pr_state(self):
        f = Fake()
        f.states[42] = "unknown"
        with self.assertRaises(mod.AuditError):
            mod.report(f)

    def test_permission_and_api_failure(self):
        for error in (403, 404, 429, 500):
            with self.subTest(error=error):
                with patch.object(mod.subprocess, "run",
                                  side_effect=subprocess.CalledProcessError(error, "gh")):
                    with self.assertRaises(mod.AuditError):
                        mod.GitHub("owner/repo").get("actions/caches")

    def test_invalid_budget(self):
        for value in (0, -1, 11, float("nan")):
            with self.assertRaises(mod.AuditError):
                mod.report(Fake(), value)

    def test_thresholds(self):
        for size, level in ((6, "normal"), (7, "warning"), (8, "high"), (9, "critical")):
            f = Fake()
            f.entries[0]["size_in_bytes"] = size * mod.GIB
            self.assertEqual(mod.report(f)["level"], level)
        self.assertEqual(mod.report(Fake(), 5)["planning_limit_gib"], 5)

    def test_invalid_metadata(self):
        f = Fake()
        f.entries[0]["size_in_bytes"] = -1
        with self.assertRaises(mod.AuditError):
            mod.report(f)


class TestDeletion(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        for name in ("GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITHUB_SHA"):
            os.environ.pop(name, None)

    def deleting(self, fake):
        fake.deleted = []
        fake.delete = fake.deleted.append
        return fake

    def test_deletes_only_closed_pr_caches(self):
        f = self.deleting(Fake())
        result = mod.delete_candidates(f, mod.report(f))
        self.assertEqual(f.deleted, ["actions/caches/2"])
        self.assertEqual(result, {"deleted": 1, "freed_bytes": 100})

    def test_active_runs_block_deletion(self):
        f = self.deleting(Fake())
        f.active = True
        with self.assertRaisesRegex(mod.AuditError, "active workflow runs"):
            mod.delete_candidates(f, mod.report(f))
        self.assertEqual(f.deleted, [])

    def test_usage_discrepancy_blocks_deletion(self):
        f = self.deleting(Fake())
        f.stale = True
        with self.assertRaisesRegex(mod.AuditError, "usage discrepancy"):
            mod.delete_candidates(f, mod.report(f))
        self.assertEqual(f.deleted, [])

    def test_own_maintenance_run_does_not_block(self):
        f = self.deleting(Fake())
        f.active = True
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "99",
                                     "GITHUB_SHA": "abc"}):
            result = mod.delete_candidates(f, mod.report(f))
        self.assertEqual(result["deleted"], 1)

    def test_refuses_non_pr_candidate(self):
        f = self.deleting(Fake())
        plan = mod.report(f)
        plan["candidates"][0]["ref"] = "refs/heads/main"
        with self.assertRaises(mod.AuditError):
            mod.delete_candidates(f, plan)
        self.assertEqual(f.deleted, [])


class TestTransport(unittest.TestCase):
    def test_get_only(self):
        with patch.object(mod.subprocess, "run") as run:
            run.return_value.stdout = "{}"
            mod.GitHub("owner/repo").get("actions/caches", page=2)
            self.assertEqual(run.call_args.args[0][:4], ["gh", "api", "--method", "GET"])

    def test_query_and_hostname(self):
        with patch.object(mod.subprocess, "run") as run:
            run.return_value.stdout = "{}"
            mod.GitHub("owner/repo").get("actions/runs?status=queued", page=2)
            args = run.call_args.args[0]
            self.assertEqual(args[4:6], ["--hostname", "github.com"])
            self.assertEqual(args[-1], "repos/owner/repo/actions/runs?status=queued&page=2")

    def test_pagination(self):
        api = mod.GitHub("owner/repo")
        with patch.object(api, "get", side_effect=[
            {"total_count": 101, "items": [{"id": i} for i in range(100)]},
            {"total_count": 101, "items": [{"id": 100}]},
        ]):
            self.assertEqual(len(api.pages("test", "items")), 101)

    def test_pagination_duplicate(self):
        api = mod.GitHub("owner/repo")
        with patch.object(api, "get", return_value={
            "total_count": 2, "items": [{"id": 1}, {"id": 1}]}):
            with self.assertRaises(mod.AuditError):
                api.pages("test", "items")

    def test_pagination_incomplete(self):
        api = mod.GitHub("owner/repo")
        with patch.object(api, "get", return_value={"total_count": 2, "items": []}):
            with self.assertRaises(mod.AuditError):
                api.pages("test", "items")

    def test_pagination_changed_total(self):
        api = mod.GitHub("owner/repo")
        with patch.object(api, "get", side_effect=[
            {"total_count": 2, "items": [{"id": 1}]},
            {"total_count": 3, "items": [{"id": 2}]},
        ]):
            with self.assertRaises(mod.AuditError):
                api.pages("test", "items")

    def test_workflow_write_only_in_opt_in_cleanup(self):
        text = (ROOT / ".github/workflows/github-cache-maintenance.yml").read_text()
        self.assertIn("workflow_dispatch:", text)
        self.assertNotIn("schedule:", text)
        self.assertNotIn("pull_request_target:", text)
        self.assertIn("permissions: {}", text)
        audit, cleanup = text.split("\n  cleanup:\n")
        self.assertNotIn("actions: write", audit)
        self.assertNotIn("--delete", audit)
        self.assertEqual(text.count("actions: write"), 1)
        self.assertIn("if: github.ref == 'refs/heads/main' && inputs.delete", cleanup)
        self.assertIn("needs: audit", cleanup)
        self.assertIn("--delete", cleanup)
        self.assertEqual(text.count("github.ref == 'refs/heads/main'"), 2)
        self.assertEqual(text.count("persist-credentials: false"), 2)

    def test_delete_uses_delete_method_and_exact_path(self):
        with patch.object(mod.subprocess, "run") as run:
            mod.GitHub("owner/repo").delete("actions/caches/7")
            args = run.call_args.args[0]
            self.assertEqual(args[:4], ["gh", "api", "--method", "DELETE"])
            self.assertEqual(args[-1], "repos/owner/repo/actions/caches/7")
        for bad in ("actions/caches", "actions/caches/0", "actions/caches/7/x",
                    "actions/runs/7", "actions/caches?key=x"):
            with self.subTest(path=bad):
                with self.assertRaises(mod.AuditError):
                    mod.GitHub("owner/repo").delete(bad)


if __name__ == "__main__":
    unittest.main()
