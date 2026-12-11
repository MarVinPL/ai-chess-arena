# Issue #623 — D4 acceptance audit (APK-5A)

Baseline reviewed: `6dcdc758168288058619ee62fed32d0712f443f1`, PR #630,
main `58aae00059c60ccfc2bcc6e04cf193e3c4ca3ba1`.
This audit adds isolated regression evidence; it does not authorize or certify a release.

## Evidence and classification

- I-PASS: the stated expected result has isolated executable or source-level evidence
  in the approved scope. It is not a production or migration certificate.
- PARTIAL: some evidence exists, but an essential integration or operational observation
  is missing. Do not mark the corresponding Issue checklist item fully accepted.
- The authoritative matrix in #623 is TR (24), D1 (16), D2 (18), total 58.
  D3-I01–I08 are integration obligations, not an additional eight matrix rows.

Existing CI for the baseline: Python 48864425259, job 150263720739
(4340 passed, 4 skipped, 1058 subtests); Rust 48864425265, job 150263721031
(292 passed); ARM64 48864425517, job 150263822314 (actual compile and
signature/SHA-256 check, versionName 0.1.5, zero uploaded artifacts);
docs 48864425472, job 150263722094 (impact/build PASS, deploy skipped);
Browser 48864425434, job 150263720795 (headless and axe PASS).
All five conclusions SUCCESS. This ARM64 evidence is PR compile-only,
not manual dispatch on merged main and not a signed release.

New APK-5A isolated changes:
- Combined manual CI rechecks the selected run/attempt of every workflow after
  qualification of all three workflows. Reject a newer failure, retry or newer
  success without its own job verification. Observations remain non-atomic.
- Test checked-in mandatory step names; preserve historical Latest source policy.
- Test schema-3 next-code after both legacy channels, conflicting allocation
  plans and exact recovery of synthetic signed bytes.
- 81 cases across manual CI and isolated lifecycle, including 12 added cases.
- Expanded regression suite: 554 passed, one expected duplicate ZIP fixture warning.
  No manual CI dispatch or live write.

Evidence references below use the following files (test names are abbreviated
only where unambiguous):
R = tests/test_android_release_registry.py;
C = tests/test_android_manual_ci_evidence.py;
M = tests/test_android_manual_write_lifecycle.py;
A = tests/test_android_compile_only_ci.py;
T = tests/test_worker_android_trusted_release.py;
O = tests/test_android_release_registry_remote.py;
F = tests/test_android_release_fingerprint.py.
All new writer-side operations occur only in FakeGitHub test fixtures; the
SQLite approval/attempt store is temporary and uses synthetic authority.


## TR — policy matrix (24)

| ID | Status | Evidence / limitation |
|---|---|---|
| TR-T01 | I-PASS | T preflight Pre-release valid; C explicit source-kind PR-head. |
| TR-T02 | PARTIAL | APK-5B: exact merged-main source integrated into both read-only phases and isolated allocation/build. The live trusted-release dispatch still lacks the new release route. |
| TR-T03 | I-PASS | T valid Latest; C explicit Latest historical policy test. |
| TR-T04 | I-PASS | T fork; C fork/base-repo denials. |
| TR-T05 | I-PASS | C merge_sha mismatch denied. |
| TR-T06 | I-PASS | C explicit source-kind / invalid combinations; T invalid channel. |
| TR-T07 | PARTIAL | APK-5B: C exact parent comparison, required docs and scoped Browser, latest exact run/attempt/job and combined recheck. Real manual CI and historical evidence strictness remain. |
| TR-T08 | I-PASS | C run_sha/job_sha; T wrong_ci_sha. |
| TR-T09 | I-PASS | C job_skipped/job_failed; T skipped_job. |
| TR-T10 | PARTIAL | A guard and selector; successful PR compile-only CI is not a real manual main dispatch. |
| TR-T11 | I-PASS | R manual lifecycle independent build/attestation required, build_skipped denied; F isolated build handoff. |
| TR-T12 | I-PASS | R shared sequence, M schema3 next code after both legacy channels and competing allocation revision. |
| TR-T13 | I-PASS | M active/unreconciled allocation denial; R withdrawal and abandonment regressions. |
| TR-T14 | I-PASS | R mixed history and rollback; M reviewed reuse preserves history. |
| TR-T15 | I-PASS | R schema3 V1 projection, feed/Visual Preview regressions; Rust candidate tests. |
| TR-T16 | I-PASS | APK-5C: independently pinned fixture build evidence, actual fixture-byte hashes and fingerprint verifier; mismatched certificate/identity observation and fingerprint denied before signed record. Actual APK signature validation on new route remains HOLD. |
| TR-T17 | I-PASS | O signed synthetic JWT rejects wrong repo/ref/workflow SHA/event/audience; current writer rejects schema3. |
| TR-T18 | I-PASS | APK-5C: authenticated test admission before build callback, original reserve origin and exact CI, main/CI/revocation recheck immediately before callback; changed main causes STOP without build or write. Live route still HOLD. |
| TR-T19 | I-PASS | R lost release/receipt responses; M lost receipt ACK exact readback. |
| TR-T20 | I-PASS | APK-5C.2: separately authenticated original-byte recovery with anchored claim/receipt in FakeGitHub, exact ACK/readback, original operation and V1 projection, distinct recovery and receipt workflow anchors; unknown outcomes remain reconcile-only. Live recovery writer remains HOLD. |
| TR-T21 | I-PASS | M uncertain ACK, restart, competing subprocess and replay tests. |
| TR-T22 | I-PASS | No runtime/source changes; dispatch, update-hold and resume regressions pass. |
| TR-T23 | I-PASS | M missing independent synthetic approval, changed actor/bytes, revocation denied; no production grant. |
| TR-T24 | PARTIAL | A unconfirmed resources STOP; actual free-resource/storage proof missing. |

