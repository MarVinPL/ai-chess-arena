"""Read-only qualification of manual CI evidence on synthetic GitHub responses."""
from copy import deepcopy
import json
import sys

import pytest

from tools import android_release_registry as registry

SHA = "a" * 40
REPO = registry.REPOSITORY
SPECS = {
    "python-tests.yml": ("tests", "ubuntu-latest", ["Checkout", "Run complete test suite"]),
    "worker-rust-tests.yml": ("rust-unit-tests", "ubuntu-24.04",
                             ["Run Rust library tests (no desktop packaging)"]),
    "worker-multiplatform.yml": ("android_main / apk", "ubuntu-24.04",
                                 ["Recheck manual exact-main admission after queue",
                                  "Recheck manual exact main immediately before compilation",
                                  "Compile Android Worker", "Verify signature and SHA-256"]),
}


class FakeManualCI:
    def __init__(self):
        self.routes = []
        self.data = {
            "pulls/623": {"number": 623, "state": "closed", "merged": True,
                          "merge_commit_sha": SHA,
                          "base": {"ref": "main", "repo": {"full_name": REPO}},
                          "head": {"sha": "c" * 40, "repo": {"full_name": REPO}}},
            "git/ref/heads/main": {"ref": "refs/heads/main",
                                   "object": {"type": "commit", "sha": SHA}},
        }
        self.runs = {}
        self.jobs = {}
        for number, (workflow, (name, label, steps)) in enumerate(SPECS.items(), 1):
            path = ".github/workflows/" + workflow
            self.data["actions/workflows/" + workflow] = {"id": number, "path": path}
            run = {"id": number * 100, "run_number": 2, "run_attempt": 3,
                   "workflow_id": number, "path": path, "event": "workflow_dispatch",
                   "head_sha": SHA, "head_branch": "main", "status": "completed",
                   "conclusion": "success", "repository": {"full_name": REPO},
                   "head_repository": {"full_name": REPO}}
            old = {**run, "id": run["id"] - 1, "run_number": 1}
            listing = {"total_count": 2, "workflow_runs": [old, run]}
            self.runs[workflow] = listing
            self.data[f"actions/workflows/{workflow}/runs?head_sha={SHA}&event=workflow_dispatch&per_page=100"] = listing

            def job(job_id, job_name, required_steps, conclusion="success"):
                return {"id": job_id, "name": job_name, "run_id": run["id"],
                        "run_attempt": 3, "head_sha": SHA, "head_branch": "main",
                        "status": "completed", "conclusion": conclusion, "labels": [label],
                        "runner_name": "GitHub Actions 1",
                        "steps": [{"name": step, "status": "completed", "conclusion": "success"}
                                  for step in required_steps]}

            jobs = [job(number * 1000, name, steps)]
            if workflow == "worker-multiplatform.yml":
                jobs += [job(3001, "detect", ["Admit exact-main manual compile-only"])]
                jobs += [job(3002 + i, skipped, [], "skipped")
                         for i, skipped in enumerate(("linux", "windows", "android", "prune"))]
            self.jobs[workflow] = {"total_count": len(jobs), "jobs": jobs}
            self.data[f"actions/runs/{run['id']}/attempts/3/jobs?per_page=100"] = self.jobs[workflow]

    def __call__(self, route, *, body=None, pages=False):
        assert body is None and not pages
        self.routes.append(route)
        return deepcopy(self.data[route])


def request():
    return registry.release_identity("623", SHA, SHA, "0.1.5", "Pre-release", "7")


def test_exact_manual_run_attempt_job_and_read_only_cli(monkeypatch, capsys):
    api = FakeManualCI()
    evidence = registry.verify_test_ci(api, request(), source_kind="merged-main")
    assert len(evidence) == 3
    assert [(row["run_id"], row["run_attempt"], row["job_id"]) for row in evidence] == [
        (100, 3, 1000), (200, 3, 2000), (300, 3, 3000)]
    assert all(row["repository"] == REPO and row["source_sha"] == SHA
               and row["event"] == "workflow_dispatch" for row in evidence)
    monkeypatch.setattr(registry.GitHub, "api", lambda self, route: api(route))
    monkeypatch.setattr(sys, "argv", ["registry", "verify-ci", "--ci-source-kind", "merged-main"])
    for key, value in {"GITHUB_REPOSITORY": REPO, "PR_NUMBER": "623",
                       "SOURCE_SHA": SHA, "GITHUB_SHA": SHA, "APP_VERSION": "0.1.5",
                       "RELEASE_CHANNEL": "Pre-release", "TEST_NUMBER": "7"}.items():
        monkeypatch.setenv(key, value)
    registry.main()
    qualification = json.loads(capsys.readouterr().out)
    assert qualification["ci"] == evidence
    assert qualification["release_authorized"] is False
    assert qualification["source"] == {"repository": REPO, "pr": "623",
                                      "source_kind": "merged-main", "source_sha": SHA,
                                      "workflow_sha": SHA}
    assert api.routes.count("git/ref/heads/main") == 2
    assert all(route.startswith("actions/") or route in ("pulls/623", "git/ref/heads/main")
               for route in api.routes)


