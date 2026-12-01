#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]]; then
    echo "Usage: $0 /path/to/stop-supervisor-probe.apk" >&2
    exit 2
fi
output="$(realpath -m "$1")"
cd "$(dirname "$0")"

: "${ANDROID_HOME:?Android SDK is required}"
android_jar="${ANDROID_PLATFORM_JAR:-$ANDROID_HOME/platforms/android-36/android.jar}"
build_tools="${ANDROID_BUILD_TOOLS:-$ANDROID_HOME/build-tools/36.0.0}"
ndk="${ANDROID_NDK_HOME:-$ANDROID_HOME/ndk/27.2.12479018}"
jdk="${JAVA_HOME:+$JAVA_HOME/bin/}"
export PATH="${JAVA_HOME:+$JAVA_HOME/bin:}$PATH"

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/host" "$stage/classes" "$stage/lib/arm64-v8a"

"${jdk}javac" -Xlint:all -Werror -d "$stage/host" ExecutionObservation.java ObservationTest.java
"${jdk}java" -cp "$stage/host" pl.arena.stopprobe.ObservationTest
"${jdk}javac" --release 11 -Xlint:all -Werror -classpath "$android_jar" -d "$stage/classes" \
    ExecutionObservation.java ProbeExecutorService.java StopProbeTest.java Supervisor.java
jar --create --file "$stage/classes.jar" -C "$stage/classes" .
"$build_tools/d8" --min-api 31 --lib "$android_jar" --output "$stage" "$stage/classes.jar"

"$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android31-clang" \
    -std=c17 -Wall -Wextra -Werror -O2 -shared -fPIC -Wl,-z,max-page-size=16384 \
    stop_probe.c -o "$stage/lib/arm64-v8a/libarena_stop_probe.so"

"$build_tools/aapt2" link -I "$android_jar" --manifest AndroidManifest.xml -o "$stage/unsigned.apk"
(cd "$stage" && zip -q unsigned.apk classes.dex lib/arm64-v8a/libarena_stop_probe.so)
"$build_tools/zipalign" -f -P 16 4 "$stage/unsigned.apk" "$stage/aligned.apk"
"${jdk}keytool" -genkeypair -storetype PKCS12 -keystore "$stage/probe.p12" \
    -alias stop-probe -storepass android -keypass android -keyalg RSA -keysize 2048 \
    -validity 30 -dname "CN=Arena STOP probe (debug only)" >/dev/null 2>&1
"$build_tools/apksigner" sign --ks "$stage/probe.p12" --ks-pass pass:android \
    --out "$stage/signed.apk" "$stage/aligned.apk"
"$build_tools/apksigner" verify --min-sdk-version 31 "$stage/signed.apk"
cp "$stage/signed.apk" "$output"
