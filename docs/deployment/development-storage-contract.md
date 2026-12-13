# ADR: additional-disk development toolchain (Issue #582)

Status: Direction A approved in #581/#506/#582/#583/#586. Proposed
light-development contract (2J), no activation. Heavy local builds remain
operational NO-GO; the 2H source contract is preserved as a dormant heavy-build
boundary. Parent #581; operational migration and final acceptance #586.
No new daemon, broker, parallel ledger, cleanup controller or runner.

## Decision and boundary

Two independent tracks apply:

- Light development: the narrow, bounded per-task contract below may use the
  existing SDK and Rustup on /data after its own implementation, review and
  separately authorized pilot. This is not a heavy admission receipt. It must
  not invoke #510, its synthetic adapter, a self-hosted build workflow or any
  fallback heavy entry point.
- Heavy build: #506/PR #510 remains the sole proposed Arena heavy local
  launcher and attempt lifecycle. It is not operationally accepted. No local
  heavy builds, including through self-hosted runners or manual commands.
  Only already approved free GitHub-hosted workflows, within separately
  approved scopes; no dispatch or policy change in this ADR.

For both tracks no global environment, PATH, fstab, production unit,
database, release registry, Visual Preview, Agent Browser or runner
registration change. Preserve SDK/Rustup source copies. Gradle, Cargo, npm,
worktrees, evidence and runner relocation remain separate approved stages;
no duplicate SDK/Rustup copy. Hosted GitHub Actions use their own paths.

The 2C receipt in #582 verified both sources and both copies against baseline
(87,254 regular-file reads, 106,210 entries, no differences). The 2D receipt
demonstrates isolated per-invocation path and version checks, Rust/Cargo 1.100.1
and ARM64 target, SDK 37.0 revision 2, NDK 27.2.12479018 and executable tools.
Neither proves a complete Android build, persistent activation, exclusive host
admission or reboot recovery. See #582 for operator evidence; no private host
identifiers, secrets or manifests are embedded here.

## Heavy-build contract (preserved, disabled) — protected configuration and identity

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

## Heavy-build resource invariants (unchanged)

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

## Historical heavy-build integration map (PR #510)

Reviewed exact #510 HEAD f1423b93aff81098028ce4427facbb825de22f70,
tested against main 66ebdeab8862269abe15a4db47d25b8f207130d7.
This receipt does not cover later main changes; #510 needs a fresh sync
and review before any future merge.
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

## Heavy-build acceptance and rollback (deferred)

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

Heavy execution requires a future owner decision reopening operational
admission, protected execution and independent release, real namespace,
reboot and rollback acceptance. #586 may proceed with separately approved
light migration, not heavy activation. Preserve source trees and previous
approved profiles. No implicit fallback, unmount, source deletion or
restart is authorized by this ADR. #506 remains open; light evidence cannot
satisfy its operational criteria.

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


## Stage 2I — operational dependency disposition (historical)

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

The owner has since selected Direction A in the existing five issues.
Heavy admission remains deferred and operationally NO-GO. #583 no longer
depends on withdrawn Admin Tools #4: release-slot admission retains its
independent 3/5 limit, fail-closed checks and writer protection, without
providing heavy-workload admission. No local lock, maintenance window or
terminal event is equivalent to global exclusive admission.

## Stage 2J — light-development contract (proposed, not installed)

### Scope and trust boundary

A light task is an exact, pre-reviewed operation with bounded input, output,
wall time, CPU, memory, process count and write set, not any command labelled
"test". The initial allowlist is read-only version/metadata/target checks
using the existing SDK/Rustup, and explicitly reviewed small offline
synthetic tests of pure logic. Each test must have an exact source SHA,
reviewed executable and arguments, bounded fixture inventory, no build,
network, installer, subprocess escape or hidden setup/teardown work.
No arbitrary shell, user-supplied executable, unrestricted pytest discovery
or dynamic package install. No Gradle tasks, Cargo build/check/test, npm
install/scripts, Tauri, CMake/Ninja, Android emulator, APK/signing, benchmark,
large checkout or full dependency-tree hashing/copy as a light task.
Full migration/integrity scans are separately budgeted maintenance steps,
not light test sessions; do not repeat the successful 2C/2D scans merely
to prove historical evidence.

The existing 2D receipt ran a short env-isolated pilot as the administrative
debian account. It is evidence of paths and versions, not a privilege
boundary, read-only mounts or enforced cgroup limits. A future executor must
be an independently approved unprivileged identity without sudo, delegated
cgroups, administrative groups, host sockets or write access to protected
code, configuration and receipts. Check actual credentials and capabilities;
do not infer isolation from a username or invoke arbitrary PR code with
administrator privileges. Reuse the host's native bounded execution and
sandbox mechanisms for one-shot tasks; no daemon, second build launcher,
shared admission authority or persistent service in this contract. The
protected implementation and effective isolation require separate review
before pilot authorization. If no suitable bounded executor exists, refuse.

### Initial storage selection

| Role | Proposed path/constraint |
| --- | --- |
| SDK | /data/development/android-sdk, read-only in task |
| Rustup | /data/development/rustup, read-only in task |
| NDK | SDK/ndk/27.2.12479018, same device and internal path |
| Rust/Cargo | 1.100.1-x86_64-unknown-linux-gnu, actual pinned executable, Android ARM64 target present |
| Source/test inputs | Existing explicitly approved read-only source or bounded fixture; /data worktree relocation separate |
| Mutable scratch | Private bounded tmpfs, no persistent home/cache write, removed after task |
| Durable evidence | Proposed /data/evidence/ai-chess-arena/light, separately approved protected writer, bounded files; not created |
| Legacy | Existing source directories retained; explicit separately approved rollback, no automatic fallback |

No global exports. Construct a minimal environment with consistent
ANDROID_HOME, ANDROID_SDK_ROOT, NDK_HOME, ANDROID_NDK_HOME, RUSTUP_HOME and
RUSTUP_TOOLCHAIN. Resolve actual tool paths against the approved inventory;
Rust/Cargo version commands only, no implicit update or install. Isolate
HOME, Android user home, CARGO_HOME, TMPDIR and XDG paths into bounded
scratch. Do not select or mutate shared Gradle/Cargo/npm caches in this
initial scope. Disallow network and credential inheritance, host agent
sockets, production data and unrelated /data trees; read-only system/tool
inputs with minimal exact visibility and no broad write roots. Explicit
read-only dependency mounts are a different task policy from #510 mutable
WRITE_ROOTS, not a weakening of that heavy profile. This contract does not
install the heavy data-v1/legacy profile.

### Proposed conservative initial limits (review before activation)

These limits are a design choice for the first pilot, not measured performance,
host quotas or approval of a larger workload. Enforce all simultaneously or
refuse. Existing stricter resource and maintenance-window checks still apply.

| Limit | Initial maximum/minimum |
| --- | --- |
| Concurrent light tasks | 1, no overlap with known heavy jobs or conflicting maintenance |
| Total wall time | 300 s including setup, execution and bounded stop |
| CPU | 25% of one CPU |
| Memory | 256 MiB cgroup max; swap 0 |
| Processes/threads | 32 tasks, no delegation or restart |
| Scratch | 64 MiB and 4096 inodes, private tmpfs, counted within memory budget |
| Durable evidence | 4 MiB total, at most 16 files, trusted writer; included in FS budget |
| Independent system reserve | 10 GB (10,000,000,000 bytes) after planned growth, including host logs |
| Data filesystem reserve | At least 6 GiB after planned growth |
| Free inode reserve | At least 200000 on each affected FS after planned growth; preserve any stricter applicable requirement |

Use actual enforceable cgroup limits, finite output capture and bounded
scratch, not just nice/ionice or an estimated filesystem budget. Account
for journal/log writes, evidence and directory metadata on the actual
physical devices; apply stricter existing consumer-specific requirements.
If host logging growth or any write path cannot be bounded, do not start.
Do not place arbitrary mutable files directly in an unlimited /data tree.
A future disk-backed scratch/cache task needs its own enforceable budget
and acceptance; the initial tmpfs scratch does not constitute migration
of worktrees or caches. Stop on observed capacity, PSI, memory/swap,
CPU/I/O or service-health deterioration according to reviewed numeric
preflight/stop policy; unknown measurements, unavailable policy, backup
conflict, active runner/job or unqualified consumer => refuse. The exact
health/pressure thresholds and observation latency must be reviewed against
current host evidence before execution; do not invent a PASS from idle
runner status. A local one-shot guard is not global heavy-session admission.

### Preflight, lifecycle and evidence

1. Bind exact task identifier, boot identity, operator approval, input SHA
   and argv, allowed paths, expected UUIDs from independently approved
   inventory, policy digest, planned bytes/inodes and deadline. Verify
   /data is the expected mounted ext4 block device, read-write on host,
   and all selected directories are canonical, nonsymlinked and on the
   correct physical device. Reject nested/unexpected mounts, ACL or owner
   changes, inaccessible observations and aliases. Verify actual root FS
   separately. Do this before creating any scratch or evidence path.
