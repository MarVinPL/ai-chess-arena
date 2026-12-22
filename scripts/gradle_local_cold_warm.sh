#!/usr/bin/env bash
# Explicitly approved hosted-only execution. Never use a GitHub cache action.
set -euo pipefail
umask 077
test "${ACTIONS_CACHE_MODE:-}" = none
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${RUNNER_OS:-}" = Linux
test "${RUNNER_ARCH:-}" = X64
test "${GITHUB_EVENT_NAME:-}" = workflow_dispatch
test "${GITHUB_RUN_ATTEMPT:-}" = 1
test "${GITHUB_REPOSITORY:-}" = MarVinPL/ai-chess-arena
test "${GITHUB_REF:-}" = refs/heads/feat/issue-508-ci-toolchain
[[ "${EXPECTED_SHA:-}" =~ ^[0-9a-f]{40}$ ]]
test "$EXPECTED_SHA" = "$GITHUB_SHA"
root="$(git rev-parse --show-toplevel)"
test "$(git -C "$root" rev-parse HEAD)" = "$EXPECTED_SHA"
test -z "$(git -C "$root" status --porcelain --untracked-files=no --ignore-submodules=all)"
admit() { python3 -I "$root/scripts/hosted_disk_admission.py" "$@"; }
case "${ARENA_HOSTED_MODE:-}" in
  configure) admit configure ;;
  cold-warm) admit cold ;;
  *) echo "Invalid hosted proof mode" >&2; exit 1 ;;
esac
base="$(mktemp -d "$RUNNER_TEMP/arena-gradle-local.XXXXXX")"
cold="$base/cold"
warm="$base/warm"
second="$base/source"
mkdir "$cold" "$warm" "$base/npm"
cleanup() {
  local rc=$?
  trap - EXIT
  if test -d "$second"; then git -C "$root" worktree remove --force "$second" || rc=1; fi
  rm -rf --one-file-system -- "$base" || rc=1
  exit "$rc"
}
trap cleanup EXIT
export NPM_CONFIG_CACHE="$base/npm"
export GRADLE_OPTS="${GRADLE_OPTS:-} -Dorg.gradle.daemon=false -Dorg.gradle.caching=false"
export GRADLE_USER_HOME="$cold"
export CARGO_BUILD_JOBS=2
helper="$root/scripts/gradle_toolchain.py"
pin="$root/.github/gradle-cache/gradle-wrapper.properties"
python3 -I "$helper" stage --pin "$pin" --staging "$base/toolchain"
module_helper="$root/scripts/tauri_android_module.py"
python3 -I "$module_helper" stage --staging "$base/toolchain"
# Setup/checkout from exact commit; warm regenerates from clean source.
git -C "$root" worktree add --detach "$second" "$EXPECTED_SHA"
test "$(git -C "$second" rev-parse HEAD)" = "$EXPECTED_SHA"
prepare() {
  npm ci "$@"
  npx --no-install tauri android init --ci --skip-targets-install
  python3 android/inject_package_installer.py
  python3 android/force_extracted_native_libs.py
  bash android/install_pawn_icons.sh
  python3 -I "$helper" prepare --worker . --pin "$pin" --staging "$base/toolchain"
  python3 -I "$module_helper" prepare --worker . --staging "$base/toolchain"
}
fingerprint() {
  python3 -I "$root/scripts/native_android_toolchain.py" verify >&2
  python3 -I "$helper" verify --worker "$1/remote_worker_gui" --pin "$pin"
  (cd "$1"; GITHUB_OUTPUT="$base/fingerprint.out" python3 scripts/gradle_dependency_cache_key.py --android-platform 37.2)
}
apk=src-tauri/gen/android/app/build/outputs/apk/universal/debug/app-universal-debug.apk
native=src-tauri/gen/android/app/src/main/jniLibs/arm64-v8a
if test "$ARENA_HOSTED_MODE" = configure; then
  # Only configuration tasks. Never synthesize Tauri-generated declarations;
  # if the real CLI does not emit them, this mode fails closed.
  for source in "$root" "$second"; do
    if test "$source" = "$root"; then export GRADLE_USER_HOME="$cold"; else export GRADLE_USER_HOME="$warm"; fi
    cd "$source/remote_worker_gui"
    admit configure
    prepare
    python3 -I "$module_helper" verify --worker . --generated
    (cd src-tauri/gen/android
     bash ./gradlew --no-daemon --warning-mode all -Pandroid.debug.obsoleteApi=true help tasks --all :app:buildEnvironment :tauri-android:buildEnvironment)
    (cd src-tauri/gen/android
     bash ./gradlew --no-daemon --dry-run --warning-mode all :app:assembleUniversalDebug)
    python3 -I "$module_helper" verify --worker . --generated --allow-build
    test ! -e "$apk"
    admit checkpoint
  done
  echo CONFIGURE_ONLY_COMPLETED_NOT_APK_PROOF
  exit 0
