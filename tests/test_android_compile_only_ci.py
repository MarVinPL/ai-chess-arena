"""#441 A: real compile-only CI on PR and main, not a release workflow."""
from pathlib import Path
import os
import re
import subprocess
import tempfile
import textwrap
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows"
CALLER = (WF / "worker-multiplatform.yml").read_text()
BUILD = (WF / "android-worker-apk.yml").read_text()
POLICY = {".github/workflows/android-worker-apk.yml", ".github/workflows/worker-multiplatform.yml"}
# The trusted release workflow also rebuilds Android on main: a Latest release
# requires android_main / apk on the exact main commit that changed it.
ANDROID_POLICY = POLICY | {".github/gradle-cache/gradle-wrapper.properties",
                           ".github/workflows/worker-android-trusted-release.yml"}
CERT = "3f0449ec3a2399ec669cce2dcbd6aa7262671345dfb983c33e2cadf4d1b0da12"


def test_compile_only_exact_routing_and_real_build_on_both_events():
    trigger = CALLER.split("\npermissions:", 1)[0]
    for event in ("push", "pull_request"):
        section = trigger.split(f"  {event}:\n", 1)[1].split("\n  pull_request:", 1)[0]
        assert "branches: [main]" in section
        assert {p for p in re.findall(r"^      - '([^']+)'$", section, re.M)
                if p.startswith(".github/")} == ANDROID_POLICY
    filters = CALLER.split("          filters: |\n", 1)[1].split("      - name: Select", 1)[0]
    android = filters.split("            android:\n", 1)[1]
    assert {p for p in re.findall(r"^              - '([^']+)'$", android, re.M)
            if p.startswith(".github/")} == ANDROID_POLICY
    assert ".github/workflows/" not in filters.split("            android:\n", 1)[0]
    assert ".github/gradle-cache/" not in filters.split("            android:\n", 1)[0]
    assert "scripts/gradle_toolchain.py" not in filters.split("            android:\n", 1)[0]
    assert "'scripts/gradle_toolchain.py'" in android
    selector = textwrap.dedent(CALLER.split("      - name: Select only changed platforms\n", 1)[1]
                              .split("        run: |\n", 1)[1].split("\n\n  linux:", 1)[0])
    with tempfile.TemporaryDirectory() as td:
        output = Path(td) / "output"
        for shared, linux, windows, android, expected in [
            ("false", "false", "false", "true", ("false", "false", "true")),
            ("false", "false", "false", "false", ("false", "false", "false")),
            ("true", "false", "false", "false", ("true", "true", "true")),
            ("false", "true", "false", "false", ("true", "false", "false")),
            ("false", "false", "true", "false", ("false", "true", "false")),
        ]:
            output.write_text("")
            subprocess.run(["bash", "-e", "-c", selector], check=True,
                env={**os.environ, "GITHUB_OUTPUT": str(output), "SHARED": shared,
                     "LINUX": linux, "WINDOWS": windows, "ANDROID": android})
            assert output.read_text().splitlines() == [f"{k}={v}" for k, v in zip(
                ("linux", "windows", "android"), expected)]
    assert "false && needs.detect.outputs.linux == 'true'" in CALLER
    assert "if: needs.detect.outputs.worker_source == 'true' && needs.detect.outputs.windows == 'true'" in CALLER
    for job, event in (("android", "pull_request"), ("android_main", "push")):
        section = CALLER.split(f"\n  {job}:\n", 1)[1].split("\n\n  ", 1)[0]
        assert "needs.detect.outputs.worker_source == 'true'" in section
        assert "needs.detect.outputs.android == 'true'" in section
        assert f"github.event_name == '{event}'" in section
        assert "uses: ./.github/workflows/android-worker-apk.yml" in section
        assert "contents: read" in section and "secrets:" not in section
    assert "github.ref == 'refs/heads/main'" in CALLER.split("\n  android_main:", 1)[1]
    assert "continue-on-error:" not in BUILD
    assert "npx --no-install tauri android build --apk --target aarch64 --ci\n" in BUILD
    assert BUILD.index("Compile Android Worker") < BUILD.index("Verify signature and SHA-256")
    rust = (WF / "worker-rust-tests.yml").read_text()
    assert all(f"      - '{p}'" in rust for p in POLICY)