2. Check both filesystem capacities/inodes after projected growth, current
   consumers, backup window, runner state and resource/health policy.
   Use bounded low-priority observations; no production stress tests.
   Recheck immediately before start; no shared heavy authority needed for
   this narrow approved task, but never proceed on uncertainty.
3. Before executing the allowlisted operation, independently verify
   effective unprivileged identity, read-only SDK/Rustup and source
   visibility, actual mount namespace and resource limits, network and
   privilege isolation, exact task digest, no other writable paths beyond
   bounded scratch. No fallback to a bare shell if sandbox unavailable.
4. Recheck mount identity, resource/health limits and task deadline at
   bounded intervals and phase boundaries. On mismatch, timeout, lost
   visibility or unknown state stop only the owned task through its
   existing native execution boundary. Confirm its entire process tree
   exited and no writers remain. Never kill unrelated tasks or assume
   success from exit code alone. Refuse another task or cleanup while
   state is ambiguous; reboot does not prove a successful completion.
5. Record redacted task/input/policy digest, path/mount checks, resource
   limits and measurements, exact version/target or test outcome, exit
   type and confirmed quiescence. Bound output; on truncation label the
   receipt incomplete, not PASS. A protected operator stores and verifies
   the small manifest before cleanup. Preserve earlier evidence; minimum
   90-day evidence retention and active Issue/PR holds remain. Failure
   or unavailable evidence prevents acceptance; no automatic deletion.
6. Rollback ends the isolated invocation, retains all original SDK/Rustup
   files and selects the prior approved light environment only after
   rechecking its physical identity and resources. No global setting,
   symlink, bind-mount change, source removal, restart or hidden fallback.
   The 2D environment-only rollback is historical; persistent activation
   and operational rollback each require separate acceptance in #586.

### Acceptance and sequencing

- Historical evidence: 2C confirmed 87,254 regular-file reads and 106,210
  entries across both sources and copies, zero differences; 2D confirmed
  actual Rust/Cargo, ADB/AAPT/Clang paths and versions, ARM64 target and
  SDK/NDK metadata, exit 0. No full Android build or enforced light
  sandbox is proved. Retain the receipts, requalify current identity and
  integrity as appropriate before a future approved task; do not recopy.
- Source review of proposed bounded light policy; independently review
  numeric pressure/health gates, protected execution identity, limits
  and evidence ownership. Future negative fixtures must reject wrong or
  absent mount, wrong source/digest, attempted writes/updates/network,
  insufficient root/data space/inodes, exceeded byte/inode/time/process
  budget, heavy command, busy/unknown consumer and failed stop/evidence.
  Positive fixtures must prove the exact allowlisted operations, intact
  SDK/Rustup and cleanup of only the owned scratch. A real bounded pilot
  needs separate authorization and actual effective-policy evidence.
- #582 owns inventory and this ADR in existing #596; complete remaining
  cache/worktree/consumer inventory and review/CI before closing.
  #586 owns separately authorized operational light profile and selective
  migration of Gradle/Cargo/npm, then light worktrees/test environments;
  #585 owns evidence/backup policy; #584 owns protected deployment and
  systemd changes if ever approved. Runner relocation is a separate
  stage, no activation of offline runner. #583 owns release slots only.
  #506/#510 remains deferred operationally; #509 keeps integrated hosted
  build acceptance distinct. No new issue, PR, runner or controller
  needed for this planning decision.

2J changes documentation only. No installed policy, executor, test
session, mount, directory relocation, SDK/Rustup copy, heavy build,
service restart, CI dispatch, merge or source removal.

## Stage 2K — current inventory and migration acceptance plan (2026-12-04)

This is the planning receipt for #582, not an execution or deletion
allowlist. Raw private inventory and receipts are held by the operator
and referenced in #582. All observations are point-in-time. Do not copy
credentials, private file listings or host UUIDs into the public repo.

### Inventory and capacity

The named-root scan found 112 existing candidates across the Arena home
trees, selected cache/evidence and temporary roots, both runner installations
and the development disk. 111 non-symlink candidates have allocated-byte
measurements (du -x, blocks charged once within the pass); the remaining
symlink is recorded, not followed. The scan completed despite the SSH
response timeout; no second full walk for apparent size was performed.
These are not a complete file/ACL/extent manifest, content integrity
receipt, upper bound on copy size or permission to remove anything.
Recompute exact logical/allocated size, file/inode count, cross-root
hardlinks, sparse extents, xattrs/ACL and stable content manifest for the
approved subset immediately before any separately authorized copy. Unknown
or changed paths/metadata/consumers block that subset.

At observation: root available 12240322560 B (11.40 GiB), data available
43412230144 B (40.43 GiB), free inodes 2201142 and 3222355 respectively.
Root headroom beyond the independent 11 GiB floor is only about 410 MiB.
Both filesystems were mounted ext4 with the approved /data identity.
Existing development subtree occupied 5044703232 B including another
project's benchmark scratch; do not allocate, move or delete that scratch.

| Scope | Allocated bytes | Classification and proposed destination |
| --- | ---: | --- |
| SDK source | 3034660864 | Existing verified copy /data/development/android-sdk; do not recopy |
| Rustup source | 1994153984 | Existing verified copy /data/development/rustup; do not recopy |
| Gradle home | 1571946496 | Select only verified dependency/wrapper cache, /data/development/gradle |
| Cargo home | 262115328 | Select verified registry data, /data/development/cargo |
| npm home | 81281024 | Select content cache, /data/development/npm |
| Arena home candidates (including protected) | 690307072 | Inventory first; eligible development worktrees only /data/development/worktrees |
| Arena cache/evidence named candidates | 54226944 | Preserve; #585, /data/evidence/ai-chess-arena |
| Arena named var/tmp candidates | 98914304 | Classify reproducible test artifacts vs evidence; #318/#585 |
| Arena runner install | 715816960 | /data/ci/ai-chess-arena, separate approval |
| Admin Tools runner install | 722870272 | /data/ci/vps-admin-tools, separate approval |
| Python venv within Arena home count | 29323264 | Recreate from pinned verified inputs if needed; not a portable copy |

Gradle caches 1409875968 B, wrapper 158625792 B, daemon 2457600 B;
Cargo registry 261971968 B; npm _cacache 81207296 B. Gradle daemon/native/
locks, generated state, notification directories, logs and root-owned
entries are not automatically portable cache; gradle.properties and any
credential-bearing configuration remain separately protected. Cargo's
mutable registry index and cache DB/locks need a version-specific
consistency and quiescence check; do not copy live lock state or credentials.
npm logs/update metadata remain excluded from a content-cache transfer.
These homes are shared by the administrative account, not proved exclusive
to Arena. Use per-task GRADLE_USER_HOME, CARGO_HOME and NPM_CONFIG_CACHE
only after qualification; do not globally redirect or merge homes. Keep
GitHub cache #578/#579 independent. No Gradle/Cargo/npm invocation or
installation is authorized as a light task.

### Worktrees and test data

Observed 17 worktrees in the existing #596 common repository; expanded
Git inventory found 44 candidates (42 readable, two unqualified) with
10 distinct common directories. Seven readable candidates have modified
tracked or untracked entries. The counts include main checkout and
historical clones; clean status does not establish that commits are
pushed or ignored data disposable. Read-only status used no optional Git
index locks; did not inventory ignored contents file by file. Some
branches have multiple historical checkouts at different SHA, including
#506 and #463. Exact open heads #510/#526/#577/#579/#596 were matched to
their current source checkouts in the private inventory.

Production uses its separate active checkout; protect it, its database,
release paths, phone E2E current symlink and shared Git parent. Protect
the old rollback checkout, all local changes, untracked data, unknown
repositories and historical evidence, even if an Issue is closed.
Seven dirty/untracked and two unqualified candidates remain HOLD for
relocation/reconstruction until separately classified. No assumption that
all 690307072 B are movable. The shared repository administrative data
and linked worktree references must be inventoried as a graph, including
branch/HEAD, submodules, ignored state, local-only refs and object
reachability, locks and consumers. Preserve exact local changes and
untracked inputs in a private verified backup before any move; never
stash/reset/prune to make a tree appear clean. Prefer a separately
authorized fresh lightweight checkout of a proven remote SHA for
clean reconstructible tasks; a new worktree remains linked to its old
common directory unless separately relocated. For existing linked
worktree moves use supported Git worktree operations and repair/verify
both directions with all dependent worktrees quiescent; do not simply
copy .git pointers or move the common directory. Keep source backup,
verify status/HEAD/refs and rollback mapping. No heavy checkout, build,
or write to main. Python virtualenvs have absolute paths: do not copy
blindly or install dependencies in light execution. Recreate only in
separately approved bounded preparation from pinned local/offline inputs.

