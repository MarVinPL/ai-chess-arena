# GitHub Actions — Android Worker (#198)

## Continuous integration (CI)

- The entry point is [worker-multiplatform.yml](../.github/workflows/worker-multiplatform.yml). It selects platform builds for actual Worker source changes in pull requests to main and pushes to main. Documentation-only changes do not trigger APK compilation.
- [android-worker-apk.yml](../.github/workflows/android-worker-apk.yml) is a reusable workflow (workflow_call), not a manually dispatchable build. Android ARM64 compilation runs on GitHub-hosted Ubuntu 24.04, not the VPS.
- The build uses the checksum-verified Android CLI, API 36, NDK 27.2.12479018, Rust aarch64-linux-android, npm ci and Tauri Android initialization. It injects the version-controlled native installer receiver and generates the pawn launcher resources.
- npm and Rust caches, pinned setup-action source caches, the Gradle wrapper cache and fingerprinted Gradle modules cache reduce repeated downloads. A cache restore does not prove offline compilation; full cold/warm/offline validation remains in #342.
- PR and main CI builds never receive the original signing key. Main uploads a 90-day ephemeral debug artifact named `ai-chess-arena-worker-arm64-ci-debug`; PR does not upload APKs. Neither CI build is an authorized update. Only trusted release signs with the original certificate after reservation, for both channels.

## Authorized GitHub Releases

Use [worker-android-trusted-release.yml](../.github/workflows/worker-android-trusted-release.yml), manually dispatched on main. This is separate from the source-change CI workflow. Inputs: pr_number, source_sha (exact 40-character commit), version, version_code, channel (Latest or Pre-release), test_number.

- Pre-release requires the exact HEAD of an open same-repository PR targeting main, with successful Python push/PR checks and Android PR build on that SHA. Tag: worker-android-vX.Y.Z-test.N (worker-vX.Y.Z-test.N before 0.1.20).
- Latest requires the exact merge commit of a merged PR, equal to the workflow's main SHA, with successful manually dispatched Python tests and the signed Android main build on that SHA. Tag: worker-android-vX.Y.Z (worker-vX.Y.Z before 0.1.20).
- Build runs without original signing secrets; the separate sign job uses the protected android-signing environment and checks the package, ARM64 ABI, versionCode and original certificate. Publication is a separate job using the verified artifact; existing releases/tags must not be overwritten. APK, SHA256SUMS and PROVENANCE.txt are published together.
- Never commit the keystore or expose signing secrets. Do not instruct users to uninstall an existing Worker merely to bypass a signature mismatch. A successful CI build, signed release, installation, physical test and production deployment are separate events.

## Android versionCode inventory (#461)

The five published Android releases currently retain an ARM64 APK, SHA256SUMS and PROVENANCE.txt. The release provenance records these codes:

| GitHub release tag | versionCode |
| --- | ---: |
| worker-v0.1.0-test.1 | 1000 |
| worker-v0.1.0-test.2 | 1000 |
| worker-v0.1.1-test.3 | 1001 |
| worker-v0.1.2-test.4 | 1002 |
| worker-v0.1.3-test.5 | 1003 |

Issue #461 also records a historical VPS APK with code 1000. Preserve these historical assignments. The repository-wide high-water mark must include unpublished and abandoned reservations. Published release provenance alone cannot establish it.

The source version for candidate worker-v0.1.4-test.6 is 0.1.4. Its release code comes from the protected registry.

### Audit the two registry tag rulesets

For the Arena Release Registry App migration, use two independent tag rulesets
with the same exact include `refs/tags/android-release-code/*` and no excludes.
The immutable ruleset (`28413459`) uses Restrict updates and Restrict deletions
with an empty bypass list. The creation ruleset uses only Restrict creations,
with Always allow for the Arena Release Registry App (App ID `5999577`).

After separately authorizing and activating the creation ruleset, run the
read-only audit with a repository administrator's authenticated GitHub CLI.
GitHub omits the bypass list from the API response for readers without write
access to the ruleset.

```bash
GITHUB_REPOSITORY=MarVinPL/ai-chess-arena \
ANDROID_RELEASE_RULESET_ID=28413459 \
ANDROID_RELEASE_CREATION_RULESET_ID="$CREATION_RULESET_ID" \
python3 tools/android_release_registry.py verify-rulesets
```

Activate the creation ruleset only after every registry writer uses the
dedicated App and the writer integration has passed its tests.

