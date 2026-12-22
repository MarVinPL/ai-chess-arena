"""Issue #724 stage 1: signed Windows updater stays fail-closed and read-only."""
import base64
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUI = ROOT / "remote_worker_gui"
TAURI = GUI / "src-tauri"
ENDPOINT = "https://github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-stable/latest.json"
FALLBACK = "https://arena.148-113-182-137.sslip.io/aktualizacje/windows.json"


def _lib() -> str:
    return (TAURI / "src" / "lib.rs").read_text(encoding="utf-8")


OWNER_PUBKEY_ID = "FF40658E0BC01354"
OWNER_PUBKEY_B64 = "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXkgRkY0MDY1OEUwQkMwMTM1NApSV1JVRThBTGptVkEvLzhuNndia0RNMzE3WHlKNExUUEhiQlltTVU2ampqLzFTSUlTTzNUbk5EYgo="


def test_updater_config_is_reviewed_and_pinned_to_owner_public_key():
    cfg = json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))
    updater = cfg["plugins"]["updater"]
    # Owner's minisign public key (Issue #724); changing it needs a reviewed PR.
    assert updater["pubkey"] == OWNER_PUBKEY_B64
    decoded = base64.b64decode(OWNER_PUBKEY_B64, validate=True).decode("ascii").splitlines()
    assert decoded[0] == f"untrusted comment: minisign public key {OWNER_PUBKEY_ID}"
    raw = base64.b64decode(decoded[1], validate=True)
    assert len(raw) == 42 and raw[:2] == b"Ed"
    assert raw[2:10][::-1].hex().upper() == OWNER_PUBKEY_ID
    assert updater["endpoints"] == [ENDPOINT, FALLBACK]
    assert updater["requireSignedVersion"] is True
    for risky in ("dangerousInsecureTransportProtocol", "dangerousAcceptInvalidCerts",
                  "dangerousAcceptInvalidHostnames", "allowDowngrades"):
        assert risky not in updater
    assert cfg["bundle"]["active"] is False  # installer bundling is stage 2


def test_policy_endpoint_matches_config():
    policy = (TAURI / "src" / "desktop_update_policy.rs").read_text(encoding="utf-8")
    assert f'"{ENDPOINT}"' in policy.replace("\n    ", "")
    assert f'"{FALLBACK}"' in policy


def test_plugin_is_pinned_desktop_only_and_locked():
    manifest = (TAURI / "Cargo.toml").read_text(encoding="utf-8")
    lock = (TAURI / "Cargo.lock").read_text(encoding="utf-8")
    section = manifest.split("[target.'cfg(not(any(target_os = \"android\", target_os = \"ios\")))'.dependencies]", 1)[1]
    section = section.split("\n[", 1)[0]
    assert 'tauri-plugin-updater = { version = "=2.14.1", default-features = false, features = ["rustls-tls", "zip"] }' in section
    assert 'minisign-verify = "=0.3.2"' in section
    assert 'base64 = "=0.23.1"' in section
    assert 'name = "tauri-plugin-updater"\nversion = "2.14.1"' in lock


def test_plugin_registered_only_on_windows_with_valid_config():
    lib = _lib()
    setup = lib.split(".setup(|app| {", 1)[1].split(".invoke_handler(", 1)[0]
    assert 'cfg!(target_os = "windows")' in setup
    assert 'desktop_update_policy::updater_state(app.config().plugins.0.get("updater"))' in setup
    assert "if state == desktop_update_policy::UpdaterState::Configured {" in setup
    assert "app.handle().plugin(tauri_plugin_updater::Builder::new().build())?;" in setup
    assert "app.manage(DesktopUpdaterRegistration(state));" in setup


def test_check_command_is_read_only_and_hides_url_and_signature():
    lib = _lib()
    helper = lib.split("async fn checked_windows_update(", 1)[1].split("\n#[tauri::command]", 1)[0]
    assert "updater.check().await" in helper
    assert "desktop_update_policy::accept_candidate(" in helper
    command = lib.split("async fn check_windows_update(", 1)[1].split("\n// Issue #724 stage 3", 1)[0]
    assert "checked_windows_update(&app" in command
    assert "install_enabled: candidate.is_some()" in command
    for forbidden in (".download(", "download_and_install", ".install(", "std::process::Command"):
        assert forbidden not in command and forbidden not in helper
    status = lib.split("struct WindowsUpdateStatus {", 1)[1].split("}", 1)[0]
    assert "download_url" not in status and "signature" not in status
    assert "check_windows_update, install_windows_update, " in lib.split("generate_handler![", 1)[1]


def test_install_command_is_bound_to_user_consent_and_plugin_verification():
    lib = _lib()
    command = lib.split("async fn install_windows_update(", 1)[1].split("\n#[cfg_attr(mobile", 1)[0]
    # JS sends only the version the user clicked; no URL, path or signature parameter.
    assert command.startswith("app: tauri::AppHandle, version: String, channel: String) -> Result<(), String>")
    assert "UpdateChannel::from_gui(&channel)" in command
    assert "WINDOWS_UPDATE_INSTALLING.swap(true" in command
    assert "WINDOWS_UPDATE_INSTALLING.store(false" in command
    assert "desktop_update_policy::install_matches_consent(" in command
    # Plugin download() verifies signature + signed version; install() verifies again.
    assert "update.download(" in command and "update.install(&bytes)" in command
    assert command.index("install_matches_consent(") < command.index("update.download(") < command.index("update.install(")
    assert "MAX_INSTALLER_BYTES" in command
    for forbidden in ("download_and_install", "std::process::Command", "installer_args", "on_before_exit"):
        assert forbidden not in command


