# Automatic GitHub topic labels

New Issues and new PRs targeting main receive conservative topic labels from
their title, and for PRs from the changed-file list via the GitHub API.
Existing labels are preserved; unknown topics remain for manual triage.
EPIC is inferred only from an explicit Issue title prefix.
Priority, approval, deferred/physical-test, safety and other governance labels
are never assigned by automation. It cannot change the work queue, approve or
merge PRs, publish releases, or close issues.

The workflow uses a standard GitHub-hosted Linux runner (public repository),
the existing pinned checkout SHA, Python's standard library and runner gh CLI.
No new secret or action allowlist change is necessary.
pull_request_target checks out only github.sha (the base commit), never a
PR/fork head, and treats title and file paths solely as data.
Token scope is contents read and Issue/PR label writes.
API failures or potentially truncated PR file lists fail rather than guess.
No recurring runs, edits or synchronization events; manually removed labels
are not re-added on later edits. Explicit reruns reapply the topic rules.

Validation:
    python3 -m unittest discover -s tests -p test_github_labeler.py -v

After merge, validate on a new Issue and draft PR with owner approval; before
merge, the new default-branch event workflow is not live. Change the rules in
a dedicated Issue/PR. Manual topic corrections remain supported.
