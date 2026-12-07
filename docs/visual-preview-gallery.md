# Visual Preview gallery (#565 / #569)

Stage 6B is a local, read-only consumer of existing capture artifacts. It does
not call GitHub, launch an app, produce screenshots, rebuild a Worker, upload,
delete or alter remote retention. No new dependency or paid service is needed.
The authenticated GitHub adapter (6C) and storage rotation (6D) are separate
acceptance gates; do not infer them from this implementation.

## Local input and trust boundary

Use a private working directory on a trusted Linux host (no concurrent
untrusted writers). Obtain a complete capture ZIP and an independently
authenticated successful CI receipt, from GitHub metadata and trusted CI
evidence **outside** the ZIP. A matching self-reported manifest is insufficient.
Use the existing Visual Preview v1 adapter; do not execute archive content.
The caller is responsible for authenticating the supplied inventory (including
producer workflow, checkout, run, attempt and job, and source metadata).
No real fixture receipt is committed to source control because it expires.

Each local archive is named by numeric GitHub artifact ID, e.g.
15655962430.zip. The separate inventory JSON has precisely these top-level
fields: schema (1), complete (boolean), receipts (array), protected_artifact_ids
(array of IDs), replacement_artifact_id (ID or null). For a manually selected
subset set complete to false. Never claim complete for a partial or ambiguous
listing. Each receipt has:

- schema (1), artifact_id, artifact_name (derived from capture).
- archive_sha256 and archive_size (trusted GitHub ZIP digest and byte size).
- manifest_sha256 (independent trusted capture log/receipt digest).
- artifact_created_at and artifact_expires_at (UTC seconds from GitHub).
- retention_days (1–7, independently known capture policy).
- capture and source (complete independently verified v1 objects, including
  exact SHA, workflow, runtime, runner and input fingerprint).

Supply these through the following command, with the input archives and output
parent under trusted local control:

    python3 -m tools.visual_preview_gallery \
      --inventory /private/verified-inventory.json \
      --archives /private/downloads \
      --output /private/new-gallery

The output path must not already exist. The process uses a private temporary
staging directory and only exposes a finished directory. It bounds receipt
count, ZIP bytes, member count, individual and total extracted PNG bytes, and
aggregate staging (384 MiB plus at most one bounded input series during
validation). Reject duplicate members, unexpected paths, symlinks, nonregular
files, encrypted entries, unsupported compression, malformed or conflicting
receipts, hashes and images. Compare the archive digest before extracting
allowlisted flat names. Reuse validate_downloaded_preview, independently pin
the manifest and compare the entire deterministic SHA256SUMS. A WWW series
must contain exactly the 12 expected captures. Android source validation is
shared with v1; the actual Android producer is still #568.

The output directory contains index.html, retention-plan.json and series/
with numeric artifact IDs, original PNG, manifest.json and SHA256SUMS. No
APK, ZIP executable content, logs, network resources or external libraries.
Open index.html locally; use filters for platform/scenario/theme/version.
Comparison lets the user choose two available series of the same platform
and displays only matching scenario/theme/dimensions. Missing or expired
series and the lack of a previous series are explicit. Android is deferred
until #568 supplies real validated evidence; Windows/Linux/macOS/iOS are TODO.
The script is fixed and hash-pinned by CSP, metadata is escaped, paths are
relative and derived from validated names, and GitHub links require user
navigation. No screenshot is created by the gallery. The offline viewer
hides expired captures according to the local clock; an offline copy cannot
guarantee physical removal, and exporting cannot extend a source receipt's
validity. Do not retain exported copies beyond the original deadline.

## Retention dry-run

Use the earlier of the source capture expiry and actual artifact expiry.
Keep up to five most recent complete verified series per platform, sorted by
trusted capture timestamp and numeric artifact ID for ties. Report overflow,
missing/expired series, candidate IDs and reasons blocking rotation. Require
an explicitly identified verified newer replacement in the same platform,
a complete inventory and no protected evidence conflicts before proposing
overflow candidates. Expired or missing entries are reported, not deleted.
Invalid available archives abort generation; incomplete inventory may produce
a local read-only partial view, but never a deletion plan. No plan grants
deletion permission (deletion_authorized is always false).