Named /tmp pytest roots include Arena runner, debian and another service;
tmpfs is not root-disk reclaim and another service's files are excluded.
The 2H admission fixtures and exact-HEAD logs remain protected;
do not clear /var/tmp/arena-adm-* merely because they are old. Existing
Visual Preview store/benchmark, Agent Browser archives, production,
models, backup and other service data are outside this migration.
Classify each remaining test root and receipt separately; do not treat
named directories as proof of exclusivity or permission to delete.

### Runner boundary

Arena's registered runner is online/idle but Listener and service are
active and use the installation. UID:GID 975:966, install 0700,
separate service home /home/runner/service (not included in measured
install size). Admin Tools runner offline, UID:GID 974:965, install
0700 and home inside install. Both have _work, _diag, bin, externals,
private .runner/.credentials/.credentials_rsaparams. Admin Tools has
additional shell/history and reviewed-CI registry; inspect metadata
only, no secret export. Existing service references and credentials
must be preserved and kept private. The additional separate Arena service home was measured at 1175552 B
(0700, UID:GID 975:966, .rustup and .cache); it is not included in the
installation measurement. Arena _work/_diag 4096/344064 B, Admin Tools
_work/_diag 4612096/2764800 B are already included in their install
totals. The home requires separate content and consumer qualification;
do not move account homes by inference. Offline does not imply
decommissioned. No activation of offline runner or runner-policy change.
Before any approved move review actual configured work folder, service
unit/drop-ins, PATH/env, authentication, installed version, jobs and
all references; stop active runner only in an authorized no-job window,
capture protected backup and manifests, verify UID/GID/mode/ACL/xattrs,
mount dependency and rollback, preserve registration. Revalidate exact
status and paths without triggering a job. Rollback stop the relocated
runner in authorized window, restore original unit/path mapping and
original tree, verify original registration; offline runner stays
offline. Never run two listeners for one registration or copy tokens
into GitHub, receipts, chat or a public path. No runner move in 2K.

### Planning envelope and phased execution

Maintain #581's 5/11/8/4/3/19 GiB planning split. Within development
11 GiB: existing SDK/Rustup approximately 4.7 GiB, Gradle envelope
2.5 GiB, Cargo 0.5 GiB, npm 0.25 GiB, eligible worktrees 1 GiB,
bounded local runtime/fixture preparation 0.5 GiB, leaving roughly
1.55 GiB planning headroom. Account for other occupants of /data
separately, never claim category budgets are enforceable quotas.
Within test/CI 8 GiB: reserve up to 1.5 GiB for each runner install
(including required extra approved paths only if they fit), up to 2 GiB
for eligible test fixtures and 3 GiB unallocated; no heavy builds.
Evidence/backup category 4 GiB includes existing occupants, not an
extra entitlement; proposed 0.25 GiB initial Arena evidence allocation
subject to #585 review and measured existing data, min 90 days retention.
All numbers are provisional, not verified per-copy upper bounds.
Three dependency homes total 1915342848 B (1.78 GiB); both runner
installs total 1438687232 B (1.34 GiB). No guaranteed reclaimed bytes
until verified source removal; keep both copies during transition.

Each row below is a separate owner-approved operation in existing #586
with #582 inventory/contract review. Before allocation bind approved
source/destination UUID/device, planned logical/allocated bytes, inode
count and headroom (including temporary/backup/manifest space), verify
allowlisted paths, no links escaping/overmount, all relevant consumers
and a backup-safe window. For #586, preserve at least 10 GB
(10,000,000,000 bytes) on root after planned growth and all other applicable
reserves. Stop on unknown measurements, capacity/pressure breach or
unexpected mutation; keep partial copy quarantined, no fallback.

| Order | Forward scope and verification | Rollback before source deletion |
| --- | --- | --- |
| 1 | Review bounded light SDK/Rustup contract; use existing 2C/2D copies, requalify integrity as needed | End task, retain old paths; no persistent switch until approved |
| 2 | Gradle dependency/wrapper subset only; compare stable SHA-256 and exact layout/version metadata; do not run build | Select original approved Gradle path; keep original cache, no daemon migration |
| 3 | Cargo registry and npm content cache separately; validate manifests, registry checksums/npm integrity; no package scripts | Select original Cargo/npm paths; keep cache/config sources |
| 4 | Eligible worktree/test inputs and venv preparation; preserve local state, common-dir graph, verify exact SHA and read-only bounded fixtures | Restore verified original checkout and pointers; retain backups, no reset/prune |
| 5 | Redacted private evidence, #585; verify manifest and readback, retention/holds and ownership | Continue using original evidence, preserve both copies until independently verified |
| 6 | Arena runner and Admin Tools runner separately; approved stopped/idle boundary and registration proof | Revert unit/path only with separate stop/start approval; offline remains offline |
| 7 | Final acceptance and selective source retirement; independent complete writer/consumer check, verified destination and recoverable rollback | Source retirement only after separate permission; restore from verified backup if approved |

For file moves use private destination staging on correct mounted device,
exclusive destination path, preserve needed ownership/modes/timestamps/
links/ACL/xattrs and sparse data, no deletion/overwrite of sources or
unrelated paths, verify independent manifests and stable source before
atomic publish of the approved destination. Do not assume a copied cache
can be used offline or that a byte-identical venv/runner can be relocated
without path dependencies. For mutable/credential-bearing data choose
explicit protected backup or requalification, never publish raw logs.
Rollback in reverse dependency order for affected consumers, not a bulk
move back: stop own writer, select prior verified profile/path and
recheck device/resources; preserve sources and proof until acceptance.
Separate authorization for final cleanup; no unique data removal.

### Light limits review

Current host has 2 CPUs, cgroup v2 controllers cpu/memory/io/pids,
~3.74 GiB total RAM; observed available RAM ~2.87 GiB and free swap
~2.67 GiB before inventory. 2D historical pre/post snapshots show
CPU some avg10 12.55% before/0.79% after and I/O full avg10 0.18%
before/19.95% after; roughly 38 seconds between pre/post receipts,
not measured process runtime. No peak RSS, cgroup enforcement, scratch
high-water mark, bounded log rate, stop latency or network isolation was
measured. Current named-root scan also temporarily raised I/O full avg60
above 35%; do not classify full-tree scans as light tasks. A timeout is
not proof of stop/quiescence. Read-only cgroup availability is not proof
that a particular executor can enforce its limits.

Keep the conservative 2J pilot maxima (one task, 300 s, 25% of one
CPU, 256 MiB, swap 0, 32 tasks, 64 MiB/4096-inode private scratch,
4 MiB/16 evidence files) as provisional. Do not claim compatibility
for every tool or test. If even one allowed command cannot fit, refuse
and review, never silently enlarge limits or run outside the sandbox.
As proposed initial health gates reuse the stricter observed source
policy thresholds from #510 without invoking its launcher/authority:
at least 2 CPUs, available RAM >=2560 MiB, free swap >=2 GiB,
load1 <=1.0, PSI avg10 <=1.0% for CPU some, memory some/full and
I/O some/full; fresh explicit backup clearance (<=5 minutes old,
covers the whole task plus stop), no conflicting consumer and
production health verified. These are policy proposals, not a measured
safe envelope. 2D would not meet all of these conditions; do not rerun
or retroactively label it sandbox acceptance. At initial 2K sample
CPU some 0.90%, memory 0%, I/O full 0.01%, load1 0.06; subsequent
pressure spikes would deny new execution. Use multiple stable
preflight samples and conservative bounded poll/stop plan (proposed
5 s observations, 270 s setup/execution plus 30 s stop within total
300 s); immediate refusal/stop on any breach, unknown observation,
mount/identity change or service-health degradation. Independently
review actual cgroup/resource, I/O and bounded journal/output policy,
no-sudo identity and quiescence before first live pilot. No active
executor or policy is created by 2K.

Full logical-size/metadata manifests, exact approved subset ownership
and actual enforceable pilot limits remain operational preconditions,
not defects waived by inventory completion. Source review and CI of
#596 remain separate; no close of #582/#586 or admission #506.

## Stage 2L — release-layout coverage and handoff review (2026-12-04)

This supplements #582's original release-layout scope, using existing 2K
inventory and targeted read-only metadata, not another recursive scan.
The current production checkout, service configuration and open SQLite
file were identified in the private operator receipt. The active checkout
is pinned at 755cfbdf7cfa562b6eee42a8b3bfaadb417910c4; the recovered
af23d648fbe10ed40815e95c76ae6361235796a9 is protected historical code,
not an accepted rollback pair. The 2b9e38a12fbba1ab641c3a6027a9eb53822750ec
checkout hosts common Git administration for the linked trees, not a
disposable release. Preserve all three and the inactive phone-test
checkout/selector. Do not equate any current directory name or Git HEAD
with an immutable release manifest, deployed runtime fingerprint or
verified database compatibility. No database contents were accessed.
The proposed release root, selectors and private backup root below
were absent at observation; no resources were created.

### Proposed whole-project layout (not a deployment)

