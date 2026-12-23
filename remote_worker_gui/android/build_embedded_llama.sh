#!/usr/bin/env bash
# Offline-safe-to-inspect, reproducible upstream Android llama.cpp packaging.
# Requires GitHub Actions runner tools, Android NDK r30 and pinned Ninja/CMake.
# No tokens, model downloads, executable servers or arbitrary caller URL.
set -euo pipefail
umask 022

LLAMA_COMMIT=055a5ff6dc75d2d1bd8b98ea808ee3dac367a904
LLAMA_REPO=https://github.com/ggml-org/llama.cpp.git
: "${ANDROID_HOME:?Android SDK is required}"
NDK="$ANDROID_HOME/ndk/30.0.16248370"
python3 -I ../scripts/native_android_toolchain.py verify
test "$(realpath "$NDK_HOME")" = "$(realpath "$NDK")"
test "$(realpath "$ANDROID_NDK_HOME")" = "$(realpath "$NDK")"
test -f "$NDK/build/cmake/android.toolchain.cmake"

# Invoked from remote_worker_gui after tauri android init.
APP=src-tauri/gen/android/app
test -d "$APP/src/main"
STAGING="${RUNNER_TEMP:?GitHub Actions RUNNER_TEMP required}/arena-llama-android"
test ! -e "$STAGING" || { echo 'Staging path already exists; refuse overwrite' >&2; exit 1; }
mkdir -p "$STAGING/source"
git -C "$STAGING/source" init -q
git -C "$STAGING/source" remote add origin "$LLAMA_REPO"
# Fail closed if this exact object is not available. No branch/tag fallback.
git -C "$STAGING/source" fetch --no-tags --depth 1 origin "$LLAMA_COMMIT"
test "$(git -C "$STAGING/source" rev-parse FETCH_HEAD)" = "$LLAMA_COMMIT"
git -C "$STAGING/source" -c advice.detachedHead=false checkout -q --detach "$LLAMA_COMMIT"
test -s "$STAGING/source/LICENSE"
test -f "$STAGING/source/CMakeLists.txt"

# One CPU library per instruction set. The bridge loads the best one the phone
# supports at runtime, so older ARMv8.0 phones keep working and newer ones use
# dotprod, fp16 and i8mm. SVE and SME variants are left out on purpose.
CPU_VARIANTS=(android_armv8.0_1 android_armv8.2_1 android_armv8.2_2 android_armv8.6_1)
CPU_LIBS=("${CPU_VARIANTS[@]/#/ggml-cpu-}")

cmake -S "$STAGING/source" -B "$STAGING/build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_MAKE_PROGRAM="$(command -v ninja)" \
  -DCMAKE_TOOLCHAIN_FILE="$NDK/build/cmake/android.toolchain.cmake" \
  -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-31 \
  -DCMAKE_ANDROID_STL_TYPE=c++_static \
  -DBUILD_SHARED_LIBS=ON \
  -DLLAMA_BUILD_TOOLS=OFF -DLLAMA_BUILD_TESTS=OFF \
  -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=OFF \
  -DLLAMA_BUILD_COMMON=OFF -DLLAMA_OPENSSL=OFF \
  -DGGML_CCACHE=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF \
  -DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON \
  -DGGML_VULKAN=OFF -DGGML_CUDA=OFF
cmake --build "$STAGING/build" --parallel 2 --target llama "${CPU_LIBS[@]}"

# CMake upstream builds libllama + ggml dynamic dependencies.
LIB_DIR="$APP/src/main/jniLibs/arm64-v8a"
mkdir -p "$LIB_DIR"
for lib in llama ggml ggml-base "${CPU_LIBS[@]}"; do
  so="$(find "$STAGING/build" -name "lib${lib}.so" -print -quit)"
  test -n "$so" && test -s "$so" || {
    echo "Missing required upstream library: lib${lib}.so" >&2
    exit 1
  }
  cp -L "$so" "$LIB_DIR/lib${lib}.so"
done