fi
cd "$root/remote_worker_gui"
test ! -e "$cold/caches/modules-2"
prepare
bash android/build_embedded_llama.sh
cold_key="$(fingerprint "$root")"
[[ "$cold_key" =~ ^arena-gradle-modules-v3-Linux-X64-[a-f0-9]{64}$ ]]
test ! -e "$cold/caches/modules-2"
test ! -e "$apk"
python3 -I "$helper" verify --worker . --pin "$pin"
python3 -I "$module_helper" verify --worker .
python3 ../scripts/retry_http_429.py npx --no-install tauri android build --apk --target aarch64 --ci --debug
python3 -I "$helper" verify-resolved --worker . --pin "$pin" --gradle-home "$GRADLE_USER_HOME"
python3 -I "$module_helper" verify --worker . --generated --allow-build
test -s "$apk"
echo COLD_APK_VERIFICATION
bash "$root/scripts/gradle_local_verify_apk.sh"
(cd src-tauri/gen/android; bash ./gradlew --offline --stop)
# Snapshot only modules-2 and wrapper/dists, not Gradle project outputs.
admit snapshot --cold "$cold" --warm "$warm"
python3 "$root/scripts/gradle_local_snapshot.py" "$cold" "$warm" "$base/manifest.json"
admit checkpoint
(cd "$native"; sha256sum lib{llama,ggml,ggml-base,ggml-cpu-android_armv8.0_1,ggml-cpu-android_armv8.2_1,ggml-cpu-android_armv8.2_2,ggml-cpu-android_armv8.6_1,arena_llama_bridge}.so) > "$base/native.sha256"
# Prevent the warm build from silently using the original Gradle home.
mv "$cold" "$base/cold-retired"
rm -rf --one-file-system -- "$base/cold-retired"
admit warm
export GRADLE_USER_HOME="$warm"
export CARGO_NET_OFFLINE=true
cd "$second/remote_worker_gui"
prepare --offline
mkdir -p "$native"
for lib in llama ggml ggml-base ggml-cpu-android_armv8.0_1 ggml-cpu-android_armv8.2_1 ggml-cpu-android_armv8.2_2 ggml-cpu-android_armv8.6_1 arena_llama_bridge; do
  cp "$root/remote_worker_gui/$native/lib${lib}.so" "$native/"
done
(cd "$native"; sha256sum --check "$base/native.sha256")
warm_key="$(fingerprint "$second")"
test "$cold_key" = "$warm_key"
# Revalidate the transferred bytes immediately before using Gradle.
PYTHONPATH="$root/scripts" PYTHONDONTWRITEBYTECODE=1 python3 - "$warm" "$base/manifest.json" <<'PY'
import json,sys
from pathlib import Path
from gradle_local_snapshot import inventory
assert inventory(Path(sys.argv[1])) == json.loads(Path(sys.argv[2]).read_text())
PY
test ! -e "$apk"
mkdir "$warm/init.d"
cat > "$warm/init.d/arena-offline.gradle" <<'GRADLE'
gradle.startParameter.offline = true
gradle.startParameter.rerunTasks = true
gradle.startParameter.buildCacheEnabled = false
gradle.settingsEvaluated {
    if (!gradle.startParameter.offline) throw new GradleException("offline required")
    println("ARENA_LOCAL_GRADLE_OFFLINE_ENFORCED=true")
}
GRADLE
python3 -I "$helper" verify --worker . --pin "$pin"
python3 -I "$module_helper" verify --worker .
npx --no-install tauri android build --apk --target aarch64 --ci --debug 2>&1 | tee "$base/warm.log"
python3 -I "$helper" verify-resolved --worker . --pin "$pin" --gradle-home "$GRADLE_USER_HOME"
python3 -I "$module_helper" verify --worker . --generated --allow-build
grep -Fx 'ARENA_LOCAL_GRADLE_OFFLINE_ENFORCED=true' "$base/warm.log"
test -s "$apk"
# Use the existing compile-only verifier body, not the release signer.
bash "$root/scripts/gradle_local_verify_apk.sh"
(cd src-tauri/gen/android; bash ./gradlew --offline --stop)
PYTHONPATH="$root/scripts" PYTHONDONTWRITEBYTECODE=1 python3 - "$warm" <<'PY_BUDGET'
from pathlib import Path
from gradle_local_snapshot import inventory
import sys
print("WARM_DEPENDENCY_BYTES=" + str(inventory(Path(sys.argv[1]))["bytes"]))
PY_BUDGET
admit checkpoint
echo "LOCAL_GRADLE_COLD_WARM_OFFLINE_OK fingerprint=$warm_key"
# Cold Gradle home, snapshot and warm outputs remain ephemeral.