| Role | Contract | Owner |
| --- | --- | --- |
| Immutable release | /opt/ai-chess-arena/releases/<full commit SHA>; protected runtime-readable code, pinned dependency/runtime fingerprint | #583/#584 |
| Active/rollback selectors | /opt/ai-chess-arena/current and previous; only exact qualified in-root releases, atomic validated changes, no implicit fallback | #584 |
| Configuration/secrets | /etc/ai-chess-arena; protected root-owned configuration and secret references, modular units, preserve existing effective policy | #584 |
| Durable data | /var/lib/ai-chess-arena; existing active SQLite name and physical path unchanged, runtime-specific write rights | #585 |
| Backup | /var/backups/ai-chess-arena; proposed private root, separate from code and active DB, optional separately approved storage placement | #585 |
| Logs/evidence | journald by default, bounded protected evidence/archives; separate retention, 90-day minimum for applicable test receipts and active holds | #585/#507 |
| Development/test | selected /data/development, /data/ci and protected evidence paths from 2K; nonselected resources remain at existing locations | #586 |

These are target contracts, not actual configured paths except where already
established. Do not migrate production, database, secret storage, models,
Visual Preview, Agent Browser or runner policy under a light task approval.
Runtime write access must not extend to release code or selectors. A release
manifest must bind full source SHA, source/tree and materialized-file
inventory with hashes/types/ownership/modes/links, pinned runtime and
dependency identity, configuration schema/fingerprint (never secret values),
compatible database schema/backup receipt, and origin verification.
Publication requires verified manifest, exact path containment and
independent qualification of active consumers. Use protected staging,
same-filesystem atomic publication and validated selector transition; a
cross-filesystem move is not atomic. No change of live selectors in 2L.
Unknown materialized trees are protected/held, not guessed to be free slots.

#583 retains default three and hard maximum five materialized releases,
including staging and pinned releases. Reserve before materialization,
serialize slot decisions, preserve current/previous/rollback, live writers
and unknown data, account for bytes/inodes and independent 11 GiB root
reserve, default to dry-run and fail closed. No cleanup or slot admission
implementation in this ADR, no dependency on the withdrawn Admin Tools
broker, no authorization for heavy local workloads.

For a future production change, #585 requires SQLite online backup into
a private non-code directory, unique name
`arena-issue-<number>-<full source release SHA>-<YYYYMMDDTHHMMSSZ>.sqlite3`,
SHA-256, integrity_check and isolated restore test. Manifest binds issue,
source and destination full SHA, UTC, backup identity, checksum,
integrity/restore outcome and compatible code/DB pair. The active DB keeps
its name arena.sqlite3 and existing path; do not overwrite or migrate
it in development work. No validated rollback pair for recovered
af23d64 is established by these receipts; do not promote it to previous
or start it against the current DB. Historical backups do not establish
a current compatible pair. A second disk on the same host is not
independent offsite protection. #584/#585 own implementation and receipt;
production rollback requires separate owner approval.

### Review disposition and transfer boundary

- 2K's 111/112 allocated-size observations (one recorded symlink) and
  42/44 readable Git candidates are adequate for a selective planning
  map with explicit exclusions, not an exhaustive filesystem manifest.
  Seven dirty/untracked candidates and two unqualified root-owned Git
  candidates stay HOLD. All ignored/local-only data and shared consumers
  require subset-specific qualification before relocation. No assumption
  that root-owned historical directories may be moved or removed. The
  protected production, historical and common-repository roles above
  supersede any informal "old rollback checkout" wording in 2K.
- Budget arithmetic: 5+11+8+4+3+19 = 50 GiB nominal disk allocation;
  development proposal 9.45 GiB plus 1.55 GiB planning headroom, CI
  proposal 5 GiB plus 3 GiB headroom. Actual ext4 usable space is smaller
  than nominal, current other occupants are charged independently, no
  guaranteed reclaim or quota. Keep the 11 GiB independent root and
  all stricter applicable consumer reserves; no allocation if capacity,
  inode, planned-growth or log/scratch budget is unknown.
- Existing host cgroup availability and the 2D pilot only support a
  conservative initial light-policy proposal. The existing Visual
  Preview audit policy uses the same RAM/CPU/task maxima, but its
  separate identity, workload and proof are not transferable. It has
  its own stricter inode reserve; never replace it with a light-task
  minimum. The 2J/2K 256 MiB/25% CPU/32 tasks, 300 s total (270+30),
  64 MiB/4096-inode tmpfs and 4 MiB/16-file evidence bounds remain
  proposed. Require measured per-command peaks, effective controls,
  finite output/log and I/O budget, reviewed health/PSI thresholds,
  protected no-sudo identity, mount/namespace proof and verified stop
  before live acceptance. No proof of a 5 s actual observation cadence
  or 30 s guaranteed stop; unknown or failed stop means HOLD, not release.
  No light task may run a heavy command or inherit global authority.
- #586 may prepare its own reviewed source-only light-task contract and
  exact migration subset receipts after explicit approval, independent
  of dormant heavy #506. First qualify a bounded read-only SDK/Rustup
  pilot using existing copies; no recopy. Subsequent dependency/cache,
  Git/test, evidence and runner operations require their own owner GO
  and current consumer/integrity/capacity checks. #583–#585 remain
  responsible for release lifecycle, deployment and data safeguards.
  No implementation, activation, merge, deletion, or heavy build
  follows merely from this documentation review.
- #582 remains open until exact-HEAD documentation CI and separate
  authorized merge/review disposition. A planning handoff is not
  closure, CI PASS, full inventory of all filesystem contents or
  operational acceptance of #586. #510 remains dormant and will need
  synchronization/review if ever resumed.

## #583 stage 1 — bounded release inventory and dry-run

See docs/deployment/release-retention-contract.md and
tools/release_retention.py. Stage 1 observes actual directory metadata
and bounded manifest commitments without following release/selector
symlinks or recursively scanning content. It does not authenticate
manifest/consumer claims, reserve slots, authorize deletion or implement
selector changes. Retention target 3, hard limit 5 including staging and
pinned; unknown or incomplete inventory fails closed. #584/#585 retain
their responsibilities. No operational change.

## #583 stage 2 — protected reservation

See tools/release_slots.py and docs/deployment/release-retention-contract.md.
Preprovisioned pinned lock and append-only bounded ledger, shared
flock, exact mount/boot/device/UUID checks and descriptor-based actual
capacity preflight. Count staged and outstanding slots without double
counting; preserve independent 11 GiB root reserve and inode floors.
Durable append/fsync/readback tested on isolated fixtures; no
materialization or cleanup authority, no provisioning, no deployment.
Trusted qualification, real recovery and writer enforcement remain gates.

## #583 stage 3 — qualified lifecycle and retention revalidation

See tools/release_lifecycle.py and docs/deployment/release-retention-contract.md.
Versioned append-only v2 reservations/staging/publication/cancellation/
retirement observations, actual bounded tree verification against
independent manifest pins, exact dry-run hash and revalidation under
shared lock. Recovery classifies ambiguity without automatic adoption
or clearing; no real release deletion or materialization API. Existing
v1 tests preserved; no automatic migration. Actual #584/#585
consumer/backup proof, independent head and deployment remain gates.

## Stage 3A — source-only light SDK/Rustup contract (#586)

After #582 / PR #596 merged, this first independent implementation step
defines a pure review model in tools/light_development_contract.py.
The only operation IDs are rust-version, cargo-version, rust-target,
adb-version, aapt-version and clang-version. Paths and argv are fixed to
the 2D toolchain versions; use direct Rust binaries, resolved clang-18,
no rustup proxy, shell, install, adb server/device commands or builds.
The exact Android ARM64 target-libdir is specified; target library
existence/content still requires independent qualification. Additional
SDK package metadata reads and reviewed small test fixtures can be
specified in later explicitly reviewed scopes, not arbitrary commands.
No live profile file, daemon, executor, systemd unit or CLI is installed.

A plan binds exact source SHA, policy and inventory digests, task ID,
operation, binary digest, fixed argv and an explicit minimal environment
with scratch-only HOME/CARGO_HOME/TMPDIR/XDG/Android user home. These are
descriptions, not commands authorized to execute. The host review model
compares independently supplied boot, root/data mount identity (UUID,
device, mount ID, ext4, fs root, RW host), exact canonical SDK/Rustup and
binary identities (device/inode/mode/UID/GID/ACL digest and executable
hash); unknown aliases, stale observations or unqualified inputs fail.
Do not publish actual host identity or private receipts in the repository.
The trusted observer and protected pin provenance are deliberately absent;
matching caller-provided facts do not authenticate anything.

