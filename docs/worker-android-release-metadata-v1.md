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
| release_tag | worker-android-vX.Y.Z (Latest) or worker-android-vX.Y.Z-test.N (Pre-release), N 1..999999; versions before 0.1.20 use worker-v |
| release_id | positive integer, GitHub Release ID |
| asset_id | positive integer, published APK asset ID |
| asset_name | ai-chess-arena-worker-android-vX.Y.Z-arm64.apk or ai-chess-arena-worker-android-vX.Y.Z-testN-arm64.apk; versions before 0.1.20 use worker-v |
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

Releases may be deleted on GitHub (their Git tags stay). A deleted release is
left out of the candidates, so its channel falls back to the previous release
or has none. A present release with changed evidence makes the feed
unavailable.

HTTP 503 with `state: "unknown"`, an empty list and null timestamps indicates
an unavailable answer, including a disabled feed, refresh in progress,
incomplete GitHub listing, missing receipt for a visible new Worker release,
changed publication evidence or refresh failure. Responses use
`Cache-Control: no-store`. The process shares one refresh across requests,
reuses verified results for up to 30 minutes and retries a failed refresh
after a five-minute cooldown. The native client must check freshness and
validate the chosen record before using it.

Since #917 the Arena does not validate the registry through the GitHub API
itself. `worker-release-index.yml` does that in Actions and publishes the
records as `android-candidates.json` in the `worker-index` release. The Arena
downloads that file, checks every record again and falls back to the copy in
`/var/www/arena-releases/` when GitHub fails. `verified_at` is the time of
that check. A deleted or changed release is therefore noticed by the next
workflow run (after a release, daily or by hand), not by the Arena's refresh.

The endpoint is opt-in via `ARENA_ANDROID_RELEASE_FEED_ENABLED=1`. The
workflow passes the ids of both reviewed active rulesets to the validation.
Before activation, check both rulesets with the existing administrative
registry verification. GitHub's public ruleset view omits bypass actors.
The Arena server needs no ruleset ids and no GitHub token for the feed.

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


## #623 D1 — internal allocation source identity (readers-first)

Schema 3 applies only to journal allocation records. The existing schema-2
allocation fields and protected create-only revision key are unchanged.
The new fields are:

| Field | Internal invariant |
| --- | --- |
| source_kind | pr-head for Pre-release; merged-main for a real merged PR, with source_sha equal to workflow_sha |
| source_policy_version | integer 1; unknown values are rejected |
| source_authorization | exact object: repository, pr, source_sha, workflow_sha, workflow_ref, run_id, run_attempt, job_id |

The authorization binds the same repository, canonical PR string and both
SHAs as the original allocation. The workflow reference is the existing
trusted release workflow on main; run, attempt and job IDs are positive
integers. This is a structural reader contract, not live verification that
a PR or CI job qualified. The later trusted qualification must establish
those facts before any schema-3 write is permitted. No credentials or raw
OIDC token are persisted.

Historical schema 1 and 2 entries remain unchanged; their source kind is
derived from their original channel (Pre-release: pr-head, Latest:
merged-main), never from the current status of the PR. Their internal policy
version is 0 and authorization is absent (null in the reader projection).
The authorization map is keyed by the existing release_operation_id across
all allocations, including retired/reused codes. A second allocation with
the same operation identity is rejected. Exact retries of the same
create-only reference cannot replace its record. Reuse of an eligible
versionCode still requires the existing #515 withdrawal evidence and a
different operation identity.

The public ReleaseMetadataV1 request, operation ID, fingerprint and wire
fields are unchanged. Feed, native selector and Visual Preview must continue
using V1, not the internal authorization envelope. Lifecycle evidence retains
its existing schema and key routing.

### Rollout and rollback — HOLD

No writer activation is included in this reader change. The existing remote
writer still rejects schema-3 allocations and retains its exact OIDC policy
and approved workflow SHA. A reader that sees any schema-3 allocation
rejects subsequent schema-2 journal entries and blocks legacy operational
writes; read-only metadata and recovery inspection remain available.

