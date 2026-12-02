"""Regression checks for versioned Android APK filenames in the Worker workflow."""
from pathlib import Path

WORKFLOW = (
    Path(__file__).resolve().parents[1]
    / ".github/workflows/android-worker-apk.yml"
).read_text(encoding="utf-8")


def test_version_is_read_from_compiled_android_apk():
    assert '"$ANDROID_HOME/build-tools/36.0.0/aapt" dump badging "$apk"' in WORKFLOW
    assert "versionName=" in WORKFLOW
    assert r'[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]' in WORKFLOW


def test_filename_is_versioned_and_marked_pre_not_test():
    assert 'name="ai-chess-arena-worker-v${version}-pre${GITHUB_RUN_NUMBER}-arm64.apk"' in WORKFLOW
    assert 'cp "$apk" "dist/$name"' in WORKFLOW
    assert 'sha256sum "$name" > SHA256SUMS' in WORKFLOW
    assert "sha256sum --check SHA256SUMS" in WORKFLOW
    assert 'dist/ai-chess-arena-worker-arm64-debug.apk' not in WORKFLOW


def test_ci_artifact_is_separate_from_historical_signed_artifact():
    assert "WORKER_ANDROID_DEBUG_KEYSTORE_B64" not in WORKFLOW
    assert "name: ai-chess-arena-worker-arm64-ci-debug" in WORKFLOW