def test_window_permissions_do_not_expose_updater_plugin_commands():
    caps = json.loads((TAURI / "capabilities" / "default.json").read_text(encoding="utf-8"))
    assert caps["permissions"] == ["core:default"]


def test_gui_installs_only_after_explicit_click_on_offered_version():
    html = (GUI / "public" / "index.html").read_text(encoding="utf-8")
    assert 'id="checkWindowsUpdate"' in html
    assert '<button type="button" id="installWindowsUpdate" hidden>' in html
    assert "invoke('check_windows_update',{channel:chosenChannel})" in html
    assert "invoke('install_windows_update',{version,channel:chosenChannel})" in html
    assert "offeredVersion=info.version;offeredChannel=chosenChannel;" in html
    assert "plugin:updater" not in html


def test_windows_updater_block_is_hidden_outside_windows():
    html = (GUI / "public" / "index.html").read_text(encoding="utf-8")
    assert '<div id="windowsUpdater" hidden>' in html
    script = html.split("Issue #724: check signed Windows updates", 1)[1].split("</script>", 1)[0]
    assert "/Windows NT/.test(" in script
    assert "block.hidden=!onWindows" in script
    assert script.index("if(!onWindows)return;") < script.index("addEventListener('click'")


def test_no_private_signing_key_material_in_repository_files():
    patterns = [re.compile(r"untrusted comment: (rsign|minisign) encrypted secret key"),
                re.compile(r"TAURI_SIGNING_PRIVATE_KEY\s*[:=]\s*['\"]?[A-Za-z0-9+/]{40,}")]
    for path in [*GUI.rglob("*.md"), *TAURI.rglob("*.json"), *TAURI.rglob("*.b64"),
                 *(ROOT / ".github" / "workflows").glob("*.yml")]:
        if "node_modules" in path.parts or "target" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pattern in patterns:
            assert not pattern.search(text), path
    fixtures = TAURI / "tests" / "fixtures"
    assert sorted(p.name for p in fixtures.iterdir()) == ["updater-test.pub.b64", "updater-test.sig.b64"]


def test_documentation_covers_key_handling_and_free_signing_options():
    doc = (GUI / "WINDOWS_UPDATER.md").read_text(encoding="utf-8")
    for phrase in ("npx tauri signer generate", "TAURI_SIGNING_PRIVATE_KEY", "GitHub Secret",
                   "SignPath Foundation", "zero dodatkowych kosztów", "RELEASE NO-GO"):
        assert phrase in doc


def test_check_uses_channel_feed_and_installed_app_version():
    lib = _lib()
    helper = lib.split("async fn checked_windows_update(", 1)[1].split("\n#[tauri::command]", 1)[0]
    assert "channel: desktop_update_policy::UpdateChannel," in helper
    assert ".endpoints(endpoints)" in helper and "channel.endpoints()" in helper
    # Test builds override the version in tauri.conf.json, not in Cargo.toml.
    assert "app.package_info().version.to_string()" in helper
    assert 'env!("CARGO_PKG_VERSION")' not in helper
    command = lib.split("async fn check_windows_update(", 1)[1].split("\n// Issue #724 stage 3", 1)[0]
    assert command.startswith("app: tauri::AppHandle, channel: String)")
    assert "UpdateChannel::from_gui(&channel).ok_or(" in command


def test_worker_version_reports_test_build_version():
    lib = _lib()
    body = lib.split("fn worker_version() -> &'static str {", 1)[1].split("\n}\n", 1)[0]
    assert 'option_env!("ARENA_WORKER_BUILD_VERSION")' in body
    assert 'env!("CARGO_PKG_VERSION")' in body


def test_gui_auto_update_modes_default_to_notify_and_respect_off():
    html = (GUI / "public" / "index.html").read_text(encoding="utf-8")
    assert '<select id="windowsAutoUpdate"' in html
    for value in ('value="notify"', 'value="auto"', 'value="off"'):
        assert value in html.split('<select id="windowsAutoUpdate"', 1)[1].split("</select>", 1)[0]
    script = html.split("Issue #724: check signed Windows updates", 1)[1].split("</script>", 1)[0]
    assert "return modes.includes(v)?v:'notify';" in script
    assert "if(automatic&&mode==='off')return;" in script
    # Automatic install only in "auto" mode and only for the version the check just accepted.
    assert "if(automatic&&mode==='auto')autoInstall=info.version;" in script
    assert "const AUTO_CHECK_MS=6*60*60*1000;" in script
    assert script.index("if(!onWindows)return;") < script.index("schedule(15000);")
    assert "finally{schedule(AUTO_CHECK_MS);}" in script
    assert "document.getElementById('updateChannel')?.value==='pre-release'?'pre-release':'latest'" in script
