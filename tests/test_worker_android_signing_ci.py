"""Regression checks: historical Android signing key must be main-only."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CALLER = ROOT / ".github/workflows/worker-multiplatform.yml"
CALLED = ROOT / ".github/workflows/android-worker-apk.yml"

FINGERPRINT = "3f0449ec3a2399ec669cce2dcbd6aa7262671345dfb983c33e2cadf4d1b0da12"


def test_ci_never_passes_signing_secrets():
    caller = CALLER.read_text()
    workflow = CALLED.read_text()
    for source in (caller, workflow):
        assert "WORKER_ANDROID_DEBUG_" not in source
        assert "secrets: inherit" not in source
        assert "secrets:" not in source
    pr = caller.split("  android:\n", 1)[1].split("  android_main:\n", 1)[0]
    main = caller.split("  android_main:\n", 1)[1].split("  prune:\n", 1)[0]
    assert "github.event_name == 'pull_request'" in pr
    assert "github.event_name == 'push'" in main
    assert "github.ref == 'refs/heads/main'" in main
    assert "Restore original Android test signing key" not in workflow
    assert "npx --no-install tauri android build --apk" in workflow


def test_ci_rejects_original_certificate_before_local_digest():
    workflow = CALLED.read_text()
    assert workflow.index('test "$signed_cert" != ' + FINGERPRINT) < workflow.index('sha256sum -- "$apk"')
    assert "actions/upload-artifact" not in workflow
    assert "ai-chess-arena-worker-arm64-ci-debug" not in workflow
    assert not any(line.strip() == "workflow_dispatch:" for line in workflow.splitlines())


def test_pruning_does_not_target_historical_signed_artifacts():
    from scripts.prune_worker_ci_artifacts import ARTIFACT_JOBS
    assert "ai-chess-arena-worker-arm64-debug" not in ARTIFACT_JOBS
    assert ARTIFACT_JOBS["ai-chess-arena-worker-arm64-ci-debug"] == "ANDROID_MAIN_RESULT"


def test_selective_builds_no_irrelevant_rebuilds():
    caller = CALLER.read_text(encoding="utf-8")
    assert "false && needs.detect.outputs.linux == 'true'" in caller
    assert "if: needs.detect.outputs.worker_source == 'true' && needs.detect.outputs.windows == 'true'" in caller
    assert "    paths:" in caller
    assert caller.count("  workflow_dispatch:") == 1
    assert "scripts/android_manual_ci_guard.sh" in caller
    assert "free_resources_confirmed:" in caller
    assert "id-token: write" not in CALLED.read_text()
    assert "contents: write" not in CALLED.read_text()