## D1 — source identity and migration (16)

| ID | Status | Evidence / limitation |
|---|---|---|
| D1-T01 | I-PASS | R historical schema1/2 source policy. |
| D1-T02 | I-PASS | R historical schema1/2 source policy. |
| D1-T03 | I-PASS | R schema3 read preserves operation ID (pr-head). |
| D1-T04 | I-PASS | R schema3 read preserves operation ID (merged-main); M allocation. |
| D1-T05 | I-PASS | R mixed history and V1 operation ID, unchanged algorithm. |
| D1-T06 | I-PASS | R schema3 public V1 projection; native selector/feed/Visual Preview. |
| D1-T07 | I-PASS | R historical operation collision and distinct request collision tests. |
| D1-T08 | I-PASS | R unknown envelopes and schema downgrade denied. |
| D1-T09 | I-PASS | R exact retry cannot replace authorization; M changed origin denied. |
| D1-T10 | I-PASS | R historical recovery/V1 projection; original signed bytes checks. |
| D1-T11 | I-PASS | R #515 journal reuse; M reviewed legacy reuse preserves history. |
| D1-T12 | I-PASS | O wrong pinned workflow SHA denied with synthetic JWT. |
| D1-T13 | I-PASS | APK-5D: complete source-role reader/writer inventory contract, exact compatible reader pin and projection, closed admission, quiescence and fenced writer generation; incompatible or missing reader blocks the isolated candidate. Actual deployed inventory/fence remains HOLD. |
| D1-T14 | I-PASS | APK-5D: exact old reader local comparison, quiescence including unresolved/uncertain operations, immutable snapshot and durable monotonic fence; legacy reader rollback only before durable schema3, no writer activation. |
| D1-T15 | I-PASS | APK-5D: post-schema3 read-only rollback retains compatible readers, byte-bound history, versionCode and unresolved claims/attempts; rejects history deletion, downgrade, counter reset and stale generation. Actual rollback remains HOLD. |
| D1-T16 | I-PASS | R lost claim response/main race; M durable attempts and post-ACK main change. |


## D2 — independent CI matrix (18)

| ID | Status | Evidence / limitation |
|---|---|---|
| D2-T01 | I-PASS | A test_manual_dispatch_guard_and_changed_main: valid synthetic main dispatch with exact full SHA. No live dispatch. |
| D2-T02 | I-PASS | A guard rejects feature ref, wrong repo and event. |
| D2-T03 | I-PASS | A guard rejects malformed SHA and event/workflow SHA mismatch. |
| D2-T04 | I-PASS | A guard rejects changed remote main; guards before compilation in reusable workflow. |
| D2-T05 | I-PASS | A guard compares actual git rev-parse HEAD to expected SHA using fake git; rejects mismatch. Real manual checkout still unqualified. |
| D2-T06 | I-PASS | A executable selector routes manual event to ARM64 only; C rejects desktop/prune success; baseline PR CI actual ARM64. |
| D2-T07 | I-PASS | A routing, existing push/PR filters and desktop-pause regression. |
| D2-T08 | PARTIAL | A same-checkout queue source contract; no actual competing manual/automatic scheduler observation. |
| D2-T09 | I-PASS | A no binary publication/pruning tests; baseline ARM64 artifacts count zero and prune skipped. |
| D2-T10 | I-PASS | A compile-only source and signing regressions; no historical signing environment or release write permissions. |
| D2-T11 | I-PASS | A source asserts standard runner, timeout, Cargo jobs, Gradle workers/parallel/JVM limits. |
| D2-T12 | I-PASS | C exact run/attempt/job mismatch denials and combined workflow recheck. |
| D2-T13 | I-PASS | C skipped/failed Android job and missing/skipped mandatory step denials. |
| D2-T14 | I-PASS | APK-5B: common qualify_release_ci_gate used by historical reserve and verify-ci; C/M explicit merged-main reserve/build diagnostics and identical scoped evidence. Live new release routing remains HOLD. |
| D2-T15 | I-PASS | Base-to-head cache configuration unchanged; source/restore-only tests; #577 implementation not imported. Final coordination is D5. |
| D2-T16 | PARTIAL | A unconfirmed free-resources guard rejects; actual budget/storage independent admission not proven. |
| D2-T17 | I-PASS | M last observation before ref commit STOP and zero claim attempts. |
| D2-T18 | I-PASS | M exact ACK/readback then main move PINNED SNAPSHOT; later revocation STOP; fresh session RECONCILE. |