@pytest.mark.parametrize("fault", [
    "workflow", "run_sha", "run_repo", "head_repo", "branch", "event",
    "workflow_id", "latest_fail", "latest_pending", "run_attempt",
    "incomplete_runs", "duplicate_run", "incomplete_jobs", "duplicate_job",
    "job_id", "job_run", "job_attempt", "job_sha", "job_branch",
    "job_skipped", "job_failed", "runner", "step_skipped", "step_missing",
    "detect_failed", "desktop_selected", "prune_selected", "race",
])
def test_manual_ci_fail_closed(fault):
    api = FakeManualCI()
    wf = "worker-multiplatform.yml"
    listing = api.runs[wf]
    run = listing["workflow_runs"][-1]
    page = api.jobs[wf]
    job = page["jobs"][0]
    if fault == "workflow":
        api.data["actions/workflows/" + wf]["path"] = ".github/workflows/other.yml"
    elif fault == "run_sha":
        run["head_sha"] = "b" * 40
    elif fault == "run_repo":
        run["repository"] = {"full_name": "other/repo"}
    elif fault == "head_repo":
        run["head_repository"] = {"full_name": "other/repo"}
    elif fault == "branch":
        run["head_branch"] = "other"
    elif fault == "event":
        run["event"] = "push"
    elif fault == "workflow_id":
        run["workflow_id"] = 99
    elif fault == "latest_fail":
        run["conclusion"] = "failure"
    elif fault == "latest_pending":
        run["status"] = "in_progress"
    elif fault == "run_attempt":
        run["run_attempt"] = 0
    elif fault == "incomplete_runs":
        listing["total_count"] += 1
    elif fault == "duplicate_run":
        listing["workflow_runs"][0]["run_number"] = 2
    elif fault == "incomplete_jobs":
        page["total_count"] += 1
    elif fault == "duplicate_job":
        page["jobs"].append({**job, "id": 9999})
        page["total_count"] += 1
    elif fault == "job_id":
        job["id"] = 0
    elif fault == "job_run":
        job["run_id"] = 9999
    elif fault == "job_attempt":
        job["run_attempt"] = 2
    elif fault == "job_sha":
        job["head_sha"] = "b" * 40
    elif fault == "job_branch":
        job["head_branch"] = "other"
    elif fault == "job_skipped":
        job["conclusion"] = "skipped"
    elif fault == "job_failed":
        job["conclusion"] = "failure"
    elif fault == "runner":
        job["labels"] = ["self-hosted"]
    elif fault == "step_skipped":
        job["steps"][-2]["conclusion"] = "skipped"
    elif fault == "step_missing":
        job["steps"].pop()
    elif fault == "detect_failed":
        page["jobs"][1]["conclusion"] = "failure"
    elif fault == "desktop_selected":
        page["jobs"][2]["conclusion"] = "success"
    elif fault == "prune_selected":
        page["jobs"][-1]["conclusion"] = "success"
    reader = api
    if fault == "race":
        def reader(route):
            result = api(route)
            if route.startswith("actions/runs/300/"):
                run["run_attempt"] += 1
            return result
    with pytest.raises(registry.RegistryError):
        registry.verify_test_ci(reader, request(), source_kind="merged-main")


