"""Regression checks for versioned Android APK filenames in the Worker workflow."""
from pathlib import Path

WORKFLOW = (
    Path(__file__).resolve().parents[1]
    / ".github/workflows/android-worker-apk.yml"
).read_text(encoding="utf-8")


def test_version_is_read_from_compiled_android_apk():
    assert '"$ANDROID_HOME/build-tools/37.0.0/aapt" dump badging "$apk"' in WORKFLOW
    assert "versionName=" in WORKFLOW
    assert r'[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]' in WORKFLOW


def test_compile_only_keeps_actual_version_and_digest_not_release_filename():
    assert 'sha256sum -- "$apk" > "$checksum"' in WORKFLOW
    assert 'sha256sum --check "$checksum"' in WORKFLOW
    assert "verified versionName=%s" in WORKFLOW
    assert 'cat "$checksum"' in WORKFLOW
    assert 'cp "$apk"' not in WORKFLOW
    assert "mkdir -p dist" not in WORKFLOW


def test_ci_has_no_apk_artifact_or_historical_signing_key():
    assert "WORKER_ANDROID_DEBUG_KEYSTORE_B64" not in WORKFLOW
    assert "actions/upload-artifact" not in WORKFLOW
    assert "ai-chess-arena-worker-arm64-ci-debug" not in WORKFLOW