Only the selected series are copied into the export. An export is a transient
local view, not another historical capture, new retention period or remote
publication. The dry-run does not enforce the five-series storage limit in
GitHub. 6C must authenticate the real inventory; 6D must address authorized
serialization/revalidation, replacement, protection of BUILD/REUSE and
existing evidence, and fail-closed storage limits without extending PR
privileges. Existing #206/#437 Worker retention and #318 local cleanup are
unchanged. No actions:write is added.

## Acceptance

- python3 -m unittest discover -s tests -p test_visual_preview_gallery.py
- Existing test_visual_preview.py and test_www_visual_preview.py regressions.
- With existing Playwright and a sandboxed Chromium, run the local offline
  browser check: sh deploy/playwright-tools/run tests/e2e/visual-gallery.cjs
  /private/new-gallery/index.html (one actual WWW series); optional
  --synthetic for the two-series test fixture (versions 0.1.5 and 0.1.6).
  The check decodes existing PNG, exercises filters, comparison, expiry in
  the synthetic case, and verifies no external request; no screenshot.
- All unit-test images are synthetic and are not user-visible preview
  evidence. #568 remains mandatory for final #570; physical E2E stays #473.

## Read-only GitHub adapter (6C)

Run from a reviewed local checkout on a trusted Linux host with the existing
authenticated GitHub CLI. It needs only repository contents, pull requests,
Actions metadata, logs and artifact downloads in read mode. No workflow,
repository permission, token scope, or GitHub setting is modified. Every
request uses explicit GET against the fixed Arena repository. Request bytes,
time, pagination, archive and staging budgets are bounded. No producer script
from a downloaded artifact or untrusted source revision is executed.

A separate, independently reviewed local trust catalog has schema (1),
approved (array), protected_artifact_ids (array) and replacement_artifact_id
(ID or null). Each approved record has precisely three keys: capture, source
(complete trusted v1 dictionaries), and manifest_sha256 (pin from independent
capture evidence). These are the same source/capture fields and digest
verified in 4C; never obtain them by opening an untrusted ZIP and trusting
its claims. In particular, input_sha256 must have been independently
recomputed when approving the capture. The adapter verifies that the catalog
matches live GitHub evidence; it does not mint a trust decision for arbitrary
successful PRs. Do not copy tokens or secrets into the catalog or gallery.

    python3 -m tools.visual_preview_github \
      --trust /private/approved-captures.json \
      --output /private/new-gallery

The adapter lists the complete paginated artifact inventory twice, checks
the protected main SHA, exact artifact ID/name/digest and expiry, repository,
successful run/attempt/job and capture/upload/receipt steps. For a PR capture
it checks the exact merged PR head and tree, the reviewed main ancestry,
the synthetic merge workflow SHA/parents, and the same workflow blob at
the reviewed and executed revisions. Main dispatch is accepted only with
an explicit approved same-revision capture on main. The trusted catalog
binds the independently reviewed workflow revision and fingerprint. The
raw exact-job log must contain the pinned checkout, capture manifest digest,
browser sandbox/runtime, upload archive digest and artifact ID, and receipt
fields in the corresponding successful step windows. The ZIP is downloaded
only after those checks, and its actual bytes and every PNG are validated
using 6B/v1. Logs are not cryptographic attestations of arbitrary PR code.
Only the WWW producer is supported by this live adapter until the Android
producer is qualified in #568.