def test_compile_only_has_no_binary_publication_or_post_build_cache_save():
    assert BUILD.count("  workflow_call:") == 1
    assert "workflow_dispatch:" not in "\n".join(l for l in BUILD.splitlines() if not l.startswith("#"))
    assert "secrets:" not in BUILD and "secrets." not in BUILD
    assert "contents: write" not in BUILD and "actions: write" not in BUILD
    assert "actions/upload-artifact" not in BUILD and "gh release" not in BUILD
    assert "mkdir -p dist" not in BUILD and 'cp "$apk"' not in BUILD
    # Verified action-source saves occur before application initialization.
    saves = [s for s in BUILD.split("      - ")[1:] if "uses: actions/cache/save@" in s]
    assert len(saves) == 2
    assert {re.search(r"^          path: (.+)$", s, re.M).group(1) for s in saves} == {
        ".github/actions/setup-node", ".github/actions/setup-java"}
    assert BUILD.rindex("uses: actions/cache/save@") < BUILD.index("Initialize Android Worker")
    assert "package-manager-cache: false" in BUILD
    assert "cache: npm" not in BUILD
    assert "cache-jdk: false" in BUILD
    assert "save-if: 'false'" in BUILD.split("uses: swatinem/rust-cache@d1527c8f67ef9af357290475d4af4b0fab8f12e0", 1)[1].split("      - name:", 1)[0]
    assert set(re.findall(r"^          path: (.+)$", BUILD, re.M)) == {
        ".github/actions/setup-node", ".github/actions/setup-java",
        "/home/runner/.gradle/wrapper", "~/.gradle/caches/modules-2",
        "${{ steps.npm-cache-key.outputs.path }}"}
    assert "uses:" not in BUILD.split("      - name: Compile Android Worker", 1)[1]
    # The independent warm-up has no APK upload; its saved paths are
    # dependency/action/wrapper-only, never the Android build output.
    warmup = (WF / "gradle-dependencies-warmup.yml").read_text()
    assert "upload-artifact" not in warmup and "gh release" not in warmup
    assert set(re.findall(r"^          path: (.+)$", warmup, re.M)) <= {
        ".github/actions/setup-node", ".github/actions/setup-java",
        "/home/runner/.gradle/wrapper", "~/.gradle/caches/modules-2",
        "${{ steps.npm-cache-key.outputs.path }}"}
    # Only the two automatic callers use the reusable APK workflow.
    assert sum(p.read_text().count("uses: ./.github/workflows/android-worker-apk.yml")
               for p in WF.glob("*.yml")) == 2


def test_compile_only_prune_no_replacement_no_delete():
    from scripts import prune_worker_ci_artifacts as prune
    name = "ai-chess-arena-worker-arm64-ci-debug"
    assert prune.select_old_artifact_ids([
        {"id": 1, "name": name, "expired": False, "created_at": "2026-11-28T00:00:00Z",
         "workflow_run": {"id": 1, "head_branch": "main"}}
    ], name, 2) == []
    job = CALLER.split("\n  prune:\n", 1)[1]
    assert "ANDROID_MAIN_RESULT:" not in job
    assert "(needs.linux.result == 'success' || needs.windows.result == 'success')" in job
    # A caller with only a successful compile-only Android job cannot
    # request even a listing/deletion using the prune script.
    with patch.dict(os.environ, {"GITHUB_TOKEN": "synthetic", "GITHUB_REPOSITORY": "example/repo",
                                 "GITHUB_RUN_ID": "2", "GITHUB_EVENT_NAME": "push",
                                 "GITHUB_REF": "refs/heads/main"}, clear=True):
        with patch.object(prune, "request_json", side_effect=AssertionError("network forbidden")):
            assert prune.main() == 0


