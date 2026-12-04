# ADR: additional-disk development toolchain (Issue #582)

Status: proposed, source-only. Owner-approved planning, not authorization to
activate a persistent profile or to delete old trees. Parent #581; operational
migration and final acceptance #586. Existing Android build guard #506 / PR
#510 remains the sole Arena launcher, resource admission and attempt lifecycle.
No new daemon, broker, parallel ledger, cleanup controller or runner.

## Decision and boundary

An explicitly selected, administrator-approved per-task profile may select
`/data/development/android-sdk` and `/data/development/rustup`. No global
environment, PATH, fstab, production unit, database, release registry, Visual
Preview, Agent Browser or runner registration change. Existing copies remain
rollback sources. Gradle, Cargo, npm, worktrees, temporary files, logs and runner
relocation are separate stages; their current approved paths remain unchanged.
Hosted GitHub Actions use their own runner-local paths, not this VPS profile.

The 2C receipt in #582 verified both sources and both copies against baseline
(87,254 regular-file reads, 106,210 entries, no differences). The 2D receipt
demonstrates isolated per-invocation path and version checks, Rust/Cargo 1.100.1
and ARM64 target, SDK 37.0 revision 2, NDK 27.2.12479018 and executable tools.
Neither proves a complete Android build, persistent activation, exclusive host
admission or reboot recovery. See #582 for operator evidence; no private host
identifiers, secrets or manifests are embedded here.

## Protected configuration and identity

The future operator profile is versioned and root-owned, non-writable by the
build UID or PR source. The expected filesystem UUID comes from independently
approved host inventory, never from an observed mount or an untrusted build
request. Profile identity includes schema version, exact canonical mountpoint,
expected UUID, filesystem type ext4, approved SDK and Rustup roots, toolchain
and NDK pins, role/UID and SHA-256 of the approved profile. No automatic
discovery/fallback to the original directories. Missing profile, unsupported
version, malformed fields, unreadable identity or disagreement = deny.

Before allocating anything or creating directories, the existing launcher must
verify /data is an actual mount, ext4 and read-write, expected UUID matches
the mounted block device, and both approved existing directories resolve
exactly to their configured paths on that filesystem. Reject symlinked root or
ancestor, nested mount/overmount, wrong source device, missing directory,
unexpected ownership/mode/ACL or mount namespace disagreement. Verify
mountinfo device major:minor against the trusted UUID device and stat data;
st_dev alone is not a UUID or mount identity. Resolve under trusted parents;
protect against path replacement and compare the same opened directory
identity at each gate. Do not create the mountpoint or fallback to root when
/data is absent. fstab nofail is not admission. Future consuming systemd units
need RequiresMountsFor=/data plus the same identity gate; no unit changes here.

Bind the approved profile identity, resolved path map, per-root budgets, mount
identity and exact source SHA/attempt to the existing digest-protected Handoff,
reservation identity and generation. Version the contract deliberately; reject
unknown schema or stale/mismatched receipts. Revalidate before reservation,
inside the parked unit before any attempt directory creation, at phase
checkpoints and before finalization. On mount loss, namespace or identity
change, stop the owned attempt via the existing watchdog; HOLD until the
independent observer confirms quiescence. Never release based only on TTL or
a PID. No unapproved privileged operations or untrusted executable source.

## Resource invariants

Keep the existing #506 local project filesystem start floor 10 GiB and all
memory, swap, CPU, PSI, I/O, cgroup, timeout, backup-clearance and watchdog
gates. Independently preserve the #581 system filesystem floor of 11 GiB even
if worktree moves to another device. For each filesystem use actual f_bavail
and f_favail; group write-root budgets by physical filesystem without double
counting available space. Enforce the stricter existing local and shared
admission criteria: at least 6 GiB reserve and 200,000 free inode reserve after
planned allocation, at most 5 GiB and 150,000 additional inodes per heavy
session, at most one heavy session across the VPS, minimum 90 days evidence
retention. Root reserve remains independent, including temporary/log growth;
do not silently substitute the old emergency 3 GiB threshold for the stricter
policy. Include every mutable location and post-job writer, including SDK and
Rustup while the existing launcher treats them as WRITE_ROOTS. Never claim
their write budget is zero merely because toolchains are preinstalled. A
future change to read-only dependency mounts requires explicit review and
tests of tool compatibility. Planning allocations 11 GiB development and
8 GiB test/CI are not quotas or permission to exceed admission. Unknown
capacity, missing protected authority or stale approval = NO-GO for heavy work.

