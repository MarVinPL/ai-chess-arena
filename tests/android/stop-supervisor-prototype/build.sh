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

"${jdk}javac" -Xlint:all -Werror -d "$stage/host" \
    ExecutionObservation.java ObservationTest.java StopObservation.java StopObservationTest.java AssignmentWorkload.java AssignmentWorkloadTest.java
"${jdk}java" -cp "$stage/host" pl.arena.stopprobe.ObservationTest
"${jdk}java" -cp "$stage/host" pl.arena.stopprobe.StopObservationTest
"${jdk}java" -cp "$stage/host" pl.arena.stopprobe.AssignmentWorkloadTest
"${jdk}javac" --release 11 -Xlint:all -Werror -classpath "$android_jar" -d "$stage/classes" \
    ExecutionObservation.java ObserverTransport.java ProbeExecutorService.java StopObservation.java StopProbeTest.java Supervisor.java AssignmentWorkload.java
jar --create --file "$stage/classes.jar" -C "$stage/classes" .
"$build_tools/d8" --min-api 31 --lib "$android_jar" --output "$stage" "$stage/classes.jar"

compiler="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android31-clang"
libs="$stage/lib/arm64-v8a"
"$compiler" -std=c17 -Wall -Wextra -Werror -O2 -shared -fPIC -Wl,-z,max-page-size=16384 \
    stop_probe.c -o "$libs/libarena_stop_probe.so"

if [[ -n "${LLAMA_SOURCE_DIR:-}" ]]; then
    # Match the Worker pin. The caller supplies a clean checkout, with no network fetch here.
    pin="$(sed -n 's/^LLAMA_COMMIT=//p' ../../../remote_worker_gui/android/build_embedded_llama.sh)"
    test -n "$pin"
    test "$(git -C "$LLAMA_SOURCE_DIR" rev-parse HEAD)" = "$pin"
    test -z "$(git -C "$LLAMA_SOURCE_DIR" status --porcelain --untracked-files=all)"
    cmake -S "$LLAMA_SOURCE_DIR" -B "$stage/llama" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_TOOLCHAIN_FILE="$ndk/build/cmake/android.toolchain.cmake" \
        -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-31 -DCMAKE_ANDROID_STL_TYPE=c++_static \
        -DBUILD_SHARED_LIBS=ON -DLLAMA_BUILD_TOOLS=OFF -DLLAMA_BUILD_TESTS=OFF \
        -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_COMMON=OFF \
        -DLLAMA_OPENSSL=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_VULKAN=OFF \
        -DGGML_CUDA=OFF
    cmake --build "$stage/llama" --parallel 2 --target llama
    for lib in llama ggml ggml-base ggml-cpu; do
        source="$(find "$stage/llama" -name "lib${lib}.so" -print -quit)"
        test -n "$source"
        cp -L "$source" "$libs/lib${lib}.so"
    done
    "${compiler}++" -std=c++17 -Wall -Wextra -Werror -O2 -shared -fPIC -static-libstdc++ \
        -I"$LLAMA_SOURCE_DIR/include" -I"$LLAMA_SOURCE_DIR/ggml/include" \
        real_executor.cpp ../../../remote_worker_gui/android/arena_llama_bridge.cpp "$libs/libllama.so" -Wl,-rpath,'$ORIGIN' -Wl,-z,defs \
        -Wl,-z,max-page-size=16384 -o "$libs/libarena_stop_probe_llama.so"
fi

"$build_tools/aapt2" link -I "$android_jar" --manifest AndroidManifest.xml -o "$stage/unsigned.apk"
(cd "$stage" && zip -q unsigned.apk classes.dex lib/arm64-v8a/*.so)
"$build_tools/zipalign" -f -P 16 4 "$stage/unsigned.apk" "$stage/aligned.apk"
"${jdk}keytool" -genkeypair -storetype PKCS12 -keystore "$stage/probe.p12" \
    -alias stop-probe -storepass android -keypass android -keyalg RSA -keysize 2048 \
    -validity 30 -dname "CN=Arena STOP probe (debug only)" >/dev/null 2>&1
"$build_tools/apksigner" sign --ks "$stage/probe.p12" --ks-pass pass:android \
    --out "$stage/signed.apk" "$stage/aligned.apk"
"$build_tools/apksigner" verify --min-sdk-version 31 "$stage/signed.apk"
cp "$stage/signed.apk" "$output"
