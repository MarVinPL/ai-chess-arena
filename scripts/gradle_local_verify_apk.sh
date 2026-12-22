#!/usr/bin/env bash
set -euo pipefail
apk=src-tauri/gen/android/app/build/outputs/apk/universal/debug/app-universal-debug.apk
test -s "$apk"
"$ANDROID_HOME/build-tools/37.0.0/zipalign" -c -P 16 4 "$apk"
python3 -I ../scripts/verify_android_native.py "$apk"
entries="$(unzip -Z1 "$apk")"
for name in llama ggml ggml-base ggml-cpu-android_armv8.0_1 ggml-cpu-android_armv8.2_1 ggml-cpu-android_armv8.2_2 ggml-cpu-android_armv8.6_1 arena_llama_bridge; do
  grep -Fxq "lib/arm64-v8a/lib${name}.so" <<< "$entries"
done
python3 android/verify_apk_launcher.py "$apk"
python3 android/verify_apk_backup.py "$ANDROID_HOME/build-tools/37.0.0/aapt" "$apk"
signer="$ANDROID_HOME/build-tools/37.0.0/apksigner"
test -x "$signer"
verified="$("$signer" verify --verbose "$apk")"
printf '%s\n' "$verified"
grep -Fx "Number of signers: 1" <<< "$verified"
certs="$("$signer" verify --print-certs "$apk")"
signed_cert="$(awk 'sub(/^(Signer #1|V[123](\.[0-9]+)? Signer:) certificate SHA-256 digest: /, "") {print; exit}' <<< "$certs")"
[[ "$signed_cert" =~ ^[0-9a-f]{64}$ ]]
test "$signed_cert" != 3f0449ec3a2399ec669cce2dcbd6aa7262671345dfb983c33e2cadf4d1b0da12
debug_cert="$(keytool -exportcert -alias androiddebugkey -keystore "$HOME/.android/debug.keystore" -storepass android | sha256sum | cut -d ' ' -f 1)"
test "$signed_cert" = "$debug_cert"
# Read the actual version from the built Android package,
# never a hardcoded workflow version or an untrusted PR input.
badging="$("$ANDROID_HOME/build-tools/37.0.0/aapt" dump badging "$apk")"
version="$(sed -n "s/^package:.*versionName='\([^']*\)'.*/\1/p" <<< "$badging" | head -n 1)"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
  echo "::error::Unsupported Android APK versionName"; exit 1;
}
# Keep the actual version and SHA-256 in the job log; no binary
# artifact or build directory leaves this runner.
checksum="$(mktemp "$RUNNER_TEMP/android-ci-sha256.XXXXXX")"
trap 'rm -f -- "$checksum"' EXIT
sha256sum -- "$apk" > "$checksum"
sha256sum --check "$checksum"
printf 'compile-only: verified versionName=%s\n' "$version"
cat "$checksum"