The local VPS CLI can select the dedicated App for registry writes with
`--app-writes`. This mode checks both active rulesets using the operator's
GitHub CLI credentials before any write. The App credential stays in the VPS
process. Its token is limited to this repository and is used only to create
paired annotated tags and references under `android-release-code/`. A failed
App write does not fall back to the operator's credentials.

### Route workflow writes to the VPS

The six registry-writing jobs send one record per HTTPS POST to
`/android-release-registry/v1/records`. Configure
`ANDROID_RELEASE_REGISTRY_WRITER_URL` as a repository Actions variable after
the VPS service is ready. Each request uses a GitHub Actions OIDC token with an
audience derived from the exact JSON request. The VPS checks the token against
GitHub's signing keys and requires a GitHub-hosted manual run of the reviewed
trusted release workflow on main. Set
`ANDROID_RELEASE_WRITER_WORKFLOW_SHA` to the approved main commit on the VPS.
Update the pin only after reviewing the workflow on the new commit.
Update registry readers and the VPS writer before enabling a workflow that
records signing intent. Attestation records an immutable authorization tied to
the release operation, build evidence and GitHub run ID. The isolated signing
job verifies this record before opening the keystore. An authorization is
evidence that signing could have occurred, regardless of publication status.

### Reuse an abandoned versionCode

Before the first allocation with the new workflow, finish any pending release
runs and update all readers and writers to the reviewed revision. Update the
VPS pin after the rollout. Once journal records are present, rollback requires
a reader that understands them. The original reservations remain readable.

From the local VPS operator CLI, use `recovery-status` to confirm that the
old operation was explicitly abandoned. Review all signing runs, signed
copies and distribution channels for that operation. Commit the reviewed
evidence at `docs/release-withdrawals/<operation-id>.json` with
`schema: 1`, the exact `operation_id` and `version_code`,
`distribution: "none"`, and `signing: "not-signed"` or
`signing: "artifact-withdrawn"`. For a signed APK, positively verify that
no copy was distributed and retire all copies that could be published or
downloaded. An absent release, an expired artifact or a failed job alone
cannot establish that evidence.

Set the original reservation environment including `RESERVATION_WORKFLOW_SHA`
and `VERSION_CODE`, then use `python3 tools/android_release_registry.py
clear-abandoned-code --app-writes --evidence-sha <evidence-commit>`.
The command checks the committed evidence, release state and signing runs.
It only makes the code eligible. A different authorized release tag can then
request the number using the `version_code` input for the trusted workflow's
`reserve` operation. Omitting that input allocates the next unused code. A
completed release or a higher abandoned code pending withdrawal review can
block reuse. Earlier reservations made outside the allocation journal retain
their original accounting, including the abandoned code 1005.

The deployment files are [the systemd unit](../deploy/systemd/arena-release-registry.service),
[the settings example](../deploy/systemd/arena-release-registry.env.example),
and [the Caddy site](../deploy/caddy/arena-release-registry.caddy). The unit runs
one unprivileged Gunicorn worker on `127.0.0.1:8962`. Caddy exposes only the POST
route on the separate registry hostname and limits requests to 16 KiB.

After approving deployment, install the four `tools/android_release_registry*.py`
modules and the isolated Python environment under root-owned
`/opt/arena-release-registry`. From the reviewed source checkout, prepare a NEW
staged environment with `python3 -I tools/bootstrap_python.py --profile registry --venv <new-staging-venv>`.
The profile uses `tools/android_release_registry_service.requirements.txt` and the
shared hash-locked build/crypto pins. Do not modify the active environment in place;
production placement and activation require a separate deployment approval. Place the configured
settings at `/etc/arena-release-registry/writer.env` and install the unit in
`/etc/systemd/system`. Use `systemd-analyze verify`, then reload systemd before
starting the unit. Validate and reload Caddy with the host's normal service
configuration after adding the dedicated site.

Systemd loads the existing App key from `/etc/arena-release-registry/github-app.pem`
and a separate repository-scoped audit credential from
`/etc/arena-release-registry/ruleset-audit-token`. Keep both source files
`root:root` and `0600`. The process uses the audit credential only for ruleset
GET requests. GitHub requires write access to the ruleset to return the complete
bypass list. The App credential creates registry tags. Publish and recovered-publish
jobs use their own GitHub credential for the ordinary release itself.

### Enable the protected registry

