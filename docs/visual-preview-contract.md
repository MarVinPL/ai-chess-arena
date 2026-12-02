# Visual Preview contract v1 (#565 / #566)

## Scope and trust boundary

This module validates evidence for Android and WWW only. It never schedules a
build, launches an app, downloads a package, signs or publishes an APK, uploads
or deletes files, authorizes a Worker, or changes any workflow. Windows, Linux,
macOS and iOS are deferred TODOs. Consumers #567/#568/#569 must preserve the
existing authorization and platform gates.

Use `tools.visual_preview` on a standard, free GitHub-hosted Linux runner. The
module uses Python's standard library and the existing Android release registry
validator and fingerprint primitives. It is not a second BUILD/REUSE service.
As of main d13759b3, #439/#440/#441/#442 are still open: #441's compile-only
workflow is in main, but the prototype reuse validator at eaf434d is not.
Do not import that unmerged work or consider compile-only CI proof a package.
The integration adapter will consume independently verified source/input
evidence from the existing contracts when available. A cache hit or skipped
build is not evidence; a missing package returns UNAVAILABLE and never starts
a build. Do not retry a build merely to obtain a preview.

### Trusted inputs

Pass two independent dictionaries to the validator, constructed by the trusted
producer/CI adapter, not parsed from the untrusted preview manifest:

- **capture**: repository, platform, exact checkout source_sha, version,
  capture run_id/run_attempt/job_id/pr (PR may be null), runner
  (`github-hosted-standard`), actual runner_image, runtime
  (`chromium` or `android-emulator`), actual runtime_version, data_profile
  (`synthetic-offline`), created_at (UTC, from trusted capture time).
- **source**: kind, repository, platform, abi, source_sha, build_sha,
  workflow_sha, input_sha256, version, version_code, source run_id/run_attempt/
  job_id/pr, artifact_id, release_asset_id, release_id, release_operation_id,
  provenance_sha256, package_id, package_sha256, package_size,
  certificate_sha256. Unused fields must explicitly be JSON null.

The exact checkout source and build SHA must match; a PR head and a synthetic
merge checkout are not interchangeable. The PR number associates the evidence
with the review; it is not a substitute for the actual checkout identity.
`workflow_sha` identifies the executed workflow revision, not the APK bytes.
Input digest means the independently verified build/input fingerprint, not a
hash of arbitrary self-reported manifest metadata. The source and capture IDs
must match for same-job evidence. For an existing release the producing
run/job/PR can differ from the capture run/job/PR, but the requested source SHA
and version must match exactly. No cross-SHA reuse is authorized by this v1.

| Source kind | Qualification |
| --- | --- |
| web-checkout | Same-job actual checkout and verified input identity; null ABI, APK and release fields. |
| android-compile-only | Existing same-job APK, arm64-v8a, actual package/versionCode/signature/size/SHA-256 from the existing verifier; no artifact/release IDs, no APK upload. |
| android-release | Existing authenticated PUBLISHED registry metadata, mapped with `source_from_release`; reuse its exact release identity, source SHA, fingerprint, provenance digest and asset/signing origin. Independently verify the APK signature/ABI and release evidence, then compare actual bytes to its pinned size/hash. |

The registry schema validator does not authenticate metadata, and the preview
validator does not run apksigner, inspect real ABI or prove which app produced a
PNG. The producer must obtain source evidence from a trusted path, not a PR
claim. Android release APK must be treated as untrusted executable content and
launched only in the isolated, authorized preview environment; no production
credentials or dispatch. For compile-only APK, the producer must run the
existing signature/ABI/package verification first and retain the file within
the same job. A successful old compile-only run without an accessible APK is
UNAVAILABLE. Future #568 must first establish free ARM64 emulator support;
no x86 substitution or paid service.

`qualify_source(capture, source, apk_path=...)` returns READY for a consistent
available source, UNAVAILABLE for absent evidence/package, and raises
PreviewError for invalid or contradictory evidence. READY is permission to
continue preview preparation, not deployment approval or a successful capture.
Paths to the APK are selected by the trusted adapter, never by the manifest.

## Bundle

The capture-stage staging directory contains only manifest.json and the
declared PNG files, each a regular single-link file. The directory must be
private and have no concurrent untrusted writers. Archive extraction and
upload permissions belong to the consumer, not this validator.

Top-level manifest fields: schema (1), status ("captured"), source, capture,
artifact_name, created_at, expires_at, retention_days, images. Source/capture
must equal the independently supplied metadata. Artifact name is derived by
`artifact_name(capture)`: visual-preview-PLATFORM-SOURCE_SHA-RUN-ATTEMPT-JOB.
The numeric GitHub artifact ID is assigned after upload and belongs in the
consumer's GitHub metadata/receipt, not a pre-upload self-reported field.

Each image contains exactly scenario, theme (light/dark/system), width, height,
path, size and sha256. `png_name` produces
SCENARIO-THEME-WIDTHxHEIGHT.png from a restricted lowercase slug, no directories
or free-form user data. SHA-256 covers the actual normalized PNG bytes. PNGs
must be noninterlaced 8-bit RGB/RGBA. Normalize a real captured frame losslessly
to this format without resizing or modifying the visual content; strip all
ancillary metadata (text, EXIF, profiles, etc.). Validation checks CRC, zlib
stream, scanline lengths, filter types, dimensions and exact file digest.
This is not visual redaction or proof of runtime capture: the producer must use
the actual application, disable production traffic/secrets, use deterministic
synthetic offline data, and verify images before publication. No logs, tokens,
URLs, user/device IDs, or arbitrary free-form metadata in the bundle.

`validate_manifest(root, capture=..., source=..., now=..., apk_path=...)`
requalifies the source, validates the manifest against those trusted inputs,
checks all files and returns (manifest, deterministic SHA256SUMS text). It
writes nothing. The SHA256SUMS text covers the manifest and sorted PNG names;
the consumer may include it and generated HTML in a separate final packaging
step after validation. Hashes provide integrity, not authentication.
For gallery consumption, use validate_downloaded_preview with independently
verified successful-capture receipt, capture/source identity and mandatory
expected_manifest_sha256. This checks the same bundle without obtaining
or uploading the original APK; it does not qualify the APK for execution.
The consumer must authenticate the receipt/metadata, validate the artifact
identity and expiration, and safely materialize the bundle. Do not extract
ZIPs blindly or accept hashes only from the same untrusted ZIP.

## Limits and retention

Conservative initial defaults: 7 days maximum (1–7 days), 12 PNGs, 8 MiB each,
32 MiB total compressed PNGs, 32 MiB decoded per image, 4096 maximum dimension,
64 KiB manifest, APK below 200 MiB matching trusted release limit. Expiration
must equal trusted created_at plus retention_days, cannot be future-created,
and is rejected at or after expiry. This is a validation policy; #569 must set
the actual GitHub artifact retention (<=7 days), revalidate external expiry,
and link the real artifact ID. This contract does not delete anything or alter
existing #206/#437 artifact retention, #318 local cleanup, or release assets.
Never prune existing evidence needed by #223; missing/expired preview is not
grounds to rebuild or delete a source artifact.

## Acceptance and handoff

Offline tests (no new dependency): `python3 -m unittest discover -s tests -p test_visual_preview.py -v`.
All fixture images and APK bytes in tests are synthetic and are not user
previews. Real WWW/Android capture, real signature/ABI verification, source
adapter wiring, upload/retention application and gallery integration are
reserved for #567/#568/#569; physical Worker E2E stays #473. No production
activation, additional infrastructure or cost.