## Totals and disposition

| Group | Rows | I-PASS | PARTIAL |
|---|---:|---:|---:|
| TR | 24 | 20 | 4 |
| D1 | 16 | 16 | 0 |
| D2 | 18 | 16 | 2 |
| Total | 58 | 52 | 6 |

All rows reviewed; D4 PARTIAL. The 52 isolated passes are not formal
end-to-end acceptance of the Issue. In particular D2-T01/T05/T06
describe synthetic admission/checkout/routing proof; TR-T10 still
requires an actual manual dispatch. No checklist is marked complete
merely because its isolated evidence passed.

## Integration gates and next work

- I01/I02: APK-5B shares both read-only phases and implements exact scope,
  mandatory docs/required Browser and latest-attempt checks. Live merged-main
  trusted-release routing, actual manual CI and historical evidence strictness
  remain open. Keep historical Latest policy unchanged.
- I03/I04: APK-5C exercises existing RS256 verifier, durable test approvals,
  distinct synthetic build/attest/sign roles and actual fixture hashes.
  Real GitHub OIDC job/phase binding, production-compatible transport/fencing,
  and actual signed APK path are not established; no activation/signing.
- I05/I06: APK-5C/5C.2 pre-build checkpoint and separately approved
  original-byte recovery including anchored claim/receipt in FakeGitHub
  preserve TR08-B and ACK/receipt distinction. Live recovery integration
  remains HOLD. No atomic cross-system observation.
- I07: APK-5D read-only migration contract and durable isolated generation
  model cover readers-first, quiescence, exact candidate pin, writer fencing,
  pre/post-schema3 rollback and immutable history. Independently attested
  deployed inventory, actual writer fencing and migration F remain HOLD.
- I08: independent free resource/storage admission and real queue contention
  proof; retain all runtime and release holds. Coordinate #577 in D5.


## Closed dependency regressions and retained HOLDs

- #461 CLOSED: shared global versionCode, create-only allocation,
  build/attestation/signing evidence, publication/receipt and exact retry
  regression. The new synthetic allocation plans use the same journal.
- #515 CLOSED: reviewed withdrawal, reusable code floor, separate operation
  identity, stale request denial, and legacy-to-schema3 reuse with history
  preserved. No change to historical #513 decisions.
- #462 CLOSED: public V1, feed, Visual Preview and candidate projection
  unchanged; six native selector tests in the existing Rust suite.
  This is no installation or physical Worker acceptance.