1. Review the high-water mark across releases, VPS APKs, unpublished builds and previous allocations. Commit the evidence and pin its SHA.
2. Create an active GitHub tag ruleset for the exact pattern `refs/tags/android-release-code/*`, with no excludes or bypass actors. Enable Restrict updates and Restrict deletions. Set the repository Actions variable `ANDROID_RELEASE_RULESET_ID`. Activate the separate App-only creation ruleset after the writer is deployed and reviewed.
3. From a trusted checkout authenticated as a repository administrator, export `GITHUB_REPOSITORY=MarVinPL/ai-chess-arena`, `ANDROID_RELEASE_RULESET_ID` and `ANDROID_RELEASE_CREATION_RULESET_ID`. Initialize once on the VPS with `python3 tools/android_release_registry.py initialize --app-writes --historical-max "$REVIEWED_MAX" --evidence-sha "$EVIDENCE_SHA"`.
4. Dispatch the trusted workflow on main with operation `reserve` and the approved source inputs. Read the numeric code from the job summary. Reservation and release share the same workflow concurrency group. Use this workflow as the only operational writer for reservations. Changes to the source or main workflow SHA require a new operation and release tag.
5. Dispatch the trusted workflow on the same main SHA with operation `release` and the reserved inputs. Build applies the reserved code to Tauri before generation. Build and sign check the actual APK versionCode. Publish compares the signed APK with the sign job's digest and records a durable publication claim before sending the release request.

The highest reservation is the only one eligible for publication. A concurrent allocation conflict can be retried for the same identity. The publication claim pins the SHA-256 and byte length of the signed APK, `SHA256SUMS`, and `PROVENANCE.txt` before the release request. After the request, the workflow verifies that the exact tag points to the reserved source and that the published release has the expected channel and all three matching assets. The protected `published-<code>` receipt records the release ID and each asset's ID, size, and SHA-256.

If the publish job stopped after writing its claim, dispatch `reconcile` on main with the same PR, source SHA, version, code, channel, and test number. Supply the original reservation's workflow SHA in `reservation_workflow_sha`, including when main has moved. A complete release can be attested without rebuilding or signing. A missing, partial, conflicting, or changed release fails verification and requires review. Recovery writes only the receipt. Never reuse the code or delete the claim. Historical releases and workflow runs remain available. All jobs in the four historical publishing workflows are disabled in current source.

### Recover a signed APK after main advances

Deploy compatible registry readers and the VPS writer, then pin the reviewed
workflow commit on main. For an active journal reservation, use
`recovery-status` to confirm `SIGNED` and verify the original run, artifact
ID and SHA-256. Confirm that there is no publication claim or GitHub Release.
If the reservation workflow SHA differs from the current workflow SHA, the
operator creates the exact reserved release tag at the original source SHA
using their existing GitHub access. Use the create-only Git references API,
for example `gh api --method POST "repos/$repo/git/refs" -f "ref=refs/tags/$tag"
-f "sha=$source_sha"`. Verify the tag points at that source. Review an existing
tag before proceeding. A tag at any other commit blocks recovery.

Dispatch `recover-signed` for the original reservation with its original
`reservation_workflow_sha` and `recovery_run_id`. The current workflow checks
the prepared tag and the original signed bytes. It writes the publication
claim on the authenticated workflow commit while binding the original source
and exact tag. It then uses the existing tag to upload the files to a draft.
Run `verify-recovered-draft` with the original reservation environment to
confirm the draft, its asset IDs, sizes and digests before publishing with an
operator credential authorized for the exact tag. Dispatch `reconcile` after
publishing. The receipt records the workflow that verified the final assets.
A claim present after an ambiguous result stops a new publish attempt. This
procedure uses the original signature and the repo-scoped credentials
defined above.

## Evidence and remaining work

The trusted release workflow completed build/sign/publish in [run 46068713039](https://github.com/MarVinPL/ai-chess-arena/actions/runs/46068713039), producing [0.1.3-test.5](https://github.com/MarVinPL/ai-chess-arena/releases/tag/worker-v0.1.3-test.5). This proves the tested Pre-release publication path, not a physical active-game update or a completed Latest release.

- #243: shared guided updater for both channels and monotonically increasing versionCode; the trusted workflow requires a protected reservation from the same sequence for both channels.
- #342: Gradle dependency cache and offline validation; evaluate the official Android CLI initialization separately from Tauri initialization.
- #311: final physical Android integration, including STOP/ACK, checkpoint, installation and resume.

Use free GitHub-hosted CI for this public repository; no paid services or production deployment without separate authorization.
