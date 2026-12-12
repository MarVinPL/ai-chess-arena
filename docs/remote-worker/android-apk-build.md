# Android APK distribution

## Trusted release approval

Open the run under [Android Worker trusted signing and release](https://github.com/MarVinPL/ai-chess-arena/actions/workflows/worker-android-trusted-release.yml) in GitHub Actions for the intended version, channel and source commit. A normal release goes through `build → attest → sign → publish`. After `attest` succeeds, the `sign` job waits for review of the `android-signing` environment. In **Review deployments**, select that environment after checking the run and its release inputs. The GitHub Actions [review instructions](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments) describe the screen.

A workflow-level **Pending** status can indicate that it is behind another run in the same concurrency group. Check the workflow and environment names. The **Runtime artifact provenance** workflow uses the separate `runtime-release` environment. A signing request for the APK appears on the trusted Android release run under `android-signing`.

In [Latest 0.1.5, versionCode 1006](https://github.com/MarVinPL/ai-chess-arena/actions/runs/46564643906), `build` completed at 03:00:32 UTC and `attest` at 03:01:23 UTC on 1 December 2026. GitHub recorded `android-signing` as waiting at 03:01:25 UTC. The `sign` job began at 03:03:05 UTC after the environment approval. The separate [Runtime artifact provenance run 46562473541](https://github.com/MarVinPL/ai-chess-arena/actions/runs/46562473541) was queued behind [run 46542947790](https://github.com/MarVinPL/ai-chess-arena/actions/runs/46542947790), which required review of `runtime-release`.

## Historical local build notes (November 2026)

The Android edition is a native **single `.apk`** installer with application ID
`pl.marvin.aichessarena.worker`. It is not a PWA and does not require the
split-package `.apks` installer. The existing Tauri 2 / Rust UI prototype
is the starting point, **not** a working Android client or installable APK.

## Free build prerequisites

- OpenJDK 17 (or a JDK version supported by the selected Android Gradle plugin)
- Android SDK command-line tools, platform, build-tools and Android NDK
- Rust toolchain with Android targets and Tauri CLI 2
- Node.js/npm and the existing `remote_worker_gui` sources

Run the read-only check from the repository root:

```sh
python3 remote_worker_gui/scripts/android-preflight.py
```

When the prerequisites are installed, initialize Android support **in the
existing project**, not in a separate application:

```sh
cd remote_worker_gui
npm ci
npx tauri android init
npx tauri android build --apk
```

These are **future build commands for a separate, approved build host**, not
a permitted direct build path on the production VPS or evidence of a completed build. Android
Tauri support may require adjustments to native dependencies, especially the
current desktop-oriented `keyring` backend. Use Android Keystore-backed
credential storage; never embed worker tokens in the APK, logs, JavaScript,
or build artifacts. Do not ship until this is implemented and verified.

For releases, use an **offline-protected signing key** and Android's standard
APK signature verification; keep the same signing identity for updates.
Do not commit keystores or passwords. Verify the final APK signature with
`apksigner verify --verbose` and install on a test device only with user
approval. Android updates must be initiated through the platform installer;
no silent installation or security bypasses. Keep production dispatch local
until server and client integration pass the security review.

## VPS preflight (22 Nov 2026)

Installed the free Debian `openjdk-21-jdk-headless` package and verified
`javac 21.0.13.1`. The VPS has approximately 7.7 GiB free after installation,
so the remaining Android SDK/NDK and Gradle dependencies need a disk-space
budget before installation. Avoid downloading full Android Studio or creating
large build caches on the production filesystem without checking capacity.
The desktop `keyring` configuration is not Android-ready; producing a build
must not be mistaken for a secure, usable worker until Android Keystore and
network integration are verified.

## Storage and toolchain safety gate

The read-only preflight now requires at least **10 GiB free** on the filesystem
hosting the project before proceeding with an Android build, in addition to
SDK platforms, an NDK LLVM toolchain, `apksigner`, and an installed Rust Android
target. This is a conservative operational safety threshold, not an estimate
of exact APK build size. On the current VPS, about 7.6 GiB is available, so
preflight exits with status 3 and does **not** install SDK/NDK. The Debian
`android-sdk` package is not a substitute for checking compatible Android
platform/NDK versions required by Tauri 2. No existing build caches or other
project files have been deleted. Prefer a separate free build environment or
approved additional disk capacity rather than risking production disk space.

## Guarded local ARM64 debug build

Historical command reference below; direct VPS start is now intentionally
blocked until the ADM-D.4 controller supplies the authenticated adapter.
Use the administrator-owned launcher and its sibling Python modules from a
reviewed, protected controller checkout. Run the launcher as root from that trusted location. Keep
the fixed state directory `/var/lib/arena-android-build` root-owned with mode
`0700`. The transient build process runs as `debian` in the admitted worktree.

The JSON files map every named write root to a canonical absolute directory
and every root to a positive reservation in bytes. The required keys are
`worktree`, `sdk`, `gradle`, `cargo`, `npm`, `rustup`, `android_home`,
`tmp`, `logs`, and `target`. Use dedicated directories writable by
`debian`, with an existing SDK, JDK, NDK 27.2.12479018, Node, and Rust Android
target. The optional profile uses the same schema as the read-only preflight.

```sh
python3 android-build-guard.py start --sha "$BUILD_SHA" \
  --write-roots "$WRITE_ROOTS_JSON" --disk-budgets-json "$DISK_BUDGETS_JSON" \
  --java-home "$JAVA_HOME" --backup-checked-at "$CHECKED_AT" \
  --backup-clear-until "$CLEAR_UNTIL"
python3 android-build-guard.py recover
python3 android-build-guard.py cancel "$ATTEMPT"
```

The launcher writes the attempt and configuration before submitting the unit.
Systemd supplies a private credential to the service. The entry checks its
digest, the checked-out SHA, the kernel cgroup limits, and fresh preflight
data before running the fixed build commands. It creates private home, Gradle,
and temporary directories for each attempt. Cargo and Gradle use one worker.
The existing pinned llama.cpp helper still passes two jobs explicitly to
CMake. Both jobs run under the unit's CPU quota and other cgroup limits.
`IOWeight` governs relative I/O priority. Preflight checks that the cgroup v2
controllers are available at the root. Systemd can enable them for
`system.slice` when it creates the service. The service entry checks the
effective kernel limits and refuses to run the build if any are missing or
incorrect.

The unit keeps running across an MCP disconnect. Use `recover` from a new
session to recover its systemd invocation and result. A successful retained
unit is drained before the launcher records `SUCCESS`. An absent cgroup can
confirm teardown when the bound unit has stopped. Incomplete evidence leaves
`UNKNOWN` and blocks a new attempt. The per-attempt status lives in
`attempt-<id>.json` in the state directory and command output in
`<logs>/<id>.log`. Retain both for diagnosis. The systemd configuration and
resource floors must pass preflight before a cold or warm APK build.

On Debian with systemd 257, a test using short `sleep` processes verified
that systemd enabled I/O accounting for the transient service when the
controller was idle. The service verified the kernel limits and child cgroup
membership. Recovery in a fresh process recorded `SUCCESS`, a simulated disk
watchdog failure, and `CANCELLED`, each with an empty or removed cgroup.
The live preflight separately denied launch with insufficient disk space and
an expired test backup window. No APK was compiled during this check.

### ADM-B — shared host admission v1 (synthetic integration only)

The shared VPS admission authority is owned by VPS Admin Tools #4 / PR #16.
The frozen ADM-A reference is commit
`6a07febf36192eb4e7001c14ec7dd2c27d757064`, module blob
`98c5d05797b4f121bfc607d8583d3aaa7fd73883`. This step reuses Arena's
existing Store, Launcher, Handoff, preflight, watchdog and recovery; it
does not install a second controller or change the runner.

`build_admission.Adapter` is a narrow injected synthetic wire client.
It sends only the arena-local-build class, exact source SHA, stable
attempt ID, SHA-256 of canonical Handoff and profile, request ID, and
the current reservation ID, fencing generation and expected revision.
It validates replies and rejects replayed permissions, unknown fields,
invalid states or mismatched fences. There is no client release/reconcile
operation, host path/command API or production authentication.

`Launcher.reserve_shared()` uses the existing Store to persist local
intent and pending request identity before a synthetic RPC, with no
heavy allocation. Local preflight and outer reserve/checkpoint must
succeed before the existing launch routine can call an injected
`start_parked` backend. No transport call takes place under Store.lock.
At ADM-B the production Backend had no start_parked operation and the CLI
did not select this fixture path. See ADM-D.3 below for the superseding source changes. Bind the parked unit before allowing
any phase to run. The optional unit-entry gate is checked before build
plan allocation, before spawning each command and during its execution;
the test fixture never invokes real systemd or a compiler. On refusal or
uncertainty fail closed, using the existing owned-unit cancellation or
watchdog exit path. Recovery retains ambiguous pending requests and
blocks local overlap; historical or absent global status cannot clear
the local lease. Local terminal status remains authoritative for local
outcomes; finalize_shared reports outcome and evidence digest, leaving
release to an independent observer.

The original 10 GiB minimum and stricter local profile remain in force.
The fixture path adds 6 GiB primary free-space reserve, 200000 free
primary inodes, 5 GiB aggregate planned byte cap and existing local
secondary-device thresholds. A full 5 GiB primary plan requires at least
11 GiB available. The shared authority owns actual per-device allocation,
remaining plan and 150000 session inode budget; the local adapter does
not infer them from free inode counts. A mismatched aggregate local plan
refuses admission. Existing emergency 3 GiB cannot weaken the shared
6 GiB reserve in the fixture path. RAM/swap, PSI, backup window and
cgroup limits remain unchanged. No hard quota or production guarantee.

Acceptance evidence: 76/76 final affected pytest cases (including 28 new
adapter cases) and 2/2 separate interoperability fixtures against the
actual frozen ADM-A module, its existing controller dependency and
synthetic observer fixture, with exact Git blobs verified. Tests cover
busy/refusal, concurrent role exclusion, fencing/CAS, lost response,
parked start, phase gate, local terminal evidence, observer-only
release and revocation/HOLD. No heavy builds, physical tests or real
systemd launch. ADM-A source is not vendored into Arena; private external
test reference only.

Remaining ADM-C/D gates: authenticated observer receipt readback to
reconcile local FINALIZING/HOLD with the independent outer release.
Frozen v1 status after release returns STALE_GENERATION, which is not
proof of release; the local Store intentionally remains blocked.
Also cover heavy checkout before an existing worktree reaches this
launcher, all other heavy entrypoints (#509), real bounded transport,
safe ledger capacity and checkpoint cadence (2048 mutation limit in
ADM-A), resource attribution and actual containment/recovery. The
existing production CLI remains unchanged and is not authorized by
this source fixture. Native CI deferred to avoid the current Python
workflow selecting an idle VPS runner; the local evidence is not
native CI PASS. No install, service activation, runner change, merge,
APK build/publication or cost in ADM-B.

### ADM-C — independent receipt reconciliation and bounded checkpoints

The fixture adapter now pins VPS Admin Tools contract commit
`c1949b102cddf9a6bbb8769585b5f8bb3a61f09d`, authority blob
`ccad82d7e48eb60605c16ef83a8a10bc435bb2e9`. The client reads an
independent RELEASED receipt through the injected trusted authority channel.
It verifies identity digest, reservation/generation/revision when known,
terminal outcome/evidence binding and observer receipt fields. Mere
STALE_GENERATION cannot clear the local Store. No client release operation
or caller-supplied receipt. Local CAS persists RELEASED and the receipt;
a known local terminal result is preserved, an unknown result is
recorded FAILED with unknown exit, never fabricated success. Lost reserve
and finalize acknowledgements remain held until authoritative evidence.
The fixture path targets four-second checkpoints, a fresh checkpoint
at every phase boundary, and fails closed on clock regression, excessive
gap or slow/refused checkpoint. The existing local watchdog and all
resource limits are preserved.

Authority retains its 2048-entry/4 MiB limits with reserved recovery slots,
lifetime-based active capacity and no automatic eviction. Unlimited
successive builds are not supported by this bounded fixture; reviewed
ledger migration preserving consumed identities and receipts is required
before production. Actual authenticated transport, observer discovery
of all post-job writers and mounts, enforcement on all heavyweight
entrypoints, and operational containment remain ADM-D/#509 gates.
The production CLI/backend were unchanged at ADM-C; ADM-D.3 supersedes this source status.

Final affected tests: 37 authority cases, 88 Arena cases, and 3 joint
interoperability cases using exact verified external source blobs. To
reproduce the latter, supply a private directory containing the three
reviewed, hash-pinned ADM-C reference files via ADM_C_REFERENCE and run
pytest tests/test_android_shared_interop.py; without the explicit
reference the module skips. No external authority code is vendored.
No live services, compiler, heavy build, production runner changes,
merge or release. Native CI deferred to avoid automatic VPS workloads.


### ADM-D.3 — Arena entrypoint coverage (#506 / #509)

Reviewed external controller: VPS Admin Tools #4 / PR #16, commit
`805b9c527620a548e24a043b78e22eee44a1fceb`, authority Git blob
`13b0e78322c3b63e52f024651776ebfba6ba3f0f`. This extends the existing
Launcher/Store/Backend; no second controller, local global ledger, installer,
service activation or privileged worker was added.

* Standalone `android-build-guard.py start` now refuses before touching the
  registry or launching a unit. The reviewed external controller must
  supply the authenticated Adapter to the existing main entrypoint.
  No environment switch, unauthenticated fixture socket or legacy fallback
  can enable this path. Production transport is not yet available.
* The existing systemd Backend validates the durable RESERVED checkpoint,
  then parks the exact unit before build work. Direct Backend.start is
  refused. The gate runs from the reviewed administrator-owned controller
  tree, not the mutable target worktree; the protected module files and
  parent directories are checked. The transient unit retains its existing
  cgroup limits and credential binding.
* The unit checks a protected read-only publication for its exact attempt
  under `/run/arena-build-admission/<attempt>.json`. Its fields follow the
  PR #16 checkpoint schema, extended by the exact systemd invocation ID.
  This path is a required future publication location, not a provisioned
  resource. The protected external publisher must derive it from a committed
  RUNNING authority lease and independent observation. The unit checks
  identity digest, reservation, generation, grant digest, boot, invocation,
  revision, sample and earliest expiry. A parked unit waits at most 10s for
  its initial bind observation; a newer revision is required at subsequent
  checkpoint boundaries. Cached expiry and publication loss are checked at
  each existing watchdog poll and before spawn; observed revisions cannot
  roll back. Refusal is sticky. The local process exit still relies on
  systemd KillMode for its own tree, and does not replace the required
  independent external stop actuator.
* Both Android workflows (`android-worker-apk.yml` and
  `worker-android-trusted-release.yml`) already use standard GitHub-hosted
  runners and are byte-for-byte unchanged. Their signing, publishing,
  attestation and test boundaries are not modified. The only other local
  Actions routing in the audited 18 workflows was the Python idle-runner
  selector. Python CI now uses the standard hosted Ubuntu runner on this
  public repository, retaining job ID tests, triggers, setup, dependencies
  and full pytest suite. No workflow was dispatched; native CI is not
  asserted PASS.
* Scope limits: no automated heavy checkout is initiated by the local guard;
  it expects an existing reviewed worktree. Heavy preparation/checkout and
  manually invoked toolchain commands outside the launcher are not
  protected by this source change. No automatic discovery or stopping of
  arbitrary processes. Existing #507 evidence and #318 cleanup boundaries
  remain separate. Existing finalize_shared/reconcile_shared_release use the
  trusted authority receipt path; no fake receipt or manual digest is
  accepted as a substitute for independent operational evidence.

Acceptance is **source-only**: 35 affected/new tests plus one new joint
fixture against exact PR #16 authority/controller/reference test blobs.
Use ADM_D3_REFERENCE pointing to a private directory with the three pinned
files to run test_android_admission_current_contract.py; without the
reference it intentionally skips. Older unaffected ADM-A/B/C and 13D/E
tests were not repeated. The exact current contract test uses a synthetic
projection of committed authority observations, not a deployed publisher.

Remaining operational gate: authenticated authority/observer and real
publication/stop enforcement, review of actual protected controller tree,
preallocation of any heavy checkout and proof of no other heavy entrypoint
during the approved test window. The existing Agent Browser and Arenas
production API are unchanged. No operational GO or whole #506/#509 closure;
cold/warm APK acceptance, trusted release acceptance and physical worker
tests remain outside this task. No build, CI dispatch, new installation,
activation, runner setting change, merge, publishing, or paid service.

## Additional-disk development profile (#582 / #506)

Source-only integration of the proposed ADR in PR #596. Existing approved
SDK/Rustup copies may be selected via the existing administrator entry's
explicit `--storage-profile data-v1`; `legacy` is an explicit rollback,
never automatic. Standalone start still refuses without the operational
shared adapter. No profile is installed by this change.

The administrator-approved root-owned profile
`/etc/ai-chess-arena/development-storage.json` uses schema 1 with exact fields
`mount`, `filesystem`, `uuid`, `sdk`, `rustup`, `uid`, `gid`, `mode`,
`toolchain` and `ndk`. The UUID must come from the approved host inventory,
not the observed mount; paths /data/development/android-sdk and
/data/development/rustup, ext4, UID/GID 1000, decimal mode 509,
toolchain 1.100.1-x86_64-unknown-linux-gnu, NDK 27.2.12479018.
Protected file and ancestors must be root-owned and non-writable by the
build UID. Handoff v2 binds the raw profile digest, boot identity, host
mount/device and directory inodes to the existing attempt digest. No new
authority, ledger or launcher. Both new execution profiles use Handoff v2
with explicit `storage.kind` (`data-v1` or `legacy`). Historical v1 remains
readable for receipt/recovery, but cannot authorize a new parked unit or
execution. Older development-only v2 bindings without a kind must be
recaptured for a separately approved attempt, never silently upgraded.

Explicit rollback requires the independently approved root-owned
`/etc/ai-chess-arena/development-storage-legacy.json` with the same exact
schema, mount /, system filesystem UUID, SDK /home/debian/android-sdk and
Rustup /home/debian/.rustup. Both profiles require root:root protected
ancestors and a nonlinked regular file. Legacy checks UUID block device,
root and every write root's actual device/inode and rejects nested or
foreign bind aliases; every legacy write root must be on the approved
system filesystem. Other data write roots and their migration are outside
this approval. No legacy fallback on missing profile.

Host mountinfo and UUID block-device identity must agree. In the isolated
unit, require a read-only outer data mount and both exact writable
SDK/Rustup binds on the approved filesystem. Reject any other writable
alias of that device. For legacy require read-only outer root and exact
writable binds of all approved roots; reject writable root-device aliases
and writable /data or its observed device aliases. Host and unit contexts
are explicit; a host view is not unit isolation evidence. Other nested
mounts affecting approved roots, a missing profile, foreign or read-only
write roots, or inaccessible host observation deny. Recheck before
reservation, parked start, allocation, phase/poll and finalization.
The existing unit retains ProtectSystem=strict with exact ReadWritePaths;
only data-v1 requires /data. The trusted controller inventory includes
build_storage.py and the administrator entry, with root ownership,
regular single-link files, no writable group/other mode or bytecode cache. Storage failure exits 77 and local recovery holds
the lease pending the independent observer; no automatic release or retry.
The unit pins Rust/Cargo selection, verifies SDK metadata and target presence,
and keeps all existing admission, backup and cgroup constraints.

The source admission check for both data-v1 and legacy uses a system disk
reserve of exactly 10,000,000,000 bytes (10 GB), plus planned root growth
at admission. The independent 10 GiB local startup minimum still applies. Recheck after the
shared reservation/checkpoint, before unit allocation, at every phase/poll
and on successful exit. Both profiles apply the shared 6 GiB and
200000-inode reserves to every accounted filesystem, combine budgets by
device, and retain the existing 5 GiB aggregate cap. Changed resources
before launch hold the shared lease; insufficient capacity in the unit
prevents allocation or stops the attempt through the existing watchdog. The existing external
authority remains responsible for planned inode allocation (150000 max),
exclusive heavy-session reservation, independent writer reconciliation and
retention. No operational authority is assumed. The profile does not make
mutable toolchain content immutable, or establish complete network isolation
or real-time checkpoint latency. Actual sandbox mount topology, boot
recovery, independent authority, toolchain integrity and end-to-end admission
remain activation gates. No profile, systemd change, mount, production change
or heavy build was performed; rollback/activation in #586 require separate
approval.