Before a future separately approved activation, inventory and upgrade every
reader (metadata CLI, feed producer, Visual Preview and recovery paths),
prove V1 compatibility, stop new release operations and reconcile in-flight
operations. Review the qualification and lifecycle integration; fence old
writers and update the exact approved writer SHA only after all reader gates
pass. An unverified or incompatible reader or writer is a STOP condition.

Before the first durable schema-3 allocation, rollback to the old reader is
possible only after reconciling all operations and proving no schema-3 entry
exists. After a durable schema-3 allocation, disable new allocations and
retain schema-3-compatible readers and the full immutable journal. Never
delete or rewrite the history or reset versionCode. Unknown publication
outcomes remain reconcile-only; do not authorize a second publication.


### D1 isolated acceptance evidence (#623, APK-2B)

Reader/writer inventory at source level: the registry metadata CLI and the
trusted-release workflow (including its reserve, verify, lifecycle, signing
intent, abandonment and recovery calls) use `tools/android_release_registry.py`;
the remote write path uses `android_release_registry_remote.py`,
`android_release_registry_service.py` and `android_release_registry_app.py`.
The local administrative App path handles bootstrap and reuse clearance.
`android_release_feed.py` calls `release_candidates` when
`scripts/release_index.py` builds the published candidate file, and the Arena
feed reads that file;
Visual Preview maps V1 using `source_from_release`, and the Android native
selector consumes the V1 feed. No deployment, service inspection, credential
read or operational inventory/attestation is implied by this source list.

| Case | Isolated result | Evidence / limit |
| --- | --- | --- |
| D1-T01 / T02 | PASS | Schema 1/2 history and mixed journal; original records unchanged. |
| D1-T03 / T04 | PASS (structure) | Schema 3 pr-head and merged-main read; all source/channel projections. Real PR and CI qualification belongs to D3. |
| D1-T05 / T06 | PASS | Same operation ID and V1 projection; mixed-history feed and Visual Preview regressions. |
| D1-T07 | DENY | Historical duplicate allocation and deliberately injected hash collision between distinct requests. |
| D1-T08 / T09 | DENY | Unknown schema/source/policy, invalid evidence/authorization; changed authorization cannot replace exact retry. |
| D1-T10 | PASS | Existing signed/prepared recovery and receipt replay; schema 3 read-only recovery state. |
| D1-T11 | PASS | Reviewed withdrawal and eligible reuse retain old identity/evidence; new operation ID. |
| D1-T12 | DENY | Synthetic OIDC tests: wrong approved SHA/ref/repository rejected; current exact pin does not authorize schema 3. |
| D1-T13 | BLOCKED | Exact old reader rejects schema 3; current authenticated remote writer also refuses schema 3 before audit/create. Operational reader attestation and writer fencing remain HOLD. |
| D1-T14 | PASS (isolated) | Exact old and new readers agree on reconciled schema 1/2 history before a schema 3 entry. Real rollback requires separately approved operational checks. |
| D1-T15 | PRESERVED (isolated) | After synthetic schema 3, old reader refuses it; current reader preserves prior V1/history and rejects legacy writes/downgrade. Real rollback remains HOLD. |
| D1-T16 | PARTIAL / HOLD | Lost claim response and reconcile-only recovery, including pending schema 3 receipt with a changed recovery SHA, are tested. Full concurrent main-change / TR08-B qualification and publication claim integration belong to D3. |

