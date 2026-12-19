"""Issue #724 stage 2: unsigned NSIS installer built and smoke-tested in Windows CI."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAURI = ROOT / "remote_worker_gui" / "src-tauri"
WORKFLOW = ROOT / ".github" / "workflows" / "worker-multiplatform.yml"


def _windows_job() -> str:
    src = WORKFLOW.read_text(encoding="utf-8")
    return src.split("\n  windows:\n", 1)[1].split("\n  android:\n", 1)[0]


def test_installer_bundle_is_windows_only_overlay():
    base = json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))
    overlay = json.loads((TAURI / "tauri.windows.conf.json").read_text(encoding="utf-8"))
    assert base["bundle"]["active"] is False  # Linux/Android/macOS unchanged
    bundle = overlay["bundle"]
    assert bundle["active"] is True and bundle["targets"] == ["nsis"]
    assert bundle["createUpdaterArtifacts"] is False  # signing only in a trusted workflow
    assert bundle["windows"]["nsis"]["installMode"] == "currentUser"
    assert bundle["windows"]["allowDowngrades"] is False
    for forbidden in ("certificateThumbprint", "signCommand", "timestampUrl"):
        assert forbidden not in bundle["windows"]
    assert set(overlay) <= {"$schema", "bundle"}


def test_ci_builds_checks_and_smoke_tests_installer_without_secrets():
    job = _windows_job()
    build = job.index("Build Windows executable")
    step = job.index("Build and smoke-test unsigned NSIS installer (Issue #724)")
    upload = job.index("name: worker-windows-unsigned")
    assert build < step < upload
    body = job[step:upload]
    assert r".\node_modules\.bin\tauri.cmd build --bundles nsis -- --bin ai-chess-arena-worker" in body
    assert "if ($env:TAURI_SIGNING_PRIVATE_KEY) { throw" in body
    assert '$expected = "AI Chess Arena Worker_${version}_x64-setup.exe"' in body
    assert "(Get-AuthenticodeSignature $setup.FullName).Status -ne 'NotSigned'" in body
    assert "-Filter '*.sig'" in body
    assert "-ArgumentList '/S' -Wait -PassThru" in body
    assert "Installed EXE is not PE x64" in body and "Installed EXE size differs from built EXE" in body
    assert "Worker EXE still present after uninstall" in body
    assert "ai-chess-arena-worker-windows-setup.exe" in body and "SHA256SUMS" in body
    assert "secrets." not in job and "contents: write" not in job
    assert "if: github.event_name == 'push' && github.ref == 'refs/heads/main'" in job[upload - 200:]


def test_overlay_change_triggers_windows_build_only():
    src = WORKFLOW.read_text(encoding="utf-8")
    assert src.count("- 'remote_worker_gui/src-tauri/tauri.windows.conf.json'") == 3
    windows_filter = src.split("            windows:\n", 1)[1].split("            android:\n", 1)[0]
    assert "remote_worker_gui/src-tauri/tauri.windows.conf.json" in windows_filter
