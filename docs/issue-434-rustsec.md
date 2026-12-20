# RustSec remediation — #434

## 2026-12-20: re-audit after the Rust dependency updates

Owner decision 2026-12-20: run this stage only after the package updates #768, #770, #772 and #774 are merged. Baseline: main `7f49671` (all four merged). Tooling: cargo-audit 0.23.0, advisory database `c5d0516f42507460e57f18636b3dccc07e4344cb` (1663 advisories), lockfile `remote_worker_gui/src-tauri/Cargo.lock`, 484 packages, yanked check against the crates.io index. No ignores or suppressions.

Result: **0 vulnerabilities, 0 unsound, 0 yanked, 3 unmaintained.**

| Advisory | Before (2026-12-13) | Now |
| --- | --- | --- |
| RUSTSEC-2026-0594 cookie | 0.18.3, fixed | not reported |
| RUSTSEC-2026-0543 chrono (unmaintained) | chrono 0.4.45 via serde_with/tauri-utils | resolved: chrono is no longer in the lockfile since Tauri 2.13.1 and the cargo update in PR #744 |
| RUSTSEC-2024-0370 proc-macro-error (unmaintained) | 1.0.4 via GTK 0.18 macros | resolved: not in the lockfile (GTK 0.19 stack) |
| RUSTSEC-2024-0429 glib (unsound, patched >=0.20.0) | glib 0.18.5 | resolved: glib 0.22.11 |
| RUSTSEC-2026-0370 zvariant 5.15.1, RUSTSEC-2026-0371 zbus_names 4.3.5, RUSTSEC-2026-0372 zvariant_derive 5.15.1 (unmaintained) | not present | new, introduced by keyring 4.2 (PR #772); accepted risk, see below |

Before keyring 4 (main `b1ab9dd`, same database) the audit reported 0 vulnerabilities and 0 warnings; #768, #770 and #774 alone add no warnings.

### Accepted risk: zbus 5 sub-crates (Linux only)

Path: `keyring 4.2.0` (feature `v1`) → `zbus-secret-service-keyring-store 1.0.1` → `secret-service 5.2.0` → `zbus 5.19.0` → `zvariant`, `zbus_names`, `zvariant_derive`. Upstream merged these crates into zbus 6.0.0 (`wire` module), so the advisories are informational, with no patched version of the old crates and no known vulnerability.

Graph evidence: `cargo tree --locked --target TARGET -e normal,build,features -i PACKAGE` for the three packages shows nothing on `aarch64-linux-android`, `x86_64-pc-windows-msvc` and `aarch64-apple-darwin`; only `x86_64-unknown-linux-gnu` reaches them (the dependency is gated to non-Apple, non-Android Unix). The Android Worker and the Windows Worker do not compile this code. The Linux Worker stays paused.

Why not fixed now: `keyring` 4.2 `v1` hardcodes the zbus Secret Service store on Linux (`src/v1.rs`). Removing zbus would mean replacing the `v1` module with `keyring-core` plus `dbus-secret-service-keyring-store` (libdbus, like keyring 3 `sync-secret-service`), which changes the credential code path on a paused platform. `secret-service` 6.0.0 already exists; the clean fix is a new `zbus-secret-service-keyring-store`/`keyring` release on zbus 6, picked up by an ordinary `cargo update`. Re-check before activating the Linux Worker. The advisories stay visible; nothing is suppressed.

No code, lockfile, runtime, deployment or platform activation changes in this stage.

## 2026-12-13: serde_json remediation and refreshed triage

Baseline: `117b656c3355f93e5127aa7a4400a361798b6ca6`. Implementation, tests and a PR were explicitly authorized by the owner after the read-only audit; no merge or deployment is authorized by that decision.

Tooling: Rust/Cargo 1.100.1, cargo-audit 0.23.0. Advisory database: `9af89d8dc6de67777f9d58b78106c8add835ea2b`, 1641 advisories; lockfile: 484 packages. No ignores or suppressions.

- Before: serde_json 1.0.154 triggers RUSTSEC-2026-0659, RUSTSEC-2026-0649 and RUSTSEC-2026-0650.
- After: serde_json 1.0.157 meets all three patched-version thresholds; the full lockfile audit reports **0 vulnerabilities**, down from 3, against the same database. This is dependency-version evidence, not a claim that every affected API was reachable in the application.
- `cargo update -p serde_json --precise 1.0.157` also changed the cssparser-macros/syn edge; that unrelated resolver change was reverted. The lockfile diff is limited to the serde_json version and checksum. Cookie remains 0.18.3.
- Remaining warnings: chrono 0.4.45 and proc-macro-error 1.0.4 (unmaintained), glib 0.18.5 (unsound), and yanked pin-project-lite 0.2.18 plus serde/serde_core/serde_derive 1.0.229. Yanked is not automatically a vulnerability; investigate the withdrawal reason before choosing replacements.

Graph evidence: `cargo tree --locked --target TARGET -e normal,build,features -i PACKAGE`, run for the three historical warning packages. Android ARM64, Windows MSVC x86_64 and macOS ARM64 show none of the three. Linux x86_64 shows glib and proc-macro-error, but not chrono; `--target all` likewise shows no chrono. These are default-feature normal/build graphs including proc-macros, not all feature combinations, dev/test graphs or native-host build qualifications.

Chrono is an optional serde_with integration, not a default feature. Keep the advisory visible rather than manually deleting its lockfile entry. Tauri 2.12.7 selects GTK 0.18 on Linux/BSD, and GTK 0.18.2 requires glib 0.18. Adding a direct glib 0.20 dependency does not remove the vulnerable transitive version. Keep desktop activation paused pending a compatible stack migration or separately reviewed maintained backport.

Local regression: `CARGO_PROFILE_TEST_DEBUG=0 CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=2 cargo test --locked --lib` passed: **292 passed, 0 failed** on Linux x86_64 with Rust 1.100.1. This does not substitute for Android ARM64 CI or native desktop qualification.

This update is partial remediation of #434: the remaining warnings, qualified platform regression and release-owner risk disposition are still outstanding. Do not close #434 solely because the three serde_json advisories are resolved. No runtime, database, tournament, model artifacts, dispatch, deployment or platform activation changes.

## Follow-up: replace four yanked package versions

The owner requested the next stage of #434. Updated serde, serde_core and serde_derive from 1.0.229 to 1.0.230 and pin-project-lite from 0.2.18 to 0.2.19. The incidental cssparser-macros/syn resolver change was again reverted.

Upstream [pin-project-lite 0.2.19 release](https://github.com/taiki-e/pin-project-lite/releases/tag/v0.2.19) documents fixes to pin/drop guarantees and macro validation. [Serde 1.0.230](https://github.com/serde-rs/serde/releases/tag/v1.0.230) removes an automatically_derived attribute on inherent implementations and aligns rust-version with serde_derive (1.71). The exact reason for the serde yank is not maintainer-confirmed in the reviewed discussion; a third-party comment is not authoritative evidence. Crates.io reports the selected replacement versions as not yanked.

Final audit against the same database: **0 vulnerabilities, 0 yanked warnings**, with **2 unmaintained and 1 unsound warning** still visible. Repeated local cargo test --locked --lib: **292 passed, 0 failed**. These results supersede the earlier yanked count above; no unrelated package versions changed. CI on the new commit remains a separate gate.

## Historical cookie remediation

Baseline: main 82117089b33f125bac73c006e2cb48568601b676; advisory-db 3eebb903ba6c43f60c57dc0e15fa61eef06231d1 (previously reviewed).

| Advisory | Before | After / disposition |
| --- | --- | --- |
| RUSTSEC-2026-0594 | cookie 0.18.2 | 0.18.3, patched threshold; Android graph includes cookie through Tauri/runtime/Wry, default feature only. Advisory requires private-cookie operations after fork. |
| RUSTSEC-2026-0543 | chrono 0.4.45 | Unmaintained; no patched version in reviewed advisory. Not shown in locked Android ARM64 graph. Track upstream migration. |
| RUSTSEC-2024-0370 | proc-macro-error 1.0.4 | Unmaintained; no patched version. Not shown in locked Android ARM64 graph. Track upstream macro migration. |
| RUSTSEC-2024-0429 | glib 0.18.5 | Unsoundness, patched >=0.20.0. Not shown in locked Android ARM64 graph. Desktop remains paused; upgrade compatible GTK/Tauri stack before desktop activation. |

Evidence: `cargo update -p cookie --precise 0.18.3 --offline`; unrelated cssparser-macros/syn resolver change reverted; `cargo tree --locked --target aarch64-linux-android -e features -i cookie` succeeded after fetching cookie; same command offline succeeded. `cargo tree --locked --offline --target aarch64-linux-android -i PACKAGE` for each remaining package returned nothing to print. Lockfile diff restricted to cookie version/checksum. This is target-graph triage, not proof of absence from every host/build configuration. No advisory suppressed. Full cargo-audit and compilation not repeated; Android CI and regression remain required. No deployment.
