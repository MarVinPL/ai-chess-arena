# ADR: additional-disk development toolchain (Issue #582)

Status: source contract aligned with 2H; operational NO-GO. Owner-approved planning, not authorization to
activate a persistent profile or to delete old trees. Parent #581; operational
migration and final acceptance #586. Existing Android build guard #506 / PR
#510 remains the sole Arena launcher, resource admission and attempt lifecycle.
No new daemon, broker, parallel ledger, cleanup controller or runner.

## Decision and boundary

The explicitly selected, administrator-approved per-task profile data-v1 may select
`/data/development/android-sdk` and `/data/development/rustup`. No global
environment, PATH, fstab, production unit, database, release registry, Visual
Preview, Agent Browser or runner registration change. Existing copies remain
rollback sources; legacy is a separate explicitly approved profile, not a fallback. Gradle, Cargo, npm, worktrees, temporary files, logs and runner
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

The two future operator profiles are versioned, root:root, regular
single-link files with protected root:root ancestors, not writable by the
build UID or PR source. The data-v1 profile is
`/etc/ai-chess-arena/development-storage.json`; legacy uses
`/etc/ai-chess-arena/development-storage-legacy.json`. Both have schema 1;
legacy uses mount / and the separately approved system filesystem UUID,
SDK /home/debian/android-sdk and Rustup /home/debian/.rustup. The expected filesystem UUID comes from independently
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
need RequiresMountsFor=/data plus the same identity gate for data-v1 only.
In legacy, every write root must be on the approved root device; reject
nested or foreign aliases. Both profiles validate host and unit views
explicitly. Require read-only outer /data plus exact writable SDK/Rustup
binds for data-v1, read-only outer / plus exact writable roots for legacy;
reject other writable aliases of the relevant device. Legacy also rejects
writable /data and aliases of its observed host device even when the
original mount is hidden inside the unit. Manager properties are necessary
but not sufficient: actual kernel mountinfo must pass. These source checks
do not establish race-free runtime attestation.

Bind the approved profile identity, resolved path map, per-root budgets, mount
identity and exact source SHA/attempt to the existing digest-protected Handoff,
reservation identity and generation. Handoff v2 includes explicit
storage.kind, raw profile SHA-256, boot identity, UUID/device, mount IDs
and directory identities. Historical v1 remains decodable but cannot
authorize a new real parked unit or execution. Earlier development-only v2
without kind requires a separately approved recapture. Reject unknown schema
or stale/mismatched receipts. Revalidate before reservation, after the
reservation/checkpoint, inside the parked unit before any attempt directory
creation, at phase/poll checkpoints and before finalization. On mount loss, namespace or identity
change, stop the owned attempt via the existing watchdog; HOLD until the
independent observer confirms quiescence. Never release based only on TTL or
a PID. No unapproved privileged operations or untrusted executable source.

## Resource invariants

Keep the existing #506 local project filesystem start floor 10 GiB and all
memory, swap, CPU, PSI, I/O, cgroup, timeout, backup-clearance and watchdog
gates. Independently preserve the #581 system filesystem floor of 11 GiB even
if worktree moves to another device, including explicit legacy rollback.
Require 11 GiB plus planned root growth at entry; recheck independent root
capacity after reservation/checkpoint, before unit allocation, at phases/polls
and on successful exit. For each filesystem use actual f_bavail
and f_favail; group write-root budgets by physical filesystem without double
counting available space. Enforce the stricter existing local and shared
admission criteria: at least 6 GiB reserve and 200,000 free inode reserve after
planned allocation, at most 5 GiB and 150,000 additional inodes per heavy
session, at most one heavy session across the VPS, minimum 90 days evidence
retention. Local source checks cover current free bytes/inodes and byte
budgets; planned inode allocation, cross-project exclusivity, durable
reservation and independent terminal writer reconciliation still require
the operational authority. Root reserve remains independent, including temporary/log growth;
do not silently substitute the old emergency 3 GiB threshold for the stricter
policy. Include every mutable location and post-job writer, including SDK and
Rustup while the existing launcher treats them as WRITE_ROOTS. Never claim
their write budget is zero merely because toolchains are preinstalled. A
future change to read-only dependency mounts requires explicit review and
tests of tool compatibility. Planning allocations 11 GiB development and
8 GiB test/CI are not quotas or permission to exceed admission. Unknown
capacity, missing protected authority or stale approval = NO-GO for heavy work.

## Integration map (PR #510)

Reviewed exact #510 HEAD f1423b93aff81098028ce4427facbb825de22f70,
synchronized with main 66ebdeab8862269abe15a4db47d25b8f207130d7.
Reuse existing Handoff/Store, collect/evaluate, unit_spec/Backend,
build_plan and watchdog, not another launcher. Stage 2H source receipt
reports 254/254 related synthetic tests, 118/118 documentation checks and
41/41 verified evidence entries. These are historical exact-HEAD receipts,
not a new CI run or a real systemd proof.

