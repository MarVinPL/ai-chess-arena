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

These are **future build commands**, not evidence of a completed build. Android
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

Use the administrator-owned launcher and its sibling Python modules from a
reviewed checkout. Run the launcher as root from that trusted location. Keep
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
