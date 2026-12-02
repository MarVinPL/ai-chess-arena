# ReleaseMetadataV1 — #461 → #462 / #375

## Authoritative source

The producer is `tools/android_release_registry.py`. The read-only function
`release_metadata(api, code)` returns a JSON-compatible object only for a
complete PUBLISHED receipt. It validates the protected reservation history,
BUILT / VERIFIED / SIGNED lifecycle, publication claim and immutable receipt,
then rechecks the live GitHub release, tag commit, flags and every published
asset ID, size and digest. A missing receipt is an error, not an instruction
to create one. No registry ref is written by this read.

CLI (read-only GitHub token, reviewed ruleset ID and official repository):

    GITHUB_REPOSITORY=MarVinPL/ai-chess-arena \
    ANDROID_RELEASE_RULESET_ID=<reviewed-id> \
    python3 tools/android_release_registry.py metadata --code <version-code>

Use exit status 0 and parse the single JSON object. Any nonzero exit, missing
or changed evidence, unsupported schema, timeout, incomplete listing or API
error is UNKNOWN / unavailable; never interpret it as "no update". The CLI
does not enumerate candidates or install anything. Do not fetch mutable
release descriptions as a substitute for the protected evidence.

## Wire contract (schema_version = 1)

All fields below are required; unknown fields, nulls and type coercion are
rejected. Integers are JSON integers (not booleans or numeric strings).
SHA values are lowercase hexadecimal with exact length. Preserve full
integer IDs; consumers must not round them through floating point.

| Field | Type / invariant |
| --- | --- |
| schema_version | integer, exactly 1 |
| state | string, exactly PUBLISHED |
| repository | string, exactly MarVinPL/ai-chess-arena |
| release_operation_id | 64 hex; SHA-256 of canonical JSON of repository, version_code and reservation request |
| version_code | integer 1..999999999; global across channels |
| source_pr | integer 1..999999999, source pull request |
| sequence | integer 1..999999, reserved sequence (also retained for Latest) |
| version_name | canonical X.Y.Z; each component 0..999, no leading zeros |
| channel | Latest or Pre-release |
| release_tag | worker-vX.Y.Z (Latest) or worker-vX.Y.Z-test.N (Pre-release), N 1..999999 |
| release_id | positive integer, GitHub Release ID |
| asset_id | positive integer, published APK asset ID |
| asset_name | ai-chess-arena-worker-vX.Y.Z-arm64.apk or ai-chess-arena-worker-vX.Y.Z-testN-arm64.apk |
| asset_size | positive integer bytes, less than 209715200 |
| signed_apk_sha256 | 64 hex, exact published APK |
| unsigned_apk_sha256 | 64 hex, APK before original-key signing |
| certificate_sha256 | 64 hex, fixed historical trusted certificate policy |
| package_id | exactly pl.marvin.aichessarena.worker |
| abi | exactly arm64-v8a |
| source_sha | 40 hex, source commit |
| workflow_sha | 40 hex, trusted release workflow commit; equal to source_sha for Latest |
| build_fingerprint | 64 hex, effective build inputs |
| provenance_sha256 | 64 hex, exact published PROVENANCE.txt |
| provenance_asset_id | positive integer, published PROVENANCE.txt ID |
| checksum_asset_id | positive integer, published SHA256SUMS ID |
| checksum_sha256 | 64 hex, exact published SHA256SUMS |
| checksum_size | positive integer bytes, SHA256SUMS |
| provenance_size | positive integer bytes, PROVENANCE.txt |
| run_id | positive integer, original trusted signing workflow run |
| run_attempt | positive integer, original signing attempt |
| job_id | positive integer, original successful sign job |
| artifact_id | positive integer, original signed Actions artifact |

The three Release asset IDs must be distinct. Actions artifact_id is a separate
namespace, not a Release asset_id. The operation ID is stable across retry:
the producer uses UTF-8 JSON with sorted keys and separators comma/colon,
including the exact reservation request (pr, source_sha, workflow_sha,
version, channel, sequence, release_tag). Convert source_pr and sequence to
canonical decimal strings for reservation pr and sequence; map version_name
to version. Validate the resulting operation ID on consumers; never derive
it from version_name or channel alone.

The signing origin is captured from the trusted signing job and its upload
output, checked against GitHub Actions, and stored in the immutable SIGNED
record. Recovery checks the same run, attempt, job and artifact ID and
downloads by ID, never by name alone. It verifies the original bytes before
the existing create-only publication claim. The Actions artifact may expire
after seven days; that does not invalidate already-published receipt evidence.
The certificate/package/ABI fields are policy constants enforced by trusted
signing, not a fresh inspection of the binary by this read-only projection.
Historical releases lacking a complete receipt or signing origin do not
qualify for V1; do not fabricate provenance or rewrite historical tags.