- Handoff: both execution profiles bind the protected profile and actual
  host identity to the existing attempt digest. Historical v1 is not a
  launch authorization.
- collect/evaluate and shared adapter: independent root floor for both
  profiles, per-device budgets and all existing stricter gates.
- unit_spec/Backend: data-v1 mount dependency, exact ReadWritePaths,
  ProtectSystem=strict and effective manager policy; trusted source
  inventory now includes build_storage.py and the administrator entry.
- unit entry: exact kernel mount view, profile check before allocations,
  pinned Rust/Cargo and SDK/NDK paths. Other write roots remain outside
  migration approval. Existing source pin checks do not make mutable
  toolchain contents immutable.
- Existing observer/Store/Backend: storage identity failure exits 77;
  HOLD persists until an independent valid release receipt. No new
  controller, no fabricated complete observation, no TTL-only release.
  #507 owns progress/logs, #318 owns cleanup, #509 owns integrated build
  acceptance. Hosted workflows remain unchanged.

## Acceptance and rollback

Required synthetic fixtures in the existing #510 suite: missing /data,
wrong UUID/type/device, read-only mount, nested mount, symlink/parent change,
unexpected UID/mode, missing pins, mixed roots, stale or mismatched Handoff,
namespace difference between launcher/unit, remount after reservation,
root floor below 11 GiB even with ample /data, per-filesystem and aggregate
budget/inode refusal, unavailable authority and HOLD after mount loss.
Stage 2H addressed the source regressions in the existing suite, including
10.5 GiB legacy refusal, resource deterioration after reservation, exact
read-only outer mount and writable roots, physical legacy device and
protected source inventory. Positive fixtures demonstrate selected policy
branches; a successful actual rollback and real namespace remain unproved. A missing profile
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
Historical review was **NO-GO** for source acceptance; the source findings
below were corrected in 2H. Operational activation remains NO-GO. A synthetic legacy attempt with 10.5 GiB root capacity was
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


## Stage 2I — operational dependency disposition

Stage 2H addresses G1/G4/G5/G6 in source, retains G2 and existing HOLD.
Evidence: [2H review](https://github.com/MarVinPL/ai-chess-arena/pull/510#issuecomment-7415944062).
No repeat of its already accepted tests in 2I.

The original external authority is withdrawn by explicit owner decision:
[vps-admin-tools#4](https://github.com/MarVinPL/vps-admin-tools/issues/4)
and [#5](https://github.com/MarVinPL/vps-admin-tools/issues/5) are closed
not_planned; [PR #16](https://github.com/MarVinPL/vps-admin-tools/pull/16)
is closed unmerged. Preserved historical fixtures are not a deployable
accepted authority. Its F0 review found missing concrete composition
of protected transport, independent complete observations and terminal
release proof. Agent Browser #13/#14 use a separate narrowly scoped
maintenance-window contract; that is not cross-project atomic admission.
Admin Tools #29/PR #30 concerns trusted START/FINISH evidence for Termalin,
not reservation, fencing or release. Do not revive the abandoned broker
or expand those issues implicitly.

| Outstanding gate | Existing owner | Evidence required |
| --- | --- | --- |
| Operational admission decision and authority | #506 / #510 | Owner decision resolving withdrawn external dependency; authenticated exact attempt reservation, fenced checkpoint, planned bytes/inodes and cross-workload exclusivity. |
| Independent completion/recovery | #506 / #510 | Exact terminal binding, closed execution gate, empty cgroup, mounts and all writers reconciled; durable evidence and valid independent release receipt, reboot/unknown -> HOLD. |
| Protected execution and mount policy | #506 / #510, #584 | Approved installed controller/profile, actual UID privilege boundary (including sudo/delegation), actual systemd mount namespace, bounded checkpoints, fault/stop evidence without heavy build. |
| Persistent profile switch and rollback | #586, #584 | Approved UUIDs, verified toolchain content and current capacity, isolated live checks and explicit rollback, source trees retained. |
| Evidence and post-job lifecycle | #507, #585, #318 | Durable status/logs, 90-day minimum evidence retention, no cleanup before independent writer reconciliation. |
| Release admission and integrated Android acceptance | #583, #509 | Review stale dependency on withdrawn #4; no duplicate host ledger. Existing local/hosted build separation, cold/warm and APK verification only after separate authorization. |

The binding architectural choice belongs in existing #506: either keep
heavy local builds disabled while using already approved hosted workflows,
or obtain explicit approval for a revised operational design that satisfies
the same safety invariants. This ADR does not choose, implement or weaken
that design. Neither an idle runner, a single local lock, a maintenance
window nor a trusted terminal event alone proves global exclusivity.
No new issue or PR is required for this decision. Do not close #506 on
synthetic proof alone or treat #13/#14/#29 as a replacement authority.
The remaining inventory and migration stages in #581 are distinct; #582
can be reviewed on its actual documentation scope without asserting
operational acceptance. #583 must reconcile its stale #4 dependency
before implementing release admission.
