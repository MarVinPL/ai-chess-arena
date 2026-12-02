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
