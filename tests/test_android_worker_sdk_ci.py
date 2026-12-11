"""Ensure Android Worker CI installs stable SDK through the verified Android CLI."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_android_sdk_installer_uses_available_api_36_platform():
    workflow = (ROOT / ".github/workflows/android-worker-apk.yml").read_text(encoding="utf-8")
    assert "sdkmanager" not in workflow
    assert 'android="$ANDROID_HOME/cmdline-tools/22.0/bin/android"' in workflow
    assert 'platform-tools platforms/android-37.0 build-tools/36.0.0 ndk/27.2.12479018' in workflow
    assert 'sha256sum --check -' in workflow
    assert 'sdk install' in workflow

    assert 'test -s "$ANDROID_HOME/platforms/android-37.0/android.jar"' in workflow
    assert 'test -d "$ANDROID_HOME/ndk/27.2.12479018"' in workflow
    assert '"platforms;android-37"' not in workflow


def test_only_reviewed_android_workflow_changes_trigger_builds():
    parent = (ROOT / ".github/workflows/worker-multiplatform.yml").read_text(encoding="utf-8")
    assert parent.count("  workflow_dispatch:") == 1
    assert "expected_source_sha:" in parent
    assert "scripts/android_manual_ci_guard.sh" in parent
    assert "    paths:" in parent
    assert "      - '.github/workflows/android-worker-apk.yml'" in parent
    assert "      - '.github/workflows/worker-multiplatform.yml'" in parent
    assert "      - '.github/workflows/**'" not in parent
