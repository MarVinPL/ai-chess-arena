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
After successful existing checks, capture for same-repository PRs that change
UI/preview inputs, or for an explicit Browser E2E workflow_dispatch with
visual_preview enabled. Documentation-only and unrelated changes do not
generate preview candidates. Fork PRs retain ordinary regression coverage but
do not publish preview candidates.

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
