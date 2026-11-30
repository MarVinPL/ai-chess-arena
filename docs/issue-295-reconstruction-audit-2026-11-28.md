# Issue #295 / PR #296 — reconstruction audit, 2026-11-28

## Scope and evidence
- Base: 7684f426e39c4a0959e779816c7c50bbc74cbd77.
- Original PR head: 32996ac740f4a539a717d29bd4c2123cea4ed600; local backup archive/pr296-before-reconstruction-20261128.
- Implementation head before audit: 7386df39ac71ec04df09c99bf58b8d686e7613ed, six commits, 35 files.
- Branch reconstruct/issue-295-native-model-cache; isolated worktree /home/debian/ai-chess-arena-reconstruct296.
- Full Python regression at implementation head: 1459 passed, 1 skipped, 138 subtests passed; 74.70 seconds, exit 0.
- Additional HTTP authentication regression: 8 passed in 4.10 seconds (including new browser-session rejection test).
- ARM64 local APK: version 0.1.3, versionCode 1003, compile/target SDK 37, min SDK 24. APK signature v2 verified with isolated test certificate, zipalign passed, six AArch64 ELF libraries verified, extractNativeLibs true. SHA256 18e33d0556ff18b7a476e78d0aa1eb3839d66f9aedb96ddfacb3ac298230f011.
- Evidence directory /home/debian/pr296-validation; stage7-local-test-arm64.apk, stage7-apk-validation.log, stage8-full-regression.log, stage8-auth-tests.log.
- No production signature, device E2E or GitHub Actions for reconstructed HEAD.

## Disposition of 17 omitted original paths
| Path | Disposition |
|---|---|
| docs/issue-295-main-sync-dry-run-2026-11-23.md | Historical evidence retained in archive; superseded by this audit. |
| remote_worker_gui/src-tauri/Cargo.lock | Preserve main dependency lock. |
| remote_worker_gui/src-tauri/Cargo.toml | Preserve 0.1.3; no unused direct Tokio dependency added. |
| remote_worker_gui/src-tauri/src/android_quic_bridge.rs | Duplicate bridge; consolidated in android_model_quic.rs. |
| remote_worker_gui/src-tauri/src/android_update_download.rs | Cosmetic unused import deferred to #402. |
| remote_worker_update_pause.py | Keep main v4 STOP contract; private resume offer/transport not reconstructed, defer #307–310. |
| server.py | Keep main routing, integrate model-source in remote_worker_phone_api.py. |
| tests/test_android_apksigner_ci.py | Preserve current signing contract. |
| tests/test_hf_candidate_downloads.py | Preserve current model policy; archived staging isolation change not ported; review separately. |
| tests/test_remote_worker_metrics.py | Preserve current auth/metrics contract. |
| tests/test_worker_android_board_view.py | Preserve current board contract. |
| tests/test_worker_android_inference_delivery.py | Preserve current v2/v3/v4 delivery tests. |
| tests/test_worker_android_signing_ci.py | Preserve current signing isolation. |
| tests/test_worker_android_skip_targets_ci.py | Preserve current desktop build restrictions. |
| tests/test_worker_phone_move_provider.py | Preserve current move provider; archived additional cases require review against current protocol. |
| tests/test_worker_resume_status_after_update.py | Preserve main resume status; deferred native flow #307–310. |
| tests/test_worker_single_auth_route_pr296.py | Adapted core auth regression into current HTTP integration suite. |
| tests/test_worker_update_resume_offer.py | Deferred with private resume transport #307–310. |

Note: inventory contains 18 rows; prior count of 17 was an off-by-one. All listed paths are accounted for; classification is not proof of behavioral equivalence.

## Scope not complete
Native runtime, downloader, maintenance and STOP helpers are foundations, not an end-to-end executor. Actual v4 preparation/dispatch, bounded legal move generation, model transfer progress, resource enforcement, filesystem TOCTOU/crash recovery, durable STOP outbox and resume require integration and tests. Do not enable native inference, automatic model discovery, or tournament dispatch. #291, #325–327, #307–311, #314, #391/#399/#400 remain open. No original certificate device update test. Issue #295 must remain open. New backend metadata endpoint and maintenance schema require review before deployment. Static ABI validation is not physical JNI/QUIC runtime proof. Existing main functionality preserved by additive reconstruction and passing regression; not a claim of exhaustive equivalence.

## Synchronization plan
Conditional GO for updating the existing draft only; NO-GO for merge, release, production deployment or activation.
1. Confirm remote main and original PR head again. Stop if either changed; re-audit.
2. Preserve original local archive and obtain explicit authorization for remote history rewrite; recommend remote backup ref before rewrite, separately authorized.
3. Only with explicit approval, update existing PR head using exact expected old OID force-with-lease, never unconditional force push; no duplicate PR. Preserve Draft.
4. Verify remote HEAD and new CI Android-only, update PR report and Issue checklist with limitations. Do not close Issue.
5. Address remaining lifecycle/security dependencies and physical Android E2E before merge decision. Separate production approval required.

