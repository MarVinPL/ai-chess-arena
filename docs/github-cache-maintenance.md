# GitHub Actions Cache maintenance — #578

Stage 2D: read-only implementation. No deletion transport exists. The workflow
has only a manual dispatch trigger, a main-ref guard, pinned checkout with no
persisted credentials, and explicit read permissions. No dispatch was executed.
Do not enable scheduling, PR-close triggers, write permissions or deletion
without separate owner approval.

Run the inventory locally using existing authenticated GitHub CLI access:

    python3 scripts/github_cache_maintenance.py --repo MarVinPL/ai-chess-arena

Optional --planning-limit-gib lowers the assumed budget (maximum 10 GiB).
This is not verification of the administrative quota. Output is JSON; optional
--summary writes a compact Actions summary. No archive is downloaded.
Candidates are exact refs/pull/N/merge whose PR state is closed; other refs are
protected. Potential duplicate IDs share a key and version, not proven bytes.
The report double-checks inventory and PR states, rejects incomplete pagination,
and exposes delayed usage counters. Any active run is a conservative blocker,
except the current maintenance run after validating its run ID, workflow path,
event, main branch, SHA and status against the API. All other active run IDs
are conservatively treated as possible writers, including other maintenance runs.
The controller samples active runs twice. This deliberately does not claim that a
candidate is safe to delete. Future activation must distinguish the maintenance
run from possible writers using the verified identity contract, verify current jobs/ref state and IDs immediately
before deletion, handle partial failure/reconciliation, and document the residual
non-atomic reopen/delete race. No automatic pruning of main or other branches.

## Evidence — stage 2D

Base b7c45f4555c616d963426a6ab23496ae00d5b478.
Local stdlib unittest: 17 tests PASS (pagination, protection, duplicate groups,
reopen, concurrent save, stale usage, active runs, API failures, budget,
GET-only transport, manual read-only workflow).
Live read-only inventory using existing VPS CLI: 35 entries, 5,519,282,716 bytes;
aggregate usage agrees; 20,116,920 candidate bytes; queued/in_progress/pending
runs observed; deletion disabled. This is a snapshot, not a workflow-token test.
Repository Actions enabled, selected action policy, default write permissions;
the new workflow explicitly requests only read permissions. Actual workflow
token access and administrative quota remain unverified.
No heavy builds, no CI dispatch, no actual cleanup, no release modifications.


## Stage 2D.6 — security review

Administrative GET actions/cache/storage-limit returned HTTP 402 (payment
method required); no billing or quota changes made. The 10 GiB value remains
a planning assumption. Explicit read permissions are consistent with the
intended GET-only workflow; actual GITHUB_TOKEN access remains untested.
The existing auto-label run 46992105552 failed before job creation:
zero jobs, zero check runs, logs unavailable. Root cause unconfirmed;
no changes to unrelated workflow.

GET transport now explicitly targets github.com. Output JSON is single-line
and ASCII-escaped to avoid interpreting untrusted metadata as workflow commands.
Active runs are paginated, deduplicated and sampled twice; only the current
API-verified maintenance run is excluded. No DELETE transport or activation.
21 local unittest tests PASS; live inventory 35 entries / 5519282716 bytes,
aggregate usage consistent, possible writers detected. No CI dispatch.

## Synchronization with current main — #338 / #339

The controller and its read-only workflow are unchanged. Both standard and
isolated Python CI retain the main branch's hosted-only runner and hash-locked
dev bootstrap into a dedicated venv; neither requests remote pip caching.
The bootstrap's explicit --no-cache-dir is authoritative in both modes (it
filters inherited PIP_* environment variables). The historical isolated
dispatch input remains available without new cache privileges. The complete
pytest suite remains mandatory. No maintenance workflow was dispatched, no
live inventory was repeated, and no cleanup or cache activation is authorized.
The GitHub cache planning budget is independent of the VPS system reserve of
10,000,000,000 bytes. Administrative quota and operational acceptance remain HOLD.
