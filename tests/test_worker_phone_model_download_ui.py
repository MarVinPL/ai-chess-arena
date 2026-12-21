"""#830 variant A: "Pobierz" in the Android Worker (static contract checks)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "remote_worker_gui"
HTML = (ROOT / "public" / "index.html").read_text()
LIB = (ROOT / "src-tauri" / "src" / "lib.rs").read_text()
COORD = (ROOT / "src-tauri" / "src" / "android_update_coordinator.rs").read_text()


def test_ui_lists_and_downloads_without_token():
    start = HTML.index("async function listPhoneModels")
    script = HTML[start:HTML.index("document.getElementById('listPhoneModels')")]
    assert "invoke('list_phone_models'" in script and "invoke('download_phone_model'" in script
    assert "token" not in script.lower()
    assert "if(phoneWorkerEnabled)" in script  # no download while taking jobs
    assert 'id="phoneModelDownload"' in HTML[HTML.index('<div id="nativeDiagnostics" hidden>'):]


def test_commands_registered_and_report_outcome():
    assert "list_phone_models, download_phone_model," in LIB
    body = LIB[LIB.index("async fn download_phone_model"):]
    body = body[:body.index("\n}\n")]
    assert body.index("request_preparation(") < body.index("download_reserved_preparation(")
    assert body.index("record_native_ready(&path)") < body.index("Some((&digest, size))")
    assert "complete_preparation(&server, &worker_id, &reservation, None)" in body


def test_preparation_routes_are_allowlisted():
    for route in ("resource-models", "resource-request", "resource-complete"):
        assert f'"{route}"' in COORD
