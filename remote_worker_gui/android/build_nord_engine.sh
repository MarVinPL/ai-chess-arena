#!/usr/bin/env bash
# Issue #841/#861: build the optional nord engine for Qwen4-35B-A3B
# (off-grid-ai/qwen4-phone) as an app-private executable packaged like a
# native library (jniLibs/arm64-v8a/libnord_engine.so), so Android extracts it
# to nativeLibraryDir, the only app location it may execute from.
#
# Called by the Android CI and trusted release builds after
# build_embedded_llama.sh (#861). The engine ships OFF: the person enables
# "Opcjonalny silnik Qwen4-35B (nord)" in the app before anything is
# downloaded or run. Builds with ARENA_EXPERIMENTAL_NORD=1 are the separate
# test app (#841), which has it always on.
# CPU-only build (no GPU/DSP glue), ARMv8.2-A + dotprod + fp16, 16 KiB pages.
set -euo pipefail
umask 022

NORD_COMMIT=1dab7b50e9cab87e40d03f0a99d724f884309c66
NORD_REPO=https://github.com/off-grid-ai/qwen4-phone.git
: "${ANDROID_HOME:?Android SDK is required}"
NDK="$ANDROID_HOME/ndk/30.0.16248370"
CC="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android31-clang"
test -x "$CC"

APP=src-tauri/gen/android/app
test -d "$APP/src/main"
STAGING="${RUNNER_TEMP:-$(mktemp -d)}/arena-nord-android"
test ! -e "$STAGING" || { echo 'Staging path already exists; refuse overwrite' >&2; exit 1; }
mkdir -p "$STAGING/source"
git -C "$STAGING/source" init -q
git -C "$STAGING/source" remote add origin "$NORD_REPO"
# Exact object only, no branch/tag fallback.
git -C "$STAGING/source" fetch --no-tags --depth 1 origin "$NORD_COMMIT"
test "$(git -C "$STAGING/source" rev-parse FETCH_HEAD)" = "$NORD_COMMIT"
git -C "$STAGING/source" -c advice.detachedHead=false checkout -q --detach "$NORD_COMMIT"

SRC="$STAGING/source/engine/nord"
LIB_DIR="$APP/src/main/jniLibs/arm64-v8a"
mkdir -p "$LIB_DIR"
( cd "$SRC" && "$CC" -O3 -march=armv8.2-a+dotprod+fp16 -mtune=cortex-a55 -fPIE -pie \
    -Wl,-z,max-page-size=16384 -Wno-unused-function -w \
    -o "$STAGING/nord" main.c model.c forward.c kernels.c quant.c gguf.c pool.c draft.c gpuglue.c dspglue.c -ldl -lm )
"$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip" "$STAGING/nord"
# The serve protocol marker the adapter relies on must be present.
grep -q -- '--serve' "$STAGING/nord"
install -m 0755 "$STAGING/nord" "$LIB_DIR/libnord_engine.so"
# Upstream has no LICENSE; tables.h is copied from llama.cpp (MIT). Ship the notice.
install -m 0644 android/NOTICE-nord.txt "$APP/src/main/assets/NOTICE-nord.txt" 2>/dev/null || {
  mkdir -p "$APP/src/main/assets" && install -m 0644 android/NOTICE-nord.txt "$APP/src/main/assets/NOTICE-nord.txt"; }
# System DownloadManager bridge for the 24 GB pack (experiment only).
JAVA_DIR="$APP/src/main/java/pl/marvin/aichessarena/worker"
test -d "$JAVA_DIR"
install -m 0644 android/WorkerNordDownloads.kt "$JAVA_DIR/WorkerNordDownloads.kt"
# Updates from the private test index (#887): only in the separate test app.
if [[ "${ARENA_TEST_APP_UPDATES:-}" == 1 ]]; then
  install -m 0644 android/WorkerTestUpdate.kt "$JAVA_DIR/WorkerTestUpdate.kt"
  # Background work and self-update without a tap, behind the person's switch.
  python3 -I android/inject_background.py
fi
# SHA-256 progress notification (experiment only): Android 13+ needs POST_NOTIFICATIONS.
MANIFEST="$APP/src/main/AndroidManifest.xml"
grep -q 'android.permission.POST_NOTIFICATIONS' "$MANIFEST" || \
  sed -i 's#<uses-permission android:name="android.permission.INTERNET" />#&<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />#' "$MANIFEST"
grep -q 'android.permission.POST_NOTIFICATIONS' "$MANIFEST"
echo "nord engine: $(sha256sum "$LIB_DIR/libnord_engine.so" | cut -d' ' -f1) from $NORD_COMMIT"
