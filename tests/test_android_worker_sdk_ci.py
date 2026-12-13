"""Ensure Android Worker CI installs stable SDK through the verified Android CLI."""
from pathlib import Path
import subprocess
import os

ROOT = Path(__file__).resolve().parents[1]


def test_android_sdk_installer_uses_qualified_app_and_library_platforms():
    workflow = (ROOT / ".github/workflows/android-worker-apk.yml").read_text(encoding="utf-8")
    assert "sdkmanager" not in workflow
    assert 'android="$ANDROID_HOME/cmdline-tools/24.0/bin/android"' in workflow
    assert 'platform-tools@37.0.3 platforms/android-37.2@2 platforms/android-36@2 build-tools/37.0.0@37.0.0 build-tools/36.0.0@36.0.0' in workflow
    assert 'sha256sum --check -' in workflow
    assert 'sdk install' in workflow

    assert 'test -s "$ANDROID_HOME/platforms/android-37.2/android.jar"' in workflow
    assert 'test -d "$ANDROID_HOME/ndk/30.0.16248370"' in workflow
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


def test_all_active_sdk_paths_use_exact_stable_versions():
    expected = "platform-tools@37.0.3 platforms/android-37.2@2 platforms/android-36@2 build-tools/37.0.0@37.0.0 build-tools/36.0.0@36.0.0"
    for filename, build_count, cli_count in (
        ("android-worker-apk.yml", 1, 1),
        ("gradle-dependencies-warmup.yml", 3, 3),
        ("worker-android-trusted-release.yml", 1, 3),
    ):
        workflow = (ROOT / ".github/workflows" / filename).read_text()
        assert workflow.count(expected) == build_count
        assert workflow.count("native_android_toolchain.py" + (chr(34) if "trusted" in filename else "") + " bootstrap") == build_count
        assert workflow.count("commandlinetools-linux-17093898_latest.zip") == cli_count
        assert workflow.count("c71a5ad028f8cd0ed744b0876beb0007f93d082a7ba3e215685bb2b6420da9d3") == cli_count
        assert workflow.count("004febf4fc1c08a429c3a8bb9811ce5b48c69652") == cli_count
        assert "platform-tools@37.0.4" not in workflow
        assert "--canary" not in workflow and "--beta" not in workflow
        assert "cmdline-tools/22.0" not in workflow
        assert "15859902" not in workflow
        assert workflow.count('platform-tools/source.properties")') == build_count
    release = (ROOT / ".github/workflows/worker-android-trusted-release.yml").read_text()
    tail = release.split("\n  attest:", 1)[1]
    assert tail.count("sdk install build-tools/37.0.0@37.0.0") == 2
    assert "platform-tools@" not in tail
    assert "gradle_toolchain.py" not in tail


def test_revision_guard_accepts_whitespace_and_rejects_drift(tmp_path):
    workflow = (ROOT / ".github/workflows/android-worker-apk.yml").read_text()
    guard = next(line.strip() for line in workflow.splitlines()
                 if 'test "$(sed' in line and 'platform-tools/source.properties' in line)
    path = tmp_path / "platform-tools/source.properties"
    path.parent.mkdir()
    for data, valid in (
        ("Pkg.Revision=37.0.3\n", True),
        (" Pkg.Revision = 37.0.3  \n", True),
        ("Pkg.Revision=37.0.4\n", False),
        ("Pkg.Revision=37.0.3\nPkg.Revision=37.0.3\n", False),
        ("Pkg.Desc=not-a-version\n", False),
    ):
        path.write_text(data)
        result = subprocess.run(["bash", "-ec", guard], capture_output=True,
                                env={**os.environ, "ANDROID_HOME": str(tmp_path)})
        assert (result.returncode == 0) == valid