The local baseline comparison used the exact file from
`git show 58aae00059c60ccfc2bcc6e04cf193e3c4ca3ba1:tools/android_release_registry.py`
as a separate module. A FakeGitHub history was built with a published schema 1
entry, a terminal schema 2 entry with reviewed clearance, then a synthetic
schema 3 allocation reusing the eligible code. Before schema 3, the old and
new modules returned identical requests, operation IDs and V1 candidates.
After schema 3, the old reader rejected both registry and candidate reads;
the new reader retained V1 and refused legacy allocations. Exact serialized
mock journal snapshots were unchanged by read/deny operations. The isolated
comparison passed (one test); its temporary source was removed after testing.
Permanent regression coverage lives in the existing registry and remote writer
test modules. No production tag, versionCode, signing or release operation
was performed.

DD06/DD07 source-level and isolated rollback evidence is distinct from the
operational migration gate. DD08 cannot be marked fully accepted until D1-T16
is integrated and verified. Do not mark the entire Issue or EPIC complete.

### D2-B — CI qualification evidence (read-only)

The build preflight now invokes the same registry verify_test_ci function
as the reservation gate, through verify-ci using trusted workflow source.
Legacy required workflow/event/job sets are unchanged. The explicit
--ci-source-kind merged-main path is restricted to verify-ci and cannot
be passed to reserve or another mutating operation.

The new manual Pre-release qualification checks Python, Rust and actual
ARM64 build jobs on the same main SHA, workflow path/ID, repository,
event, latest run number, attempt-specific job listing, exact run/attempt/
job IDs, hosted labels and successful required steps. The Android detect
and both exact-main guards, actual compilation and APK verification must
succeed, while PR Android, desktop and prune must be skipped. Incomplete
listings, duplicate identities, wrong source, failed/skipped steps and
a changed latest run/attempt during verification fail closed.

The evidence is not a reservation or publication authorization. Real
manual dispatch, actual scheduler contention, budget confirmation for that
dispatch, optional docs/Browser scope gates and TR08-B integration remain
unaccepted until separately verified. D1-T16 remains D3 scope. No change
to writer admission, schema-3 activation, APK distribution or runtime HOLDs.

### D3-A — read-only source qualification and TR08-B model

Explicit merged-main Pre-release qualification now reads the actual
same-repository merged PR and exact main ref both before and after the
existing manual CI evidence check. The read-only CLI response contains
source and CI evidence and release_authorized=false. It grants no
reservation, build, signing or publication authority. Existing workflow
inputs, legacy reserve/build gate calls, source records and writer fencing
remain unchanged. Equal SHA values alone do not infer a new source kind.

The isolated TR08-B decision model distinguishes a known unattempted
claim from an unknown claim result and a confirmed matching durable
claim. Unknown outcomes and already claimed operations return RECONCILE;
a changed or unavailable main before claim yields STOP. With a matching
durable claim, valid authorization and a known confirmed outcome, a later
main change yields PINNED SNAPSHOT. Revocation still yields STOP. The
model's authorization/outcome inputs are assumptions supplied by a future
trusted lifecycle caller, not authenticated evidence on their own.
No production path calls the model to authorize a write. Ref observation
and claim creation are not atomic.

Isolated D1-T16/D2-T17/T18 evidence includes a synthetic committed claim
whose response is lost while main changes, immutable journal snapshots,
no second claim, reconcile-only recovery, refusal of mismatched claims,
and the existing schema-3 writer HOLD. D3-I01/I02 have initial read-only
integration; I05/I06 have model-level evidence. Remaining integration
includes actual independently authenticated authorization and claim ACK,
scope-dependent CI, checkpoints before reservation/build/claim, lifecycle
binding, signed APK verification, operational migration and full review.
The simulated outcomes do not constitute formal acceptance of D1-T16.

### D3-B — read-only lifecycle origin inspection

The inspect-manual-lifecycle CLI reviews an existing merged-main
Pre-release schema-3 reservation by original workflow SHA and explicit
versionCode. It rejects both writer modes. It checks the immutable
reservation origin against exact Actions workflow, repository, dispatch
branch, run, attempt and successful reserve job/step metadata. For SIGNED,
it also checks the corresponding sign-intent, exact successful build,
attest and sign jobs and mandatory steps, and the original signed
artifact ID, run, source and availability. It re-reads lifecycle, intent,
reservation and main before returning. A prior or concurrent claim is
reconcile-only, never an authorization to publish again.

