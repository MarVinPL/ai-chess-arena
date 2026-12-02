# WWW Visual Preview (#565 / #567)

This producer captures the **actual checked-out Arena HTML, CSS, JavaScript and
SVG assets**, with deterministic synthetic API responses. No backend, Worker,
model download, credentials, production origin, APK or new application build
is involved. These are viewport screenshots, not mockups, full-page captures
or evidence of live backend correctness.

## Execution

Reuse the existing Browser E2E job, locked Playwright dependencies and
preinstalled Chrome on a standard GitHub-hosted Ubuntu runner. The existing
routing, sandbox, smoke, headless, native zoom and axe regressions are retained.
Historical PR captures (including #575) remain valid under their reviewed
producer revision. The migration in #569/6D.2 removes automatic PR preview
publication, while retaining ordinary Browser E2E regressions. New preview
publication is prepared only for an explicitly requested first-attempt
workflow_dispatch on protected current main, after separate storage
activation. The workflow-wide visual-preview-storage-v1 concurrency group
covers capture, pre-upload capacity validation, upload and receipt. Default
visual_preview=false; unset ARENA_VISUAL_PREVIEW_STORAGE_ENABLED disables
capture. The reviewed trust catalog is supplied as non-secret JSON through
preview_trust. No PR or fork receives a publishing path in the new revision.
See docs/visual-preview-gallery.md for the required migration checks.

One series contains six views at both 1348 x 926 and 390 x 844 CSS pixels:
live (active pairing and board), tournaments, models, history, settings and
remote workers. The existing dark theme and Cburnett SVG pieces are used;
no fake light theme, injected decorative overlays or replacement UI. Each
view starts at the top of a fresh browser context with Polish locale, UTC,
fixed fixture time, reduced motion and device scale 1. Readiness is checked
using actual view selectors, scenario content, fonts and loaded images.
The capture script rechecks the real browser sandbox in its own process.

Only explicit synthetic arena.test GET routes and checked-out asset paths
are fulfilled. Unknown API calls, mutations, other origins and WebSockets
are blocked, and an unexpected request, popup, dialog or uncaught page error
fails capture. Service workers and downloads are disabled; DNS resolution
and background networking are restricted. No production service is started.
The browser receives a minimal environment and a private HOME, not the
GitHub API token or application credentials. This is isolation for the
preview, not a security boundary against arbitrary malicious PR code.

## Evidence and upload

The workflow uses read-only Actions metadata for the exact run, attempt and
unique Browser E2E job; the token is scoped to the metadata step. The producer
checks the actual Git checkout and tracked preview inputs before and after
capture. The version is git- plus the first 12 characters of the checked-out
SHA; the fingerprint binds tracked input bytes and actual runner/Chromium
versions. Workflow identity comes from GitHub's workflow SHA, which need
not equal the PR source SHA. No Android package fields are fabricated.

Exactly twelve original, validated RGB/RGBA PNGs and a Visual Preview v1
manifest are required. No partial series is uploaded. The contract checks
file names, dimensions, CRC, bounded scanlines, digests and expiry. The
validated bundle is packaged with SHA256SUMS after strict validation. The
GitHub job summary records the upload artifact ID, archive SHA-256, manifest
SHA-256 and download link. The separate CI metadata and summary are evidence,
not an attestation of the trustworthiness of arbitrary PR code. Consumers
must authenticate the run and receipt before reuse, and safely extract the
archive before validating its PNGs and manifest.

Candidate artifacts expire after at most seven days. The gallery's maximum
of five complete verified series per platform and safe rotation remain owned
by #569. This producer does not implement a gallery, delete artifacts, deploy
Pages, trigger another build or authorize reuse across different SHAs.

## Tests

- python3 -m unittest discover -s tests -p test_www_visual_preview.py
- python3 -m unittest discover -s tests -p test_visual_preview.py
- python3 tests/e2e/test_ci_impact.py
- sh deploy/playwright-tools/run --test tests/e2e/visual-preview.test.cjs
- Existing Browser E2E proves sandbox, regression and actual capture on the
  standard runner. Unit-test PNGs are synthetic and never uploaded.

Physical/production acceptance remains separate (#303/#473), and Android
capture is #568. No new dependency or paid service is required.

### Successor migration (#569, 6J)

New captures use browser-e2e-v2.yml, not the retired browser-e2e.yml.
The old path is an inert marker; its GitHub workflow ID must be disabled
separately. The producer accepts only the new path, approved successor ID,
first-attempt protected-main dispatch, exact workflow SHA and hosted job.
The input fingerprint now includes the successor workflow and shared
identity/gate/adapter sources. Existing v1 receipts retain their original
fingerprints and are not rewritten. Before capture, the read-only preflight
requires the old ID disabled and drained and the new ID active and
independently approved; the capacity gate repeats those checks before
upload. Both activation and successor ID variables remain unset during
source migration. Ordinary PRs run regressions without new preview capture.