No push, merge, production changes or inference activation performed.

## Stage 5E.4 — evidence and dependency reconciliation (2026-11-30)

Audited implementation HEAD `8e6b58f6c173523cb3ab08f06b6819bc9eb56621`; remote main `21f487561c2a1f68cba9c1ed31246c688ac547d2`. This supplement supersedes historical status statements above, not the original evidence. No functional changes or additional build.

### Evidence matrix

- 5E.1–3: Python CI 46323932141 (1723 passed, 4 skipped, 140 subtests); Rust CI 46323932211 (197 passed); selective Android CI 46323932263 SUCCESS; JS mock IPC five viewports PASS. See prior PR evidence; no new run in 5E.4.
- Independent guarded ARM64 debug APK: [build and static verification evidence](https://github.com/MarVinPL/ai-chess-arena/pull/296#issuecomment-7278246705); [resource isolation evidence #505](https://github.com/MarVinPL/ai-chess-arena/issues/505#issuecomment-7278247675). Exit 0, ZIP/signature v2/AArch64 6/6/ABI 5+11 PASS. Test certificate only; no release continuity or physical runtime claim.
- Code anchors: remote_worker_model_registry.py:66 shared resolve_admitted_artifact; remote_worker_phone_api.py resource-poll/resource-validate; android_update_coordinator.rs:1743–1744 transport; android_model_lifecycle.rs:463 check_reserved, :603 MeasurementSample; android_model_source.rs ApprovedGguf; android_native_executor.rs:11 NATIVE_DISPATCH_ENABLED=false. Keep dispatch OFF.

### Dependency disposition

| Owner | Status | Disposition |
|---|---|---|
| #325–327, #459 | CLOSED/completed | Reuse durable STOP2 outbox, recovery, verified receipt and compare-and-delete; receipt is not STOP/ACK or idle. |
| #460 | CLOSED/completed | Reuse single exact artifact admission resolver; preserve historical version IDs and decision identity. |
| PR #490 | MERGED | df700fc938b8a00ad708e0250aa41c8df9c2b713 -> 21f487561c2a1f68cba9c1ed31246c688ac547d2, CI 46296678884 SUCCESS; transactional assignment and prepare/benchmark reservation foundation. |
| #465 | OPEN | Full native credential binding and same-identity authorized replacement; new registrations only, legacy unbound records fail closed and remain preserved. No migration #407. |
| #467 | OPEN | Full common admission/maintenance boundary, trusted join/cleanup observer and end-to-end authorization regression; timeout/revoke cannot release uncertain reservation. |
| #291, #307–310 | OPEN | Authoritative STOP/ACK, checkpoint transport, resume CAS and fresh lease, recovery and update integration; no activation. |
| #393, #399 | CLOSED/completed | Reuse resource observations and compatibility evaluation; neither is admission/readiness. |
| #394, #395, #398 | OPEN | MeasurementSample and common measured ABI foundation; successful inference persistence/reporting, cancelled sample binding, bounded benchmark and operator RAM/thermal controls still require their own evidence. |
| #295 | OPEN | Native executor, cache, pinned transfer and manual preparation foundation; full live transfer progress and trusted execution/cleanup remain unresolved. |
| #311 | CLOSED/not_planned | Superseded by #473, physical scope NOT VERIFIED; retain original checklist and evidence. |
| #500, #501 | OPEN/FUTURE | Reuse #296 contracts; #501 owns A–J mapping and missing implementation issues. Do not start it in 5E.4 or invent issue numbers. |

#473 requires technical A–D, technical F, applicable G–I and E only if VPS worker approved; neither formal closure #500, J, production F nor physical PASS of other platforms is a predecessor. Windows-only training decision and platform pauses remain. #498 final documentation remains separate.

### Physical acceptance handoff

Under #473 retain all #311 cases: isolated HTTPS/database, same historical signing certificate, real Android 16 native runtime without Termux, negotiated QUIC/fallback, actual artifact bytes, preparation reservation separate from inference budget, interruption/revocation/restart/cleanup, STOP/ACK/receipt, update/resume checkpoint CAS and fresh fencing, token/ID persistence, backup/restore, legal next move and no duplicates. All NOT VERIFIED. Local debug APK is supporting static evidence only, not the final approved device/backend pair. No production migration, installation, release, merge or dispatch authorized by this supplement.

### Next gate

5E.5 review readiness, exact current main/head and outstanding blockers; no automatic merge. #505 tracks permanent build safeguards and legacy toolchain migration. No duplicate issues. No new tests executed for this documentation-only supplement.