The new command is deliberately diagnostic. Successful inspection returns
release_authorized=false and writer_activation=HOLD, not a permission to
build or publish. Actions metadata corroborates recorded historical
origin but does not independently prove dispatch input values, the
current owner's release consent, a fresh OIDC grant, actual APK bytes,
or that this process received an unambiguous claim ACK. Existing
legacy writer, OIDC service, release workflow and public V1 are unchanged.

Isolated fixtures cover mismatched run/attempt/job/workflow/repository/SHA,
failed or skipped independent build/attestation/signing steps, missing
intent, expired or foreign artifact, concurrent main change, prior and
concurrent claim, and both writer flags refused before API access.
Actual D3 write-side lifecycle and authorization/claim-ACK integration,
scope-dependent CI, operational D2 queue proof, D4/D5 acceptance and
all activation decisions remain open. No D1-T16 operational acceptance.

### D3-C — isolated write-side prototype and claim acknowledgement

The read-only planning functions validate the current schema-3 reservation,
stage sequencing, immutable stage evidence, matching signing intent,
claim asset digests and main freshness. They return exact create-only
key/target/record plans, not permission to write. No production writer,
service, CLI or workflow consumes them.

The test-only IsolatedLifecycle adapter accepts only FakeGitHub,
FakeManualCI and SyntheticAuthority. The synthetic authority independently
binds approval to operation, phase, actor and exact immutable plan bytes.
The fixture writes actual journal records in memory through create_record
and validates them with read_registry. Identical stage retries are
idempotent. Approval is rechecked and main observed immediately before
claim ref creation. A matching returned ref/tag ACK plus exact durable
readback is required; a later caller cannot reconstruct ACK from history.
Unknown transport outcome before or after ref commit, malformed ACK or
competing attempt is reconcile-only. Revocation after commit still
stops the decision. Claim remains pinned despite a subsequent main move.
The pre-claim observation and ref creation are not atomic.

The test authority and attempted-operation ledger live in memory only.
They are not production authentication, durable cross-process fencing or
proof of a fresh OIDC grant. Synthetic digests are not real APK verification.
D3 still needs independently authenticated current authorization,
durable attempt/ACK integration and writer-side controls, allocation and
receipt integration, scope-specific CI and final review. The eleven new
test cases provide integrated isolated evidence for D1-T16 and D2-T17/T18,
not operational acceptance. All activation HOLDs remain.

CI exception: prior HEAD 63ceae4baf1b0455e135b499195757def6b5ed0a
had Python/Rust/Browser/docs PASS and ARM64 run 48858188733 failed
at Maven Central HTTP 429 resolving Kotlin 2.3.21. Both compared builds
had identical Android workflow/source trees and Gradle module cache key.
The owner approved isolated continuation without retrying that run.
A successful ARM64 build on the final merge candidate is still required.

### D3-D — durable isolated authority, allocation and receipt

Read-only allocation plans use the existing journal baseline, next-code,
active-operation, unreconciled-claim, reviewed reuse and historical
operation identity checks. An exact current schema-3 reservation retry
must match the original authorization and cannot change it. Receipt
plans require a normal durable claim, correct source tag, observed
release identity and exact asset IDs, sizes and SHA-256 digests. An
existing receipt must match completely; the receipt plan is not a
publication request and can reconcile after main advances.

The test-only adapter now actually creates synthetic allocations and
receipts using create-or-confirm and exact readback. The independent
test authority uses temporary SQLite databases, separate connections,
BEGIN IMMEDIATE, synchronous=FULL and unique operation/phase keys.
Approvals bind actor and immutable plan digest, cannot be overwritten
or renewed after revocation, and each operation has one durable claim
attempt. A returned ACK is persisted for audit only; a new session
cannot acquire publication authority from the audit row or journal.
A lost or failed ACK write remains reconcile-only. Tests exercise two
independent subprocesses and abrupt exit after committed attempt.