Unknown, unapproved, expired or missing series are reported and not
downloaded. Contradictory authenticated evidence, changing main/inventory,
incomplete pagination or download validation failure abort generation.
The read-only inventory is an observation, not an atomic storage snapshot;
6D still requires protection/serialization and fresh validation. No remote
deletion is implemented. An incomplete preview inventory cannot authorize
rotation. Open the generated index.html (local link printed by the CLI);
the gallery links to the original GitHub artifacts and github-receipts.json,
which records observed main, the verified receipts, missing/unavailable
series, source links and deletion_authorized=false. No remote copy or new
artifact is uploaded; use a transient local export and retain only within
the original expiry. The actual downloadable source artifact remains the
original capture, not a separately hosted gallery.

Offline regressions: python3 -m unittest discover -s tests -p
test_visual_preview_github.py (one command on a single line).

## Storage policy and serialized preflight (6D)

The storage policy is distinct from the five-entry HTML filter. The new
read-only module tools.visual_preview_retention uses the authenticated 6C
inventory, not an exported HTML or JSON report supplied by a caller.
It checks the source/manifest and actual archive expiry, recomputes
per-platform counts and candidate IDs, refuses admission at five verified
series, and refuses admission or candidate selection on incomplete,
unknown, expired or contradictory evidence. Android admission is disabled
until its producer is qualified. Explicit protection IDs and source
Actions artifact IDs are excluded from rotation. The operator must supply
the independently reviewed evidence-protection catalog (including other
tasks' required evidence, #223/#318); absence of a protection entry is
not proof that an artifact is disposable. Only exact validated Visual
Preview identities are eligible; APKs, Worker artifacts, release assets,
unrecognized records and active/failed captures are never targets.

From a trusted Linux checkout, use a single pre-existing private (0700)
operator directory shared by all cooperating local processes:

    python3 -m tools.visual_preview_retention \
      --trust /private/approved-captures.json \
      --lock-dir /private/visual-preview-operator

This command is **dry-run only**. It takes an exclusive nonblocking flock
on a fixed owner-controlled regular file (never remove or replace the lock
file). It obtains and authenticates a fresh complete inventory using 6C
under the lock. It repeats full metadata and archive verification before
each potential candidate and again before returning the final report.
A catalog, protected main, artifact identity, replacement, expiry or
inventory change invalidates the plan. No partial actionable plan is
returned after a failed recheck. The plan includes the exact candidate
identity and archive/manifest digests, snapshot/catalog fingerprints and
capacity for each platform. The require_capacity predicate refuses a
changed/full/unqualified snapshot; it is intended for integration inside
a future trusted writer transaction, not as a standalone authorization.
Both upload_authorized and deletion_authorized are always false. The
operator directory is not a permanent archive; temporary downloads and
validated copies are removed. A dry-run does not alter GitHub storage.

### Activation boundary — no physical enforcement yet

Before 6D.2, Browser E2E has contents:read/actions:read and per-PR concurrency.
The existing Worker prune job already has actions:write and its own
main-only concurrency, but its artifact allowlist and build dependency
must remain independent (#206/#437). Do not borrow its token or trigger
Worker builds to clean up previews. GitHub's 7-day upload retention is
already present; effective gallery validity is the earlier of capture
expiry and GitHub expiry. Physical expiry is managed by GitHub from
upload, so storage removal can lag capture expiry and provider cleanup
is not an instantaneous transaction.

The local flock cannot serialize independent GitHub-hosted runners.
Before enabling physical enforcement, separately review and authorize
the following integration, including the no-capture migration plan:

1. All Visual Preview publishers and any authorized rotation executor
   must use one trusted repository-wide concurrency group (e.g.
   visual-preview-storage-v1, cancel-in-progress:false). Per-PR groups
   do not suffice. The lock must span capacity/identity revalidation
   and the mutation; do not treat a downloaded dry-run report or two
   equal list reads as a remote lock. Account for queued/running jobs
   using old workflow revisions; no simultaneous legacy writer.
2. Keep PR code read-only and unprivileged. The trusted writer/gate must
   run reviewed code from protected main, independently authenticate
   the source and verify the completed local capture before upload.
   Recheck complete inventory and capacity while holding the common
   gate. Unknown/unapproved candidates or uncertain writer coverage
   block publication. With a free slot, use the existing upload action
   and at most seven days; verify exact identity/receipt afterward.
   A failed capture never authorizes removal of an older series.
3. At five stored series, fail closed: defer upload until a slot is
   available. GitHub offers no atomic replacement of two distinct
   Actions artifact IDs. The policy forbids deleting the old verified
   series before a successful replacement and forbids silently
   creating a sixth. A strict instantaneous cap plus continuous
   replacement therefore requires an explicitly approved alternative
   transaction policy. Existing overflow (e.g. legacy sixth upload)
   may be assessed only after a newer complete same-platform
   replacement has been independently verified.
4. Any actual rotation must be separately authorized with an existing
   trusted write-capable identity (or a separately approved narrowly
   scoped solution), never exposed to PR code. Under the common lock,
   re-read the independently reviewed catalog and full inventory,
   reauthenticate and revalidate the exact candidate and replacement,
   then perform only the individually approved removal. Confirm
   absence of exactly that ID and preservation of the rest, update
   the trust catalog with the confirmed removal, and start a fresh
   complete plan before the next removal. Abort on any discrepancy,
   API error, protection conflict or loss of serialization. No
   batch deletion from an old plan, no retry of an ambiguous mutation,
   no expired/unknown asset deletion based on names.

No writer integration, remote DELETE client, permission change, workflow
change or capture was performed in 6D.1. The
physical_limit_enforced and global_writer_serialization_verified flags
are deliberately false. A real repository-wide cap is an outstanding
operational acceptance gate, not established by passing synthetic tests.
Run only the synthetic regression suite at this stage:
python3 -m unittest discover -s tests -p test_visual_preview_retention.py.


### Prepared shared writer gate (6D.2 — not activated)

The existing Browser E2E workflow is the only reviewed Visual Preview
publisher. Its proposed revision retains ordinary per-PR regression routing,
but removes the PR capture/upload path. New captures require an explicit
manual request on protected current main (first run attempt), the separate
repository variable ARENA_VISUAL_PREVIEW_STORAGE_ENABLED=true, and a reviewed
non-secret JSON trust catalog in preview_trust. The default request is false;
the variable must remain absent/disabled during migration. Do not put
credentials or personal information into a dispatch input (it is not secret).
No new token, permission, service, workflow dispatch or capture is required
to merge the implementation. GitHub Actions holds the repository-wide
visual-preview-storage-v1 workflow concurrency group for the entire requested
capture workflow, with running publishers not cancelled by another request.
Other Browser E2E executions retain their existing per-ref/per-PR groups.
Pending requests may be cancelled by GitHub concurrency semantics; no queue
ordering or eventual completion guarantee is claimed.

The existing upload step requires the successful preview-capacity gate.
The gate independently verifies protected main and the current first-attempt
run/job, reads the authenticated inventory via 6C twice, validates all
twelve local PNG and SHA256SUMS against the independently pinned producer
manifest and exact checkout, and repeats candidate validation after the
second inventory read. It refuses missing, changed, expired, unknown,
unapproved, full or ambiguous storage; the next capture is not allowed
to replace a verified old series by deleting it first. It also checks
all nonterminal Browser E2E runs before and after the observations and
refuses when another run (including a queued one) could write storage.
This conservative check can defer safe work. Android remains disabled.
The pinned existing upload action retains seven-day GitHub retention;
the consumer still enforces the earlier capture/artefact expiry. The gate
does not upload or delete itself, and no existing Worker prune token or
permission is reused. Keep the trust catalog current, including reviewed
new receipts and protected IDs; reconcile expired/missing rows only after
confirming the provider state. Unknown candidates never silently become
approved. The gate is exercised by synthetic tests, not by a real capture
or upload during the migration.

Before enabling publication, a separate operator-approved activation
review must verify: the new workflow is on protected main, no other
publisher is present, all legacy active/queued runs are drained, and
old workflow revisions/branch dispatches and reruns are prohibited by
the operating policy. GitHub reruns of old revisions do not inherit new
YAML or its lock; the active-run query alone cannot prevent an old
revision from starting after the last read. Native concurrency serializes
only cooperating runs sharing that group. Do not claim a physical cap
against other writers or an authorized administrator deliberately
bypassing the policy. If exclusive writer coverage cannot be established,
leave publication disabled. Do not start a new capture merely to validate
migration. With the variable still absent, first verify the new PR
workflow's ordinary CI and skipped capture/upload. Recheck all writers
and approved evidence after the merge (separate authorization). Only
then consider activation; the first real publication is a separate
decision. Actual rotation/deletion is not implemented or authorized.
At five series, wait for an available slot (including normal GitHub
expiry); existing overflow requires separate authorized reconciliation.
The dry-run report's global_writer_serialization_verified and
physical_limit_enforced flags remain false until operational acceptance.

Synthetic regression: python3 -m unittest discover -s tests -p test_visual_preview_publish_gate.py.

### Workflow identity migration (6J — source only)

The former Browser E2E path remains as an inert manual retirement marker.
The new browser-e2e-v2.yml owns all existing browser regressions and the
protected-main publication path. The historical workflow ID 437666506 must
be disabled_manually separately after merge; the marker alone does not stop
reruns of older workflow revisions. The new workflow is disabled for
publication by default. Keep the activation variable absent.

The optional top-level successor_workflow_id in the independently reviewed
schema-1 trust catalog is a positive numeric ID distinct from 437666506.
Before activation, obtain the new workflow ID from GitHub after registration
and separately approve it against the fixed successor path and repository.
Only then may an authorized operator set ARENA_VISUAL_PREVIEW_WORKFLOW_ID
to that independently approved ID. The publisher requires agreement of
the repository variable, trust catalog, run and workflow registry. Neither
variable is created by this source PR. The unchanged historical catalog
works without this optional field; it authenticates only the exact accepted
legacy receipt (run 46974443492/1, job 143797861726, artifact 15655962430,
original source/workflow/manifest/archive digests). A disabled legacy
workflow may still be read; newly produced or rerun legacy evidence is not
accepted. The original Visual Preview v1 manifest/fingerprint is untouched.
A successor receipt additionally requires the first protected-main dispatch,
the exact independently pinned new ID/path and successful capacity step/log
bound to its manifest and run. Both registry states are rechecked with the
inventory; any change fails closed.

Before capture and again before upload, require legacy disabled_manually,
no nonterminal legacy runs, the approved active successor, current protected
main and first-attempt dispatch, and the same reviewed catalog. All original
pre-upload capacity checks, two authenticated inventory reads, exact local
candidate validation, global concurrency and seven-day upload retention
remain in force. The old workflow's job history, logs and artifacts are not
deleted. When existing data expires, report unavailable; no TTL renewal.

Migration order: merge source only after regressions and zero preview
capture/upload; verify distinct registered successor ID; separately authorize
disabling the old workflow by numeric ID after draining its nonterminal runs;
verify historical read and current inventory with both IDs; reconcile
remaining branches (#562, #526, #577) without reintroducing old publisher
or losing #577 toolchain changes. Only after another operational review may
the two variables be set under separate approval. The first actual capture
is separate. Roll back by keeping activation off and fixing the successor
through a PR, not re-enabling the old ID. The former workflow is not disabled
by this PR. No new permissions, no remote deletion, no new historical copy.

### Lokalny magazyn VPS (6P.1)

Nowy kierunek #569: niezależny magazyn plikowy i galeria na VPS,
bez uzależnienia retencji od globalnego inwentarza Actions. Zobacz
[kontrakt lokalnego magazynu](visual-preview-local-store.md).
Na etapie źródłowym przyjmujemy tylko jawnie syntetyczne serie schema 2;
v1 i historyczne receipt GitHub bez zmian. Nie instalujemy usług ani
przeglądarki, nie aktywujemy publishera i nie usuwamy danych.
