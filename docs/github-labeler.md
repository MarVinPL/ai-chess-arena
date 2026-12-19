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
Topic labels: no recurring runs, edit or synchronization handling; manually
removed topic labels are not re-added on later edits. Explicit reruns reapply
the topic rules.

## Etykiety stanu HOLD i BLOCKED (#720)

Workflow obsługuje też zdarzenia edited, reopened i closed. Etykiety `HOLD` i
`BLOCKED` są synchronizowane wyłącznie z jawnych linii w treści:

    Stan etykiet: HOLD            -> HOLD (także DATA HOLD, NO-GO)
    Stan etykiet: BLOCKED         -> BLOCKED
    Stan etykiet: brak            -> zdejmuje HOLD i BLOCKED
    Czeka na: #12, #34            -> BLOCKED, dopóki któraś pozycja jest otwarta

Brak takich linii = automat nie dotyka etykiet stanu. Swobodny tekst,
bloki kodu i cytaty są ignorowane. Po zamknięciu pozycji zależne (z
`Czeka na: #N`) dostają odświeżone `BLOCKED`. Zdejmowane są tylko `HOLD`
i `BLOCKED`, nigdy inne etykiety. Pełny opis: docs/book/src/ci-cd.md.

Validation:
    python3 -m unittest discover -s tests -p test_github_labeler.py -v

After merge, validate on a new Issue and draft PR with owner approval; before
merge, the new default-branch event workflow is not live. Change the rules in
a dedicated Issue/PR. Manual topic corrections remain supported.