Evidence covers reviewed schema-2 code reuse with unchanged history,
active/unreconciled allocation denial, exact retry, changed origin,
restart with unknown and confirmed claim, revocation after reopen,
receipt after lost ACK and main move, mismatched/draft/partial observed
release and lost receipt response recovered by exact readback.

SQLite stores synthetic approvals/attempts only; FakeGitHub remains an
in-memory journal. No real credentials, authenticated owner approval,
production writer, deployment, actual reservation, signature or release
API is involved. No atomicity is claimed across SQLite and Git refs.
Production authorization/transport, real scheduler and resource proof,
scope-specific CI and operational migration remain unaccepted. D4 must
reconcile the entire acceptance matrix with these limitations. Positive
ARM64 on the final merge candidate is still required. Prior HEAD
51dbc685388d690f17c10b5cdbf22a252175b57e passed all five CI workflows,
including ARM64 48861376189 without the prior Maven Central 429 failure.

### APK-5B — shared isolated CI admission and exact-main scope

The common qualify_release_ci_gate is used by existing reservation and
build CI entry points without changing historical channel/event policy.
The merged-main Pre-release diagnostic phase is explicit:
verify-ci --ci-source-kind merged-main --ci-phase reserve, or
--ci-phase build --code with an existing active schema-3 reservation.
Both phases requalify source and exact CI independently; build rechecks
reservation identity and main. Both writer flags remain rejected.
A successful diagnostic response is not a release grant.

Scope is derived from the exact merged commit and its first parent.
The compare response must bind base/merge-base/source and contain a
complete bounded commit list and fewer than 300 changed files; incomplete
or ambiguous evidence is denied. Renames/copies include the old path.
Docs validation is conservatively mandatory; Browser E2E is required
unless the entire change is proven documentation Markdown only.
Single-parent merges with multiple or unknown original PR commits cannot
prove whole-PR scope from the last diff, so require Browser E2E.
Required docs/Browser steps must actually succeed on the selected latest
exact-main workflow_dispatch run/attempt/job, with the combined recheck.
The actual PR Documentation Impact Gate remains separate.

This is source-level and isolated fixture integration only. No manual
workflow was dispatched, including docs-check (which can publish Pages
under its existing settings). The trusted-release workflow and writer
activation remain unchanged. Actual merged-main release routing,
authenticated authorization, full historical CI strictness, real
manual-main CI and resource/queue qualification remain open.


### APK-5C — authenticated isolated admission, attestation and recovery

The read-only build admission plan requires an active exact schema-3
reservation with no lifecycle or signing intent, independently observed
completed reserve origin, exact scoped CI and current main. It rechecks
reservation identity, stages and main. The test executor binds a separate
approval and synthetic RS256 token to the exact plan, actor and phase,
rechecks immediately before a fixture build callback and after return,
and records built evidence only after same-session admission and local
byte/manifest verification.

The isolated test executor uses the existing verify_identity implementation
and a locally generated RSA key with a fixture public-key resolver. The
test-only phase/job claims and independent role catalog are deliberately
synthetic; no assertion is made that GitHub OIDC supplies these claims.
The approval ledger remains SQLite in pytest temporary directories.
The builder and attester have distinct fixture job identities. Actual
fixture byte hashes and verify_build_evidence are checked against
independently pinned expected inputs. Signed fixture review validates
exact historical certificate observation, package, ABI, version, native
libraries, zipalign, backup policy, size, signature observation, original
artifact/job origin, signing intent, checksum and complete provenance
before writing a simulated signed record. No actual APK signing or
cryptographic verification of an APK certificate is performed.