def test_compile_only_verifier_success_and_refusal_without_android_runtime():
    from test_native_android_toolchain import elf_fixture
    body = textwrap.dedent(BUILD.split("      - name: Verify signature and SHA-256\n", 1)[1]
                           .split("        run: |\n", 1)[1].split("\n      - ", 1)[0])
    subprocess.run(["bash", "-n"], input=body, text=True, check=True)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "remote_worker_gui"
        root.mkdir()
        scripts = root.parent / "scripts"
        scripts.mkdir()
        (scripts / "verify_android_native.py").write_bytes((ROOT / "scripts/verify_android_native.py").read_bytes())
        sdk = root / "sdk/build-tools/37.0.0"
        sdk.mkdir(parents=True)
        for name, body_text in {
            "apksigner": '#!/bin/sh\n[ "$1" = "-J-enable-native-access=ALL-UNNAMED" ] || exit 2\nshift\nif [ "$2" = "--print-certs" ]; then printf "Signer #1 certificate SHA-256 digest: %s\\n" "$MOCK_CERT"; else test "$MOCK_SIGN" = yes; fi\n',
            "aapt": '#!/bin/sh\nprintf "package: name=\x27synthetic\x27 versionName=\x27%s\x27\\n" "$MOCK_VERSION"\n',
            "zipalign": '#!/bin/sh\n[ "$1 $2 $3 $4" = "-c -P 16 4" ] && [ "$MOCK_ALIGN" = yes ]\n',
        }.items():
            p = sdk / name
            p.write_text(body_text)
            p.chmod(0o755)
        (root / "android").mkdir()
        for name in ("verify_apk_launcher.py", "verify_apk_backup.py"):
            (root / "android" / name).write_text('import os; assert os.environ["MOCK_MANIFEST"] == "yes"\n')
        (root / "android/verify_apk_release_variant.py").write_text(
            'import os; assert os.environ["MOCK_VARIANT"] == "release"\n')
        apk = root / "src-tauri/gen/android/app/build/outputs/apk/universal/release/app-universal-release.apk"
        apk.parent.mkdir(parents=True)
        for case in ("valid", "missing", "cert", "signature", "version", "manifest", "debuggable", "library", "elf", "alignment"):
            apk.unlink(missing_ok=True)
            if case != "missing":
                with zipfile.ZipFile(apk, "w") as z:
                    for lib in ("llama", "ggml", "ggml-base", "ggml-cpu-android_armv8.0_1", "ggml-cpu-android_armv8.2_1", "ggml-cpu-android_armv8.2_2", "ggml-cpu-android_armv8.6_1", "arena_llama_bridge", "arena_worker_lib"):
                        if case != "library" or lib != "ggml":
                            z.writestr(f"lib/arm64-v8a/lib{lib}.so", elf_fixture(align=4096 if case == "elf" and lib == "llama" else 16384))
                    # Optional nord engine (#861): a PIE executable packaged as a jniLib.
                    z.writestr("lib/arm64-v8a/libnord_engine.so", elf_fixture(interp=b"/system/bin/linker64\0"))
            env = dict(os.environ, ANDROID_HOME=str(root / "sdk"), RUNNER_TEMP=td,
                       MOCK_CERT=CERT if case == "cert" else "a"*64,
                       MOCK_SIGN="no" if case == "signature" else "yes",
                       MOCK_VERSION="bad" if case == "version" else "1.2.3",
                       MOCK_MANIFEST="no" if case == "manifest" else "yes",
                       MOCK_VARIANT="debug" if case == "debuggable" else "release",
                       MOCK_ALIGN="no" if case == "alignment" else "yes")
            r = subprocess.run(["bash", "-c", body], cwd=root, env=env, text=True, capture_output=True)
            assert (r.returncode == 0) == (case == "valid"), (case, r.stdout, r.stderr)
            assert ("compile-only: verified versionName=1.2.3" in r.stdout) == (case == "valid")
            assert not (root / "dist").exists()
            assert not list(root.glob("android-ci-sha256.*"))


def test_manual_dispatch_guard_and_changed_main(tmp_path):
    guard = ROOT / "scripts/android_manual_ci_guard.sh"
    # Local-only fake git: test exactly the two required read operations.
    git = tmp_path / "git"
    git.write_text("""#!/bin/bash
case "$*" in
  'rev-parse --verify HEAD') printf '%s\\n' "$MOCK_CHECKOUT" ;;
  'ls-remote --exit-code origin refs/heads/main') printf '%s\\trefs/heads/main\\n' "$MOCK_MAIN" ;;
  *) exit 99 ;;
esac
""")
    git.chmod(0o755)
    sha = "a" * 40
    valid = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
                 GITHUB_REPOSITORY="MarVinPL/ai-chess-arena", GITHUB_EVENT_NAME="workflow_dispatch",
                 GITHUB_REF="refs/heads/main",
                 GITHUB_WORKFLOW_REF="MarVinPL/ai-chess-arena/.github/workflows/worker-multiplatform.yml@refs/heads/main",
                 PUBLIC_REPOSITORY="true", FREE_RESOURCES_CONFIRMED="true",
                 RUNNER_ENVIRONMENT="github-hosted", RUNNER_OS="Linux", RUNNER_ARCH="X64",
                 EXPECTED_SOURCE_SHA=sha, GITHUB_SHA=sha, CALLER_WORKFLOW_SHA=sha,
                 MOCK_CHECKOUT=sha, MOCK_MAIN=sha,
                 GITHUB_RUN_ID="51", GITHUB_RUN_ATTEMPT="2", GITHUB_JOB="apk")
    cases = [
        ({}, None),
        ({"GITHUB_REF": "refs/heads/feature"}, "ref"),
        ({"GITHUB_REPOSITORY": "other/repo"}, "repository"),
        ({"GITHUB_EVENT_NAME": "push"}, "event"),
        ({"GITHUB_WORKFLOW_REF": "foreign/workflow"}, "workflow"),
        ({"EXPECTED_SOURCE_SHA": "a" * 39}, "expected-sha"),
        ({"EXPECTED_SOURCE_SHA": "A" * 40}, "expected-sha"),
        ({"GITHUB_SHA": "b" * 40}, "event-workflow-sha"),
        ({"CALLER_WORKFLOW_SHA": "b" * 40}, "event-workflow-sha"),
        ({"MOCK_CHECKOUT": "b" * 40}, "checkout"),
        ({"MOCK_MAIN": "b" * 40}, "current-main"),
        ({"FREE_RESOURCES_CONFIRMED": "false"}, "free-resources"),
        ({"PUBLIC_REPOSITORY": "false"}, "free-resources"),
        ({"RUNNER_ENVIRONMENT": "self-hosted"}, "runner"),
        ({"RUNNER_ARCH": "ARM64"}, "runner"),
        ({"GITHUB_RUN_ATTEMPT": "0"}, "run-identity"),
    ]
    for override, reason in cases:
        result = subprocess.run(["bash", str(guard)], env={**valid, **override},
                                capture_output=True, text=True)
        if reason is None:
            assert result.returncode == 0, result.stderr
            assert f"source={sha} run=51 attempt=2 job=apk" in result.stdout
        else:
            assert result.returncode != 0, override
            assert result.stderr.strip().endswith(reason), result.stderr
            assert "compile-only admission:" not in result.stdout


