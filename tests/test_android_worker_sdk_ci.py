"""Ensure Android Worker CI installs stable SDK through the verified Android CLI."""
from pathlib import Path
import subprocess
import os
import re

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


def test_apksigner_print_certs_avoids_pipefail_sigpipe(tmp_path):
    workflow = (ROOT / ".github/workflows/android-worker-apk.yml").read_text(encoding="utf-8")
    assert 'verify --print-certs "$apk" |' not in workflow
    assert 'certs="$("$signer" -J-enable-native-access=ALL-UNNAMED verify --print-certs "$apk")"' in workflow
    step = workflow.split("      - name: Verify signature and SHA-256\n", 1)[1].split("\n      - ", 1)[0]
    lines = [line.strip() for line in step.splitlines()
             if 'certs="$("$signer" -J-enable-native-access=ALL-UNNAMED verify --print-certs "$apk")"' in line
             or 'signed_cert="$(awk' in line
             or '[[ "$signed_cert" =~' in line]
    assert len(lines) == 3
    snippet = "set -euo pipefail\n" + "\n".join(lines) + "\nprintf '%s\\n' \"$signed_cert\"\n"

    signer = tmp_path / "apksigner"
    signer.write_text(
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        'if [ "${MOCK_FAIL:-no}" = yes ]; then exit 2; fi\n'
        'printf "%s %s\\n" "${MOCK_PREFIX:-Signer #1 certificate SHA-256 digest:}" "$MOCK_CERT"\n'
        'python3 -c "import sys; sys.stdout.write((\'Signer #1 extra \' + \'x\'*200 + \'\\n\') * 2000)"\n',
        encoding="utf-8",
    )
    signer.chmod(0o755)
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"apk")

    digest = "a" * 64
    base_env = {**os.environ, "signer": str(signer), "apk": str(apk)}
    ok = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True,
                        env={**base_env, "MOCK_CERT": digest})
    assert ok.returncode == 0, (ok.stdout, ok.stderr)
    assert ok.stdout.strip() == digest

    bad_exit = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True,
                              env={**base_env, "MOCK_CERT": digest, "MOCK_FAIL": "yes"})
    assert bad_exit.returncode != 0

    bad_digest = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True,
                                env={**base_env, "MOCK_CERT": "not-a-sha256"})
    assert bad_digest.returncode != 0

    for prefix in ("V2 Signer: certificate SHA-256 digest:", "V3.0 Signer: certificate SHA-256 digest:"):
        v_ok = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True,
                              env={**base_env, "MOCK_PREFIX": prefix, "MOCK_CERT": digest})
        assert v_ok.returncode == 0, (prefix, v_ok.stdout, v_ok.stderr)
        assert v_ok.stdout.strip() == digest

    for bad_prefix in ("SourceStamp certificate SHA-256 digest:", "V2 Signer: public key SHA-256 digest:"):
        v_bad = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True,
                               env={**base_env, "MOCK_PREFIX": bad_prefix, "MOCK_CERT": digest})
        assert v_bad.returncode != 0, (bad_prefix, v_bad.stdout, v_bad.stderr)


def test_trusted_release_reads_signer_digest_from_apksigner_37_output():
    release = (ROOT / ".github/workflows/worker-android-trusted-release.yml").read_text(encoding="utf-8")
    assert "sed -n 's/^Signer #1 certificate SHA-256 digest: //p'" not in release
    line = next(line.strip() for line in release.splitlines()
                if line.strip().startswith('cert="$(awk '))
    script = "set -euo pipefail\ncerts=\"$(cat)\"\n" + line + "\nprintf '%s' \"$cert\"\n"
    digest = "3f0449ec3a2399ec669cce2dcbd6aa7262671345dfb983c33e2cadf4d1b0da12"
    for prefix in ("Signer #1 certificate SHA-256 digest:", "V3.0 Signer: certificate SHA-256 digest:"):
        out = subprocess.run(["bash", "-c", script], input=f"{prefix.split(' certificate')[0]} certificate DN: CN=Android Debug\n{prefix} {digest}\n",
                             capture_output=True, text=True, check=True).stdout
        assert out == digest
    for bad in ("SourceStamp certificate SHA-256 digest:", "V2 Signer: public key SHA-256 digest:"):
        out = subprocess.run(["bash", "-c", script], input=f"{bad} {digest}\n",
                             capture_output=True, text=True, check=True).stdout
        assert out == ""


def test_trusted_release_changes_rebuild_android_on_main():
    parent = (ROOT / ".github/workflows/worker-multiplatform.yml").read_text(encoding="utf-8")
    assert parent.count("- '.github/workflows/worker-android-trusted-release.yml'") == 3


def test_installed_inputs_measure_the_cmdline_tools_that_ci_installs():
    root = Path(__file__).resolve().parents[1]
    script = (root / "scripts/worker_installed_inputs.py").read_text()
    workflow = (root / ".github/workflows/android-worker-apk.yml").read_text()
    version = re.search(r'sdk / "cmdline-tools/([0-9.]+)"', script)[1]
    assert f"$ANDROID_HOME/cmdline-tools/{version}" in workflow