# Compile a small, app-owned open/close shim against the exact pinned ABI.
CXX="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android31-clang++"
test -x "$CXX"
# Identity of exact native inputs, not an attestation of remote execution.
BRIDGE_INPUT_SHA=$( { sha256sum android/arena_llama_bridge.cpp android/build_embedded_llama.sh | cut -d' ' -f1
    for lib in llama ggml ggml-base "${CPU_LIBS[@]}"; do sha256sum "$LIB_DIR/lib${lib}.so" | cut -d' ' -f1; done
} | sha256sum | cut -d' ' -f1)
BUILD_ID="$LLAMA_COMMIT:$BRIDGE_INPUT_SHA"
"$CXX" -std=c++17 -O2 -fPIC -shared -fvisibility=hidden \
  -static-libstdc++ -Wl,-z,max-page-size=16384 "-DARENA_LLAMA_BUILD_ID=\"$BUILD_ID\"" \
  -I"$STAGING/source/include" \
  -I"$STAGING/source/ggml/include" \
  android/arena_llama_bridge.cpp \
  "$(realpath "$LIB_DIR/libllama.so")" "$(realpath "$LIB_DIR/libggml.so")" "$(realpath "$LIB_DIR/libggml-base.so")" -Wl,-rpath,'$ORIGIN' \
  -o "$LIB_DIR/libarena_llama_bridge.so"

NM="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-nm"
READELF="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-readelf"
"$NM" -D --defined-only "$LIB_DIR/libllama.so" > "$STAGING/llama-symbols.txt"
for sym in llama_backend_init llama_model_load_from_file llama_model_load_from_file_ptr llama_init_from_model llama_process llama_batch_ext_init llama_batch_ext_add_token llama_batch_ext_set_pos llama_batch_ext_set_output_logits llama_sampler_init_greedy llama_get_logits_ith llama_vocab_n_tokens llama_token_to_piece llama_n_ctx llama_n_batch llama_n_ubatch llama_n_threads llama_n_threads_batch; do
  # Read the complete symbols file; with pipefail, grep -q on a live nm/awk
  # pipe could SIGPIPE the producer and incorrectly report a missing symbol.
  awk -v expected="$sym" '$NF == expected { found=1 } END { exit !found }' \
    "$STAGING/llama-symbols.txt" || {
    echo "Pinned llama.cpp ABI missing symbol $sym" >&2
    exit 1
  }
done
"$NM" -D --defined-only "$LIB_DIR/libggml-base.so" > "$STAGING/ggml-base-symbols.txt"
for sym in ggml_tensor_overhead ggml_graph_overhead_custom; do
  awk -v expected="$sym" '$NF == expected { found=1 } END { exit !found }' "$STAGING/ggml-base-symbols.txt" || {
    echo "Missing pinned ggml sizing symbol $sym" >&2; exit 1; }
done
"$NM" -D --defined-only "$LIB_DIR/libarena_llama_bridge.so" > "$STAGING/bridge-symbols.txt"
for sym in arena_llama_begin_session arena_llama_model_open arena_llama_model_open_fd arena_llama_model_close arena_llama_model_is_open arena_llama_generate_greedy arena_llama_benchmark arena_llama_benchmark_v1 arena_llama_generate_measured_v1 arena_llama_generate_legal_v1 arena_llama_request_stop arena_llama_inference_quiesced arena_llama_runtime_phase arena_llama_runtime_observation_v1 arena_llama_build_identity_v1 arena_llama_planner_metadata_v1; do
  awk -v expected="$sym" '$NF == expected { found=1 } END { exit !found }' \
    "$STAGING/bridge-symbols.txt" || {
    echo "Missing native bridge symbol $sym" >&2; exit 1
  }
done
for so in "$LIB_DIR"/*.so; do
  header="$("$READELF" -h "$so")"
  grep -Fq 'AArch64' <<< "$header"
done
printf 'Packaged pinned llama.cpp: %s\n' "$LLAMA_COMMIT"
(cd "$LIB_DIR" && sha256sum ./*.so)