## #462 — release candidate endpoint

The Arena API exposes `GET /api/android-worker/release-candidates/v1` on
the official Arena HTTPS origin. It accepts a GET with an exact path and
requires no Worker token or Arena session. The response is JSON with
`schema_version: 1`, `state`, `candidates`, `verified_at` and `expires_at`.
A successful response is HTTP 200 with `state: "verified"`, the complete
set of validated V1 candidates for both channels in ascending versionCode
order, and Unix timestamps in whole seconds. A verified empty list means no
publication qualified. Historical releases listed in the registry's fixed
baseline mapping are outside the V1 candidate set.

HTTP 503 with `state: "unknown"`, an empty list and null timestamps indicates
an unavailable answer, including a disabled feed, refresh in progress,
incomplete GitHub listing, missing receipt for a visible new Worker release,
changed publication evidence or refresh failure. Responses use
`Cache-Control: no-store`. The process shares one refresh across requests,
reuses verified results for up to 30 minutes and retries a failed refresh
after a five-minute cooldown. The native client must check freshness and
validate the chosen record before using it.

The endpoint is opt-in via `ARENA_ANDROID_RELEASE_FEED_ENABLED=1`. Operators
set `ANDROID_RELEASE_RULESET_ID` and
`ANDROID_RELEASE_CREATION_RULESET_ID` to the reviewed active rulesets.
Before activation, check both rulesets with the existing administrative
registry verification. GitHub's public ruleset view omits bypass actors.
The feed uses a read-only GitHub request path. If needed for the request
budget, `ARENA_ANDROID_RELEASE_FEED_GITHUB_TOKEN` accepts a server-side
read-only credential scoped to the public repository. Keep the token out
of APK configuration, client headers and the endpoint response.

## #462 — native Android consumer

Android discovery reads this endpoint from the fixed official Arena origin
`https://arena.148-113-182-137.sslip.io`. It validates the V1 response and
compares each channel's highest versionCode with the installed package read
through PackageManager. An unavailable or stale snapshot produces a
check failure. Equal or lower versionCode is ineligible, even if the
release tag is newer by SemVer.

Keep the existing selector and native updater. Obtain metadata only from
an authoritative registry-backed source, not a JSON object supplied by an
untrusted caller. Validate the entire schema and official source; match the
release flags, tag, asset ID, SHA-256, size and channel. Compare the installed
versionCode obtained from PackageManager with the candidate version_code,
not SemVer alone. A stale/unknown/ambiguous candidate or downgrade is not
eligible. Pin the full identity for the operation; a change of candidate,
channel or evidence requires a new explicit selection. Download over HTTPS
from the official GitHub asset and recheck digest, size, package, ABI,
historical certificate and actual versionCode before PackageInstaller.
Existing consent, CredentialVault, PendingHold/PendingInstall, STOP/ACK,
fencing and checkpoint protections remain unchanged. V1 is not installation
authorization, nor proof that a device installed the APK.

An eligible selection receives an opaque in-memory ID. A new check supersedes
the previous selection. Download, verify and install accept this ID and
revalidate the entire pinned record against the current channel result. They
never switch to a different candidate. The APK is requested by GitHub asset
ID and staged under the release operation ID. The installer checks the same
size and digest, reads the Android package, signer and both versionCodes,
and verifies the bytes again while copying them into its session.
A restart requires a fresh selection. Existing persisted installation and
hold journals still govern recovery across restarts.

## #375 — Arena informational consumer

Use the same producer and schema in the existing server-side cache. Cache
successful observations for 1 hour; mark failed/incomplete refresh as
stale/unknown, not as a newer release or no update. Keep last verified
metadata distinct from freshness and from WorkerVersionReport evidence.
Update history retention remains 90 days; it is not the lifetime of the
protected release receipt. Do not duplicate the global version counter,
select on behalf of Android, refresh Worker heartbeat, authorize installation
or dispatch tasks. A client's declared version/channel is not independent
attestation. No secrets, token, lease or journal contents in metadata.

## Integration boundary

This change supplies the producer and validation contract. Native Rust
parsing/selection and Arena SQLite/API/cache integration belong to #462 and
#375 respectively. Their implementations must enforce equivalent validation.
Real release, ruleset initialization and physical Worker verification remain
separate approval gates.