Preflight requires 10 GB (10,000,000,000 bytes) on root and 6 GiB on data
*after* declared growth, at least 200000 free inodes and any separately
pinned stricter floors, an explicit nonzero root log/metadata allowance,
and at least 4 MiB/16 inodes for evidence on data. These are checks on
planned allocation, not quotas or proof of a bounded writer. Require backup clearance covering
300 s, fresh observation within 5 s, reviewed health and no conflicting
consumers. Numeric source proposal retains 2J/2K (2 CPUs, 2560 MiB RAM,
2 GiB free swap, load1 <=1, PSI avg10 <=1%); multiple stable host samples
and enforceable monitoring are still required before live use.

Separate review functions check declared effective sandbox and completion
facts: exact pinned unprivileged UID/GID, no sudo/capability/delegation,
read-only toolchains, hidden unrelated paths/host sockets, no network,
exclusive one-task boundary, CPU <=25% one core, memory <=256 MiB,
swap 0, tasks <=32, scratch <=64 MiB/4096 inodes within memory,
300 s total (<=270+<=30), bounded I/O/output. Ambiguous stop, changed
boot, missed poll, truncated output, failed operation, missing intact
inputs or lack of evidence verification before cleanup => HOLD. Receipt max
4 MiB/16 files, min 90-day retention; active Issue holds remain.
These fact models are intentionally not a state machine, enforcement,
authentication, observation, durable HOLD or release authority.
Every result, even a successful fixture, has execution_authorized=False.
The expected UID/GID in fixtures are fabricated, not accounts to create.

Before any actual pilot, independently qualify protected policy and
observer, mount/namespace/cgroup enforcement and exact complete input
closure (including dynamic libraries, loader, target libraries and
parent ACL/path ancestry), measured I/O/log/metadata budgets, output
content validator and reliable monotonic lifecycle with bounded stop,
quiescence, durable HOLD and protected receipts. Source model accepts
typed synthetic evidence for review only; it cannot prove the evidence
is truthful or that these independent checks occurred in order. Retain
2C/2D receipts, no recopy; requalify only selected inputs as needed.
#583 controls release slots; #584 owns future unit/deployment policy;
#585 owns durable backup/evidence storage. None is superseded or closed
by this source step. No global heavy admission/controller. No actual
task, mount, account, profile, service, receipt cleanup or data migration
in 3A. Source tests are isolated pure fixtures, not a physical Worker test.

## Stage 3B — protected pins, observer and exact input/output evidence (#586)

Independent review of 3A (c6d19cf) confirms the six fixed operations and
non-authorizing review type are useful, but matching caller-supplied facts,
a single executable hash and the output_verified flag cannot establish
provenance, dependency closure or output content. 3A's 139 tests and its
source model are retained byte-for-byte. The additive
tools/light_development_evidence.py implements a pure typed-data contract;
it cannot collect a file, inspect a kernel, execute a command or grant
authority. No live pin or receipt is issued by this stage.

### Signature and trust boundary

Owner-signed Ed25519 pins bind the exact source SHA and operation,
canonical plan, policy digest (including expected host/resource facts,
declared dependency graph, output digest, observer key/code digest and
UID/GID, invocation ID and bounded validity), canonical input inventory
digest and a fresh per-attempt challenge. Owner and observer keys must
differ; the observer identity and primary group must differ from the
task's pinned executor identity and group. Separate signature domains
prevent substitution of an observation for owner approval. The observer
signs the complete pin digest, challenge, invocation, its code digest and
identity, preflight/sandbox/completion facts, both input inventories and
dependency graphs, monotonic chronology and exact captured stdout/stderr.

The verifier must receive the owner public key, expected challenge, boot
ID, invocation ID and current boot-relative time from an independently
protected context, never from a submitted payload. Signature success
proves possession of the respective signing key relative to that anchor,
not the truth of kernel observations or isolation of that key. The
protected observer flag and complete-closure flag are signed claims,
not measured facts in 3B. No key loading/provisioning, trusted collector,
wire decoder or durable replay store is implemented. Repeated pure review
is possible and is explicitly not acceptance or release. A future
protected authority must bind fresh one-use challenges and invocations
to durable state, reject replays across restarts, protect key provenance
and separate observer from the task. Fixture keys and identities are
fabricated and must never be installed. Existing cryptography dependency
is used; no additional package or service required by this source change.

### Exact selected inputs and outputs

Each operation requires a canonical ordered, unique inventory including
the SDK/Rustup roots, exact executable, parent directories, the pinned
ELF loader and all declared libraries; target operation also includes
the exact Android ARM64 target library directory and at least a pinned
libstd rlib. Every entry binds canonical path, physical mount and device,
inode, owner, mode, ACL digest and (for regular files) size, single link
and SHA-256. No unexpected path, alias, duplicate inode or hardlink,
unlisted parent, device crossing, changed entry, missing target library
or unreachable declared dependency is accepted. A canonical dependency
graph must reach every declared loader/library from the executable;
before/after inventories and graphs must equal protected pins exactly.
These checks validate the *declared* closure. They do not discover ELF
DT_NEEDED, RPATH/RUNPATH, interpreter aliases, dynamically loaded files,
loader configuration or the real complete target library set. Real
canonical alias/ancestry qualification and independent resolution of
the full transitive runtime/target closure, protected against concurrent
mutation, remain mandatory before a pilot. Unknown aliases are denied;
do not weaken this rule to fit existing symlinks.

For each of rust-version, cargo-version, rust-target, adb-version,
aapt-version and clang-version the verifier requires bounded printable
ASCII stdout with exact newline/field structure and reference values
from 2D; stderr must be empty and output must match the owner-pinned
SHA-256. Rust target requires the exact pinned aarch64-linux-android
libdir, not merely a plausible path. ADB kernel release is format-checked
and exact-hash pinned. Versions/build fingerprints are pinned to 2D;
changes require a new qualified reference, not permissive regexes.
A correct-looking output does not replace binary/input verification.
2D's historical combined log provides reference content, not proof of
separate live stdout/stderr or exact bytes; future qualified capture
must confirm stream boundaries and content without relaxation.

New conservative source-model bounds (not observed host limits):
256 manifest entries, 1024 declared edges, 512 MiB logical regular-file
closure, 4096 bytes stdout, 512 KiB canonical pins, 2 MiB canonical
observation, 256 poll timestamps. These are maximum accepted review
shapes, not authorization to read/hash 512 MiB during a light task.
Real input qualification must use its own approved bounded maintenance
step and assess whether these proposals fit. The actual signed payloads
plus signatures must fit the declared evidence byte budget and 4 MiB
overall cap; the protected writer must account for complete receipt,
file count and filesystem overhead separately. No wire-input allocation
guarantee is claimed: a future bounded decoder must validate before
constructing typed objects, reject duplicate/unknown fields and oversized
raw inputs. No plaintext secrets or real host-specific pins in Git.

### Observer chronology and remaining gates

Signed chronology is boot-relative and ordered: fresh preflight,
sandbox, start, finish, stop, evidence verification, cleanup. Actual
start must still fall within the 5 s freshness interval and backup
clearance must cover the whole worst-case window. Timestamp gaps must
be positive and at most 5 s until confirmed stop, and durations must
fit both the 300/270/30 s proposal and any stricter effective sandbox
time budgets. Receipt must have intact controls, verified outputs,
quiescence, unchanged inputs and evidence before cleanup, with 90-day
retention. Mismatch, bad signature, stale or incomplete evidence,
invalid output or timing => HOLD. These are checks on signed supplied
timestamps, not a real watchdog, checkpoint health measurement or proof
of PID/cgroup identity, stop, persistence or cleanup. Next source stage
must bind the actual process/namespace/cgroup observation contract,
checkpoint measurements, protected pin reader/issuer, one-use lifecycle
and durable HOLD/evidence interface before any separately approved live
executor. #584/#585 own their independent deployment and durable-data
contracts; no duplicate heavy admission authority. Even a completely
valid signed review has execution_authorized=False.

No actual SDK/Rustup probe, key creation on host, file-content hash of
toolchain, new copy, account, mount, service, CI dispatch, merge or
activation in 3B. All new tests use fabricated Ed25519 keys and synthetic
inputs, not real secrets or live outputs. The historical 2C/2D evidence
remains preserved; no full-tree verification repeated.

## Stage 3C — observer lifecycle and durable HOLD contract (#586)

Additive source-only model in tools/light_development_lifecycle.py.
The 3A/3B modules and their 286 tests are preserved byte-for-byte.
3C fixes the integration boundary left by 3B: a final signed observation
alone cannot reserve an attempt, establish continuity of the observed
process, prove intermediate health, or prevent replay. The model accepts
typed synthetic inputs, returns immutable CAS proposals, and checks
signed storage receipts. It neither performs nor authorizes any launch,
stop, release, write, archive, timer, mount, signal or key operation.

### Reservation, trust and replay

