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
| Independent system reserve | 11 GiB after planned growth, including host logs |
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
