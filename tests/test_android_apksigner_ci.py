"""Regression checks for locating APK signature verifier in Android CI."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "android-worker-apk.yml"


def test_android_apksigner_comes_from_installed_sdk_build_tools():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert 'signer="$ANDROID_HOME/build-tools/36.0.0/apksigner"' in text
    assert 'test -x "$signer"' in text
    assert '"$signer" verify --verbose "$apk"' in text
    assert '          apksigner verify --verbose "$apk"' not in text


def test_apk_is_verified_locally_without_artifact_upload():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.index('"$signer" verify --verbose "$apk"') < text.index('sha256sum -- "$apk"')
    assert 'sha256sum --check "$checksum"' in text
    assert "actions/upload-artifact" not in text
    assert not any(line.strip() == "workflow_dispatch:" for line in text.splitlines())


def test_android_policy_edits_trigger_real_build():
    parent = (ROOT / ".github/workflows/worker-multiplatform.yml").read_text(encoding="utf-8")
    assert parent.count("  workflow_dispatch:") == 1
    assert "expected_source_sha:" in parent
    assert "scripts/android_manual_ci_guard.sh" in parent
    for name in ("android-worker-apk.yml", "worker-multiplatform.yml"):
        assert parent.count("      - '.github/workflows/" + name + "'") == 3
