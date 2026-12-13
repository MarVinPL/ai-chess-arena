"""Guard the Android Worker CI migration to Google's version-pinned Android CLI."""
from pathlib import Path


def test_android_worker_uses_verified_android_cli_without_sdkmanager():
    workflow = (Path(__file__).resolve().parents[1] /
                '.github/workflows/android-worker-apk.yml').read_text()
    assert 'android-actions/setup-android@' not in workflow
    assert 'sdkmanager' not in workflow
    assert 'commandlinetools-linux-17093898_latest.zip' in workflow
    assert 'c71a5ad028f8cd0ed744b0876beb0007f93d082a7ba3e215685bb2b6420da9d3' in workflow
    assert 'sha256sum --check -' in workflow
    assert '--sdk="$ANDROID_HOME" sdk install' in workflow
    for package in ('platform-tools', 'platforms/android-37.2', 'build-tools/37.0.0',
                    'ndk/30.0.16248370'):
        assert package in workflow
    assert 'test -x "$ANDROID_HOME/build-tools/37.0.0/apksigner"' in workflow
    assert 'rustup toolchain install 1.100.1 --profile minimal --no-self-update --target aarch64-linux-android' in workflow
    assert 'npx tauri android init --ci --skip-targets-install' in workflow
    assert 'python3 ../scripts/retry_http_429.py npx --no-install tauri android build --apk --target aarch64 --ci --debug' in workflow
    assert 'WORKER_ANDROID_DEBUG_KEYSTORE_B64' not in workflow