## Integration map (PR #510)

Reviewed HEAD bc1fca7e277452cb31b0c57138df312e39d11432; implementation must
first synchronize with current main and review changes. The current Handoff
validates canonical existing directories and positive budgets for WRITE_ROOTS;
build_preflight.collect groups by st_dev, with primary selected by worktree;
build_launcher.unit_spec derives ReadWritePaths from the same path map;
build_unit_entry.build_plan already derives ANDROID_HOME, ANDROID_SDK_ROOT,
NDK_HOME and RUSTUP_HOME from paths. Reuse those points, not another launcher.

- Handoff: bind approved storage profile and mount evidence to the exact
  attempt; keep canonical path checks and disjoint roots.
- collect/evaluate and shared adapter: explicit root floor and per-device
  accounting, not just primary/worktree; retain existing stricter gates.
- unit_spec/Backend: protected mount dependency and effective unit checks;
  do not broaden write access to all of /data or alter other units.
- unit entry: verify mount/profile before build_plan creates directories.
  Explicit pinned RUSTUP_TOOLCHAIN, no implicit install/update; resolve
  rustc/cargo and Android/NDK tooling to the approved roots, not stale PATH.
  Keep isolated HOME, Android user home, Gradle and temporary paths; resolve
  NDK aliases consistently, no mixed SDK roots. Do not change hosted workflows.
- Existing observer/Store/Backend: same stop/receipt/recovery contract,
  recheck mount identity and all writers before release; preserve #507 logs
  and #318 cleanup responsibilities. The operational shared authority is not
  yet accepted; vps-admin-tools #4 was closed not_planned. Do not resurrect
  its abandoned PR or assume a live broker. Resolve operational admission
  within #506 before any heavy job; source-only synthetic adapter is not
  sufficient for activation.

## Acceptance and rollback

Required synthetic fixtures in the existing #510 suite: missing /data,
wrong UUID/type/device, read-only mount, nested mount, symlink/parent change,
unexpected UID/mode, missing pins, mixed roots, stale or mismatched Handoff,
namespace difference between launcher/unit, remount after reservation,
root floor below 11 GiB even with ample /data, per-filesystem and aggregate
budget/inode refusal, unavailable authority and HOLD after mount loss.
Positive fixtures must demonstrate same-device grouping, existing strict
gates, correct path selection and explicit legacy rollback. A missing profile
must not silently select the legacy profile. No heavy build for source tests.

After source acceptance and separate owner approval in #586, activate only
new development/test tasks using the approved profile. Preflight consumers,
runner idle, backup window, resource measurements, profile/manifest integrity
and mount identity immediately before switch; run bounded version/target
checks and validate no production or global changes. Preserve source trees
and previous approved profile. Rollback means stop owned tasks, verify
quiescence and select the explicitly approved previous per-task profile;
recheck legacy paths and reserves. No implicit fallback, mount unmount,
source deletion or restart is part of this ADR. Persistent activation,
heavy build, reboot acceptance and later source removal each need their
own approval and receipts. Keep #582/#586 open until their full criteria
are met.

## Stage 2G review disposition

Reviewed PR #510 exact HEAD d71bd233f26bb66633891c7d56dcf11fc8602ca8.
Source review is **NO-GO** for final acceptance; operational activation is
also NO-GO. A synthetic legacy attempt with 10.5 GiB root capacity was
accepted by the existing local/shared preflight despite the intended
11 GiB independent floor. Enforce that floor (including planned root
growth at entry) for both data-v1 and explicit legacy rollback at existing
launcher, parked-unit and watchdog gates. Validate actual legacy device
identity rather than lexical path exclusion alone. A synthetic unit mount
view with the whole data mount writable and no exact write-root binds was
accepted; require the intended kernel isolation, not only requested manager
properties, and test the actual effective namespace in a separately approved
operational receipt. The protected controller source inventory omits the
newly imported storage helper; include it in the existing trusted-file
contract. Handoff v2 digest/attempt binding and negative host mount parser
fixtures passed; this does not prove complete toolchain integrity, mount
race exclusion or real service isolation.

The external operational authority remains unavailable; the former Admin
Tools PR #16 is closed unmerged. Retain the independent observer, fencing,
exclusive heavy-session, planned inode and writer-reconciliation contract
in #506; no independent release or heavy job from synthetic proof alone.
Retain existing source copies and explicit rollback. This note records
review findings; no implementation, waiver, activation or merge to main.
