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