Before reservation, validate the original owner-signed 3B pins and a
separate owner-signed lifecycle policy in their distinct signature
domains. Policy binds the exact pin digest, protected store identity and
storage public key, independently known host namespace identities, exact
proposed invocation-specific cgroup path, and finite per-task I/O,
logical scratch-write, root-log and output byte budgets. Owner,
observer and storage signing keys must be distinct. Trusted context
must independently supply those keys, boot ID, challenge, invocation
ID, current boot-relative time and a current journal anchor
(store UUID, revision, digest); never obtain these from task payloads.
The proposed cgroup path ends in the invocation UUID. This is a new
source contract for the light profile, not an installed unit path.
Actual manager/namespace mapping remains to be qualified.

The journal has one active attempt, monotonic revision, previous
journal digest, a completion digest and durable tombstones for both
challenge and invocation ID. Reservation consumes both identifiers
in the same proposed transition that occupies the slot; either reused
identifier, active attempt, uncertain anchor or exhausted tombstone
capacity blocks reservation. The attempt digest also binds old journal
head, new revision, reservation time, boot and both signed policies.
There is no reset, rotation or tombstone eviction API. Proposed source
bounds: 4096 used identifiers, 128 signed events per attempt and a
2 MiB canonical journal. These are review-shape bounds, not operational
storage quotas. A full history/compaction policy requires separate
acceptance without loss of anti-replay guarantees.

### Lifecycle and exact observed identity

Ordered successful transitions: RESERVED, PREFLIGHT, SANDBOX, RUNNING,
STOPPING, QUIESCENT, SEALED, COMPLETE. Checkpoints are allowed during
RUNNING and STOPPING. Each event binds the attempt, next sequence,
previous signed-body digest, strict monotonic time and pinned observer
code/UID/GID, with a separate observer signature domain. Unexpected
fields or transition, missing sequence, stale or substituted event
proposes HOLD on the independently anchored active attempt. If that
anchor is not trustworthy, return no candidate and freeze instead of
writing a potentially incorrect HOLD.

At SANDBOX bind the exact cgroup2 path, device, mount ID and inode,
and namespace identities for PID, mount, network, user and cgroup.
PID/mount/network namespace identities must differ from the
independently pinned host ones; user/cgroup identities may match host
but cannot change after binding. START binds host PID, start ticks,
protected opaque pidfd identity token, executable path/device/inode/
hash and exact executor UID/GID to that boundary. A reused PID is not
the same process. Checkpoints carry the complete declared cgroup task
membership and match pids.current, each host TID/TGID/start ticks,
boundary digest and credentials. This deliberately narrow initial
proposal admits only threads of the pinned leader, no child process
or new TGID. A live command needing another TGID must be refused and
reviewed rather than silently widening the policy. Before start the
declared task set is empty. RUNNING requires the original leader; in
STOPPING the retained original handle is used even when the leader
has gone. Namespace or cgroup substitution, extra/escaped member or
unavailable observation is not acceptance. These identities are
signed declared observations, not actual procfs/pidfd or cgroup reads.
Independent real kernel membership, actual exec identity, handle
retention and prevention of concurrent mutation remain future gates.

### Checkpoints, time and bounded stop

Every observation sample repeats the 3A host and effective sandbox
checks (mount and input identity, bytes/inodes after growth, CPU/RAM/
swap/PSI, consumer and service health, isolation and limits).
This conservative proposal requires refreshed backup clearance
covering 300 s from each sample, not just the remaining task time.
The sandbox control digest must stay unchanged after binding.
Check observed current/peak memory, zero swap, tasks, private scratch
bytes/inodes, cumulative CPU/read/logical scratch-write/log/output
counters against the effective limits and separately owner-pinned
budgets. Cumulative counters may not decrease; task cgroup physical
block writes must stay zero. Host journal/receipt writes are outside
the task and need independent protected budgets. The example test
I/O values are fabricated and do not establish feasible real limits.
CPU quota is a verified effective-control claim, not inferred from
average CPU consumption. Actual counter sources and accounting
(including logical read/write versus cgroup block I/O) must be
qualified independently; signed flags cannot substitute for them.

Keep the 5 s observation ceiling even during STOPPING: phase markers
do not replace explicit polls. Check the original 300/270/30 s bounds
and any tighter effective sandbox deadlines, measured from reservation
as appropriate, plus pin expiry. An independent deadline-review
interface can propose HOLD on missing checkpoints, expired pins,
clock/boot mismatch or deadline breach even without an observer event.
It has no live timer or ability to terminate tasks. An eventual
executor must stop only its own pinned boundary on uncertainty.
STOPPED requires retained original pidfd-exit evidence, same cgroup
identity, populated=false, complete empty membership, no writers,
complete visibility and successful exit status. Nonzero exit,
ambiguous or unconfirmed stop => HOLD, not release or cleanup.

### Durable transition and receipt contract

The state machine returns a candidate and the exact previous anchor;
a candidate is NOT persisted. Storage must atomically compare the
prior revision/digest, durably write and read back the candidate and
its referenced signed event archive, then advance an independently
protected anti-rollback anchor. Separate storage signature binds
store, old/new revisions and digests, CAS success, file/directory
fsync, independent readback, anchor advancement and archive subject
digest/readback. The confirmation routine only verifies these signed
claims against the independently supplied current anchor. No storage
or actual fsync is implemented. Failed/unknown CAS or confirmation
means freeze: do not use the proposed candidate, retry blindly,
launch, release or assume that either state is durable. An actual
storage adapter must specify atomic crash recovery across the journal,
archive and protected anchor, independently trusted latest-head lookup
and the identity of its protected signer.

QUIESCENT is not permission to clean up. Before cleanup, SEALED
requires a separately storage-signed manifest digest bound to the
attempt and exact stopped prefix, verified readback/fsync claim,
4 MiB/16-file cap and minimum 90-day retention. The seal's declared
size must cover the signed prefix. CLEANED requires the actual final
3B signed observation as input to review_signed, matches its original
preflight/sandbox digests, exact phase timestamps and explicit poll
list, pinned output byte count and previously sealed prefix. The
combined signed payload lower bound, including final observation,
must fit the declared evidence allocation and overall cap. Full
manifest content, actual archive overhead, files and retention/holds
must still be checked by the protected writer in #585. Completion
proposes clearing the active slot and preserving replay tombstones
only after successful complete review; a separate matching durable
receipt and protected readback remain necessary. None of these
results grants actual execution or release authority.

HOLD is sticky: retain the original phase, process/boundary identity,
attempt, replay tombstones, previous accepted prefix and reason.
A failed/missing/invalid observation or restart with any active attempt
proposes HOLD rather than inferring quiescence. A latched HOLD cannot
resume, clear itself or reserve another attempt in this model.
Recovery with unknown or rolled-back anchor has no writable candidate.
Manual reconciliation/authorized release after independent terminal
proof, persistent storage implementation, boot/key rotation and
trusted readback are deliberately absent. No global heavyweight
admission or additional live controller is created.

3C is pure contract review. Real observer, protected policy/anchor
readers, bounded wire decoder, actual namespace/pidfd/cgroup and
dependency qualification, durable replay/HOLD and evidence adapter,
independent timer and measured limits must be implemented and
reviewed in subsequent stages before any separately approved live
pilot. #584/#585 keep deployment and durable-data ownership;
#506 remains operational NO-GO. No real process, service, key,
configuration, migration, toolchain copy, CI dispatch or merge here.

## Stage 3D — protected persistence and crash-recovery contract (#586)

Independent review of 3C: the signed CAS receipt binds journal revisions
and an archive subject digest, but not the exact durable archive bytes;
an independently current anchor is an assumption, and the receipt flags
do not establish the order of writes or distinguish a crash before/after
anchor advancement. A stale signed journal and receipt remain valid
signatures. The public Proposal type is constructible, so a storage
adapter must never treat an arbitrary submitted Proposal as authorization.
The additive pure model tools/light_development_persistence.py preserves
all 3A–3C modules and 462 tests. It reviews a separately authenticated
two-phase anchor protocol and synthetic crash snapshots, not a disk
backend, trusted anchor service, key provisioner or live executor.

### Protected storage and authority boundary

Proposed, not created, private store root:
 /data/evidence/ai-chess-arena/light-development (mode 0700, independently
pinned owner/group, directory inode, ACL digest and canonical realpath,
exact ext4 /data UUID/device/mount ID, no alias or fallback).
No actual host identities or credentials in repository fixtures.
The eventual #585 storage implementation must independently establish
protection of the whole path ancestry, file types, ACL and absence of
task/executor access, exclusive writer, bounded bytes and inodes, complete
visibility of staging, durable immutable generation objects and their
referenced archive. Signed observations in 3D declare these facts; they
are not filesystem or ACL measurements. Unknown protection fails closed.
Changed mount identity, even after reboot, requires separately authorized
requalification, never initialization of an empty replacement store.

Add a fourth distinct key (anchor/transition authority), separate from
owner, observer and storage signer; the anchored protection digest binds
the entire keyset and exact expected store identity. No implicit rotation
or recovery by changing those pins. The anchor authority must independently
recompute the exact 3C transition using the authenticated original inputs,
owner/observer signatures, lifecycle policy and matching keyset before
signing the intent, not simply sign a client-generated Proposal. The 3D
structural cross-check also preserves all used IDs, prevents clearing HOLD
or premature completion, and checks prior revision, digest and legal
phase/sequence. It does not duplicate the full 3C validation. No real
transition reviewer or signer is implemented.

