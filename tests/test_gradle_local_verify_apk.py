"""Regression tests for scripts/gradle_local_verify_apk.sh."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from test_native_android_toolchain import elf_fixture

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/gradle_local_verify_apk.sh"
PROD_CERT = "3f0449ec3a2399ec669cce2dcbd6aa7262671345dfb983c33e2cadf4d1b0da12"
DEBUG_CERT_BYTES = b"synthetic-android-debug-cert-fixture"
DEBUG_CERT = hashlib.sha256(DEBUG_CERT_BYTES).hexdigest()


def _build_fixture(td: str, *, include_apk: bool = True, missing_lib: str | None = None,
                   bad_elf_lib: str | None = None):
    base = Path(td)
    root = base / "remote_worker_gui"
    root.mkdir()
    scripts_dir = base / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "verify_android_native.py").write_bytes(
        (ROOT / "scripts/verify_android_native.py").read_bytes()
    )

    sdk = root / "sdk/build-tools/37.0.0"
    sdk.mkdir(parents=True)

    apksigner = sdk / "apksigner"
    apksigner.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'if [ "$2" = "--verbose" ]; then\n'
        '  if [ "${MOCK_VERIFY_FAIL:-no}" = yes ]; then exit 2; fi\n'
        '  printf "%s\\n" "${MOCK_VERBOSE_OUT:-Number of signers: 1}"\n'
        'elif [ "$2" = "--print-certs" ]; then\n'
        '  if [ -n "${MOCK_CERTS_OUT+x}" ]; then\n'
        '    printf "%s\\n" "$MOCK_CERTS_OUT"\n'
        '  else\n'
        '    printf "%s %s\\n" "${MOCK_PREFIX:-Signer #1 certificate SHA-256 digest:}" "${MOCK_CERT:-}"\n'
        '  fi\n'
        '  if [ "${MOCK_LARGE_STDOUT:-yes}" = yes ]; then\n'
        "    python3 -c \"import sys; sys.stdout.write(('Signer #1 extra ' + 'x'*200 + '\\n') * 2000)\"\n"
        '  fi\n'
        '  if [ "${MOCK_PRINT_FAIL:-no}" = yes ]; then exit 2; fi\n'
        'else\n'
        '  exit 99\n'
        'fi\n',
        encoding="utf-8",
    )
    apksigner.chmod(0o755)

    aapt = sdk / "aapt"
    aapt.write_text(
        '#!/bin/sh\n'
        'printf "package: name=\'synthetic\' versionName=\'%s\'\\n" "${MOCK_VERSION:-1.2.3}"\n',
        encoding="utf-8",
    )
    aapt.chmod(0o755)

    zipalign = sdk / "zipalign"
    zipalign.write_text(
        '#!/bin/sh\n'
        '[ "$1 $2 $3 $4" = "-c -P 16 4" ] && [ "${MOCK_ALIGN:-yes}" = yes ]\n',
        encoding="utf-8",
    )
    zipalign.chmod(0o755)

    fake_bin = base / "bin"
    fake_bin.mkdir()
    keytool = fake_bin / "keytool"
    keytool.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'if [ -n "${MOCK_KEYTOOL_MARKER:-}" ]; then : > "$MOCK_KEYTOOL_MARKER"; fi\n'
        'if [ "${MOCK_KEYTOOL_FAIL:-no}" = yes ]; then exit 3; fi\n'
        'printf "%s" "${MOCK_DEBUG_CERT_PAYLOAD:-synthetic-android-debug-cert-fixture}"\n',
        encoding="utf-8",
    )
    keytool.chmod(0o755)

    (root / "android").mkdir()
    for name in ("verify_apk_launcher.py", "verify_apk_backup.py"):
        (root / "android" / name).write_text(
            'import os\nassert os.environ.get("MOCK_MANIFEST", "yes") == "yes"\n',
            encoding="utf-8",
        )

    fake_home = base / "home"
    (fake_home / ".android").mkdir(parents=True)
    (fake_home / ".android/debug.keystore").write_bytes(b"synthetic-keystore")

    runner_temp = base / "runner_temp"
    runner_temp.mkdir()

    apk = root / "src-tauri/gen/android/app/build/outputs/apk/universal/debug/app-universal-debug.apk"
    apk.parent.mkdir(parents=True)
    if include_apk:
        with zipfile.ZipFile(apk, "w") as zf:
            for lib in ("llama", "ggml", "ggml-base", "ggml-cpu-android_armv8.0_1", "ggml-cpu-android_armv8.2_1", "ggml-cpu-android_armv8.2_2", "ggml-cpu-android_armv8.6_1", "arena_llama_bridge", "arena_worker_lib"):
                if lib == missing_lib:
                    continue
                align = 4096 if lib == bad_elf_lib else 16384
                zf.writestr(f"lib/arm64-v8a/lib{lib}.so", elf_fixture(align=align))

    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(fake_home),
        "ANDROID_HOME": str(root / "sdk"),
        "RUNNER_TEMP": str(runner_temp),
        "MOCK_CERT": DEBUG_CERT,
    }
    return root, runner_temp, env


def test_gradle_local_verify_apk_contract_and_syntax():
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'verify --print-certs "$apk" |' not in text
    assert 'certs="$("$signer" verify --print-certs "$apk")"' in text
    assert (
        'signed_cert="$(awk \'sub(/^(Signer #1|V[123](\\.[0-9]+)? Signer:) certificate SHA-256 digest: /, "") '
        '{print; exit}\' <<< "$certs")"'
    ) in text
    assert '[[ "$signed_cert" =~ ^[0-9a-f]{64}$ ]]' in text
    assert f'test "$signed_cert" != {PROD_CERT}' in text
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_gradle_local_verify_apk_accepts_legacy_and_build_tools_37_prefixes_with_large_stdout():
    prefixes = (
        "Signer #1 certificate SHA-256 digest:",
        "V1 Signer: certificate SHA-256 digest:",
        "V2 Signer: certificate SHA-256 digest:",
        "V3 Signer: certificate SHA-256 digest:",
        "V3.0 Signer: certificate SHA-256 digest:",
        "V3.1 Signer: certificate SHA-256 digest:",
    )
    with tempfile.TemporaryDirectory() as td:
        root, runner_temp, base_env = _build_fixture(td)
        for prefix in prefixes:
            res = subprocess.run(
                ["bash", str(SCRIPT)],
                cwd=root,
                env={**base_env, "MOCK_PREFIX": prefix, "MOCK_CERT": DEBUG_CERT, "MOCK_LARGE_STDOUT": "yes"},
                capture_output=True,
                text=True,
            )
            assert res.returncode == 0, (prefix, res.stdout, res.stderr)
            assert "compile-only: verified versionName=1.2.3" in res.stdout
            assert list(runner_temp.glob("android-ci-sha256.*")) == []

        # Leading SourceStamp / public key lines must be skipped in favor of actual signer certificate.
        mixed_output = "\n".join([
            f"SourceStamp certificate SHA-256 digest: {'b' * 64}",
            f"V2 Signer: public key SHA-256 digest: {'c' * 64}",
            f"V2 Signer: certificate SHA-256 digest: {DEBUG_CERT}",
        ])
        res = subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=root,
            env={**base_env, "MOCK_CERTS_OUT": mixed_output, "MOCK_LARGE_STDOUT": "yes"},
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, (res.stdout, res.stderr)
        assert "compile-only: verified versionName=1.2.3" in res.stdout


def test_gradle_local_verify_apk_rejects_untrusted_prefixes_errors_digests_and_prod_key():
    with tempfile.TemporaryDirectory() as td:
        root, _, base_env = _build_fixture(td)

        # Unacceptable prefixes (SourceStamp, public key, Signer #2, V4 Signer).
        for bad_prefix in (
            "SourceStamp certificate SHA-256 digest:",
            "V2 Signer: public key SHA-256 digest:",
            "V3.0 Signer: public key SHA-256 digest:",
            "Signer #2 certificate SHA-256 digest:",
            "V4 Signer: certificate SHA-256 digest:",
        ):
            res = subprocess.run(
                ["bash", str(SCRIPT)],
                cwd=root,
                env={**base_env, "MOCK_PREFIX": bad_prefix, "MOCK_CERT": DEBUG_CERT},
                capture_output=True,
                text=True,
            )
            assert res.returncode != 0, (bad_prefix, res.stdout, res.stderr)

        # Non-zero exit from apksigner --print-certs must fail even if stdout had a valid digest.
        res = subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=root,
            env={**base_env, "MOCK_PREFIX": "V2 Signer: certificate SHA-256 digest:",
                 "MOCK_CERT": DEBUG_CERT, "MOCK_PRINT_FAIL": "yes"},
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0, (res.stdout, res.stderr)

        # Empty and malformed SHA-256 digests must be rejected.
        for bad_digest in ("", "not-a-sha256", "A" * 64, "a" * 63, "a" * 65, f"{DEBUG_CERT} extra"):
            res = subprocess.run(
                ["bash", str(SCRIPT)],
                cwd=root,
                env={**base_env, "MOCK_PREFIX": "V2 Signer: certificate SHA-256 digest:",
                     "MOCK_CERT": bad_digest},
                capture_output=True,
                text=True,
            )
            assert res.returncode != 0, (bad_digest, res.stdout, res.stderr)

        # Production signing certificate must be rejected explicitly before keytool is even called.
        marker = Path(td) / "keytool.called"
        res = subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=root,
            env={**base_env, "MOCK_PREFIX": "V2 Signer: certificate SHA-256 digest:",
                 "MOCK_CERT": PROD_CERT, "MOCK_KEYTOOL_MARKER": str(marker)},
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0, (res.stdout, res.stderr)
        assert not marker.exists(), "production cert must fail before keytool comparison"

        # Valid non-production digest that differs from debug.keystore must fail.
        other_cert = "b" * 64
        assert other_cert != DEBUG_CERT and other_cert != PROD_CERT
        res = subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=root,
            env={**base_env, "MOCK_PREFIX": "V3.0 Signer: certificate SHA-256 digest:",
                 "MOCK_CERT": other_cert},
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0, (res.stdout, res.stderr)


def test_gradle_local_verify_apk_preserves_existing_apk_checks():
    for case in ("missing", "alignment", "library", "elf", "manifest", "verify_fail", "two_signers", "version"):
        with tempfile.TemporaryDirectory() as td:
            root, _, base_env = _build_fixture(
                td,
                include_apk=(case != "missing"),
                missing_lib="ggml" if case == "library" else None,
                bad_elf_lib="llama" if case == "elf" else None,
            )
            overrides = {
                "MOCK_PREFIX": "V2 Signer: certificate SHA-256 digest:",
                "MOCK_ALIGN": "no" if case == "alignment" else "yes",
                "MOCK_MANIFEST": "no" if case == "manifest" else "yes",
                "MOCK_VERIFY_FAIL": "yes" if case == "verify_fail" else "no",
                "MOCK_VERBOSE_OUT": "Number of signers: 2" if case == "two_signers" else "Number of signers: 1",
                "MOCK_VERSION": "bad" if case == "version" else "1.2.3",
            }
            res = subprocess.run(
                ["bash", str(SCRIPT)],
                cwd=root,
                env={**base_env, **overrides},
                capture_output=True,
                text=True,
            )
            assert res.returncode != 0, (case, res.stdout, res.stderr)