- #223/#439/#440 and #295 retain their existing HOLDs; #338/#339 remain
  OPEN/PARTIAL PASS as recorded in #623; native dispatch, supervisor handoff,
  and resume v4 (#308/#309) remain OFF; #407 remains NO-GO.
- #463/#526/#464 installer scope remains separate; physical #473 deferred
  until the end. No automatic installation, additional platform, paid
  resources, production migration F, first release G, writer activation,
  actual reservation, signature, publication or deployment authorized here.
- Prior external Maven HTTP 429 evidence is retained. The successful ARM64
  baseline does not waive positive ARM64 on the final merge candidate.
  No merge. No manual dispatch or rerun of already-qualified CI.


## APK-5B follow-up — shared CI gate and scope

Input HEAD 579aef4c3f0fb6b319e0117cf05274dbf146f954: existing five
CI workflows SUCCESS, including Python 48868377780 and ARM64
48868377910. The common gate now supports explicit read-only reserve
and build phases for merged-main Pre-release. Build checks the exact
active schema-3 allocation before and after CI. Existing legacy
reservation and verify-ci share the gate, with unchanged Latest policy.
The isolated adapter uses these new phases at allocation and built.

Scope uses the exact merged commit and first parent, fails closed on
incomplete comparison, includes rename/copy origins, and requires
docs validation for every scope plus Browser E2E for all but proven
documentation-only changes. Ambiguous squash/rebase requires Browser.
Both scoped workflows require successful latest exact-main run/attempt,
job and mandatory steps. The PR documentation impact gate is separate.
29 added cases; expanded Python regression 583/583 PASS (one expected
duplicate ZIP fixture warning), targeted gate/registry suite 328/328.
D2-T14 gains isolated PASS; TR-T02 and TR-T07 remain PARTIAL. The real
merged-main release dispatch, actual manual CI evidence and production
authorization are not enabled. No manual dispatch, Pages publication,
reservation or writer activation. All HOLDs and final ARM64 requirement
remain.


## APK-5C follow-up — authenticated isolated admission and recovery

Input HEAD fe5474de7d19266296d34663eadccb7b18054b61: all five CI workflows
SUCCESS, including Python 48872656229 and ARM64 48872656238. No rerun.
The original admin-work connector was unavailable; existing debian-local
administrative SSH session verified the same VPS/checkout and exact
branch/main, without changing connection configuration.

Evidence: tests/test_android_manual_authenticated_lifecycle.py adds 55
isolated cases, expanded regression 638/638 PASS (one expected duplicate
ZIP fixture warning). The actual existing RS256 identity verifier is
exercised with ephemeral local test keys and synthetic claims, with durable
SQLite approvals and independent fixture job catalog. No real OIDC token.
The new read-only admission plan binds original reserve origin, exact CI,
active schema-3 reservation and current main before any build callback.
Test executor requires same-session admission to record built evidence.
Independent attestation verifies real fixture bytes and the existing
fingerprint verifier against pinned fixture observations. Signed review
rejects mismatched certificate observation/fingerprint, bytes, identity,
size, native libraries, zipalign, backup and provenance before synthetic
write. No real APK certificate validation or signing is claimed.

Recovery diagnostic verifies original signed bytes and trusted origin,
requires independently approved current recovery workflow/actor/plan,
and rechecks data and approval. It returns RECOVERED_BYTES_VERIFIED
with writer HOLD and no release authorization; uncertain or existing
claim remains RECONCILE. Recovery claim/receipt writer integration is
still absent. TR-T16 and TR-T18 gain isolated PASS; TR-T20 remains PARTIAL.
Total: 48 I-PASS / 10 PARTIAL. All original HOLDs remain; no live workflow,
writer, reservation, signing, production, publication or paid operation.


## APK-5C.2 follow-up — anchored isolated recovery journal

Input HEAD 39f38afe43f2d745ec9b454591010180d43974b9 passed all five
existing PR CI workflows (Python 48877365042, ARM64 48877365174,
Rust 48877365157, docs 48877365037, Browser 48877365113). No rerun.
Used existing debian-local administrative session and exact clean checkout.
Added read-only prepared recovery claim and observed receipt plans,
and a test-only journal adapter using FakeGitHub, existing synthetic
RS256 verifier and the shared durable SQLite attempt ledger.
Original operation ID/code/source/workflow and V1 projection are preserved;
claim and receipt have separate approved workflow anchors. The claim
requires original bytes, signing origin, intent, prepared unpublished
tag and current recovery workflow. Exact ACK/readback, no repeated
attempt, recheck of main/tag/bytes/approval, and reconcile-only handling
of unknown outcome are exercised. Receipt requires observed final
release and exact asset metadata; lost receipt response recovers by
exact readback only. No actual prepared tag creation or release API.
26 new tests; expanded local regression 664/664 PASS (expected duplicate
ZIP fixture warning). TR-T20 gains I-PASS; total 49 I-PASS / 9 PARTIAL.
Real authentication, publication/recovery writer and migration remain
HOLD. No production, signing, release, actual reservation or paid action.


## APK-5D follow-up — isolated migration contract

Input HEAD 39553b3a34b2d14d643a1cca31200f193ae803cb passed all five
existing PR CI workflows, including Python 48880302441 and ARM64
48880302502. No requalification or rerun. Existing debian-local checkout
and remote base confirmed; filesystem reserve observed at 33,997,238,272
available bytes and 4,301,388 free inodes before work.

Added tools/android_release_migration_contract.py and isolated tests.
The read-only contract binds complete source-role inventory, candidate
reader pin, schema1/2/3 compatibility, exact V1 projection and immutable
journal snapshot, closed admission, drained/fenced writer roles and
monotonic generation. The SQLite model rejects stale/competing generations
and wrong writer pins; all plans remain HOLD even on a matching pin.
Pre-schema3 rollback requires complete quiescence and legacy V1 parity;
after schema3 it retains compatible readers, history, counter and
reconcile-only claims/uncertain attempts. The exact old reader comparison
passed locally; it skips if a shallow checkout lacks the pinned base.
37 new tests, expanded local regression 701/701 PASS (one expected
duplicate ZIP fixture warning). D1-T13/T14/T15 gain I-PASS; total
52 I-PASS / 6 PARTIAL. These are source-role and fixture proofs, not
attested active readers, actual effective writer fencing or migration F.
All HOLDs preserved. No production service, writer pin, migration,
actual reservation, signing, release, merge or paid operation.
