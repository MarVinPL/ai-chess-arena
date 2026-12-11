#!/usr/bin/env bash
# Offline synthetic JVM fixture. No APK, no device, no real Keystore access.
set -euo pipefail
test -n "$KOTLIN_COMPILER_CP"
test -f "$KOTLIN_STDLIB"
test -f "$ANDROID_JAR"
root="$(cd "$(dirname "$0")/../../.." && pwd)"
fixture="$root/tests/android/credential-diagnostic"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$tmp/kotlin" "$tmp/java"
java -Xmx384m -cp "$KOTLIN_COMPILER_CP" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler \
    -no-stdlib -no-reflect -jvm-target 17 \
    -classpath "$KOTLIN_STDLIB:$ANDROID_JAR" -d "$tmp/kotlin" \
    "$root/remote_worker_gui/android/WorkerCredentialVault.kt"
javac -cp "$tmp/kotlin:$KOTLIN_STDLIB:$ANDROID_JAR" -d "$tmp/java" \
    "$fixture/android/content/Context.java" "$fixture/android/content/SharedPreferences.java" \
    "$fixture/android/util/Base64.java" "$fixture/CredentialDiagnosticFixture.java"
java -cp "$tmp/java:$tmp/kotlin:$KOTLIN_STDLIB:$ANDROID_JAR" CredentialDiagnosticFixture