The independent anti-rollback head contains store UUID, strictly
increasing serial, committed journal revision/digest, exact committed
archive SHA-256 and length, previous committed intent digest, pending
intent digest (or zero) and protection digest. Serial advances twice per
journal revision (begin and commit). Trust must independently supply the
latest serial/digest, keyset and expected store, fresh read challenge,
boot-relative time and protected writer epoch. Anchor witness and
storage readback have separate signature domains and the same fresh
challenge, boot and head digest. A signed historical head is not freshness.
The anchor must exist outside the data disk's restore/rollback domain;
a file, backup or second partition restored with the VPS is insufficient.
No actual independent durable authority is selected or installed here.
A lost or unavailable independently current anchor freezes all work.
If both local storage and the supposedly independent trusted head can
be rolled back together, the model cannot detect the rollback. This
is a hard operational NO-GO, not waived by successful fixtures.

### Proposed transaction protocol

1. Recompute 3C candidate on the exact committed head. Independently
   approve canonical proposal digest, next journal revision/digest,
   archive subject, exact opaque archive delta bytes/hash/length,
   protected writer epoch, boot and a finite write window. Intent uses
   its own signature domain. No arbitrary proposal or missing old
   archive accepted; verify the exact current journal and archive bytes.
2. CAS independent anchor from stable to pending, consuming the next
   serial and recording the exact signed intent digest BEFORE any local
   writes. Require confirmed latest-head readback before local staging.
   An uncertain CAS freezes; no blind retry, new intent or local write.
   Pending is a durable store-wide block, including before reservation
   is committed. A restore of local files cannot clear it.
3. Write only the intent-bound immutable archive generation, fsync
   content and parent directory and independently read back exact bytes.
   Then stage the intent-bound journal generation with the same
   durability checks. Retain the old generation. Do not overwrite
   current or mutate old evidence. Signed facts distinguish absent,
   protected partial and durable objects; record original writer-epoch
   archive durability and journal start/durability ordering. A matching
   hash without file AND directory fsync/readback is insufficient.
4. Only the original uninterrupted protected writer epoch in the same
   boot within the approved window may propose final anchor CAS. Require
   exact old and staged journal/archive bytes and authenticated ordered
   readback. Advance serial, commit the candidate journal and archive
   digests, clear pending in that one independent CAS. Generation
   classification changes logically by anchor; no later mutable pointer
   rename is relied on for correctness. Do not perform post-CAS removal.
5. Confirm the final independently current anchor and exact committed
   bytes with a fresh storage view, then verify the 3C receipt against
   that anchor, prior revision and archive subject. An acknowledgement
   lost after final CAS is inspected, not replayed as a new transition.

New conservative source proposals: a 5 s maximum intent window
(including staging and anchor round trip, not a measured achievable
latency), a fresh read within 5 s, and a writer epoch that must rotate
on restart or uncertain ownership. Pending readback can be classified
across boots without interpreting old monotonic timestamps as the new
boot's clock. Original timestamp ordering is signed claimed history;
actual external CAS, exclusive ownership, clock and durable timestamps
remain to be established. Normal commit cannot use a different epoch,
boot or expired intent. Recovery never calls normal commit.

The journal shape remains capped at 2 MiB. The opaque per-transition
archive delta is capped at 4 MiB; this is NOT an extra 4 MiB entitlement
per event or authorization to allocate that amount. Independent
budget qualification must account for the original 3C total evidence
4 MiB/16 files, retention minimum 90 days, active holds and separate
journal/intent/generation metadata and inode/temporary costs, including
retained predecessor objects. #585 must verify complete archive manifest,
actual signed event chain and historical reachability, redaction,
retention/backup/restore and aggregate quotas before a real writer.
The opaque bytes are exact hash commitments, not proof of complete
archive content. This module does not parse a manifest or implement
retention, offsite backup, wire decoding, filesystem access or compaction.
Do not evict tombstones or unique data to fit a budget.

### Fault and recovery disposition

| Observation after fault | Disposition |
| --- | --- |
| Stable anchor, exact old journal/archive, no staging | Stable readback only; active attempt requires HOLD |
| Pending intent, no/partial archive, no journal | Preserve pending; incomplete, no retry |
| Pending, durable exact archive, absent/partial journal | Preserve pending; incomplete, no retry |
| Pending, both durable and ordered, exact signed intent | Pending verified; manual reconciliation required |
| Journal staged before durable archive, wrong digest, missing intent, unclassified objects, unreadable/rolled-back anchor or protection mismatch | Freeze, no writable candidate |
| Final CAS committed, acknowledgement lost, exact committed pair | Inspect only; active attempt requires HOLD, latched HOLD remains latched |
| Final CAS committed, new journal/archive missing or corrupt | Freeze; never fall back to previous head |

Recovery returns only a classification, never a candidate head. A
pending anchor is not a successfully written HOLD journal; it is an
independent block that prevents another reservation or slot reuse.
When an active committed attempt is recovered, 3C can propose HOLD
using the same protected two-phase protocol only after separately
authorized reconciliation. Unknown anchor or ambiguous pending
transaction cannot be "repaired" by writing an unanchored HOLD,
clearing pending, restoring older journal or claiming termination.
A latched HOLD and replay tombstones are preserved; no automatic
resume, release, cancellation, rollback or deletion API. Even an
exact committed readback does not establish operational stop or
authorization; every Result has execution_authorized=False,
release_authorized=False and persisted=False. The last property
describes the pure review, not a claim about a real disk.

#585 owns the actual protected archive/manifest, aggregate budget,
journal retention, independent backup/restore and recovery implementation;
its SQLite code/DB pair and active production database are unchanged.
#584 owns future deployment/systemd and #583 release slots. Coordinate
source interfaces; do not create a duplicate backup/retention service
or global admission controller. Before live use independently resolve
the anchor's real failure domain and durability, protected signer and
3C recomputation, bounded decoder, manifest closure, transaction lease,
actual fsync/atomic CAS under crashes, store ACLs, measurable total
budgets and authorized manual reconciliation. No store, anchor, key,
account, unit, timer, real file write test, tool execution, copy,
activation, heavy build, CI dispatch or merge in 3D.

## Stage 3G — Cloudflare wire contract (design only)

See docs/deployment/light-anchor-wire-contract.md for the proposed
bounded canonical transport, signed request/response and CAS receipts,
exact Python 3A–3D mapping, synthetic-only disclosure, replay/failure
semantics and Free budgets. A remote anchor cannot sign a measured
VPS monotonic observation by itself: fresh-witness/clock compatibility
and pending receipt ordering must be resolved and tested offline
before claiming parity. No resource or implementation approved.

## Stage 3H — dual-clock and pending-CAS evidence (source only)

The additive tools/light_development_clock_bridge.py separates remote
signed head/clock evidence from storage-signed VPS readback and adds
pre-staging pending review, consumed acceptance binding, strict
archive-start-after-pending chronology and independent remote CAS
clock/head gate. See the 3H extension in
docs/deployment/light-anchor-wire-contract.md. Existing 3A–3D
domains and tests remain unchanged. No live authority, clock, ledger,
storage, backend, final-readback/recovery bridge or actual CAS.

## Stage 3I — final readback, recovery and E5 (source only)

See the 3I extension in docs/deployment/light-anchor-wire-contract.md
and tools/light_development_recovery_bridge.py. Exact historical
final-receipt proof plus fresh current head is separate from restart
disposition; pending cannot auto-commit and active/HOLD cannot release.
Owner and observer signed narrow mount-ID-only preflight for a
completed stable store preserves archive commitments and replay
history; maintenance CAS/write/readback and reconciliation remain
unimplemented. Existing modules, signature domains and tests retained.

## Stage 3J — frozen implementation and acceptance plan

See docs/deployment/light-anchor-implementation-acceptance.md for
the consolidated 3A–3I audit, exact source baseline, finite packages
A–G, ownership #584/#585/#586 and measurable acceptance/failure gates.
No further speculative model is required before the bounded offline
implementation slice. Operational NO-GO remains; no deployment,
real-data export, resource creation or merge authorized.

## W1 — shared development workspace and single-filesystem clarification

This additive clarification records the owner-approved direction in
#581/#586 for one used system filesystem. The historical additional-disk
inventory and 2C–3J evidence remain history, not current capacity or
permission to copy, activate or mount a second disk. This section does
not change any executable admission rule or frozen VP1.1 wire contract.

### W1.1 — layout and roles (WS01–WS04)