def test_manual_ci_not_available_to_mutating_cli(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setattr(sys, "argv",
                        ["registry", "reserve", "--remote-writes", "--allocation-journal",
                         "--ci-source-kind", "merged-main"])
    def no_api(*args, **kwargs):
        pytest.fail("unexpected API access")
    monkeypatch.setattr(registry.GitHub, "__init__", no_api)
    with pytest.raises(SystemExit) as exc:
        registry.main()
    assert exc.value.code != 0


def test_manual_ci_requires_exact_workflow_sha():
    with pytest.raises(registry.RegistryError, match="exact workflow SHA"):
        registry.verify_test_ci(FakeManualCI(), {**request(), "workflow_sha": "b" * 40},
                                source_kind="merged-main")


@pytest.mark.parametrize("fault", ["wrong_pr", "fork", "base_repo", "base_ref", "unmerged",
                                   "merge_sha", "main_sha", "main_ref", "main_type"])
def test_manual_source_qualification_denies_invalid_source(fault):
    api = FakeManualCI()
    pr = api.data["pulls/623"]
    main = api.data["git/ref/heads/main"]
    if fault == "wrong_pr":
        pr["number"] = 624
    elif fault == "fork":
        pr["head"]["repo"]["full_name"] = "other/repo"
    elif fault == "base_repo":
        pr["base"]["repo"]["full_name"] = "other/repo"
    elif fault == "base_ref":
        pr["base"]["ref"] = "feature"
    elif fault == "unmerged":
        pr["merged"] = False
    elif fault == "merge_sha":
        pr["merge_commit_sha"] = "b" * 40
    elif fault == "main_sha":
        main["object"]["sha"] = "b" * 40
    elif fault == "main_ref":
        main["ref"] = "refs/heads/feature"
    elif fault == "main_type":
        main["object"]["type"] = "tag"
    with pytest.raises(registry.RegistryError):
        registry.qualify_manual_release(api, request())
    assert not any(route.startswith("actions/") for route in api.routes)


def test_main_changes_while_ci_is_being_qualified():
    api = FakeManualCI()

    def reader(route):
        result = api(route)
        if route.startswith("actions/runs/300/"):
            api.data["git/ref/heads/main"]["object"]["sha"] = "b" * 40
        return result

    with pytest.raises(registry.RegistryError, match="main changed"):
        registry.qualify_manual_release(reader, request())


def test_source_kind_is_explicit_not_inferred_from_equal_sha():
    api = FakeManualCI()
    pr = api.data["pulls/623"]
    pr.update(state="open", merged=False)
    pr["head"]["sha"] = SHA
    assert registry.qualify_release_source(api, request(), "pr-head")["source_kind"] == "pr-head"
    with pytest.raises(registry.RegistryError, match="merged source"):
        registry.qualify_release_source(api, request(), "merged-main")
    latest = registry.release_identity("623", SHA, SHA, "0.1.5", "Latest", "7")
    with pytest.raises(registry.RegistryError, match="PR head"):
        registry.qualify_release_source(api, latest, "pr-head")
    with pytest.raises(registry.RegistryError, match="unknown source"):
        registry.qualify_release_source(api, request(), "unknown")


@pytest.mark.parametrize("fault", ["new_failure", "new_attempt", "new_success"])
def test_combined_ci_rechecks_earlier_workflows(fault):
    api = FakeManualCI()
    changed = False

    def reader(route):
        nonlocal changed
        result = api(route)
        if route.startswith("actions/runs/300/") and not changed:
            changed = True
            listing = api.runs["python-tests.yml"]
            last = listing["workflow_runs"][-1]
            if fault == "new_attempt":
                last["run_attempt"] += 1
            else:
                listing["workflow_runs"].append({
                    **last, "id": 101, "run_number": 3,
                    "conclusion": "failure" if fault == "new_failure" else "success",
                })
                listing["total_count"] += 1
        return result

    with pytest.raises(registry.RegistryError):
        registry.verify_test_ci(reader, request(), source_kind="merged-main")
    assert changed


def test_manual_ci_step_names_match_checked_in_workflows():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / ".github/workflows"
    for workflow, (_, _, steps) in SPECS.items():
        path = "android-worker-apk.yml" if workflow == "worker-multiplatform.yml" else workflow
        names = {line.strip().removeprefix("- name: ") for line in (root / path).read_text().splitlines()
                 if line.strip().startswith("- name: ")}
        assert set(steps) <= names
    assert "- name: Admit exact-main manual compile-only" in (root / "worker-multiplatform.yml").read_text()


def test_explicit_latest_source_retains_historical_policy():
    api = FakeManualCI()
    latest = registry.release_identity("623", SHA, SHA, "0.1.5", "Latest", "7")
    api.data["git/ref/heads/main"]["object"]["sha"] = "b" * 40
    assert registry.qualify_release_source(api, latest, "merged-main")["source_kind"] == "merged-main"
    assert "git/ref/heads/main" not in api.routes
