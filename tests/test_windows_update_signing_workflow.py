"""Issue #724 stage 2b: trusted, manual-only signing workflow for Windows updates."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "worker-windows-update-signing.yml"


def _load():
    text = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    return text, data, data.get("on", data.get(True))


def test_only_manual_dispatch_from_exact_main_commit():
    text, data, triggers = _load()
    assert set(triggers) == {"workflow_dispatch"}
    assert "pull_request" not in text and "push:" not in text and "schedule" not in text
    assert data["permissions"] == {"contents": "read"}
    guard = text.split("  guard:\n", 1)[1].split("\n  sign:\n", 1)[0]
    assert '[[ "$GITHUB_REF" == refs/heads/main ]]' in guard
    assert '[[ "$EXPECTED_SOURCE_SHA" == "$GITHUB_SHA" ]]' in guard
    assert "scripts/windows_updater_manifest.py check-config" in guard
    assert "secrets." not in guard


def test_secrets_only_in_protected_signing_job_without_cache_or_publish():
    text, data, _ = _load()
    jobs = data["jobs"]
    assert list(jobs) == ["guard", "sign", "manifest", "publish"]
    sign = jobs["sign"]
    assert sign["environment"] == "windows-update-signing"
    assert sign["needs"] == "guard" and sign["permissions"] == {"contents": "read"}
    sign_text = text.split("\n  sign:\n", 1)[1].split("\n  manifest:\n", 1)[0]
    manifest_text = text.split("\n  manifest:\n", 1)[1].split("\n  publish:\n", 1)[0]
    assert sign_text.count("secrets.") == 2
    assert "secrets.TAURI_SIGNING_PRIVATE_KEY }}" in sign_text
    assert "secrets.TAURI_SIGNING_PRIVATE_KEY_PASSWORD }}" in sign_text
    assert "secrets." not in manifest_text and "secrets: inherit" not in text
    assert "rust-cache" not in text and "actions/cache/save" not in text
    before_publish = text.split("\n  publish:\n", 1)[0]
    for forbidden in ("contents: write", "gh release", "releases", "git tag", "git push"):
        assert forbidden not in before_publish.replace("releases/download", "")
    # The sign job never stores a git credential: it fetches anonymously (no checkout).
    assert "actions/checkout" not in sign_text and "github.token" not in sign_text
    # Inline JSON loses its quotes in PowerShell; the override goes through a file.
    assert "$override | ConvertTo-Json -Compress | Set-Content -Path $updaterConfig" in sign_text
    assert "@{ version = $env:BUILD_VERSION; bundle = @{ createUpdaterArtifacts = $true } }" in sign_text
    assert "if ($env:CHANNEL -eq 'nord') { $env:ARENA_WORKER_BUILD_VERSION = $env:BUILD_VERSION }" in sign_text
    assert "--config $updaterConfig" in sign_text and "--config '{" not in sign_text


def test_manifest_job_verifies_before_publishing_artifact():
    text, data, _ = _load()
    manifest = text.split("\n  manifest:\n", 1)[1].split("\n  publish:\n", 1)[0]
    verify = manifest.index("verify-and-build")
    upload = manifest.index("name: worker-windows-update-verified")
    assert manifest.index("sha256sum -c --strict") < verify < upload
    assert "--setup \"$setup\" --sig \"$setup.sig\"" in manifest
    assert 'AI.Chess.Arena.Worker_${version}_x64-setup.exe' in manifest
    assert data["jobs"]["manifest"]["needs"] == ["guard", "sign"]


def test_toolchain_setup_matches_ci_windows_job():
    text, _, _ = _load()
    ci = (ROOT / ".github/workflows/worker-multiplatform.yml").read_text(encoding="utf-8")
    for pin in ("8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce", "node-version: '26.15.1'",
                "rustup toolchain install 1.100.1", "python scripts/verify_cached_setup_node.py"):
        assert pin in text and pin in ci


def test_windows_sign_job_exports_worker_tree_instead_of_full_checkout():
    # deploy/ holds systemd unit names with backslashes that Windows cannot check out.
    _, data, _ = _load()
    steps = data["jobs"]["sign"]["steps"]
    assert not any("actions/checkout" in str(step.get("uses", "")) for step in steps)
    export = steps[0]["run"]
    assert 'git fetch --no-tags --depth=1 origin "$GITHUB_SHA"' in export
    assert 'test "$(git rev-parse FETCH_HEAD)" = "$GITHUB_SHA"' in export
    assert "git archive --format=tar --prefix=remote_worker_gui/" in export
    assert "test ! -e deploy" in export


def test_publish_is_opt_in_after_verification_and_never_latest():
    text, data, triggers = _load()
    publish_input = triggers["workflow_dispatch"]["inputs"]["publish"]
    assert publish_input["type"] == "boolean" and publish_input["default"] is False
    job = data["jobs"]["publish"]
    assert job["needs"] == "manifest" and job["if"] == "${{ inputs.publish }}"
    assert job["environment"] == "windows-update-signing"
    assert job["permissions"] == {"contents": "write"}
    publish = text.split("\n  publish:\n", 1)[1]
    assert "secrets." not in publish and "actions/checkout" not in publish
    assert "name: worker-windows-update-verified" in publish
    run = job["steps"][1]["run"]
    assert run.index("sha256sum -c --strict SHA256SUMS") < run.index("gh release create")
    assert 'echo "Release $tag already exists"; exit 1' in run
    # Never mark a Windows release as Latest: Android 0.1.5 discovers APKs via Latest.
    assert run.count("gh release create") == 2 and run.count("--latest=false") == 2
    # Nord builds are prereleases and only move the Nord feed; official ones move both.
    assert "kind=(--prerelease)" in run
    assert "feeds=(worker-windows-nord); else feeds=(worker-windows-stable worker-windows-nord)" in run
    assert 'tag="worker-windows-v${version}"' in run
    assert 'gh release upload "$feed" verified/latest.json --clobber' in run
    for forbidden in ("gh release delete", "git push", "--latest=true"):
        assert forbidden not in run


def test_channel_input_defaults_to_official_and_is_never_interpolated_into_scripts():
    text, data, triggers = _load()
    channel = triggers["workflow_dispatch"]["inputs"]["channel"]
    assert channel["options"] == ["latest", "nord"] and channel["default"] == "latest"
    assert data["jobs"]["guard"]["outputs"]["version"] == "${{ steps.config.outputs.version }}"
    for job in data["jobs"].values():
        for step in job["steps"]:
            assert "inputs." not in step.get("run", "") and "outputs.version" not in step.get("run", "")