def test_manual_dispatch_routing_and_same_checkout_queue():
    assert "workflow_dispatch:" in CALLER
    assert "workflow_dispatch:" not in BUILD
    assert CALLER.count("uses: ./.github/workflows/android-worker-apk.yml") == 2
    assert "format('manual-{0}', github.run_id)" in CALLER
    assert "cancel-in-progress: ${{ github.event_name != 'workflow_dispatch' }}" in CALLER
    assert "group: android-arm64-build-${{ github.sha }}" in BUILD
    assert "queue: max" in BUILD
    assert "cancel-in-progress: false" in BUILD
    assert BUILD.count("run: bash scripts/android_manual_ci_guard.sh") == 2
    assert BUILD.index("Recheck manual exact-main admission after queue") < BUILD.index("Initialize Android Worker")
    assert BUILD.index("Recheck manual exact main immediately before compilation") < BUILD.index("Compile Android Worker")
    assert "timeout-minutes: 90" in BUILD
    assert "CARGO_BUILD_JOBS: '2'" in BUILD
    assert "-Dorg.gradle.workers.max=2 -Dorg.gradle.parallel=false -Dorg.gradle.jvmargs=-Xmx1536m" in BUILD
    selector = textwrap.dedent(CALLER.split("      - name: Select only changed platforms\n", 1)[1]
                              .split("        run: |\n", 1)[1].split("\n\n  linux:", 1)[0])
    with tempfile.TemporaryDirectory() as td:
        output = Path(td) / "output"
        subprocess.run(["bash", "-e", "-c", selector], check=True,
                       env={**os.environ, "GITHUB_OUTPUT": str(output), "MANUAL": "true",
                            "SHARED": "true", "LINUX": "true", "WINDOWS": "true", "ANDROID": "false"})
        assert output.read_text().splitlines() == ["linux=false", "windows=false", "android=true"]
    assert "github.event_name == 'pull_request'" in CALLER.split("\n  android:\n", 1)[1].split("\n  android_main:", 1)[0]
    assert "github.event_name == 'push'" in CALLER.split("\n  prune:\n", 1)[1]


def test_manual_resources_are_observations_in_existing_job_only():
    phases = ("before-setup", "before-sdk", "before-worker", "before-compile", "after-compile", "final")
    steps = BUILD.split("      - name: Observe manual resources (")[1:]
    assert len(steps) == len(phases)
    for step, phase in zip(steps, phases):
        assert step.startswith(phase + ")")
        section = step.split("      - ", 1)[0]
        assert "if: github.event_name == 'workflow_dispatch'" in section
        assert f"manual-resources --phase {phase}" in section
    for phase, next_step in (("before-setup", "Read and validate setup-node gitlink"),
                             ("before-sdk", "Install pinned official Android CLI"),
                             ("before-worker", "Compile independent STOP supervisor"),
                             ("before-compile", "Compile Android Worker"),
                             ("after-compile", "Verify signature and SHA-256")):
        assert BUILD.index(f"Observe manual resources ({phase})") < BUILD.index(next_step)
    assert BUILD.index("Measure locked Android Cargo dependencies") < BUILD.index("Observe manual resources (final)")
    assert BUILD.count("FREE_RESOURCES_CONFIRMED: ${{ inputs.free_resources_confirmed }}") == 3
    assert "FREE_RESOURCES_CONFIRMED: true" not in BUILD
    assert "resource-probe" not in BUILD and "resource-probe" not in CALLER
    for filename in ("gradle-dependencies-warmup.yml", "worker-android-trusted-release.yml"):
        other = (WF / filename).read_text()
        assert "manual-resources --phase" not in other