The read-only recovery plan uses the existing original-byte verifier
and shared signed-origin corroboration, retains source/operation identity,
checks original intent, size and current recovery workflow SHA, and
rechecks the evidence. A separate authenticated test approval is required;
the original signer token cannot authorize recovery. Existing or uncertain
claim attempts remain reconcile-only. A successful diagnostic reports
RECOVERED_BYTES_VERIFIED with release_authorized=false and
writer_activation=HOLD. It does not create a recovery claim or receipt.
No production writer/CLI/workflow activation, real reservation, actual
GitHub OIDC token, publication or installation is exercised. Current
authorization transport, independent real APK inspection and recovery
claim/receipt integration remain open; observations are not atomic.


### APK-5C.2 — anchored isolated recovery claim and receipt

Read-only recovery claim planning uses the original signed bundle and
existing schema-2 recovery envelope under the schema-3 reservation.
It requires a prepared unpublished tag pointing to the reserved source,
a distinct current recovery workflow SHA, the original signing origin
and intent, and exact original byte digests. It binds the same operation
key and code, includes the tag object SHA, and rechecks the bundle,
reservation, tag and main before returning a plan.

A test-only FakeGitHub adapter uses the existing synthetic RS256 identity
verification and durable SQLite approval/attempt ledger. Claim and
receipt are independently approved, and normal/recovery attempts share
the operation key. Last reliable observations and approval precede
create-only ref creation. Exact response ACK, durable tag/ref and
validated history are required. Lost/malformed ACK or uncertain attempt
is reconcile-only. A later main move is recorded in the in-session
snapshot decision; changed bytes/tag or unavailable main require
reconciliation, and revoked approval stops the decision. No atomic
cross-system operation is claimed.

Recovery receipt planning observes an existing final release and all
pinned asset IDs, sizes and digests, including the original tag object.
It supports a separately approved current workflow anchor while preserving
any existing receipt anchor. The test adapter rechecks evidence and
approval immediately before reference creation; exact readback can recover
a lost receipt response but cannot recreate claim authority. Public V1
still refers to the original source/workflow/operation and signed digest.
Prepared tags and published metadata are injected fixture observations;
there is no real publisher, APK signer, OIDC grant, CLI writer route,
production migration or release action. TR-T20 is isolated PASS only.


### APK-5D — isolated readers-first, rollback and fencing contract

The offline read-only migration contract snapshots validated journal
refs/tags (canonical digests include the original serialized tag message),
operation identities, baseline, high code, revision and public V1
projection. Repeated ref observations reject a changed journal; they
are not atomic with external writes. It requires the complete source-role
inventory (metadata CLI, candidate feed, Visual Preview, native selector,
trusted release, recovery, administrative App and remote writer);
each reader observation binds the candidate SHA, schema compatibility,
projection, journal digest and fence generation. All four writer roles
must be drained and fenced. These are fixture observations, not actual
deployed-service attestations.

The contract yields only a candidate, legacy-reader rollback or
schema3-read-only diagnostic, with writer_sha null, admission closed,
writer_activation HOLD and release_authorized false. Preparation and
pre-schema3 rollback require no unresolved reservation, unreconciled claim,
inflight operation or uncertain attempt. Pre-schema3 rollback also requires
legacy projection parity; the exact historical reader comparison runs
locally when the pinned base is present (skipped on shallow checkouts).
After durable schema3, compatible readers are retained, all new writes
remain closed and unresolved/uncertain operations stay reconcile-only.
Baseline, high code, revision, original refs/tag messages and operation
identities cannot regress or disappear. The model never resets versionCode
or removes historical records.

The isolated SQLite fence model persists the generation, snapshot and
unknown attempts, rejects stale generation and wrong candidate pin,
and admits only one competing transition at a generation. Reopening the
database cannot restore earlier state; uncertain attempts cannot silently
disappear. Even a matching candidate pin is diagnostic HOLD, not a grant.
No production service consumes these contracts. Actual reader inventory,
authenticated deployment attestations, writer SHA change, effective
transport fencing and migration F still require separate approval and
evidence. D1-T13/T14/T15 have isolated evidence only.