The development-only workspace is `/home/debian/workspace`, with logical
subdirectories `repositories/`, `worktrees/`, `cache/`, `logs/`,
`artifacts/`, `locks/`, `state/` and `tmp/`. The existing developer
identity owns the structure (directories 0700, private documents 0600,
per-operation creation umask 0077). Its local WORKSPACE.md and task schema
are planning records, not an installed executor or protected ledger.
Remote Shell MCP and SSH MCP v2 admin-work may share the workspace
subject to existing policy and task approval. Admin-view retains its
read scope; Termalin is operationally read-only, SentinelX monitoring-only,
Agent Browser HOLD and Codex Cloud independent. No account, ACL, global
umask, MCP configuration or permission widening is approved. A shared
UID is not a security boundary or protected observer/anchor authority.

### W1.2 — Git and cooperative coordination (WS05–WS09)

Prefer one qualified common Git directory per project and distinct
worktrees for new implementation Issues/branches with one PR each.
This is a forward adoption target, not a mandatory legacy migration.
Existing active tasks may finish in their present paths. Do not copy
or move an old checkout merely to conform to the new layout. When a
legacy task ends, separately qualify preservation and removal; recreate
a needed clean checkout in the new workspace only from verified refs
or preserved local evidence under separate approval.

Before mutation verify repository, Issue/PR, current main and PR HEAD,
effective author/committer identity and authorized operation. Synchronize
with main before implementation and merge under the applicable approval;
never rewrite local-only commits or change global identity. Bind each
task to project, Issue, PR, stage, attempt, expected HEAD and executor.
Require exclusive cooperative ownership of the affected worktree and
coordination of common-dir/ref mutation, shared cache updates, disk
reservations and cleanup. Advisory locks among the same UID are only
cooperative; review stable lock identity/order and two-client exclusion
before relying on them. A filename, empty lock directory, PID alone
or stale RUNNING record proves neither ownership nor quiescence. Never
unlink a held lock. Unknown ownership or consumer visibility means HOLD,
not automatic takeover, retry, release or reset. No second controller,
daemon, ledger or global admission authority is proposed. The existing
protected six-operation light profile and its single slot remain separate;
ordinary Git coordination grants no execution or protected writer authority.

### W1.3 — single physical pool (WS10–WS11)

The current layout uses one system filesystem for root, workspace and
/data (bind mount sourced from /srv/arena-data on that filesystem).
Distinct mount IDs and a loop-backed logical store do not establish
independent physical capacity. An unused extra disk is not available
capacity and its presence does not prove provider cancellation.
Observe canonical paths, mount and backing filesystem identity, bytes
and inodes. Account for physical free capacity once, while qualifying
each mount/namespace separately. Include aggregate peak new growth and
outstanding allocations, logs, staging, caches, metadata and evidence;
do not count existing allocated bytes twice or credit speculative cleanup.

For #586, preserve the 10 GB system floor (10,000,000,000 bytes) after
planned growth, the existing 6 GiB data gate, 200000-inode floor, evidence
allowances and all stronger applicable limits. Neither sum nor collapse previously
independent-filesystem thresholds into a new authorized admission limit.
B4.4F.2C.2 confirmed the shared physical pool in the host namespace.
The versioned #586 source contract below defines the offline shared-pool
review. Operational admission on the shared pool remains HOLD. Keep
existing pinned toolchains and compatible cache fingerprints and isolate
outputs. No SDK/Rustup recopy,
cache relocation, reinstall or activation. #508/PR #577 retains its own
acceptance, and #506/PR #510 heavy local builds remain operational NO-GO,
including manual and runner fallback.

#### Shared-pool storage contract v2 (#586)

**Selection and compatibility.** The protected owner policy explicitly
selects either the existing distinct-filesystem mode or the shared-pool
mode. Select shared-pool only from a v2 policy with a matching v2
observation. Bind the mode, mount and pool facts, account of projected
growth and reservation state to the existing signed policy and observation
chain, including the attempt/challenge, boot and trusted observation time.
Bind the selected policy version to the policy digest. If signed shapes or
their semantics change, use new versions and signature domains for the
affected objects. Preserve each supported legacy signed encoding, test its
original verification path and reject mixed versions, missing or unknown
modes and fallback to a weaker check. Existing evidence stays immutable.
The distinct-filesystem path retains its separate free-space and inode
checks, including the #586 10 GB root floor from B4.4F.2C.1.

**Mount proof.** Pin the trusted host mount namespace and validate both
mounts separately at / and /data. The root is an ext4 filesystem root,
and /data is the exact read-write bind of /srv/arena-data on that
filesystem. Require distinct mount IDs and a common backing device, UUID
and filesystem identity. Verify /data and its pinned source refer to the
same directory by device and inode, with mount roots / and
/srv/arena-data respectively. Resolve the pinned source through the root
mount and check canonical paths and mount ancestry so a nested mount,
overmount, symlink or unrelated bind cannot supply the evidence. Keep the
existing input path pins and verify the effective executor namespace at
its existing sandbox gates. Recheck mount identity around each trusted
capacity sample and at existing lifecycle checkpoints. Mount drift or
contradictory samples cause HOLD. The existing recovery rebind rule
remains mount-ID-only and supplies no authority to change topology.

**Capacity proof.** Use available blocks and available inodes from one
qualified sample of the backing filesystem, with exact integer byte
conversion. Never add capacity from mount aliases, an unmounted disk or
a loop volume. For bytes and inodes independently:

```text
projected remaining = sampled available
                    - peak remaining growth for the current attempt
                    - outstanding unconsumed reservations for other work
```

Bound aggregate growth across / and /data at the peak, including host logs,
evidence, temporary files, staging and metadata. Treat growth as concurrent
unless phase exclusion is qualified. Charge each obligation once under the
existing reservation ownership boundary. Use one coherent capacity and
reservation view, with bounded visibility of other writers and revalidation
at existing lifecycle checkpoints. The offline implementation debits the
full pinned growth allowance for the current attempt at each checkpoint.
The protected observer supplies the verified reservation account for other
work and binds any materialized portion to independent evidence in that
sample. An allocation already reflected in the
sample reduces an outstanding obligation only with independent evidence
that binds it to that reservation. Do not credit speculative cleanup.
Unknown, stale, inconsistent or unbounded inputs and negative projected
capacity fail closed.

Check projected remaining bytes separately against the #586 system floor
of exactly 10,000,000,000 bytes and the existing 6 GiB data floor. Both
checks use the same residual and accept equality. The floors are thresholds,
not allocations to add together. Apply each root/data inode floor of at
least 200000 and every stricter applicable guard. Separate work, evidence
and scratch limits still apply. An operation that requires physically
independent capacity stays HOLD on the shared pool.

The acceptance plan defines the offline source cases. Operational
acceptance still requires a protected observer that measures the mounts and
pool and qualifies the external reservation evidence at the checkpoints.
Existing #506, #583, #584, #585, Visual Preview and Cargo #335 boundaries
still apply.

### W1.4 — legacy retirement and custody (WS05–WS07, WS12–WS15)

Requalify the common-dir/worktree graph, stale registrations, all
relevant local refs, untracked and ignored evidence, submodules, actual
consumers and independently current remote reachability. Clean status,
matching HEAD or a closed Issue does not establish that a checkout is
disposable. Preserve production, rollback roots, shared Git parents,
divergent histories and other HOLD resources. Do not move a common
directory, edit Git pointers, prune, stash, reset or discard unknown state.
No blanket migration of legacy workspaces is required. Retirement may
be scheduled as a task finishes, but only after its individual acceptance,
consumer exclusion, evidence preservation, rollback qualification and
separate deletion approval. Keep the source until these gates pass.
Reconstruct fresh worktrees for subsequent tasks when qualified rather
than moving redundant historical checkouts. Automatic cleanup stays HOLD.

Private per-attempt records and redacted durable logs may reference the
exact source/head, task identity, result, manifest and preserved evidence;
they are not protected authority. #585 owns protected custody, backup,
retention and recovery; #584 owns actual observer, isolation and STOP.
Before approved cleanup preserve the exact local commits/refs and required
non-reconstructible data in a verified private bundle or qualified
equivalent, verify manifest/object integrity, and demonstrate bounded
isolated recovery. A bundle header, pack trailer or checksum alone is
not a restore test. The #508 C2.2/C3.2 example preserves local commits
and manifests after isolated checkout cleanup; C3.2 remains PARTIAL/HOLD
for full I01–I12, seed, BUILD/REUSE and #442 integration. Do not publish
private bundles, inventories, logs or credentials. After interruption,
reconcile actual processes, held locks, refs, reservations and evidence
before resuming. Uncertain state remains HOLD; no automatic release.

### W1.5 — acceptance boundary (WS01–WS16)

See light-anchor-implementation-acceptance.md, W1 mapping. This is a
documentation-only clarification: no change to VP1.1, packages A–G,
existing tests, signature domains, CAS, receipt or wire semantics.
#583 release slots remain separate; #584/#585 keep their responsibilities.
No live profile, runner change, anchor deployment, production migration,
automated cleanup, paid resource or permission to execute is introduced.
