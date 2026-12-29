#[cfg(target_os = "android")]
mod jni_bridge;
mod hexfmt;
mod tls;
#[cfg(any(target_os = "android", all(test, unix)))]
#[allow(dead_code)]
mod android_native_stop_outbox;
#[cfg(any(target_os = "android", test))]
#[allow(dead_code, unused_imports)]
mod android_native_executor;
#[cfg(any(target_os = "android", test))]
#[allow(dead_code)]
mod android_supervisor_handoff;
#[cfg(target_os = "android")]
#[allow(dead_code)]
mod android_supervisor_bridge;
#[cfg(any(target_os = "android", all(test, unix)))]
#[allow(dead_code)]
mod credential_journal;
// Native updater asset metadata gate; installation stays disabled until
// verified APK bytes, signing certificate, package and coordinator idle checks.
#[allow(dead_code)]
mod android_update_asset;
#[cfg(any(target_os = "android", test))]
mod android_release_candidate;
#[allow(dead_code)]
mod android_update_download;
#[cfg(any(target_os = "android", test))]
mod android_apk_system_download;
// Pure policy gate; native Android PackageManager evidence is not wired yet.
// Never expose this as a claim that a staged APK is ready for installation.
#[allow(dead_code)]
mod android_update_identity;
#[allow(dead_code)]
mod android_update_install_evidence;
#[cfg(target_os = "android")]
mod android_update_package_manager;
#[cfg(target_os = "android")]
mod android_install_permission;
#[cfg(target_os = "android")]
mod android_update_package_installer;
mod android_update_coordinator;
#[cfg(any(target_os = "android", test))]
mod android_update_events;
#[cfg(any(target_os = "android", all(test, target_os = "linux")))]
mod worker_notifications;
mod android_alerts;
#[cfg(any(target_os = "android", test))]
#[allow(dead_code)] // Issue #308: consumed by the native restore in #309.
mod android_resume_checkpoint;
mod worker_version_report;
// Issue #1039: which failed job steps are tried again without a tap.
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
mod arena_link;
mod android_update_recovery;
mod android_update_install_journal;
#[allow(dead_code)]
mod android_embedded_llama;
// #734: single dlopen/dlsym loader shared by the llama.cpp bridge modules.
#[cfg(any(target_os = "android", all(test, unix)))]
mod native_bridge_loader;
#[allow(dead_code)]
mod android_panel_models;
mod android_model_cache;
#[cfg(any(target_os = "android", test))]
mod android_native_readiness;
#[allow(dead_code)]
mod android_cache_observation;
#[allow(dead_code)]
mod android_model_download;
#[allow(dead_code)]
mod android_model_lifecycle;
#[allow(dead_code)]
mod android_memory_estimate;
#[allow(dead_code)]
mod android_runtime_observation;
#[cfg(any(target_os = "android", test))]
mod android_preparation_proof;
#[allow(dead_code)]
mod android_model_preflight;
#[allow(dead_code)]
mod android_model_source;
#[cfg(target_os = "android")]
#[allow(dead_code)]
mod android_model_quic;
#[allow(dead_code)]
mod android_model_runtime_guard;
#[cfg(target_os = "android")]
#[allow(dead_code)]
mod android_llama_runtime;
mod android_local_llama;
// Issue #841: experimental nord engine adapter (Qwen4-35B-A3B phone pack).
// Not wired to dispatch; OFF until a separately approved stage.
#[cfg(any(target_os = "android", all(test, unix)))]
#[allow(dead_code)]
mod android_nord_engine;
#[cfg(any(target_os = "android", all(test, unix)))]
#[allow(dead_code)]
mod android_nord_pack;
#[cfg(target_os = "android")]
mod android_nord_dm;
#[cfg(target_os = "android")]
mod android_push;
// Issue #887: the Qwen4 test app updates itself from its own private index.
#[cfg(any(target_os = "android", test))]
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
mod android_test_update;
mod android_background;
// Issue #1039: takes jobs and panel commands while the page sleeps.
#[cfg(any(target_os = "android", test))]
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
mod android_screen_off;
// Issue #1083: what Android did while the phone was silent, for a later diagnosis.
#[cfg(any(target_os = "android", test))]
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
mod android_sleep_diary;
// Issue #869: v5 Arena jobs on the nord engine.
#[cfg(target_os = "android")]
mod android_nord_executor;
// Issue #864: packaged engines and the person's choice between them.
#[cfg(any(target_os = "android", all(test, unix)))]
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
mod android_engine_catalog;
// Issue #890: engines compared on 200 fixed positions, started by the person.
#[cfg(any(target_os = "android", all(test, unix)))]
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
mod android_engine_comparison;
// Issue #395: speed of the downloaded GGUF model, measured only on request.
#[cfg(any(target_os = "android", all(test, unix)))]
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
mod android_speed_benchmark;
mod android_hardware_profile;
mod android_resource_snapshot;
#[cfg(any(target_os = "android", all(test, unix)))]
mod android_resource_preferences;
#[cfg(any(target_os = "android", all(test, unix)))]
mod android_resource_gate;
#[cfg(any(target_os = "android", test))]
mod android_telemetry;
#[cfg(target_os = "android")]
mod android_worker_token_store;
#[cfg(any(target_os = "android", test))]
mod credential_diagnostic;
mod credential_vault;
mod credential_vault_native;
#[allow(dead_code)]
mod android_update_install_state;
// Issue #724: signed Windows updater policy (fail-closed; install only on user click).
#[cfg(not(any(target_os = "android", target_os = "ios")))]
mod desktop_update_policy;
#[cfg(target_os = "windows")]
mod windows_open_page;
// Issue #868 (W1): local OpenAI-compatible engine server; nothing calls it yet.
#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[allow(dead_code)]
mod desktop_engine_server;

use serde::{Deserialize, Serialize};
use std::time::Duration;


#[tauri::command]
fn inspect_android_hardware_profile() -> Result<android_hardware_profile::HardwareProfile, String> {
    android_hardware_profile::inspect()
}

// Stage A: native desired preferences. The existing UI and collector are
// unchanged until the separately approved integration stage.
#[tauri::command]
async fn read_local_resource_preferences() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    return tauri::async_runtime::spawn_blocking(|| {
        serde_json::to_value(android_resource_preferences::read()?)
            .map_err(|_| "Preferencje niedostępne".into())
    }).await.map_err(|_| "Odczyt preferencji przerwany".to_owned())?;
    #[cfg(not(target_os = "android"))]
    Err("Preferencje dostępne tylko na Androidzie".into())
}

#[tauri::command]
async fn initialize_local_resource_preferences(legacy_monitoring: Option<String>) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    return tauri::async_runtime::spawn_blocking(move || {
        serde_json::to_value(android_resource_preferences::initialize(legacy_monitoring.as_deref())?)
            .map_err(|_| "Preferencje niedostępne".into())
    }).await.map_err(|_| "Inicjalizacja preferencji przerwana".to_owned())?;
    #[cfg(not(target_os = "android"))]
    { let _ = legacy_monitoring; Err("Preferencje dostępne tylko na Androidzie".into()) }
}

#[tauri::command]
async fn save_local_resource_preferences(expected_revision: String, document: String) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    return tauri::async_runtime::spawn_blocking(move || {
        serde_json::to_value(android_resource_preferences::save(&expected_revision, &document)?)
            .map_err(|_| "Preferencje niedostępne".into())
    }).await.map_err(|_| "Zapis preferencji przerwany".to_owned())?;
    #[cfg(not(target_os = "android"))]
    { let _ = (expected_revision, document); Err("Preferencje dostępne tylko na Androidzie".into()) }
}

#[tauri::command]
async fn set_local_resource_monitoring(enabled: bool, expected_revision: Option<String>) -> Result<(), String> {
    #[cfg(target_os = "android")]
    return tauri::async_runtime::spawn_blocking(move || {
        if !enabled { return android_resource_snapshot::set_enabled(false); }
        android_resource_preferences::enable_monitoring(
            expected_revision.as_deref().ok_or("Brak rewizji preferencji")?)
    }).await.map_err(|_| "Zmiana monitoringu przerwana".to_owned())?;
    #[cfg(not(target_os = "android"))]
    { let _ = expected_revision; android_resource_snapshot::set_enabled(enabled) }
}

#[tauri::command]
async fn inspect_android_resource_snapshot(foreground: bool) -> Result<Option<android_resource_snapshot::ResourceSnapshot>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        android_resource_snapshot::sample_with_activity(foreground, android_resource_snapshot::activity_now())
    }).await.map_err(|_| "Nie można odczytać pomiaru Androida.".to_owned())?
}

#[tauri::command]
async fn set_telemetry_sharing(server: String, worker_id: String, enabled: bool) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    return serde_json::to_value(android_telemetry::set_sharing(server, worker_id, enabled).await?)
        .map_err(|_| "Stan telemetrii niedostępny".into());
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id, enabled); Err("Telemetria dostępna tylko na Androidzie".into()) }
}

#[tauri::command]
async fn sync_worker_telemetry(server: String, worker_id: String, foreground: bool) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    return serde_json::to_value(android_telemetry::sync(server, worker_id, foreground).await?)
        .map_err(|_| "Stan telemetrii niedostępny".into());
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id, foreground); Err("Telemetria dostępna tylko na Androidzie".into()) }
}

#[tauri::command]
async fn reconcile_telemetry_consent(server: String, worker_id: String) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    return serde_json::to_value(android_telemetry::reconcile(server, worker_id).await?)
        .map_err(|_| "Stan telemetrii niedostępny".into());
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id); Err("Telemetria dostępna tylko na Androidzie".into()) }
}

#[tauri::command]
fn pause_worker_telemetry() {
    #[cfg(target_os = "android")]
    android_telemetry::pause();
}

// A native request takes a shared permit before loading a bound token.
// Changes take the exclusive permit. The synchronous change and vault gates
// are held only for local I/O.
static CREDENTIAL_USE: tokio::sync::RwLock<()> = tokio::sync::RwLock::const_new(());
static CREDENTIAL_CHANGE_GATE: std::sync::Mutex<()> = std::sync::Mutex::new(());

pub(crate) fn credential_use_permit() -> Result<tokio::sync::RwLockReadGuard<'static, ()>, String> {
    CREDENTIAL_USE.try_read().map_err(|_| "Trwa zmiana poświadczenia Workera".into())
}

fn credential_mutation_permit() -> Result<tokio::sync::RwLockWriteGuard<'static, ()>, String> {
    CREDENTIAL_USE.try_write().map_err(|_| "Poświadczenie Workera jest używane".into())
}

pub(crate) fn credential_change_gate() -> Result<std::sync::MutexGuard<'static, ()>, String> {
    CREDENTIAL_CHANGE_GATE.lock().map_err(|_| "Blokada poświadczeń niedostępna".into())
}

// A pending coordinator hold requires the *original* machine token for
// explicit authenticated release. Never let webview rotation/deletion orphan it.
fn ensure_no_pending_update() -> Result<(), String> {
    #[cfg(target_os = "android")]
    android_supervisor_handoff::require_clear()?;
    #[cfg(target_os = "android")]
    if android_native_stop_outbox::StopOutbox.load().map_err(|_| "Dziennik STOP niedostępny")?.is_some() {
        return Err("Nierozliczony raport STOP".into());
    }
    #[cfg(target_os = "android")]
    credential_journal::check_credential_rotation()?;
    if android_update_install_journal::load()?.is_some() { return Err("Nierozliczona instalacja".into()); }
    match android_update_recovery::load_pending() {
        Ok(None) => Ok(()),
        Ok(Some(_)) => Err(
            "Trwa uzgadnianie rezerwacji aktualizacji. Nie zmieniaj tokenu Workera.".into()
        ),
        Err(_) => Err(
            "Nie można ustalić stanu rezerwacji aktualizacji. Zmiana tokenu zablokowana.".into()
        ),
    }
}

#[derive(Serialize)]
struct UpdateRecoveryStatus {
    pending: bool,
    blocked: bool,
    message: &'static str,
}

/// Read-only diagnostic: neither hold secret, worker id nor server URL leaves
/// Rust. Corrupt/unavailable keyring is displayed as BLOCKED, not empty.
#[tauri::command]
fn update_recovery_status() -> UpdateRecoveryStatus {
    let _guard = match credential_change_gate() {
        Ok(guard) => guard,
        Err(_) => return UpdateRecoveryStatus { pending: false, blocked: true, message: "Stan aktualizacji niedostępny." },
    };
    match android_update_install_journal::load() {
        Ok(None) => (),
        Ok(Some(_)) => return UpdateRecoveryStatus { pending: true, blocked: true, message: "Nierozliczona instalacja APK." },
        Err(_) => return UpdateRecoveryStatus { pending: false, blocked: true, message: "Stan instalacji niedostępny lub uszkodzony." },
    }
    match android_update_recovery::load_pending() {
        Ok(None) => UpdateRecoveryStatus {
            pending: false, blocked: false,
            message: "Brak oczekującej rezerwacji aktualizacji.",
        },
        Ok(Some(_)) => UpdateRecoveryStatus {
            pending: true, blocked: true,
            message: "Wykryto niezakończoną rezerwację. Przydziały pozostają zablokowane do uzgodnienia z koordynatorem.",
        },
        Err(_) => UpdateRecoveryStatus {
            pending: false, blocked: true,
            message: "Stan rezerwacji jest niedostępny lub uszkodzony. Aktualizacja i zmiana tokenu zablokowane.",
        },
    }
}

#[tauri::command]
async fn initialize_update_journals(server: String, worker_id: String) -> Result<&'static str, String> {
    #[cfg(not(target_os = "android"))]
    {
        let _ = (server, worker_id);
        Err("Inicjalizacja dzienników jest dostępna na Androidzie.".into())
    }
    #[cfg(target_os = "android")]
    {
        // #901: name the step that failed; most local checks share one message.
        if !credential_journal::needs_initialization().map_err(|e| format!("Krok 1/3 (stan dziennika w telefonie): {e}"))? {
            return Ok("already_initialized");
        }
        if android_local_llama::generation_active() {
            return Err("Zatrzymaj lokalne obliczenia przed inicjalizacją dzienników.".into());
        }
        let baseline = credential_journal::JournalBaseline::inspect()
            .map_err(|e| format!("Krok 2/3 (stan instalatora Androida): {e}"))?;
        android_update_coordinator::reconcile_journal_initialization(&server, &worker_id, &baseline).await
            .map_err(|e| format!("Krok 3/3 (uzgodnienie z Areną): {e}"))?;
        Ok("initialized")
    }
}

// Recovery is read-only: the private hold capability is used inside Rust,
// never returned to the webview. No reservation is released automatically.
#[tauri::command]
async fn inspect_update_hold() -> Result<String, String> {
    let _credential_use = credential_use_permit()?;
    if android_update_recovery::load_pending()?.is_none() {
        return Err("Brak oczekującej rezerwacji".into());
    }
    let status = android_update_coordinator::inspect_pending_update().await?;
    Ok(status.to_owned())
}

/// Query authenticated coordinator stop instructions through native HTTPS.
/// This is real network transport, but the Worker still has NO inference
/// executor. Never claim a STOP/ACK or authorize an install from this poll.
#[tauri::command]
async fn poll_worker_update_pause(server: String, worker_id: String) -> Result<&'static str, String> {
    let _credential_use = credential_use_permit()?;
    // A local unresolved update journal wins over any newly reported status.
    if android_update_recovery::load_pending()?.is_some() {
        return Err("Trwa uzgadnianie poprzedniej aktualizacji".into());
    }
    let token = token_entry()?.get_password(&server, &worker_id)?;
    use android_update_coordinator::StopInstruction;
    match android_update_coordinator::poll_pause_instruction(
        &server, &worker_id, &token,
    ).await? {
        StopInstruction::None => Ok("none"),
        StopInstruction::StopCheckpoint { .. } | StopInstruction::NativeStopCheckpoint { .. } => Ok("stop_checkpoint"),
        StopInstruction::AwaitReconciliation => Ok("await_reconciliation"),
        StopInstruction::Blocked => Ok("blocked"),
    }
}

/// Read-only OS session inventory. Requires an existing private hold journal;
/// no install session creation, commits or automatic coordinator release.
#[tauri::command]
fn inspect_android_install_sessions() -> Result<&'static str, String> {
    if android_update_recovery::load_pending()?.is_none() {
        return Err("Brak oczekującej rezerwacji aktualizacji".into());
    }
    #[cfg(not(target_os = "android"))]
    {
        Err("Stan instalatora jest dostępny tylko na Androidzie".into())
    }
    #[cfg(target_os = "android")]
    {
        use android_update_package_installer::SessionObservation as S;
        let observation = android_update_package_installer::observe_own_session()?;
        // No observation is a confirmed terminal installation result.
        if android_update_package_installer::observation_is_terminal(observation) {
            return Err("Brak wiarygodnego wyniku systemowego".into());
        }
        Ok(match observation {
            S::NoVisibleSession => "not_visible",
            S::Uncommitted => "uncommitted",
            S::CommittedOrAwaitingConsent => "committed_or_pending",
            S::Ambiguous => "ambiguous",
        })
    }
}

fn token_entry() -> Result<credential_vault::CredentialVault<credential_vault_native::NativeBackend>, String> {
    credential_vault_native::native()
}

#[tauri::command]
async fn store_worker_token(token: String, server: String, worker_id: String) -> Result<(), String> {
    #[cfg(not(target_os = "android"))]
    {
        let _use_permit = credential_mutation_permit()?;
        let _credential_guard = credential_change_gate()?;
        token_entry()?.set_password(&server, &worker_id, &token, ensure_no_pending_update)
    }
    #[cfg(target_os = "android")]
    {
        let _operation = android_local_llama::acquire_local_operation()?;
        let _use_permit = credential_mutation_permit()?;
        let vault = token_entry()?;
        let verified = vault.authenticate_registration(
            &server, &worker_id, &token, authenticate_worker(&server, &worker_id, &token),
        ).await?;
        let _credential_guard = credential_change_gate()?;
        vault.commit_registration(
            verified,
            credential_journal::check_registration_storage,
            ensure_no_pending_update,
        )
    }
}

#[tauri::command]
fn has_saved_worker_token() -> bool {
    token_entry().and_then(|entry| entry.has_credential()).unwrap_or(false)
}

// No secret crosses IPC; distinguish missing from inaccessible storage.
#[tauri::command]
fn worker_token_state() -> &'static str {
    #[cfg(target_os = "android")]
    let result = {
        let (result, observation) = match token_entry() {
            Ok(entry) => entry.observed_credential_state(|backend| backend.read_optional_observed()),
            Err(error) => (Err(error), credential_diagnostic::Observation::Unknown),
        };
        credential_diagnostic::publish(observation);
        result
    };
    #[cfg(not(target_os = "android"))]
    let result = token_entry().and_then(|entry| entry.has_credential());
    match result {
        Ok(true) => "saved",
        Ok(false) => "missing",
        Err(_) => "unavailable",
    }
}

#[cfg(target_os = "android")]
#[tauri::command]
fn inspect_worker_credential_diagnostic() -> &'static str {
    credential_diagnostic::snapshot()
}

#[tauri::command]
fn forget_worker_token() -> Result<(), String> {
    #[cfg(target_os = "android")]
    let _operation = android_local_llama::acquire_local_operation()?;
    let _use_permit = credential_mutation_permit()?;
    let _credential_guard = credential_change_gate()?;
    token_entry()?.delete_credential(ensure_no_pending_update)
}


#[tauri::command]
fn worker_version() -> &'static str {
    // Windows Nord test builds set ARENA_WORKER_BUILD_VERSION (X.Y.Z-test.N, the same
    // value as the tauri.conf.json override); every other build reports Cargo's version.
    match option_env!("ARENA_WORKER_BUILD_VERSION") {
        Some(version) if !version.is_empty() => version,
        _ => env!("CARGO_PKG_VERSION"),
    }
}

#[derive(Serialize)]
struct WorkerStatus {
    connected: bool,
    running: bool,
    message: &'static str,
}

// A phone can run an optional local llama.cpp server. Desktop continues to
// show a disabled inference path. "running" means an active local request.
#[tauri::command]
fn worker_status() -> WorkerStatus {
    WorkerStatus {
        connected: false,
        running: android_local_llama::generation_active(),
        message: "Brak trwałej sesji przydziału; status obliczeń jest lokalny",
    }
}

#[tauri::command]
fn phone_inference_supported() -> bool {
    cfg!(target_os = "android")
}

#[tauri::command]
async fn inspect_phone_model_storage() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(|| {
            let root = android_model_quic::android_gguf_cache_root()?;
            let inventory = android_model_cache::inspect_model_cache(&root)?;
            let free = android_model_cache::android_private_free_bytes()?;
            // Unknown while the preferences cannot be read; free space still shows.
            let reserve = android_resource_preferences::execution_snapshot()
                .and_then(|preferences| android_resource_gate::disk_reserve(&preferences.limits)).ok();
            Ok(serde_json::json!({"free_bytes": free, "reserve_bytes": reserve,
                "available_for_models_bytes": reserve.map(|r| free.saturating_sub(r)),
                "cached_models": inventory.model_count, "cached_bytes": inventory.occupied_bytes}))
        }).await.map_err(|_| "Diagnostyka pamięci przerwana")?
    }
    #[cfg(not(target_os = "android"))]
    Err("Diagnostyka dostępna tylko na Androidzie".into())
}

#[tauri::command]
async fn inspect_embedded_llama_engine() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(|| {
            android_embedded_llama::probe_embedded_llama_library()?;
            let snapshot = android_runtime_observation::read_runtime_snapshot(
                android_llama_runtime::observed_native_runtime);
            Ok(serde_json::json!({"abi_available": true,
                "native_dispatch_enabled": android_native_executor::NATIVE_DISPATCH_ENABLED,
                "native_runtime_phase": snapshot.phase(),
                "legacy_generation_active": android_local_llama::generation_active(),
                "runtime_snapshot": snapshot}))
        }).await.map_err(|_| "Diagnostyka silnika przerwana")?
    }
    #[cfg(not(target_os = "android"))]
    Err("Diagnostyka dostępna tylko na Androidzie".into())
}

#[cfg(target_os = "android")]
fn record_native_ready(path: &std::path::Path) -> Result<(), String> {
    let digest = path.file_name().and_then(|n| n.to_str())
        .and_then(|n| n.strip_suffix(".gguf")).ok_or("Nieprawidłowa nazwa GGUF")?;
    let root = path.parent().ok_or("Nieprawidłowy katalog GGUF")?;
    let size = android_model_cache::cached_size(root, digest)?;
    android_native_readiness::record_prepared(root, digest, size)
}

// Explicit manual command, never called by polling or automatic dispatch.
// Only a coordinator-issued preparation reservation can authorize transfer.
#[tauri::command]
async fn prepare_reserved_phone_gguf(server: String, worker_id: String) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        let (path, _protocol, _local_proof, memory_estimate) =
            android_model_quic::download_reserved_preparation(server, worker_id, |_, _| {}).await?;
        // #829: remember the verified model for native readiness. The
        // content-addressed file name is the verified SHA-256.
        record_native_ready(&path)?;
        // Local success is not independent cleanup evidence or a release.
        // Partial payloads are not a RAM authorization or applied evidence.
        Ok(serde_json::json!({"status":"prepared_local_hold_retained",
            "memory_estimate":memory_estimate}))
    }
    #[cfg(not(target_os = "android"))]
    {
        let _ = (server, worker_id);
        Err("Android required".into())
    }
}

// Issues #841/#861: optional Qwen4/nord engine. It ships in Android builds but
// every command refuses until the person turns it on in the app (the test app
// built with ARENA_EXPERIMENTAL_NORD=1 has it always on).
// No Arena token, reservation, admission or dispatch is involved.
// The pack lives in the app's external files dir, where the system
// DownloadManager can write it; the old internal location is cleaned up.
#[cfg(target_os = "android")]
fn nord_pack_root() -> Result<std::path::PathBuf, String> { android_nord_dm::pack_dir() }

/// Where the on/off choice for the optional engine is kept (app external files dir).
#[cfg(target_os = "android")]
fn nord_settings_dir() -> Result<std::path::PathBuf, String> {
    let root = nord_pack_root()?;
    root.parent().map(|p| p.to_path_buf()).ok_or_else(|| "Brak katalogu aplikacji".to_string())
}

#[cfg(target_os = "android")]
fn nord_require_enabled() -> Result<(), String> { android_nord_pack::require_enabled_in(&nord_settings_dir()?) }

/// The engine executable is packaged (absent only in builds made without build_nord_engine.sh).
#[cfg(target_os = "android")]
fn nord_engine_packaged() -> bool {
    android_embedded_llama::native_library_dir()
        .map(|dir| android_nord_engine::engine_path(&dir).is_file())
        .unwrap_or(false)
}

/// #869: nord may take Arena jobs: packaged, CPU supported, turned on (not the
/// separate test app) and the pinned pack downloaded and verified.
#[cfg(target_os = "android")]
fn nord_plays_arena() -> Result<bool, String> {
    Ok(android_native_executor::NORD_DISPATCH_ENABLED
        && !android_nord_pack::test_build()
        && nord_engine_packaged()
        && android_engine_catalog::nord_cpu_supported()
        && android_nord_pack::enabled_in(&nord_settings_dir()?)
        && android_nord_pack::is_complete(&nord_pack_root()?))
}

/// App-private directory (outside the GGUF cache) that keeps the llama.cpp choice.
#[cfg(target_os = "android")]
fn engine_settings_dir() -> Result<std::path::PathBuf, String> {
    let gguf = android_model_quic::android_gguf_cache_root()?;
    gguf.parent().map(|p| p.to_path_buf()).ok_or_else(|| "Brak katalogu aplikacji".to_string())
}

/// Packaged engines with their state on this phone. Read-only: nothing is loaded.
/// Empty where the person has no choice (desktop and the separate Qwen4 test app).
#[tauri::command]
async fn list_worker_engines() -> Result<Vec<serde_json::Value>, String> {
    #[cfg(target_os = "android")]
    {
        use android_engine_catalog::{describe, llama_enabled_in, nord_cpu_supported, Engine, Observed};
        if android_nord_pack::test_build() { return Ok(Vec::new()); }
        tauri::async_runtime::spawn_blocking(|| {
            let native = android_embedded_llama::native_library_dir()?;
            let gguf = android_model_quic::android_gguf_cache_root()?;
            Ok(vec![
                describe(Engine::LlamaCpp, &Observed {
                    packaged: native.join("libarena_llama_bridge.so").is_file(),
                    cpu_supported: true,
                    enabled: llama_enabled_in(&engine_settings_dir()?),
                    model_ready: android_native_readiness::current(&gguf).is_some(),
                }),
                describe(Engine::Nord, &Observed {
                    packaged: nord_engine_packaged(),
                    cpu_supported: nord_cpu_supported(),
                    enabled: android_nord_pack::enabled_in(&nord_settings_dir()?),
                    model_ready: android_nord_pack::is_complete(&nord_pack_root()?),
                }),
            ])
        }).await.map_err(|_| "Odczyt silników przerwany".to_string())?
    }
    #[cfg(not(target_os = "android"))]
    { Ok(Vec::new()) }
}

#[tauri::command]
fn set_worker_engine_enabled(id: String, enabled: bool) -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        use android_engine_catalog::{nord_cpu_supported, set_enabled, Engine};
        let engine = Engine::from_id(&id)?;
        // Refused while a job, a model load or a download owns the engine.
        let idle = android_local_llama::acquire_local_operation()?;
        if engine == Engine::Nord && enabled {
            if !nord_engine_packaged() { return Err("Ta wersja aplikacji nie zawiera silnika nord".into()); }
            if !nord_cpu_supported() { return Err("Procesor tego telefonu nie obsługuje silnika nord".into()); }
        }
        set_enabled(&idle, engine, enabled, &engine_settings_dir()?, &nord_settings_dir()?)
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (id, enabled); Err("Android required".into()) }
}

#[cfg(target_os = "android")]
fn nord_remove_legacy_internal_pack() {
    if let Ok(gguf) = android_model_quic::android_gguf_cache_root() {
        if let Some(parent) = gguf.parent() { let _ = std::fs::remove_dir_all(parent.join("nord-pack-r13")); }
    }
}

#[tauri::command]
async fn nord_experiment_status() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        let available = nord_engine_packaged();
        let test_build = android_nord_pack::test_build();
        if !available || !android_nord_pack::enabled_in(&nord_settings_dir()?) {
            return Ok(serde_json::json!({"enabled": false, "available": available, "test_build": test_build}));
        }
        let root = nord_pack_root()?;
        let s = android_nord_pack::status_with(&root, &android_nord_dm::AndroidDownloads);
        let free = android_model_cache::android_private_free_bytes().ok();
        Ok(serde_json::json!({"enabled": true, "available": true, "test_build": test_build, "verified_files": s.verified_files,
            "files": android_nord_engine::PACK_FILES.len(), "downloaded": s.downloaded, "total": s.total,
            "free_bytes": free, "space_needed": android_nord_pack::space_needed(&root),
            "busy": android_nord_pack::busy(), "complete": android_nord_pack::is_complete(&root),
            "notifications": android_nord_dm::notifications_enabled(),
            "operation": android_nord_pack::operation().map(|(t, secs)| serde_json::json!({"text": t, "seconds": secs})),
            "details": android_nord_pack::file_details(&root, &android_nord_dm::AndroidDownloads).into_iter()
                .map(|d| serde_json::json!({"name": d.name, "size": d.size, "bytes": d.bytes, "state": d.state, "checked": d.checked, "reason": d.reason}))
                .collect::<Vec<_>>()}))
    }
    #[cfg(not(target_os = "android"))]
    { Ok(serde_json::json!({"enabled": false, "available": false, "test_build": false})) }
}

#[tauri::command]
async fn nord_experiment_download(server: String, worker_id: String) -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        nord_require_enabled()?;
        let _busy = android_nord_pack::acquire()?;
        let root = nord_pack_root()?;
        nord_remove_legacy_internal_pack();
        // Issue #487: display-only entries, kept only for a Worker whose token is
        // on this phone. The download itself needs neither the token nor the Arena.
        let recorded = !android_nord_pack::is_complete(&root)
            && credential_use_permit().and_then(|_permit| token_entry()?.get_password(&server, &worker_id)).is_ok();
        let stream = format!("nord-pack:{}", worker_notifications::now_ms().unwrap_or_default());
        let notice = |kind| if recorded {
            worker_notifications::note(&server, &worker_id, worker_notifications::Notice {
                bytes: Some(android_nord_pack::total_bytes()), ..worker_notifications::Notice::new(kind, &stream) });
        };
        notice(worker_notifications::Kind::PackTransferStarted);
        android_nord_dm::enable_verify_notifications();
        let result = android_nord_pack::download_with_system(&root, &android_nord_dm::AndroidDownloads, android_model_cache::android_private_free_bytes).await;
        android_nord_dm::verify_finished(&result);
        if let Some(kind) = worker_notifications::Kind::pack_outcome(&result) { notice(kind); }
        result
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id); Err("Android required".into()) }
}

#[tauri::command]
fn nord_experiment_notifications() -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        nord_require_enabled()?;
        android_nord_dm::open_notification_settings()
    }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

#[tauri::command]
fn nord_experiment_cancel() { #[cfg(target_os = "android")] android_nord_pack::cancel(); }

#[tauri::command]
async fn nord_experiment_remove() -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        nord_require_enabled()?;
        let root = nord_pack_root()?;
        if android_nord_pack::busy() { return Err("Najpierw przerwij pobieranie lub test".into()); }
        // #869: never delete files a running Arena engine still uses.
        let _idle = android_local_llama::acquire_local_operation()?;
        android_nord_pack::cancel_system(&root, &android_nord_dm::AndroidDownloads);
        android_nord_pack::remove_all(&root)
    }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

#[tauri::command]
async fn nord_experiment_test() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        nord_require_enabled()?;
        // One engine at a time: the same permit guards llama.cpp jobs (#864).
        let operation = android_local_llama::acquire_local_operation()?;
        operation.name("test Qwen4");
        let busy = android_nord_pack::acquire()?;
        let root = nord_pack_root()?;
        let engine = android_nord_engine::engine_path(&android_embedded_llama::native_library_dir()?);
        tauri::async_runtime::spawn_blocking(move || {
            let _operation = operation;
            let _busy = busy;
            android_nord_pack::run_local_test(&engine, &root)
        }).await.map_err(|_| "Test nord przerwany".to_string())?
    }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

// Issue #890: local comparison of the packaged engines on 200 fixed positions.
// The page names an engine only; paths, models and positions stay native.
#[cfg(target_os = "android")]
fn engine_comparison_dir() -> Result<std::path::PathBuf, String> { Ok(engine_settings_dir()?.join("engine-comparison")) }

/// Engines that can be compared now: (engine id, contender with the model identity).
#[cfg(target_os = "android")]
fn engine_comparison_contenders() -> Result<Vec<(&'static str, String)>, String> {
    use android_engine_comparison::android::{llama_contender, NORD};
    let mut ready = Vec::new();
    if nord_engine_packaged() && android_engine_catalog::nord_cpu_supported()
        && android_nord_pack::enabled_in(&nord_settings_dir()?) && android_nord_pack::is_complete(&nord_pack_root()?) {
        ready.push(("nord", NORD.to_string()));
    }
    if android_engine_catalog::llama_enabled_in(&engine_settings_dir()?) {
        if let Some(digest) = android_native_readiness::current(&android_model_quic::android_gguf_cache_root()?) {
            ready.push(("llama.cpp", llama_contender(&digest)));
        }
    }
    Ok(ready)
}

/// Cheap enough for polling: what can run, what runs now and which results exist.
#[tauri::command]
async fn engine_comparison_status() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(|| Ok(serde_json::json!({
            "ready": engine_comparison_contenders()?.into_iter()
                .map(|(engine, contender)| serde_json::json!({"engine": engine, "contender": contender})).collect::<Vec<_>>(),
            "saved": android_engine_comparison::saved(&engine_comparison_dir()?),
            "live": android_engine_comparison::live(),
            "test_app": android_test_update::enabled(),
        }))).await.map_err(|_| "Odczyt porównania przerwany".to_string())?
    }
    #[cfg(not(target_os = "android"))]
    { Ok(serde_json::json!({"ready": [], "saved": [], "live": null, "test_app": false})) }
}

/// Runs until all positions are answered, the person pauses or the engine fails.
#[tauri::command]
async fn engine_comparison_start(engine: String, model: Option<String>) -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        // One engine at a time: Arena jobs take the same permit (#864).
        let permit = android_local_llama::acquire_native_generation()?;
        permit.name("porównanie silników");
        tauri::async_runtime::spawn_blocking(move || {
            use android_engine_comparison::android::{run_llama, run_nord};
            let dir = engine_comparison_dir()?;
            // The panel may name any downloaded GGUF; run_llama verifies the file itself.
            if let Some(digest) = model {
                if engine != "llama.cpp" || !android_model_cache::valid_digest(&digest) {
                    return Err("Nieznany model".into());
                }
                if !android_engine_catalog::llama_enabled_in(&engine_settings_dir()?) {
                    return Err("Włącz silnik llama.cpp na telefonie".into());
                }
                return run_llama(permit, &dir, digest);
            }
            let (_, contender) = engine_comparison_contenders()?.into_iter().find(|(id, _)| *id == engine)
                .ok_or("Ten silnik nie jest gotowy: włącz go i pobierz model")?;
            if engine == "nord" {
                let exe = android_nord_engine::engine_path(&android_embedded_llama::native_library_dir()?);
                return run_nord(permit, &dir, exe, nord_pack_root()?);
            }
            let digest = contender.strip_prefix("llama-").ok_or("Nieznany model")?.to_string();
            run_llama(permit, &dir, digest)
        }).await.map_err(|_| "Porównanie przerwane".to_string())?
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (engine, model); Err("Android required".into()) }
}

#[tauri::command]
fn engine_comparison_pause() { #[cfg(target_os = "android")] android_engine_comparison::pause(); }

/// Full results of every saved contender and the paired comparison of each two.
#[tauri::command]
async fn engine_comparison_results() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(|| {
            use android_engine_comparison::{compare, results, saved};
            let dir = engine_comparison_dir()?;
            let names = saved(&dir);
            let mut pairs = Vec::new();
            for (i, a) in names.iter().enumerate() {
                for b in &names[i + 1..] { if let Ok(pair) = compare(&dir, a, b) { pairs.push(pair); } }
            }
            // A damaged file stays visible, so that the person can delete it.
            let contenders: Vec<_> = names.iter().map(|name| results(&dir, name)
                .unwrap_or_else(|error| serde_json::json!({"contender": name, "error": error}))).collect();
            Ok(serde_json::json!({"contenders": contenders, "pairs": pairs}))
        }).await.map_err(|_| "Odczyt wyników przerwany".to_string())?
    }
    #[cfg(not(target_os = "android"))]
    { Ok(serde_json::json!({"contenders": [], "pairs": []})) }
}

#[tauri::command]
fn engine_comparison_reset(contender: String) -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        let _idle = android_local_llama::acquire_local_operation()?;
        android_engine_comparison::reset(&engine_comparison_dir()?, &contender)
    }
    #[cfg(not(target_os = "android"))]
    { let _ = contender; Err("Android required".into()) }
}

// Issue #395: manual speed measurement of the ready GGUF model on llama.cpp.
// Local only: no token, reservation, dispatch, ranking or report to the Arena.
#[cfg(target_os = "android")]
fn speed_benchmark_file() -> Result<std::path::PathBuf, String> { Ok(engine_settings_dir()?.join("speed-benchmark.json")) }

#[cfg(target_os = "android")]
fn speed_benchmark_model() -> Result<Option<String>, String> {
    if !android_engine_catalog::llama_enabled_in(&engine_settings_dir()?) { return Ok(None); }
    Ok(android_native_readiness::current(&android_model_quic::android_gguf_cache_root()?))
}

/// Android's own flag on the WebView: the screen does not turn off by itself while it is set.
/// The page's Screen Wake Lock stays, but the phone's screen still went dark during a run.
#[cfg(target_os = "android")]
fn keep_screen_on(window: &tauri::WebviewWindow, on: bool) {
    let _ = window.with_webview(move |webview| webview.jni_handle().exec(move |env, _, view| {
        let value = [jni021::objects::JValue::Bool(on.into())];
        if env.call_method(view, "setKeepScreenOn", "(Z)V", &value).is_err() {
            let _ = env.exception_clear();
        }
    }));
}

#[tauri::command]
async fn speed_benchmark_status() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(|| {
            let (runs, error) = match android_speed_benchmark::load(&speed_benchmark_file()?) {
                Ok(runs) => (runs, None),
                Err(error) => (Vec::new(), Some(error)),
            };
            Ok(serde_json::json!({"model": speed_benchmark_model()?,
                "live": android_speed_benchmark::live(), "runs": runs, "error": error}))
        }).await.map_err(|_| "Odczyt pomiarów przerwany".to_string())?
    }
    #[cfg(not(target_os = "android"))]
    { Ok(serde_json::json!({"model": null, "live": null, "runs": [], "error": null})) }
}

/// Bounded run started by the person; the permit refuses it while a move is computed.
#[tauri::command]
async fn speed_benchmark_start(window: tauri::WebviewWindow) -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        let permit = android_local_llama::acquire_native_generation()?;
        permit.name("pomiar szybkości modelu");
        // A screen that goes dark hides the app and ends the run.
        keep_screen_on(&window, true);
        let result = tauri::async_runtime::spawn_blocking(move || {
            let digest = speed_benchmark_model()?.ok_or("Włącz llama.cpp i pobierz model")?;
            android_speed_benchmark::android::run(permit, &speed_benchmark_file()?, digest)
        }).await.map_err(|_| "Pomiar przerwany".to_string());
        keep_screen_on(&window, false);
        result?
    }
    #[cfg(not(target_os = "android"))]
    { let _ = window; Err("Android required".into()) }
}

#[tauri::command]
fn speed_benchmark_stop() { #[cfg(target_os = "android")] android_speed_benchmark::stop(); }

#[tauri::command]
fn speed_benchmark_clear() -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        let _idle = android_local_llama::acquire_local_operation()?;
        android_speed_benchmark::clear(&speed_benchmark_file()?)
    }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

#[tauri::command]
fn open_install_permission() -> Result<(), String> {
    #[cfg(target_os = "android")]
    { android_install_permission::open_install_permission() }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

/// Fallback page of the Arena server (#949, worker_release_page.py).
pub(crate) const UPDATE_PAGE: &str = "https://arena.148-113-182-137.sslip.io/aktualizacje";

/// Opens that one fixed page in the system browser; the GUI passes no address.
#[tauri::command]
fn open_update_page() -> Result<(), String> {
    #[cfg(target_os = "android")]
    { android_install_permission::open_update_page() }
    #[cfg(target_os = "windows")]
    { windows_open_page::open_update_page() }
    // Elsewhere the GUI shows the address instead.
    #[cfg(not(any(target_os = "android", target_os = "windows")))]
    { Err("Otwórz stronę w przeglądarce".into()) }
}

/// GitHub page of one Worker release; `None` for anything but a strict Worker tag.
fn release_page_url(tag: &str) -> Option<String> {
    [WorkerReleaseChannel::Latest, WorkerReleaseChannel::PreRelease].into_iter()
        .find_map(|channel| worker_release_version(tag, channel))?;
    Some(format!("https://github.com/MarVinPL/ai-chess-arena/releases/tag/{tag}"))
}

/// "Opcja awaryjna": opens the release in the system browser; the GUI names only the tag.
#[tauri::command]
fn open_release_page(tag: String) -> Result<(), String> {
    let address = release_page_url(&tag).ok_or("Nieprawidłowe wydanie Workera")?;
    #[cfg(target_os = "android")]
    { android_install_permission::open_in_browser(&address) }
    #[cfg(target_os = "windows")]
    { windows_open_page::open_in_browser(&address) }
    #[cfg(not(any(target_os = "android", target_os = "windows")))]
    { let _ = address; Err("Otwórz stronę w przeglądarce".into()) }
}

// Issue #887: updates of the separate Qwen4 test app. The page names only the
// version it showed; address, size, SHA-256 and signer stay native.
#[tauri::command]
async fn test_app_update_check() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        if !android_test_update::enabled() { return Ok(serde_json::json!({"supported": false})); }
        android_test_update::check().await
    }
    #[cfg(not(target_os = "android"))]
    { Ok(serde_json::json!({"supported": false})) }
}

// The "Działaj w tle" switch (both apps); `None` only reads it.
#[tauri::command]
async fn background_mode(enable: Option<bool>) -> Result<bool, String> {
    #[cfg(target_os = "android")]
    {
        android_background::mode(enable)
    }
    #[cfg(not(target_os = "android"))]
    { let _ = enable; Err("Android required".into()) }
}

/// #1022: the same status line in the "Działaj w tle" notification. False = the service is off.
#[tauri::command]
async fn background_status(title: String, text: String) -> Result<bool, String> {
    let short = |value: String| value.chars().filter(|c| !c.is_control()).take(160).collect::<String>();
    let (title, text) = (short(title), short(text));
    #[cfg(target_os = "android")]
    {
        android_background::show_status(&title, &text)
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (title, text); Err("Android required".into()) }
}

#[tauri::command]
async fn suspend_background_for_update() -> Result<bool, String> {
    #[cfg(target_os = "android")]
    {
        android_background::suspend_for_update()
    }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

// Android's own question; the app cannot lift the battery limits by itself.
#[tauri::command]
async fn background_battery(ask: bool) -> Result<bool, String> {
    #[cfg(target_os = "android")]
    {
        android_background::battery_unrestricted(ask)
    }
    #[cfg(not(target_os = "android"))]
    { let _ = ask; Err("Android required".into()) }
}

#[tauri::command]
async fn open_autostart_settings() -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        android_background::open_autostart()
    }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

// Shared model folder (#959), in both apps: whether it is picked, and the picker.
#[tauri::command]
async fn shared_model_folder(pick: bool) -> Result<String, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(move || {
            if pick { android_model_quic::pick_probe_folder()?; }
            Ok(if android_model_quic::shared_folder_ready()? { "ready" } else { "missing" }.to_string())
        }).await.map_err(|_| "Wybór folderu przerwany")?
    }
    #[cfg(not(target_os = "android"))]
    { let _ = pick; Err("Android required".into()) }
}

#[tauri::command]
async fn test_app_update_install(app: tauri::AppHandle, version_code: u64) -> Result<String, String> {
    #[cfg(target_os = "android")]
    {
        if !android_test_update::enabled() { return Err("Tylko w aplikacji testowej".into()); }
        // Installing ends the process: never during a test, a game or a model download.
        let _operation = android_local_llama::acquire_local_operation()?;
        _operation.name("instalowanie aktualizacji");
        if android_nord_pack::busy() { return Err("Najpierw przerwij pobieranie lub test".into()); }
        android_test_update::install(&app, version_code).await
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (app, version_code); Err("Android required".into()) }
}

// What is on the phone: the GGUF digests, and first the Qwen4 pack when all of it is verified.
#[cfg(target_os = "android")]
fn downloaded_digests() -> Vec<String> {
    let mut digests = android_model_quic::android_gguf_cache_root()
        .map(|root| android_model_cache::cached_digests(&root)).unwrap_or_default();
    if nord_pack_root().is_ok_and(|root| android_nord_pack::is_complete(&root)) {
        digests.insert(0, android_nord_pack::PANEL_DIGEST.into());
        digests.truncate(16);
    }
    digests
}

#[tauri::command]
async fn downloaded_phone_models() -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        let mut digests = downloaded_digests();
        let nord = digests.first().is_some_and(|d| d == android_nord_pack::PANEL_DIGEST);
        if nord { digests.remove(0); }
        // The one model used for tasks; the page offers no button for it.
        let active = android_model_quic::android_gguf_cache_root().ok()
            .and_then(|root| android_native_readiness::current(&root));
        Ok(serde_json::json!({"gguf": digests, "nord": nord, "active": active}))
    }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

// Panel commands: the token stays native, the WebView sees only a closed kind.
#[tauri::command]
async fn poll_panel_command(app: tauri::AppHandle, server: String, worker_id: String, allowed: bool) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    { android_screen_off::page_poll(app, server, worker_id, allowed).await }
    #[cfg(not(target_os = "android"))]
    { let _ = (app, server, worker_id, allowed); Err("Android required".into()) }
}

#[cfg(target_os = "android")]
pub(crate) async fn ask_panel_command(server: &str, worker_id: &str, allowed: bool) -> Result<serde_json::Value, String> {
    let cached = downloaded_digests();
    // With the switch off nothing about the comparison leaves the phone.
    let comparison = if allowed {
        tauri::async_runtime::spawn_blocking(|| engine_comparison_dir().ok()
            .map(|dir| android_engine_comparison::report(&dir))).await.ok().flatten()
    } else { None };
    let speed = if allowed {
        tauri::async_runtime::spawn_blocking(|| speed_benchmark_file().ok()
            .map(|file| android_speed_benchmark::report(&file))).await.ok().flatten()
    } else { None };
    let llama = if allowed {
        engine_settings_dir().ok().map(|dir| android_engine_catalog::llama_enabled_in(&dir))
    } else { None };
    let answer = android_update_coordinator::poll_panel_command(server, worker_id, allowed, cached, comparison, speed, llama).await;
    android_sleep_diary::polled(server, worker_id, allowed, answer.is_ok()).await;
    answer
}

#[tauri::command]
async fn report_panel_command(server: String, worker_id: String, command_id: String, reason: Option<String>,
    detail: Option<String>, install: Option<bool>) -> Result<(), String> {
    #[cfg(target_os = "android")]
    { android_update_coordinator::report_panel_command(&server, &worker_id, &command_id, reason, detail, install == Some(true)).await }
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id, command_id, reason, detail, install); Err("Android required".into()) }
}

// A download ordered from the panel starts only on an unmetered network.
#[tauri::command]
async fn network_is_metered() -> Result<bool, String> {
    #[cfg(target_os = "android")]
    { android_model_quic::active_network_is_metered() }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

// Removes the one GGUF the Arena's command named; the WebView passes only the command id.
#[tauri::command]
async fn remove_phone_model(command_id: String) -> Result<bool, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(move || {
            let root = android_model_quic::android_gguf_cache_root()?;
            android_panel_models::remove_ordered(&root, &command_id)
        }).await.map_err(|_| "Usuwanie modelu przerwane")?
    }
    #[cfg(not(target_os = "android"))]
    { let _ = command_id; Err("Android required".into()) }
}

// Notification that opens the app when a panel command waits; tokens stay native.
#[tauri::command]
async fn register_panel_push(server: String, worker_id: String, ask: bool) -> Result<bool, String> {
    #[cfg(target_os = "android")]
    { android_update_coordinator::register_panel_push(&server, &worker_id, ask).await }
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id, ask); Err("Android required".into()) }
}

// #830 variant A: list models the Arena admitted for this phone. The token
// stays native; the WebView receives only display fields.
#[tauri::command]
async fn list_phone_models(server: String, worker_id: String) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        let mut list = android_update_coordinator::list_preparation_models(&server, &worker_id).await?;
        // #905: every model is listed; the person sees whether it fits now.
        let available = android_resource_snapshot::system_memory().ok().and_then(|m| m.available_bytes);
        if let Some(models) = list["models"].as_array_mut() {
            for model in models {
                let need = model["size_bytes"].as_u64().and_then(android_resource_gate::listing_ram_need);
                model["ram_needed_bytes"] = serde_json::json!(need);
                model["ram_available_bytes"] = serde_json::json!(available);
            }
        }
        Ok(list)
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id); Err("Android required".into()) }
}

// #830 variant A: explicit "Pobierz" by the person at the phone. Reserve,
// download through the existing verified path, remember native readiness
// and report the outcome so the Arena releases the hold.
#[tauri::command]
async fn download_phone_model(app: tauri::AppHandle, server: String, worker_id: String, model_id: u64, version_id: u64)
    -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        // The page and the stand-in for it (#1039) must not share one reservation:
        // the refused one would report the other's download as failed.
        static ONE: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
        let _one = ONE.try_lock().map_err(|_| "Pobieranie modelu już trwa")?;
        let hold = android_update_coordinator::request_preparation(&server, &worker_id, model_id, version_id).await?;
        let reservation = hold.id().to_owned();
        // Issue #487: display-only entries of the local notification center.
        let notice = |kind, bytes| worker_notifications::note(&server, &worker_id,
            worker_notifications::Notice { bytes, ..worker_notifications::Notice::new(kind, &reservation) });
        notice(worker_notifications::Kind::ModelTransferStarted, None);
        // Issue #926: display-only progress for the page; bytes and hashes are checked natively.
        let mut throttle = android_model_download::ProgressThrottle::default();
        // Issue #967: SHA-256 percent on the page and in an Android notification.
        let verify_app = app.clone();
        let mut verify_throttle = android_model_download::ProgressThrottle::default();
        let verify_scope = android_model_cache::VerifyProgressScope::enter(move |checked, total| {
            use tauri::Emitter;
            if total == 0 || !verify_throttle.due(std::time::Instant::now(), checked, total) { return; }
            let _ = verify_app.emit("phone-model-download-progress",
                serde_json::json!({"received": checked, "total": total, "verify": true}));
            let permille = (checked.min(total) as u128 * 1000 / total as u128) as i32;
            android_model_quic::notify_model(
                &format!("Sprawdzam SHA-256: {}%", permille / 10), permille, true);
        });
        let progress = move |received: u64, total: u64| {
            use tauri::Emitter;
            if throttle.due(std::time::Instant::now(), received, total) {
                let _ = app.emit("phone-model-download-progress",
                    serde_json::json!({"received": received, "total": total,
                        "waiting": android_model_quic::transfer_waiting()}));
            }
        };
        let outcome = async {
            let (path, _protocol, _local_proof, memory_estimate) =
                android_model_quic::download_reserved_preparation(server.clone(), worker_id.clone(), progress).await?;
            record_native_ready(&path)?;
            let digest = path.file_name().and_then(|n| n.to_str())
                .and_then(|n| n.strip_suffix(".gguf")).ok_or("Nieprawidłowa nazwa GGUF")?.to_owned();
            let size = android_model_cache::cached_size(path.parent().ok_or("Nieprawidłowy katalog GGUF")?, &digest)?;
            Ok::<_, String>((digest, size, memory_estimate))
        }.await;
        drop(verify_scope);
        match &outcome {
            Ok((_, size, _)) => notice(worker_notifications::Kind::ModelVerified, Some(*size)),
            Err(_) => notice(worker_notifications::Kind::ModelFailed, None),
        }
        match &outcome {
            Ok(_) => android_model_quic::notify_model("Model gotowy (SHA-256 zgodny).", -1, false),
            Err(error) => android_model_quic::notify_model(&format!("Pobieranie nieudane: {error}"), -1, false),
        }
        match outcome {
            Ok((digest, size, memory_estimate)) => {
                android_update_coordinator::complete_preparation(&server, &worker_id, &reservation, Some((&digest, size))).await?;
                Ok(serde_json::json!({"status": "prepared", "sha256": digest, "size_bytes": size,
                    "memory_estimate": memory_estimate}))
            }
            Err(error) => {
                // Best effort: an unreported hold needs the Admin release button.
                let reported = android_update_coordinator::complete_preparation(&server, &worker_id, &reservation, None).await.is_ok();
                Err(if reported { error } else { format!("{error} (rezerwacja nie zgłoszona, Admin może ją zwolnić po 15 min)") })
            }
        }
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (app, server, worker_id, model_id, version_id); Err("Android required".into()) }
}

// Independent of native inference dispatch; #395/#398 must enforce resource limits.
const MANUAL_NATIVE_BENCHMARK_ENABLED: bool = false;

fn require_manual_native_benchmark() -> Result<(), String> {
    if !MANUAL_NATIVE_BENCHMARK_ENABLED {
        return Err("Benchmark natywny wyłączony".into());
    }
    Ok(())
}

// Explicit manual command, never invoked by polling or automatic dispatch.
#[tauri::command]
async fn benchmark_reserved_phone_gguf(server: String, worker_id: String) -> Result<serde_json::Value, String> {
    require_manual_native_benchmark()?;
    #[cfg(target_os = "android")]
    { android_llama_runtime::run_reserved_benchmark(server, worker_id).await }
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id); Err("Android required".into()) }
}

#[tauri::command]
async fn inspect_phone_quic_protocol() -> Result<String, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(android_model_quic::probe_protocol)
            .await.map_err(|_| "Diagnostyka QUIC przerwana")?
    }
    #[cfg(not(target_os = "android"))]
    Err("Diagnostyka dostępna tylko na Androidzie".into())
}

// The desktop app connects outbound only. Never pass the token into JS or a URL.
// HTTPS is mandatory; redirect following is disabled to avoid credential leakage.
#[tauri::command]
async fn verify_worker_connection(server: String, worker_id: String) -> Result<bool, String> {
    let _credential_use = credential_use_permit()?;
    let token = token_entry()?.get_password(&server, &worker_id)?;
    authenticate_worker(&server, &worker_id, &token).await
}

#[tauri::command]
async fn report_worker_version(server: String, worker_id: String, channel: String) -> Result<(), String> {
    worker_version_report::send_observation(&server, &worker_id, &channel).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct WorkerAuthentication {
    authenticated: bool,
    worker_id: String,
}

impl WorkerAuthentication {
    fn confirms_identity(&self, worker_id: &str) -> bool {
        self.authenticated && self.worker_id == worker_id
    }
}

async fn authenticate_worker(server: &str, worker_id: &str, token: &str) -> Result<bool, String> {
    if !(8..=96).contains(&worker_id.len())
        || !worker_id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        return Err("Nieprawidłowy identyfikator komputera".into());
    }
    let url = credential_vault::coordinator_url(server)?;
    let client = crate::tls::client_builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(12))
        .build().map_err(|_| "Błąd klienta HTTPS")?;
    let endpoint = url.join("api/remote-workers/authenticate")
        .map_err(|_| "Nieprawidłowy adres endpointu")?;
    let response = client.post(endpoint).json(&serde_json::json!({
        "worker_id": worker_id, "token": token
    })).send().await.map_err(|_| "Nie udało się połączyć przez HTTPS")?;
    if response.status() == reqwest::StatusCode::UNAUTHORIZED {
        return Ok(false);
    }
    if response.status() != reqwest::StatusCode::OK {
        return Err("Serwer odrzucił żądanie".into());
    }

    let result: WorkerAuthentication = bounded_json_response(response, 4096).await?;
    Ok(result.confirms_identity(worker_id))
}

#[cfg(test)]
#[test]
fn worker_authentication_requires_exact_confirmed_identity() {
    let id = "worker_12345678";
    let accepted = r#"{"authenticated":true,"worker_id":"worker_12345678"}"#;
    let reply: WorkerAuthentication = serde_json::from_str(accepted).unwrap();
    assert!(reply.confirms_identity(id));
    assert!(!reply.confirms_identity("worker_87654321"));
    let rejected: WorkerAuthentication =
        serde_json::from_str(&accepted.replace("true", "false")).unwrap();
    assert!(!rejected.confirms_identity(id));
    for malformed in [
        r#"{"authenticated":true}"#,
        r#"{"authenticated":false,"authenticated":true,"worker_id":"worker_12345678"}"#,
    ] {
        assert!(serde_json::from_str::<WorkerAuthentication>(malformed).is_err());
    }
}

// Read-only, explicit job inspection. This never starts inferencing, downloads
// models, executes a command, or acknowledges a chess move.
#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct PendingWorkerJob {
    version: u8,
    job_id: String,
    fen: String,
    model_sha256: String,
    max_tokens: u16,
    timeout_seconds: u16,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    variant: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    legal_moves: Option<Vec<String>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PendingJobResponse {
    job: Option<PendingWorkerJob>,
}

fn validate_pending_worker_job(job: &PendingWorkerJob) -> bool {
    let id = job.job_id.as_bytes();
    if !matches!(job.version, 1..=3) || id.len() < 8 || id.len() > 96 ||
        !id.iter().all(|c| c.is_ascii_alphanumeric() || *c == b'_' || *c == b'-') {
        return false;
    }
    if job.model_sha256.len() != 64 ||
        !job.model_sha256.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return false;
    }
    if !(1..=1024).contains(&job.max_tokens) || !(1..=600).contains(&job.timeout_seconds) {
        return false;
    }
    match (job.version, job.variant.as_deref(), job.legal_moves.as_ref()) {
        (1, None, None) => {},
        (2, None, Some(moves)) | (3, Some("standard" | "elimination"), Some(moves)) => {
            if moves.is_empty() || moves.len() > 256 || !moves.windows(2).all(|w| w[0] < w[1]) ||
                !moves.iter().all(|m| {
                    let b = m.as_bytes();
                    matches!(b.len(), 4 | 5) && matches!(b[0], b'a'..=b'h') && matches!(b[1], b'1'..=b'8') &&
                    matches!(b[2], b'a'..=b'h') && matches!(b[3], b'1'..=b'8') &&
                    (b.len() == 4 || b"qrbn".contains(&b[4])) && b[..2] != b[2..4]
                }) { return false; }
        },
        _ => return false,
    }
    // A structural FEN check is defense in depth. The VPS validates a full
    // chess.Board and is the sole legal-move/checkpoint authority.
    if job.fen.len() > 120 || !job.fen.is_ascii() { return false; }
    let parts: Vec<&str> = job.fen.split(' ').collect();
    if parts.len() != 6 || !["w", "b"].contains(&parts[1]) ||
        !parts[4].bytes().all(|c| c.is_ascii_digit()) ||
        !parts[5].bytes().all(|c| c.is_ascii_digit()) ||
        parts[4].is_empty() || parts[5].is_empty() {
        return false;
    }
    if parts[3] != "-" && !(parts[3].len() == 2
        && matches!(parts[3].as_bytes()[0], b'a'..=b'h')
        && matches!(parts[3].as_bytes()[1], b'3' | b'6')) {
        return false;
    }
    if parts[2] != "-" && (parts[2].is_empty() ||
        parts[2].len() > 4 || !parts[2].bytes().all(|c| b"KQkq".contains(&c))) {
        return false;
    }
    let ranks: Vec<&str> = parts[0].split('/').collect();
    ranks.len() == 8 && ranks.iter().all(|rank| {
        let mut n = 0usize;
        for b in rank.bytes() {
            if (b'1'..=b'8').contains(&b) { n += (b - b'0') as usize; }
            else if b"prnbqkPRNBQK".contains(&b) { n += 1; }
            else { return false; }
        }
        n == 8
    })
}

#[tauri::command]
async fn preview_worker_job(server: String, worker_id: String) -> Result<Option<PendingWorkerJob>, String> {
    let _credential_use = credential_use_permit()?;
    if worker_id.len() < 8 || worker_id.len() > 96 ||
        !worker_id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-') {
        return Err("Nieprawidłowy identyfikator Workera".into());
    }
    let url = credential_vault::coordinator_url(&server)?;
    let token = token_entry()?.get_password(&server, &worker_id)?;
    let client = crate::tls::client_builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(12)).build()
        .map_err(|_| "Błąd klienta HTTPS")?;
    let endpoint = url.join("api/remote-workers/job")
        .map_err(|_| "Błąd adresu endpointu")?;
    let mut response = client.post(endpoint)
        .json(&serde_json::json!({"worker_id": worker_id, "token": token}))
        .send().await.map_err(|_| "Błąd sieci HTTPS")?;
    if response.status() == reqwest::StatusCode::UNAUTHORIZED {
        return Err("Serwer odrzucił zapisany token".into());
    }
    if response.status() == reqwest::StatusCode::TOO_MANY_REQUESTS {
        return Err("Przekroczono limit sprawdzania zadań".into());
    }
    if !response.status().is_success() {
        return Err("Serwer nie udostępnia jeszcze odbioru zadań".into());
    }
    if response.content_length().map(|n| n > 4096).unwrap_or(false) {
        return Err("Nieprawidłowy rozmiar odpowiedzi".into());
    }
    // Limit actual bytes too: chunked/malformed servers must not cause
    // an unbounded allocation on a battery-powered volunteer device.
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| "Błąd odczytu HTTPS")? {
        if chunk.len() > 4096 - bytes.len() {
            return Err("Zbyt duża odpowiedź serwera".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    let reply: PendingJobResponse = serde_json::from_slice(&bytes)
        .map_err(|_| "Nieprawidłowa struktura zadania")?;
    if let Some(ref job) = reply.job {
        if !validate_pending_worker_job(job) {
            return Err("Nieprawidłowe lub niekompletne zlecenie inferencji".into());
        }
    }
    Ok(reply.job)
}

// Read untrusted HTTPS JSON with a strict memory budget, including chunked
// responses and inaccurate Content-Length values. Never allow a remote host
// to allocate unlimited memory on an Android device.
async fn bounded_response_bytes(mut response: reqwest::Response, limit: usize)
    -> Result<Vec<u8>, String> {
    if response.content_length().map(|n| n > limit as u64).unwrap_or(false) {
        return Err("Zbyt duża odpowiedź HTTPS".into());
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| "Błąd odczytu HTTPS")? {
        if chunk.len() > limit - bytes.len() {
            return Err("Zbyt duża odpowiedź HTTPS".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(bytes)
}

async fn bounded_json_response<T: serde::de::DeserializeOwned>(response: reqwest::Response, limit: usize)
    -> Result<T, String> {
    let bytes = bounded_response_bytes(response, limit).await?;
    serde_json::from_slice(&bytes).map_err(|_| "Nieprawidłowy JSON HTTPS".into())
}

// Advisory only: the server currently returns unknown until its durable
// coordinator job registry is wired. Never interpret an error as idle.
#[tauri::command]
async fn check_update_safety(server: String, worker_id: String) -> Result<String, String> {
    update_safety(server, worker_id, false).await
}

/// `confirm_idle`: the person tapped install and this app has stopped its work, so
/// the Arena may confirm idle if it has no job for this Worker either.
async fn update_safety(server: String, worker_id: String, confirm_idle: bool) -> Result<String, String> {
    let _credential_use = credential_use_permit()?;
    if worker_id.len() < 8 || worker_id.len() > 96 ||
        !worker_id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-') {
        return Err("Nieprawidłowy identyfikator komputera".into());
    }
    let url = credential_vault::coordinator_url(&server)?;
    let token = token_entry()?.get_password(&server, &worker_id)?;
    let client = crate::tls::client_builder().redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(12)).build().map_err(|_| "Błąd klienta HTTPS")?;
    let endpoint = url.join("api/remote-workers/update-safety")
        .map_err(|_| "Nieprawidłowy endpoint")?;
    let nonce = android_update_coordinator::random_nonce()?;
    let mut body = serde_json::json!({ "worker_id": worker_id, "token": token, "nonce": nonce });
    if confirm_idle { body["confirm_idle"] = true.into(); }
    let response = client.post(endpoint).json(&body)
        .send().await.map_err(|_| "Nie udało się sprawdzić stanu zadań")?;
    if !response.status().is_success() { return Err("Nie udało się potwierdzić stanu zadań".into()); }
    let data: serde_json::Value = bounded_json_response(response, 4096).await?;
    let state = data.get("state").and_then(|v| v.as_str()).unwrap_or("unknown");
    // Server response must explicitly prove fresh coordinator-derived idle:
    // previously cached or unauthenticated "idle_confirmed" is NOT enough.
    // Legacy servers without nonce/time/task evidence remain fail-closed.
    if state == "running" { return Ok("running".into()); }
    let now = android_update_coordinator::system_unix_ms()?;
    if android_update_coordinator::fresh_authenticated_idle(&data, &worker_id, &nonce, now) {
        Ok("idle_confirmed".into())
    } else {
        Ok("unknown".into())
    }
}

// Read-only release discovery. GitHub metadata is never treated as permission
// to install: signed Tauri artifacts and a verified idle state are required.
#[derive(Serialize)]
struct ReleaseCandidateDetails {
    version_code: u64,
    size_bytes: u64,
}

#[derive(Serialize)]
struct ReleaseInfo {
    current_version: String,
    installed_version_code: Option<u64>,
    selection_id: Option<String>,
    latest_version: Option<String>,
    candidate_details: Option<ReleaseCandidateDetails>,
    update_available: bool,
    release_notes_url: Option<String>,
    // Read-only indicator: candidate metadata is not an installable APK.
    apk_asset_available: bool,
}

fn numeric_version(version: &str) -> Option<[u64; 3]> {
    let version = version.strip_prefix('v').unwrap_or(version);
    if version.is_empty() || version.contains('-') || version.contains('+') { return None; }
    let parts: Vec<_> = version.split('.').collect();
    if parts.len() != 3 || parts.iter().any(|p| p.is_empty() || !p.bytes().all(|c| c.is_ascii_digit())) { return None; }
    Some([parts[0].parse().ok()?, parts[1].parse().ok()?, parts[2].parse().ok()?])
}

// Explicit, read-only release channels. Neither channel permits installation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum WorkerReleaseChannel { Latest, PreRelease }

impl WorkerReleaseChannel {
    fn parse(name: &str) -> Result<Self, String> {
        match name {
            "latest" => Ok(Self::Latest),
            "pre-release" => Ok(Self::PreRelease),
            _ => Err("Nieznany kanał aktualizacji".into()),
        }
    }
    #[cfg(any(not(target_os = "android"), test))]
    fn is_prerelease(self) -> bool { self == Self::PreRelease }
}

fn worker_release_version(tag: &str, channel: WorkerReleaseChannel) -> Option<[u64; 3]> {
    let (_, version) = android_update_asset::split_android_tag(tag)?;
    if channel == WorkerReleaseChannel::Latest { return numeric_version(version); }
    let (base, suffix) = version.split_once('-')?;
    if suffix.is_empty() || suffix.len() > 64 || suffix.starts_with('.')
        || suffix.ends_with('.') || suffix.contains("..")
        || suffix.split('.').any(|part| part.is_empty() ||
            !part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-')) {
        return None;
    }
    numeric_version(base)
}

#[cfg(any(not(target_os = "android"), test))]
fn release_published_at(release: &serde_json::Value) -> &str {
    release.get("published_at").and_then(|v| v.as_str()).unwrap_or("")
}

// Filter out server releases, drafts, and mismatched prerelease flags.
#[cfg(any(not(target_os = "android"), test))]
fn newest_worker_release(releases: &[serde_json::Value], channel: WorkerReleaseChannel)
    -> Option<([u64; 3], &str, &serde_json::Value)> {
    releases.iter()
        .filter(|r| r.get("draft").and_then(|v| v.as_bool()) == Some(false)
            && r.get("prerelease").and_then(|v| v.as_bool()) == Some(channel.is_prerelease()))
        .filter_map(|r| {
            let tag = r.get("tag_name")?.as_str()?;
            Some((worker_release_version(tag, channel)?, tag, r))
        })
        .max_by(|a, b| a.0.cmp(&b.0)
            .then_with(|| release_published_at(a.2).cmp(release_published_at(b.2)))
            .then_with(|| a.1.cmp(b.1)))
}

// The desktop informational check can read public GitHub release listings.
#[cfg(not(target_os = "android"))]
async fn fetch_worker_releases() -> Result<Vec<serde_json::Value>, String> {
    let client = crate::tls::client_builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(8))
        .build().map_err(|_| "Błąd klienta HTTPS")?;
    // This repository publishes server and adapter releases too.
    let response = client.get("https://api.github.com/repos/MarVinPL/ai-chess-arena/releases?per_page=100")
        .header(reqwest::header::USER_AGENT, "ai-chess-arena-worker-update-check")
        .send().await.map_err(|_| "Nie udało się sprawdzić wydań")?;
    if !response.status().is_success() {
        return Err("GitHub nie udostępnił informacji o wydaniach".into());
    }
    let data: serde_json::Value = bounded_json_response(response, 1024 * 1024).await
        .map_err(|_| "Nieprawidłowe metadane wydań")?;
    let releases = data.as_array().ok_or("Nieprawidłowa lista wydań")?;
    Ok(releases.clone())
}

#[tauri::command]
async fn check_worker_release(channel: String) -> Result<ReleaseInfo, String> {
    let channel = WorkerReleaseChannel::parse(&channel)?;
    #[cfg(target_os = "android")]
    return check_android_worker_release(channel).await;
    #[cfg(not(target_os = "android"))]
    return check_desktop_worker_release(channel).await;
}

#[cfg(target_os = "android")]
async fn fetch_android_release_candidates() -> Result<android_release_candidate::CandidateFeed, String> {
    // Official release evidence is independent of the configurable game coordinator.
    const CANDIDATE_FEED_URL: &str =
        "https://arena.148-113-182-137.sslip.io/api/android-worker/release-candidates/v1";
    let client = crate::tls::client_builder()
        .https_only(true)
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(28))
        .build().map_err(|_| "Błąd klienta HTTPS")?;
    let response = client.get(CANDIDATE_FEED_URL).send().await
        .map_err(|_| "Nie udało się odczytać rejestru wydań Workera")?;
    if response.status() != reqwest::StatusCode::OK {
        return Err("Rejestr wydań Workera jest niedostępny".into());
    }
    bounded_json_response(response, 256 * 1024).await
}

#[cfg(target_os = "android")]
fn release_selection() -> Result<std::sync::MutexGuard<'static, android_release_candidate::ReleaseSelection>, String> {
    static SELECTION: std::sync::LazyLock<std::sync::Mutex<android_release_candidate::ReleaseSelection>> =
        std::sync::LazyLock::new(Default::default);
    SELECTION.lock().map_err(|_| "Stan wyboru wydania jest niedostępny".into())
}

#[cfg(target_os = "android")]
fn release_clock() -> Result<u64, String> {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .map(|time| time.as_secs())
        .map_err(|_| "Nieprawidłowy zegar urządzenia".into())
}

#[cfg(target_os = "android")]
async fn check_android_worker_release(channel: WorkerReleaseChannel) -> Result<ReleaseInfo, String> {
    use android_update_identity::{WORKER_PACKAGE_ID, WORKER_SIGNING_CERT_SHA256};
    if android_update_identity::TEST_APP {
        return Err("Aplikacja testowa aktualizuje się z indeksu testowego".into());
    }
    let id = android_update_coordinator::random_nonce()?;
    release_selection()?.begin(id.clone());
    let installed = android_update_package_manager::inspect_installed_worker_identity()?;
    if installed.package_name != WORKER_PACKAGE_ID || installed.long_version_code == 0
        || !installed.platform_signing_verified || installed.current_signer_count != 1
        || installed.certificate_sha256 != WORKER_SIGNING_CERT_SHA256
    {
        return Err("Nie można potwierdzić zainstalowanego APK Workera".into());
    }
    let feed = fetch_android_release_candidates().await?;
    let candidate = feed.select(channel, release_clock()?)?;
    let upgrade = candidate.filter(|row| {
        android_release_candidate::is_upgrade(row, installed.long_version_code)
    });
    release_selection()?.finish(&id, upgrade.cloned())?;
    Ok(ReleaseInfo {
        current_version: env!("CARGO_PKG_VERSION").to_owned(),
        installed_version_code: Some(installed.long_version_code),
        selection_id: upgrade.map(|_| id),
        latest_version: candidate.map(|row| row.release_tag.clone()),
        candidate_details: candidate.map(|row| ReleaseCandidateDetails {
            version_code: row.version_code,
            size_bytes: row.size_bytes(),
        }),
        update_available: upgrade.is_some(),
        release_notes_url: candidate.map(|row| {
            format!("https://github.com/MarVinPL/ai-chess-arena/releases/tag/{}", row.release_tag)
        }),
        apk_asset_available: upgrade.is_some(),
    })
}

#[cfg(target_os = "android")]
async fn refresh_pinned_candidate(id: &str) -> Result<(android_release_candidate::ReleaseCandidate, u64), String> {
    let candidate = release_selection()?.require(id)?.clone();
    let result = async {
        let feed = fetch_android_release_candidates().await?;
        if feed.select(candidate.channel()?, release_clock()?)? != Some(&candidate) {
            return Err("Wybrane wydanie zmieniło się. Sprawdź aktualizację ponownie".into());
        }
        let expires_at = feed.expires_at().ok_or("Brak terminu ważności wydania")?;
        release_selection()?.require(id)?;
        Ok((candidate, expires_at))
    }.await;
    if result.is_err() {
        release_selection()?.invalidate(id);
    }
    result
}

#[cfg(target_os = "android")]
fn inspect_pinned_apk(
    apk: &std::path::Path,
    candidate: &android_update_asset::ApkCandidate,
    expected_code: u64,
) -> Result<(u64, u64), String> {
    let metadata = std::fs::symlink_metadata(apk).map_err(|_| "Najpierw pobierz APK")?;
    if !metadata.file_type().is_file() || metadata.len() != candidate.size {
        return Err("Nieprawidłowy pobrany APK".into());
    }
    let mut file = std::fs::File::open(apk)
        .map_err(|_| "Nie można odczytać pobranego APK")?;
    if !android_update_asset::verify_apk_stream(&mut file, candidate)
        .map_err(|_| "Błąd weryfikacji SHA-256")? {
        return Err("APK nie przeszedł kontroli integralności".into());
    }
    let (identity, previous, target) =
        android_update_package_manager::inspect_staged_worker_apk_details(apk)?;
    if identity != android_update_identity::IdentityCheck::Verified || target != expected_code {
        return Err("Podpis, pakiet lub versionCode APK nie zgadza się z wyborem".into());
    }
    Ok((previous, target))
}

#[cfg(not(target_os = "android"))]
async fn check_desktop_worker_release(channel: WorkerReleaseChannel) -> Result<ReleaseInfo, String> {
    let current = env!("CARGO_PKG_VERSION").to_string();
    let releases = fetch_worker_releases().await?;
    let installed = numeric_version(&current).ok_or("Nieprawidłowa wersja aplikacji")?;
    let candidate = newest_worker_release(&releases, channel);
    let Some((latest, tag, data)) = candidate else {
        return Ok(ReleaseInfo { current_version: current, installed_version_code: None, selection_id: None, candidate_details: None, latest_version: None, update_available: false, release_notes_url: None, apk_asset_available: false });
    };
    let expected_path = format!("/MarVinPL/ai-chess-arena/releases/tag/{tag}");
    let notes = data.get("html_url").and_then(|v| v.as_str())
        .and_then(|raw| reqwest::Url::parse(raw).ok())
        .filter(|url| url.scheme() == "https" && url.host_str() == Some("github.com")
            && url.path() == expected_path
            && url.port().is_none() && url.query().is_none()
            && url.fragment().is_none()
            && url.username().is_empty() && url.password().is_none())
        .map(|url| url.to_string());
    // Preserve the desktop informational comparison. APK operations are Android-only.
    let apk_asset_available = latest > installed
        && android_update_asset::select_apk_candidate(data, tag).is_some();
    Ok(ReleaseInfo { current_version: current, installed_version_code: None, selection_id: None, candidate_details: None, latest_version: Some(tag.to_owned()), update_available: latest > installed, release_notes_url: notes, apk_asset_available })
}

// Release notes are optional display text, independent of APK authorization.
#[tauri::command]
async fn read_worker_release_notes(selection_id: String) -> Result<Option<String>, String> {
    #[cfg(not(target_os = "android"))]
    {
        let _ = selection_id;
        Ok(None)
    }
    #[cfg(target_os = "android")]
    {
        #[derive(Deserialize)]
        struct Notes {
            id: u64,
            tag_name: String,
            draft: bool,
            prerelease: bool,
            body: Option<String>,
        }
        let candidate = release_selection()?.require(&selection_id)?.clone();
        let client = crate::tls::client_builder()
            .https_only(true)
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(8))
            .build().map_err(|_| "Błąd klienta HTTPS")?;
        let url = format!("https://api.github.com/repos/MarVinPL/ai-chess-arena/releases/{}", candidate.release_id());
        let response = client.get(url)
            .header(reqwest::header::USER_AGENT, "ai-chess-arena-worker-release-notes")
            .send().await.map_err(|_| "Nie udało się odczytać opisu wydania")?;
        if response.status() != reqwest::StatusCode::OK {
            return Err("Opis wydania jest niedostępny".into());
        }
        let notes: Notes = bounded_json_response(response, 128 * 1024).await?;
        if notes.id != candidate.release_id() || notes.tag_name != candidate.release_tag
            || notes.draft || notes.prerelease != (candidate.channel()? == WorkerReleaseChannel::PreRelease)
        {
            return Err("Opis dotyczy innego wydania".into());
        }
        release_selection()?.require(&selection_id)?;
        Ok(notes.body.map(|body| body.trim().chars().take(4096).collect()))
    }
}

// Issue #375: identity of one observational update-history operation. The
// operation ID is the native random selection ID, later reused as the session
// intent correlation so the post-restart confirmation joins the same operation.
#[cfg(target_os = "android")]
fn update_event_operation(
    selection_id: &str, candidate: &android_release_candidate::ReleaseCandidate,
    previous_version_code: Option<u64>,
) -> android_update_events::UpdateOperation {
    android_update_events::UpdateOperation {
        operation_id: selection_id.to_owned(),
        previous_version_code,
        target_version_code: Some(candidate.version_code),
        release_identity: Some(candidate.release_operation_id.clone()),
        channel: match candidate.channel() {
            Ok(WorkerReleaseChannel::Latest) => Some("latest"),
            Ok(WorkerReleaseChannel::PreRelease) => Some("pre-release"),
            Err(_) => None,
        },
    }
}

// The WebView supplies only the opaque ID issued for the native selection.
// Optional server/worker ID only address best-effort update history (#375).
#[tauri::command]
async fn download_worker_apk(
    app: tauri::AppHandle, selection_id: String,
    server: Option<String>, worker_id: Option<String>,
) -> Result<(), String> {
    #[cfg(not(target_os = "android"))]
    {
        let _ = (app, selection_id, server, worker_id);
        Err("Pobieranie APK jest dostępne wyłącznie na Androidzie".into())
    }
    #[cfg(target_os = "android")]
    {
        use android_update_events::{report, FailReason, Phase};
        // A second attempt cannot be installed before the first one is settled.
        // An unreadable journal still only blocks the installation itself.
        if matches!(android_update_recovery::load_pending(), Ok(Some(_)))
            || matches!(android_update_install_journal::load(), Ok(Some(_))) {
            return Err("Poprzednia aktualizacja czeka na dokończenie".into());
        }
        let (candidate, _) = refresh_pinned_candidate(&selection_id).await?;
        let op = update_event_operation(&selection_id, &candidate, None);
        let (server, worker_id) = (server.as_deref(), worker_id.as_deref());
        report(server, worker_id, &op, Phase::DownloadStarted);
        if let Err(error) = android_update_download::stage_candidate(
            &app, candidate.apk(), &candidate.mirror_url(), &candidate.release_operation_id,
        ).await {
            report(server, worker_id, &op, Phase::Failed(FailReason::DownloadError));
            return Err(error);
        }
        release_selection()?.require(&selection_id)?;
        report(server, worker_id, &op, Phase::Downloaded);
        Ok(())
    }
}

#[derive(Serialize)]
struct WorkerApkIdentityResult {
    verified: bool,
    installer_permission: bool,
    reason: &'static str,
}

#[tauri::command]
async fn verify_downloaded_worker_apk(
    app: tauri::AppHandle, selection_id: String,
    server: Option<String>, worker_id: Option<String>,
) -> Result<WorkerApkIdentityResult, String> {
    #[cfg(not(target_os = "android"))]
    {
        let _ = (app, selection_id, server, worker_id);
        Err("Sprawdzanie APK jest dostępne wyłącznie na Androidzie".into())
    }
    #[cfg(target_os = "android")]
    {
        use android_update_events::{report, FailReason, Phase};
        let (candidate, _) = refresh_pinned_candidate(&selection_id).await?;
        let apk = android_update_download::staged_apk_path(&app, &candidate.release_operation_id)?;
        let (server, worker_id) = (server.as_deref(), worker_id.as_deref());
        let (previous, _) = match inspect_pinned_apk(&apk, &candidate.apk(), candidate.version_code) {
            Ok(codes) => codes,
            Err(error) => {
                let op = update_event_operation(&selection_id, &candidate, None);
                report(server, worker_id, &op, Phase::Failed(FailReason::SignatureMismatch));
                return Err(error);
            }
        };
        release_selection()?.require(&selection_id)?;
        report(server, worker_id, &update_event_operation(&selection_id, &candidate, Some(previous)), Phase::Verified);
        Ok(WorkerApkIdentityResult {
            verified: true,
            installer_permission: android_update_package_manager::
                can_request_package_installation().unwrap_or(false),
            reason: "Podpis, pakiet i versionCode zgodne z wybranym wydaniem",
        })
    }
}

/// Start a genuine OS PackageInstaller transaction. No path, digest or
/// signing certificate is accepted from JavaScript. On active jobs, refuse
/// installation until the real executor has fenced the previous lease.
#[tauri::command]
async fn install_downloaded_worker_apk(
    app: tauri::AppHandle, server: String, worker_id: String, selection_id: String,
) -> Result<&'static str, String> {
    #[cfg(not(target_os = "android"))]
    {
        let _ = (app, server, worker_id, selection_id);
        Err("Instalacja APK jest dostępna wyłącznie na Androidzie".into())
    }
    #[cfg(target_os = "android")]
    {
        if android_local_llama::generation_active() {
            return Err("Telefon aktualnie oblicza ruch — instalacja APK zablokowana".into());
        }
        let _operation = android_local_llama::acquire_local_operation()?;
        if android_native_stop_outbox::StopOutbox.load()
            .map_err(|_| "Dziennik STOP niedostępny lub uszkodzony")?.is_some() {
            return Err("Nierozliczony raport STOP — instalacja APK zablokowana".into());
        }
        if android_update_recovery::load_pending()?.is_some()
            || android_update_install_journal::load()?.is_some() {
            return Err("Wcześniejsza instalacja wymaga uzgodnienia".into());
        }
        // Reject an orphan or ambiguous OS session BEFORE creating another
        // coordinator hold. Session absence alone does not resolve a hold.
        if android_update_package_installer::observe_own_session()?
            != android_update_package_installer::SessionObservation::NoVisibleSession
        {
            return Err("Wcześniejsza sesja Android wymaga uzgodnienia".into());
        }
        let _gguf_gate = android_model_runtime_guard::begin_exclusive_update()?;
        // Never turn a failed/unknown coordinator response into an idle state.
        // The server's reserve transaction rechecks state atomically.
        let mut state = check_update_safety(server.clone(), worker_id.clone()).await?;
        if state == "unknown" {
            // An older Arena refuses the extra field; the answer above then stands.
            state = update_safety(server.clone(), worker_id.clone(), true).await.unwrap_or(state);
        }
        let interrupted = state != "idle_confirmed";
        if interrupted && !android_update_coordinator::INTERRUPTED_UPDATE_ENABLED {
            return Err("Najpierw bezpiecznie przerwij zadanie Workera; brak potwierdzenia STOP".into());
        }
        let (pinned, expires_at) = refresh_pinned_candidate(&selection_id).await?;
        let candidate = pinned.apk();
        let apk = android_update_download::staged_apk_path(&app, &pinned.release_operation_id)?;
        let (previous, target) = inspect_pinned_apk(&apk, &candidate, pinned.version_code)?;
        if !android_update_package_manager::can_request_package_installation()? {
            return Err("Zezwól Android Workerowi na instalowanie aplikacji w ustawieniach systemu".into());
        }
        let _credential_use = credential_use_permit()?;
        let (machine_token, generation) = token_entry()?.bound_password(&server, &worker_id)?;
        let (install_times, callback) = android_update_install_evidence::collect(None)?
            .creation_baseline(previous)?;
        // The native selection ID is already a fresh CSPRNG 128-bit value.
        // Its FIRST install attempt reuses it as correlation so update history
        // joins across restart (#375); any retry of the same selection gets a
        // fresh random correlation, so an intent is never reused.
        let correlation = {
            static INTENT_SELECTIONS: std::sync::Mutex<Vec<String>> = std::sync::Mutex::new(Vec::new());
            let mut used = INTENT_SELECTIONS.lock().map_err(|_| "Brak identyfikatora zamiaru sesji")?;
            if used.contains(&selection_id) {
                let mut random = [0u8; 16];
                getrandom::fill(&mut random).map_err(|_| "Brak identyfikatora zamiaru sesji")?;
                random.iter().map(|b| format!("{b:02x}")).collect::<String>()
            } else {
                used.push(selection_id.clone());
                selection_id.clone()
            }
        };
        let event_operation_id = correlation.clone();
        let intent = android_update_recovery::SessionIntent {
            schema_version: 1, correlation,
            credential_generation: generation, release_operation_id: pinned.release_operation_id.clone(),
            apk_sha256: candidate.expected_sha256.clone(), previous_version_code: previous,
            target_version_code: target, install_times, callback,
        };
        if !intent.valid() { return Err("Nieprawidłowy zamiar sesji".into()); }
        release_selection()?.require(&selection_id)?;
        // A non-idle worker must obtain a distinct, exact B1 STOP receipt.
        // Never reinterpret unknown as idle or call ordinary reserve_update
        // after an interrupted reservation attempt fails.
        let interrupted_hold = if interrupted {
            Some(android_update_coordinator::reserve_interrupted_update(
                &server, &worker_id, &pinned.release_operation_id,
                &candidate.expected_sha256, previous, target, &intent,
            ).await?)
        } else {
            // Existing idle path; reserve journals the hold before the request.
            android_update_coordinator::reserve_update(&server, &worker_id, &machine_token, &intent).await?;
            None
        };
        // Do not hold a synchronous selection lock across network awaits.
        // Stage only while the exact selection, APK and active proof match.
        let journal = {
            let mut selection = release_selection()?;
            selection.require(&selection_id)?;
            if release_clock()? >= expires_at {
                selection.invalidate(&selection_id);
                return Err("Dowód wybranego wydania wygasł".into());
            }
            if let Some((pending, proof)) = &interrupted_hold {
                proof.require_current(pending)?;
                if android_update_recovery::load_pending()?.as_ref() != Some(pending) {
                    return Err("Zapisana rezerwacja zmieniła się".into());
                }
            }
            let (identity, installed_now, archive_code) =
                android_update_package_manager::inspect_staged_worker_apk_details(&apk)?;
            if identity != android_update_identity::IdentityCheck::Verified
                || (installed_now, archive_code) != (previous, target)
            {
                return Err("Tożsamość zainstalowanego lub pobranego APK zmieniła się".into());
            }
            let pending = android_update_recovery::load_pending()?
                .ok_or("Brak trwałego zamiaru sesji")?;
            if pending.session_intent.as_ref() != Some(&intent) {
                return Err("Zapisany zamiar sesji zmienił się".into());
            }
            android_update_package_installer::stage_verified_apk_session(
                &apk, true, true, &candidate.expected_sha256, &pending, |session_id| {
                    let journal = android_update_install_journal::PendingInstall::for_intent(
                        &pending, session_id, None,
                    )?;
                    android_update_install_journal::save(&journal)?;
                    Ok(journal)
                },
            )?
        };
        // An existing exact B1 receipt, not a second reservation, is checked
        // again after staging and durable journal write. Any uncertainty
        // leaves both journals and the session fenced for reconciliation.
        let checked = if let Some((pending, first)) = &interrupted_hold {
            let checked = android_update_coordinator::recheck_interrupted_update(pending).await?;
            if !first.same_receipt(&checked) {
                return Err("Koordynator zwrócił inną rezerwację".into());
            }
            Some(checked)
        } else {
            None
        };
        let mut selection = release_selection()?;
        selection.require(&selection_id)?;
        if release_clock()? >= expires_at {
            selection.invalidate(&selection_id);
            return Err("Dowód wybranego wydania wygasł".into());
        }
        let pending = android_update_recovery::load_pending()?
            .ok_or("Brak zapisanej rezerwacji instalacji")?;
        android_update_install_journal::verify_hold_binding(&journal, &pending)?;
        if android_update_install_journal::load()?.as_ref() != Some(&journal) {
            return Err("Dziennik instalacji zmienił się".into());
        }
        if let Some((expected, first)) = &interrupted_hold {
            if &pending != expected {
                return Err("Zapisana rezerwacja zmieniła się".into());
            }
            first.require_current(&pending)?;
            checked.as_ref().ok_or("Brak ponownej weryfikacji rezerwacji")?
                .require_current(&pending)?;
            let (identity, installed_now, archive_code) =
                android_update_package_manager::inspect_staged_worker_apk_details(&apk)?;
            if identity != android_update_identity::IdentityCheck::Verified
                || (installed_now, archive_code) != (previous, target)
            {
                return Err("Tożsamość APK zmieniła się przed zatwierdzeniem".into());
            }
            // Recheck the two deadlines after local I/O, immediately before
            // the existing single OS commit. No automatic retry of a session.
            first.require_current(&pending)?;
            checked.as_ref().ok_or("Brak ponownej weryfikacji rezerwacji")?
                .require_current(&pending)?;
        }
        if release_clock()? >= expires_at {
            selection.invalidate(&selection_id);
            return Err("Dowód wybranego wydania wygasł".into());
        }
        // Success here means submitted to Android, NOT installed.
        // Consent is handled by the non-exported Kotlin receiver.
        let session_id = journal.session_id;
        android_update_package_installer::commit_staged_session(session_id)?;
        selection.invalidate(&selection_id);
        drop(selection);
        let op = update_event_operation(&event_operation_id, &pinned, Some(previous));
        for phase in [android_update_events::Phase::AwaitingConsent, android_update_events::Phase::InstallSubmitted] {
            android_update_events::report(Some(&server), Some(&worker_id), &op, phase);
        }
        Ok("submitted")
    }
}

// Caller holds the generation permit across this check and dispatch.
#[cfg(target_os = "android")]
async fn check_native_stop_recovery(server: &str, worker: &str, token: &str) -> Result<(), String> {
    let report = android_native_stop_outbox::StopOutbox.load()
        .map_err(|_| "Dziennik STOP niedostępny lub uszkodzony")?;
    android_update_coordinator::pending_stop_dispatch_gate(report, |report| async move {
        android_update_coordinator::validate_pending_stop(server, worker, token, &report).await
    }).await
}

/// Inspect only the job that Arena has atomically assigned to this phone.
/// This does not run inference, claim a lease or mutate Arena's chess state.
#[tauri::command]
async fn poll_my_inference_job(
    server: String, worker_id: String,
) -> Result<serde_json::Value, String> {
    let _credential_use = credential_use_permit()?;
    if android_update_recovery::load_pending()?.is_some()
        || android_update_install_journal::load()?.is_some() {
        return Ok(serde_json::json!({"state": "blocked"}));
    }
    let machine_token = token_entry()?.get_password(&server, &worker_id)?;
    let assignment = android_update_coordinator::fetch_my_inference_job(
        &server, &worker_id, &machine_token,
    ).await;
    // Issue #487: display-only; the answer itself is returned unchanged.
    #[cfg(target_os = "android")]
    worker_notifications::connection(&server, &worker_id, assignment.is_ok());
    assignment
}

/// Issue #487: local history of notifications of this Arena and Worker.
/// Read-only and offline; no token is opened and nothing is sent.
#[tauri::command]
async fn worker_notifications(app: tauri::AppHandle, server: String, worker_id: String)
    -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        worker_notifications::attach(app);
        tauri::async_runtime::spawn_blocking(move || {
            let scope = worker_notifications::scope(&server, &worker_id)?;
            worker_notifications::store()?.view(&scope, worker_notifications::now_ms()?)
        }).await.map_err(|_| "Odczyt powiadomień przerwany")?
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (app, server, worker_id); Ok(serde_json::json!({"state": "unsupported"})) }
}

#[tauri::command]
async fn mark_worker_notifications_read(server: String, worker_id: String, revision: u64, ids: Vec<String>)
    -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(move || {
            let scope = worker_notifications::scope(&server, &worker_id)?;
            worker_notifications::store()?.mark_read(&scope, revision, &ids)
        }).await.map_err(|_| "Zapis powiadomień przerwany")?
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id, revision, ids); Err("Android required".into()) }
}

#[tauri::command]
async fn mute_worker_notifications(server: String, worker_id: String, revision: u64, category: String, muted: bool)
    -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(move || {
            let category = serde_json::from_value(category.into()).map_err(|_| "Nieznana kategoria")?;
            let scope = worker_notifications::scope(&server, &worker_id)?;
            worker_notifications::store()?.set_muted(&scope, revision, category, muted)
        }).await.map_err(|_| "Zapis powiadomień przerwany")?
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (server, worker_id, revision, category, muted); Err("Android required".into()) }
}

/// Removes only the dedicated notification files, never a journal or a token.
#[tauri::command]
async fn clear_worker_notifications() -> Result<(), String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(|| worker_notifications::store()?.clear())
            .await.map_err(|_| "Usuwanie powiadomień przerwane")?
    }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

/// Issue #487: the Android notifications. `category` with `on` changes one
/// switch first; `ask` opens Android's question about notifications.
#[tauri::command]
async fn worker_alerts(category: Option<String>, on: Option<bool>, ask: Option<bool>)
    -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    {
        tauri::async_runtime::spawn_blocking(move || {
            if let (Some(category), Some(on)) = (category, on) {
                android_alerts::set(serde_json::from_value(category.into()).map_err(|_| "Nieznana kategoria")?, on)?;
            }
            if ask == Some(true) { android_push::request_notifications()?; }
            android_alerts::state()
        }).await.map_err(|_| "Zmiana powiadomień przerwana")?
    }
    #[cfg(not(target_os = "android"))]
    { let _ = (category, on, ask); Ok(serde_json::json!({"state": "unsupported"})) }
}

#[tauri::command]
async fn open_worker_alert_settings() -> Result<(), String> {
    #[cfg(target_os = "android")]
    { android_alerts::open_settings() }
    #[cfg(not(target_os = "android"))]
    { Err("Android required".into()) }
}

/// Refuse new or completed inference when Arena has asked for STOP.
/// This is a negative safety gate, NOT STOP/ACK: the Arena remains owner of
/// the checkpoint and keeps the execution lease fenced until reconciliation.
#[cfg(target_os = "android")]
async fn check_phone_stop_gate(
    server: &str, worker_id: &str, token: &str, job_id: &str,
) -> Result<(), String> {
    use android_update_coordinator::StopInstruction;
    match android_update_coordinator::poll_pause_instruction(
        server, worker_id, token,
    ).await? {
        StopInstruction::None => Ok(()),
        StopInstruction::StopCheckpoint { job_id: requested, .. } => {
            if requested != job_id {
                Err("Polecenie STOP dotyczy innego zadania — blokada".into())
            } else {
                Err("Arena zażądała STOP. Telefon nie wyśle ruchu; wymagane uzgodnienie checkpointu przez Arenę".into())
            }
        }
        StopInstruction::NativeStopCheckpoint { .. } | StopInstruction::AwaitReconciliation | StopInstruction::Blocked => {
            Err("Arena blokuje inferencję do uzgodnienia zatrzymania".into())
        }
    }
}

/// Execute exactly one Arena-assigned move on THIS Android device, using a
/// local llama.cpp service (for example in Termux). No VPS inference, no game
/// state or checkpoint writes on the phone. The local llama-server model
/// alias prevents accidental model mismatches but is not a GGUF hash proof.
#[tauri::command]
async fn execute_phone_inference_once(
    server: String, worker_id: String,
) -> Result<serde_json::Value, String> {
    // #1039: one step at a time, shared with the stand-in for a sleeping page.
    #[cfg(target_os = "android")]
    { android_screen_off::page_step(server, worker_id).await }
    #[cfg(not(target_os = "android"))]
    execute_phone_inference_step(server, worker_id).await
}

/// One job step and its place in the local history, for the page and its stand-in.
#[cfg(target_os = "android")]
pub(crate) async fn run_phone_step(
    server: String, worker_id: String,
) -> Result<serde_json::Value, String> {
    #[cfg(target_os = "android")]
    let clocks = android_sleep_diary::Clocks::now();
    let outcome = execute_phone_inference_step(server.clone(), worker_id.clone()).await
        .or_else(|error| match arena_link::retry_state(&error) {
            Some(state) => Ok(serde_json::json!({"state": state})),
            None => Err(error),
        });
    // Issue #487: display-only, after the outcome is already decided.
    worker_notifications::job_step(&server, &worker_id, &outcome);
    #[cfg(target_os = "android")]
    android_sleep_diary::step(clocks, outcome.is_ok()).await;
    outcome
}

/// #1039: the page no longer takes jobs; `pressed` = Stop on the phone.
#[tauri::command]
fn stop_phone_jobs(pressed: bool) {
    #[cfg(target_os = "android")]
    android_screen_off::page_stops(pressed);
    #[cfg(not(target_os = "android"))]
    let _ = pressed;
}

async fn execute_phone_inference_step(
    server: String, worker_id: String,
) -> Result<serde_json::Value, String> {
    #[cfg(not(target_os = "android"))]
    {
        let _ = (server, worker_id);
        Err("Lokalna inferencja telefonu wymaga Androida".into())
    }
    #[cfg(target_os = "android")]
    {
        // The default path preserves legacy behavior. If a reviewed future
        // build opens the gate, route only the authenticated v4 assignment
        // to the native executor while retaining local and credential permits.
        // This entry alone may recover a pending handoff. No new generation,
        // credential change or maintenance may use the recovery permit.
        let mut permit = android_local_llama::acquire_supervisor_recovery()?;
        let _credential_use = credential_use_permit()?;
        let token = token_entry()?.get_password(&server, &worker_id)?;
        if let Some(handoff) = android_supervisor_handoff::read()? {
            handoff.verify_binding(&server, &worker_id)?;
            let outbox = android_native_stop_outbox::StopOutbox;
            outbox.drain_pending(&permit, &server, &worker_id, &token).await?;
            if let Some(proof) = android_update_coordinator::fetch_supervised_stop_proof(
                &server, &worker_id, &token,
            ).await? {
                // The recovered STOP must belong to this exact journaled generation.
                proof.verify_handoff(&server, &worker_id, &handoff)?;
                outbox.persist_supervised_stop(&permit, proof)?;
                outbox.drain_pending(&permit, &server, &worker_id, &token).await?;
            }
            use android_supervisor_handoff::HandoffStatus;
            match android_update_coordinator::fetch_supervised_handoff_status(
                &server, &worker_id, &token, &handoff,
            ).await? {
                HandoffStatus::Terminated(proof) => {
                    // Local Binder reply is never a termination proof.
                    android_supervisor_bridge::release(&handoff)?;
                    android_supervisor_handoff::clear(proof)?;
                    return Ok(serde_json::json!({"state": "supervisor_reconciled"}));
                }
                HandoffStatus::Registered => {
                    // Replay already signed evidence, never launch a replacement.
                    let _ = tauri::async_runtime::spawn_blocking(move ||
                        android_supervisor_bridge::recover(&handoff)
                    ).await.map_err(|_| "Nie można odzyskać sesji nadzorcy")??;
                }
                HandoffStatus::Pending => {
                    android_native_executor::retry_unregistered_handoff(
                        server, worker_id, token, permit, _credential_use, handoff,
                    ).await?;
                }
            }
            return Ok(serde_json::json!({"state": "awaiting_supervisor"}));
        }
        if !android_native_executor::NATIVE_DISPATCH_ENABLED {
            permit.mark_legacy_generation();
        }
        if android_native_stop_outbox::StopOutbox
            .drain_pending(&permit, &server, &worker_id, &token).await? {
            return Ok(serde_json::json!({"state": "stop_report_delivered"}));
        }
        if android_update_recovery::load_pending()?.is_some()
            || android_update_install_journal::load()?.is_some() {
            return Err("Trwa aktualizacja APK — inferencja zablokowana".into());
        }
        if android_native_executor::NATIVE_DISPATCH_ENABLED
            && android_native_executor::SUPERVISOR_HANDOFF_ENABLED
        {
            if let Some(proof) = android_update_coordinator::fetch_supervised_stop_proof(
                &server, &worker_id, &token,
            ).await? {
                let outbox = android_native_stop_outbox::StopOutbox;
                outbox.persist_supervised_stop(&permit, proof)?;
                if outbox.drain_pending(&permit, &server, &worker_id, &token).await? {
                    return Ok(serde_json::json!({"state": "stop_report_delivered"}));
                }
                return Err("Brak trwałego raportu nadzorowanego STOP".into());
            }
        }
        let assignment = if android_native_executor::NATIVE_DISPATCH_ENABLED {
            android_update_coordinator::fetch_native_inference_job(&server, &worker_id, &token).await?
        } else {
            android_update_coordinator::fetch_my_inference_job(&server, &worker_id, &token).await?
        };
        use android_native_executor::DispatchRoute;
        match android_native_executor::dispatch_route(android_native_executor::NATIVE_DISPATCH_ENABLED, &assignment)? {
            DispatchRoute::NativeV4 => {
                // A native error returns directly. No Termux fallback.
                return match android_native_executor::run(server, worker_id, permit, _credential_use, assignment).await? {
                    android_native_executor::Outcome::AwaitingSupervisor => Ok(serde_json::json!({"state": "awaiting_supervisor"})),
                    android_native_executor::Outcome::MoveReceived(state) => Ok(serde_json::json!({"state": state})),
                    android_native_executor::Outcome::StopReportDelivered => Ok(serde_json::json!({"state": "stop_report_delivered"})),
                };
            }
            DispatchRoute::NordV5 => {
                // #869: only when the person has turned nord on; never llama.cpp or Termux.
                if !nord_plays_arena()? {
                    return Ok(serde_json::json!({"state": "engine_disabled"}));
                }
                let engine = android_nord_engine::engine_path(&android_embedded_llama::native_library_dir()?);
                return match android_nord_executor::run(server, worker_id, permit, _credential_use, assignment,
                        engine, nord_pack_root()?).await? {
                    android_native_executor::Outcome::AwaitingSupervisor => Ok(serde_json::json!({"state": "awaiting_supervisor"})),
                    android_native_executor::Outcome::MoveReceived(state) => Ok(serde_json::json!({"state": state})),
                    android_native_executor::Outcome::StopReportDelivered => Ok(serde_json::json!({"state": "stop_report_delivered"})),
                };
            }
            DispatchRoute::Blocked => return Ok(serde_json::json!({"state": "blocked"})),
            DispatchRoute::Legacy => permit.mark_legacy_generation(),
        }
        let state = assignment.get("state").and_then(serde_json::Value::as_str)
            .ok_or("Brak stanu przydziału Areny")?;
        if state == "none" {
            // #869: with llama.cpp turned off and nord on and ready, the phone
            // offers the pinned Qwen4 pack (protocol 5). One engine at a time.
            if android_native_executor::NATIVE_DISPATCH_ENABLED
                && !android_engine_catalog::llama_enabled_in(&engine_settings_dir()?)
                && nord_plays_arena()?
            {
                let ready = android_update_coordinator::announce_phone_ready(
                    &server, &worker_id, &token, &android_nord_engine::pack_manifest_sha256(), 5, Some("nord"),
                ).await?;
                return Ok(serde_json::json!({"state": ready}));
            }
            // #864: a turned-off engine is never advertised, so no new job
            // arrives. A job assigned earlier, STOP and recovery above still run.
            if !android_engine_catalog::llama_enabled_in(&engine_settings_dir()?) {
                return Ok(serde_json::json!({"state": "engine_disabled"}));
            }
            // Only an actually reachable on-phone llama.cpp instance with a
            // SHA-formatted model alias may advertise readiness. This alias
            // is NOT cryptographic GGUF byte verification.
            if android_native_executor::NATIVE_DISPATCH_ENABLED {
                // #829: advertise only the model recorded after a verified
                // preparation in the app-private cache, as protocol 4. Never
                // the Termux alias. Full SHA-256 is re-verified before load.
                let root = android_model_quic::android_gguf_cache_root()?;
                let Some(digest) = android_native_readiness::current(&root) else {
                    return Ok(serde_json::json!({"state": "no_native_model"}));
                };
                let ready = android_update_coordinator::announce_phone_ready(
                    &server, &worker_id, &token, &digest,
                    android_native_readiness::NATIVE_PROTOCOL_VERSION, None,
                ).await?;
                return Ok(serde_json::json!({"state": ready}));
            }
            let model_alias = android_local_llama::probe_local_model_alias().await?;
            let ready = android_update_coordinator::announce_phone_ready(
                &server, &worker_id, &token, &model_alias,
                android_update_coordinator::PHONE_PROTOCOL_VERSION, None,
            ).await?;
            return Ok(serde_json::json!({"state": ready}));
        }
        if state != "assigned" {
            return Ok(serde_json::json!({"state": state}));
        }
        let job = assignment.get("job")
            .ok_or("Brak zadania obliczeń")?;
        let job_id = job.get("job_id").and_then(serde_json::Value::as_str)
            .ok_or("Brak identyfikatora zadania")?;
        // STOP and missing coordinator connectivity both fail closed. This
        // request does not ACK the pause nor release its lease.
        check_phone_stop_gate(&server, &worker_id, &token, job_id).await?;
        let uci = android_local_llama::infer_local_uci(job).await?;
        check_phone_stop_gate(&server, &worker_id, &token, job_id).await?;
        // This check is also performed atomically by the coordinator result
        // endpoint. It guards against APK installation while generating.
        if android_update_recovery::load_pending()?.is_some()
            || android_update_install_journal::load()?.is_some() {
            return Err("Aktualizacja rozpoczęła się podczas obliczeń".into());
        }
        let again = android_update_coordinator::fetch_my_inference_job(
            &server, &worker_id, &token,
        ).await?;
        if again.get("state").and_then(serde_json::Value::as_str) != Some("assigned")
            || again.get("job") != Some(job) {
            return Err("Arena zmieniła lub unieważniła zadanie podczas obliczeń".into());
        }
        let result = android_update_coordinator::submit_my_inference_move(
            &server, &worker_id, &token, job_id, &uci,
        ).await?;
        Ok(serde_json::json!({
            "state": result, "job_id": job_id,
        }))
    }
}

/// Arena is the sole owner of the chessboard and checkpoint.
#[tauri::command]
async fn get_my_worker_board(
    server: String, worker_id: String,
) -> Result<serde_json::Value, String> {
    let _credential_use = credential_use_permit()?;
    let machine_token = token_entry()?.get_password(&server, &worker_id)?;
    android_update_coordinator::fetch_worker_board_view(
        &server, &worker_id, &machine_token,
    ).await
}

/// Recover only an EMPTY, previously idle phone update. Arena stores a
/// one-time proof created after exact update-hold release; it is consumed
/// by an authenticated local-model readiness. This never resumes an in-flight
/// chess move or reads a checkpoint payload.
#[tauri::command]
async fn reconcile_idle_phone_after_update(
    server: String, worker_id: String,
) -> Result<&'static str, String> {
    #[cfg(not(target_os = "android"))]
    {
        let _ = (server, worker_id);
        Err("Uzgodnienie telefonu wymaga Androida".into())
    }
    #[cfg(target_os = "android")]
    {
        let _permit = android_local_llama::acquire_generation()?;
        let _credential_use = credential_use_permit()?;
        if android_update_recovery::load_pending()?.is_some()
            || android_update_install_journal::load()?.is_some() {
            return Err("Niezakończona instalacja APK blokuje wznowienie".into());
        }
        let token = token_entry()?.get_password(&server, &worker_id)?;
        check_native_stop_recovery(&server, &worker_id, &token).await?;
        let resume = android_update_coordinator::fetch_resume_status(
            &server, &worker_id, &token,
        ).await?;
        if resume != "no_checkpoint" {
            return Err("Przerwane zadanie wymaga oddzielnego ACK Areny".into());
        }
        let assignment = android_update_coordinator::fetch_my_inference_job(
            &server, &worker_id, &token,
        ).await?;
        if assignment.get("state").and_then(serde_json::Value::as_str)
            != Some("none") {
            return Err("Worker ma już przydział lub nierozliczoną partię".into());
        }
        // A local llama.cpp SHA alias is a routing check, NOT byte-level GGUF
        // attestation. No new inference job is started by this command.
        let (digest, protocol, engine) = if android_native_executor::NATIVE_DISPATCH_ENABLED
            && !android_engine_catalog::llama_enabled_in(&engine_settings_dir()?) && nord_plays_arena()? {
            (android_nord_engine::pack_manifest_sha256(), 5, Some("nord"))
        } else if android_native_executor::NATIVE_DISPATCH_ENABLED {
            let root = android_model_quic::android_gguf_cache_root()?;
            (android_native_readiness::current(&root)
                .ok_or("Brak zweryfikowanego modelu GGUF w pamięci telefonu")?,
             android_native_readiness::NATIVE_PROTOCOL_VERSION, None)
        } else {
            (android_local_llama::probe_local_model_alias().await?,
             android_update_coordinator::PHONE_PROTOCOL_VERSION, None)
        };
        let status = android_update_coordinator::announce_phone_ready(
            &server, &worker_id, &token, &digest, protocol, engine,
        ).await?;
        if status != "ready" {
            return Err("Arena nie potwierdziła bezczynnego Workera".into());
        }
        Ok("ready")
    }
}

/// Read coordinator resume readiness after an Android update. A checkpoint
/// without a real inference executor does not permit launching a game.
#[tauri::command]
async fn inspect_worker_resume_readiness(
    server: String, worker_id: String,
) -> Result<&'static str, String> {
    let _credential_use = credential_use_permit()?;
    if android_update_recovery::load_pending()?.is_some()
        || android_update_install_journal::load()?.is_some() {
        return Ok("waiting_update_reconciliation");
    }
    let token = token_entry()?.get_password(&server, &worker_id)?;
    android_update_coordinator::fetch_resume_status(&server, &worker_id, &token).await
}

/// Read OS install callback only for the journaled session. This does not
/// release the coordinator hold or claim an installed update.
#[tauri::command]
fn inspect_android_install_result() -> Result<&'static str, String> {
    #[cfg(not(target_os = "android"))]
    {
        Err("Wynik instalatora jest dostępny tylko na Androidzie".into())
    }
    #[cfg(target_os = "android")]
    {
        let journal = android_update_install_journal::load()?
            .ok_or("Brak oczekującej instalacji Android")?;
        let status = android_update_package_installer::read_session_result(journal.session_id)?;
        // Android PackageInstaller status values:
        // 0 success; -1 pending user action; 1 failure; other positives failure.
        // Never report installed just because STATUS_SUCCESS was received.
        Ok(match status {
            None => "no_callback",
            Some(-1) => "awaiting_user_consent",
            Some(0) => "os_success_unverified",
            Some(_) => "os_failed_or_cancelled",
        })
    }
}

/// Reconcile after restart using actual installed package version and signer.
/// No timeout, absent session or UI label is ever evidence of success.
#[tauri::command]
async fn reconcile_installed_worker_update() -> Result<&'static str, String> {
    #[cfg(not(target_os = "android"))]
    {
        Err("Weryfikacja instalacji jest dostępna tylko na Androidzie".into())
    }
    #[cfg(target_os = "android")]
    {
        use credential_journal::InstallOutcome;
        let _operation = android_local_llama::acquire_local_operation()?;
        let _credential_use = credential_use_permit()?;
        if let Some(outcome) = credential_journal::recover_install_release()? {
            return Ok(outcome.label());
        }
        use android_update_install_evidence::{Outcome, PrecommitAction};
        use android_update_install_journal::{PendingInstall, RecoveryKind};
        let pending = android_update_recovery::load_pending()?;
        let journal = android_update_install_journal::load()?;
        let pending = match pending {
            Some(pending) => pending,
            None => {
                if journal.is_some() { return Err("Brak rezerwacji dla dziennika instalacji".into()); }
                let evidence = android_update_install_evidence::collect(None)?;
                return Ok(if evidence.no_pending_install(false) { "no_pending_install" } else { "not_confirmed" });
            }
        };
        // Both normal and pre-create recovery retain the exact credential
        // generation, never a new worker or an arbitrary WebView identity.
        let machine_token = if let Some(intent) = &pending.session_intent {
            let (token, generation) = token_entry()?.bound_password(&pending.server, &pending.worker_id)?;
            if generation != intent.credential_generation {
                return Err("Poświadczenie zapisanego zamiaru zmieniło się".into());
            }
            token
        } else if let Some(op) = &pending.interrupted {
            let (token, generation) = token_entry()?.bound_password(&pending.server, &pending.worker_id)?;
            if generation != op.credential_generation {
                return Err("Poświadczenie zapisanej aktualizacji zmieniło się".into());
            }
            token
        } else {
            token_entry()?.get_password(&pending.server, &pending.worker_id)?
        };
        let journal = match journal {
            Some(journal) => journal,
            None => {
                // Only the new pre-create protocol can prove that no commit
                // was possible without a checked normal install journal.
                // Never adopt/commit a historical or unidentified session.
                let Some(intent) = &pending.session_intent else { return Ok("not_confirmed"); };
                let evidence = android_update_install_evidence::collect_for_intent(intent)?;
                // The target version may also have been installed another way,
                // e.g. by hand. Then this unfinished attempt is simply over.
                let id = if evidence.target_reached(intent.previous_version_code, intent.target_version_code) {
                    evidence.visible_session().unwrap_or(-1)
                } else {
                    let PrecommitAction::RecordCancellation(id) = evidence.precommit_action(intent, None)
                        else { return Ok("not_confirmed"); };
                    id
                };
                let journal = PendingInstall::for_intent(&pending, id, Some(RecoveryKind::CancelBeforeCommit))?;
                android_update_install_journal::save(&journal)?;
                journal
            }
        };
        android_update_install_journal::verify_hold_binding(&journal, &pending)?;
        let (previous, target) = (journal.previous_version_code, journal.target_version_code);
        let (outcome, evidence) = if journal.cancellation_only() {
            let intent = pending.session_intent.as_ref().ok_or("Brak zamiaru anulowania sesji")?;
            let evidence = android_update_install_evidence::collect_for_intent(intent)?;
            if evidence.target_reached(previous, target) {
                (InstallOutcome::Installed, evidence)
            } else {
                if evidence.precommit_action(intent, Some(journal.session_id)) == PrecommitAction::Abandon(journal.session_id) {
                    android_update_package_installer::abandon_precommit_session(&pending, &journal)?;
                }
                let evidence = android_update_install_evidence::collect_for_intent(intent)?;
                if evidence.precommit_action(intent, Some(journal.session_id)) != PrecommitAction::Release {
                    return Ok("not_confirmed");
                }
                (InstallOutcome::Cancelled, evidence)
            }
        } else {
            // Preserve B3.1A for every ordinary (including legacy) journal.
            let evidence = android_update_install_evidence::collect(Some(&journal))?;
            let outcome = match evidence.outcome() {
                Outcome::InstalledCandidate if android_update_identity::installed_update_matches_journal(
                    evidence.identity(), journal.previous_version_code, journal.target_version_code,
                ) => InstallOutcome::Installed,
                Outcome::FailedCandidate => InstallOutcome::Cancelled,
                _ => return Ok("not_confirmed"),
            };
            (outcome, evidence)
        };
        // Re-read both journals and the appropriate OS evidence immediately
        // before the one authenticated, idempotent release request.
        if android_update_recovery::load_pending()?.as_ref() != Some(&pending)
            || android_update_install_journal::load()?.as_ref() != Some(&journal)
        { return Ok("not_confirmed"); }
        let latest = if journal.cancellation_only() {
            android_update_install_evidence::collect_for_intent(
                pending.session_intent.as_ref().ok_or("Brak zamiaru sesji")?,
            )?
        } else { android_update_install_evidence::collect(Some(&journal))? };
        // Once the target version runs, a late callback or a vanished session
        // changes nothing: the version alone settles the update.
        if latest.target_reached(previous, target) {
            if latest.visible_session() == Some(journal.session_id) {
                // Best effort: a leftover session must not keep the Worker blocked.
                let _ = android_update_package_installer::abandon_superseded_session(journal.session_id, target);
            }
        } else if latest != evidence { return Ok("not_confirmed"); }
        let receipt = android_update_coordinator::release_update(
            &pending.server, &pending.worker_id, &machine_token,
        ).await?;
        credential_journal::record_install_release(&receipt, &journal, outcome)?;
        // Issue #375: observational history only, after the durable release
        // record. Legacy journals without a session intent have no operation ID.
        if let Some(intent) = &pending.session_intent {
            use android_update_events::{CancelReason, Phase, UpdateOperation};
            let op = UpdateOperation {
                operation_id: intent.correlation.clone(),
                previous_version_code: Some(journal.previous_version_code),
                target_version_code: Some(journal.target_version_code),
                release_identity: Some(intent.release_operation_id.clone()),
                channel: None,
            };
            let phase = match outcome {
                // A still newer version did not come from this operation.
                InstallOutcome::Installed if latest.identity().long_version_code == target =>
                    Phase::ConfirmedAfterRestart,
                _ => Phase::Cancelled(CancelReason::Unknown),
            };
            android_update_events::report(Some(&pending.server), Some(&pending.worker_id), &op, phase);
        }
        // The coordinator returns UNKNOWN. A real worker resume dispatcher
        // must independently reconcile its checkpoint and lease.
        Ok(outcome.label())
    }
}

// Fail closed: a missing coordinator confirmation is not an idle worker.
// The scheduler transport must provide an authenticated, fresh idle state.

#[allow(dead_code)] // Running is reserved for authenticated scheduler state integration.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum VerifiedTaskState {
    IdleConfirmed,
    // A job may be interrupted for an update after the real executor has
    // stopped and its previous lease has been fenced. This is NOT idle.
    InterruptedAndFenced,
    Running,
    Unknown,
}

fn may_install_update(state: VerifiedTaskState, signature_verified: bool, newer_version: bool) -> bool {
    matches!(state, VerifiedTaskState::IdleConfirmed | VerifiedTaskState::InterruptedAndFenced)
        && signature_verified && newer_version
}

#[derive(Serialize)]
struct UpdateReadiness {
    can_install: bool,
    reason: &'static str,
}

// Explicitly report blocked state until BOTH verified coordinator idle and
// cryptographically verified update artifacts are integrated. Never infer idle
// from a disconnected worker or from the read-only GitHub release listing.
#[tauri::command]
fn update_installation_readiness() -> UpdateReadiness {
    let can_install = may_install_update(VerifiedTaskState::Unknown, false, false);
    UpdateReadiness {
        can_install,
        reason: "Instalacja niedostępna: brak potwierdzenia bezczynności i podpisanej aktualizacji",
    }
}

#[cfg(test)]
mod version_tests {
    use super::{numeric_version, newest_worker_release, release_page_url, worker_release_version, WorkerReleaseChannel, may_install_update, update_installation_readiness, VerifiedTaskState, PendingWorkerJob, validate_pending_worker_job};
    use serde_json::json;
    #[test]
    fn selects_newest_stable_worker_only() {
        let releases = vec![
            json!({"tag_name":"v99.0.0","draft":false,"prerelease":false}),
            json!({"tag_name":"worker-v4.0.0","draft":false,"prerelease":true}),
            json!({"tag_name":"worker-v3.0.0","draft":true,"prerelease":false}),
            json!({"tag_name":"worker-v1.10.0","draft":false,"prerelease":false}),
            json!({"tag_name":"worker-v1.9.9","draft":false,"prerelease":false}),
            json!({"tag_name":"worker-v1.11.0-rc1","draft":false,"prerelease":false}),
        ];
        let selected = newest_worker_release(&releases, WorkerReleaseChannel::Latest).unwrap();
        assert_eq!(selected.1, "worker-v1.10.0");
        assert_eq!(selected.0, [1,10,0]);
    }
    #[test]
    fn variant_jobs_require_known_rules_and_sorted_uci() {
        let job = serde_json::json!({
            "version": 3, "variant": "elimination", "job_id": "job_12345678",
            "fen": "4k3/8/8/8/8/8/4R3/4K3 w - - 0 1",
            "model_sha256": "a".repeat(64), "max_tokens": 32,
            "timeout_seconds": 300, "legal_moves": ["e2e7", "e2e8"]
        });
        let valid = |v| validate_pending_worker_job(&serde_json::from_value::<PendingWorkerJob>(v).unwrap());
        assert!(valid(job.clone()));
        for (field, value) in [("variant", serde_json::json!("unknown")),
                               ("version", serde_json::json!(2)),
                               ("legal_moves", serde_json::json!(["e2e8", "e2e7"])),
                               ("legal_moves", serde_json::json!(["e2e7", "e2e7"])),
                               ("legal_moves", serde_json::json!(["e2e2"]))] {
            let mut bad = job.clone();
            bad[field] = value;
            assert!(!valid(bad));
        }
        let mut missing = job;
        missing.as_object_mut().unwrap().remove("variant");
        assert!(!valid(missing));
    }

    #[test]
    fn only_complete_typed_worker_jobs_are_displayable() {
        let ok: PendingWorkerJob = serde_json::from_value(serde_json::json!({
            "version": 1, "job_id": "job_12345678",
            "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
            "model_sha256": "a".repeat(64),
            "max_tokens": 512, "timeout_seconds": 300
        })).unwrap();
        assert!(validate_pending_worker_job(&ok));
        let mut illegal = serde_json::to_value(&ok).unwrap();
        illegal["fen"] = serde_json::json!("not a chess position");
        assert!(!validate_pending_worker_job(
            &serde_json::from_value::<PendingWorkerJob>(illegal).unwrap()
        ));
        let mut illegal = serde_json::to_value(&ok).unwrap();
        illegal["model_sha256"] = serde_json::json!("../unexpected-file.gguf");
        assert!(!validate_pending_worker_job(
            &serde_json::from_value::<PendingWorkerJob>(illegal).unwrap()
        ));
        let mut illegal = serde_json::to_value(&ok).unwrap();
        illegal["timeout_seconds"] = serde_json::json!(601);
        assert!(!validate_pending_worker_job(
            &serde_json::from_value::<PendingWorkerJob>(illegal).unwrap()
        ));
        let mut illegal = serde_json::to_value(&ok).unwrap();
        illegal["command"] = serde_json::json!("exec");
        assert!(serde_json::from_value::<PendingWorkerJob>(illegal).is_err());
        let mut illegal = serde_json::to_value(&ok).unwrap();
        illegal.as_object_mut().unwrap().remove("max_tokens");
        assert!(serde_json::from_value::<PendingWorkerJob>(illegal).is_err());
    }

    #[test]
    fn test_channel_finds_real_signed_worker_prerelease_only() {
        let releases = vec![
            json!({"tag_name":"issue-190-lora-v1","draft":false,"prerelease":true}),
            json!({"tag_name":"worker-v0.1.0-test.1","draft":false,"prerelease":true,
                   "published_at":"2026-11-21T15:00:00Z"}),
            json!({"tag_name":"worker-v0.1.0-test.2","draft":false,"prerelease":true,
                   "published_at":"2026-11-22T15:00:00Z"}),
            json!({"tag_name":"worker-v0.1.0-test.3","draft":true,"prerelease":true}),
            json!({"tag_name":"worker-v0.1.0","draft":false,"prerelease":false}),
            json!({"tag_name":"worker-v99.0.0","draft":false,"prerelease":true}),
        ];
        let selected = newest_worker_release(&releases, WorkerReleaseChannel::PreRelease).unwrap();
        assert_eq!(selected.1, "worker-v0.1.0-test.2");
        assert_eq!(selected.0, [0, 1, 0]);
    }
    #[test]
    fn channel_names_and_release_tag_flags_are_strict() {
        assert_eq!(WorkerReleaseChannel::parse("latest").unwrap(), WorkerReleaseChannel::Latest);
        assert_eq!(WorkerReleaseChannel::parse("pre-release").unwrap(), WorkerReleaseChannel::PreRelease);
        assert!(WorkerReleaseChannel::parse("anything-else").is_err());
        for tag in ["worker-v1.2.3", "worker-v1.2.3-",
                    "worker-v1.2.3-../bad", "worker-v1.2.3-foo/evil",
                    "worker-v1.2.3-test..1", "worker-v1.2.3-test.1+build"] {
            assert!(worker_release_version(tag, WorkerReleaseChannel::PreRelease).is_none());
        }
        assert!(worker_release_version("worker-v1.2.3-test.1", WorkerReleaseChannel::Latest).is_none());
        assert_eq!(worker_release_version("worker-v0.1.0-test.1", WorkerReleaseChannel::PreRelease), Some([0,1,0]));
        let invalid = vec![
            json!({"tag_name":"worker-v1.2.3","draft":false,"prerelease":true}),
            json!({"tag_name":"worker-v1.2.3-test.1","draft":false,"prerelease":false}),
        ];
        assert!(newest_worker_release(&invalid, WorkerReleaseChannel::Latest).is_none());
        assert!(newest_worker_release(&invalid, WorkerReleaseChannel::PreRelease).is_none());
    }
    #[test]
    fn only_a_strict_worker_tag_becomes_a_browser_address() {
        for tag in ["worker-v0.1.5", "worker-android-v0.1.31", "worker-android-v0.1.31-test.1"] {
            assert_eq!(release_page_url(tag).unwrap(),
                format!("https://github.com/MarVinPL/ai-chess-arena/releases/tag/{tag}"));
        }
        for tag in ["", "server-v1.0.0", "worker-android-v1.2.3/../../evil", "worker-android-v1.2.3?x=1",
                    "worker-android-v1.2.3-a/b", "worker-android-v1.2.3#x", "https://evil.test/"] {
            assert!(release_page_url(tag).is_none(), "{tag}");
        }
    }
    #[test]
    fn same_version_prerelease_does_not_authorize_install() {
        assert_eq!(worker_release_version("worker-android-v1.2.3", WorkerReleaseChannel::Latest), Some([1,2,3]));
        assert_eq!(worker_release_version("worker-android-v1.2.3-test.1", WorkerReleaseChannel::PreRelease), Some([1,2,3]));
        assert!(worker_release_version("worker-windows-v1.2.3", WorkerReleaseChannel::Latest).is_none());
        let base = worker_release_version("worker-v0.1.0-test.1", WorkerReleaseChannel::PreRelease).unwrap();
        assert_eq!(base, numeric_version("0.1.0").unwrap());
        assert!(!(base > numeric_version("0.1.0").unwrap()));
        assert!(!update_installation_readiness().can_install);
    }
    #[test]
    fn no_eligible_release_means_no_update() {
        let releases = vec![json!({"tag_name":"worker-v2.0.0","draft":true,"prerelease":false}), json!({"tag_name":"server-v9.0.0","draft":false,"prerelease":false})];
        assert!(newest_worker_release(&releases, WorkerReleaseChannel::Latest).is_none());
    }
    #[test]
    fn gui_never_offers_installation_before_integrations() {
        assert!(!update_installation_readiness().can_install);
    }
    #[test]
    fn update_installation_requires_verified_idle_and_signature() {
        assert!(may_install_update(VerifiedTaskState::IdleConfirmed, true, true));
        // The user may update while a game is active, but ONLY after an
        // authenticated stop and exclusive lease fencing — never while running.
        assert!(may_install_update(VerifiedTaskState::InterruptedAndFenced, true, true));
        assert!(!may_install_update(VerifiedTaskState::InterruptedAndFenced, false, true));
        for state in [VerifiedTaskState::Running, VerifiedTaskState::Unknown] {
            assert!(!may_install_update(state, true, true));
        }
        assert!(!may_install_update(VerifiedTaskState::IdleConfirmed, false, true));
        assert!(!may_install_update(VerifiedTaskState::IdleConfirmed, true, false));
    }
    #[test]
    fn compares_numeric_versions_without_lexical_ordering() {
        assert!(numeric_version("v1.10.0") > numeric_version("1.9.9"));
        assert_eq!(numeric_version("v0.1.0"), Some([0, 1, 0]));
    }
    #[test]
    fn accepts_worker_tag_versions() {
        assert_eq!(numeric_version("worker-v1.2.3".strip_prefix("worker-v").unwrap()), Some([1, 2, 3]));
    }
    #[test]
    fn rejects_untrusted_or_prerelease_tags() {
        for v in ["", "latest", "1.2", "1.2.3-beta", "1.2.3+meta", "1.2.3/evil", "1..3"] {
            assert!(numeric_version(v).is_none(), "{v}");
        }
    }
}

// Issue #724: registration result of the signed Windows updater.
#[cfg(not(any(target_os = "android", target_os = "ios")))]
struct DesktopUpdaterRegistration(desktop_update_policy::UpdaterState);

#[derive(Serialize)]
struct WindowsUpdateStatus {
    /// "configured" only on Windows with the reviewed public key and endpoint.
    updater: &'static str,
    update_available: bool,
    version: Option<String>,
    notes: Option<String>,
    /// Stage 3: true only when an accepted candidate exists; the user must still click.
    install_enabled: bool,
}

// Stage 3: one install at a time (double click, second window).
#[cfg(not(any(target_os = "android", target_os = "ios")))]
static WINDOWS_UPDATE_INSTALLING: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

// Ask the plugin for the manifest and pass it through the project policy.
#[cfg(not(any(target_os = "android", target_os = "ios")))]
async fn checked_windows_update(
    app: &tauri::AppHandle,
    timeout: Duration,
    channel: desktop_update_policy::UpdateChannel,
) -> Result<Option<(tauri_plugin_updater::Update, desktop_update_policy::WindowsUpdateCandidate)>, String> {
    use tauri::Manager;
    use tauri_plugin_updater::UpdaterExt;
    let configured = app.try_state::<DesktopUpdaterRegistration>()
        .is_some_and(|state| state.0 == desktop_update_policy::UpdaterState::Configured);
    if !configured {
        return Err("not_configured".into());
    }
    // Only reviewed feeds; JS picks a channel name, never a URL.
    let endpoints = channel.endpoints().iter()
        .map(|url| reqwest::Url::parse(url))
        .collect::<Result<Vec<_>, _>>()
        .map_err(|_| "Aktualizator jest niedostępny")?;
    let updater = app.updater_builder()
        .endpoints(endpoints)
        .map_err(|_| "Aktualizator jest niedostępny")?
        .timeout(timeout)
        .build()
        .map_err(|_| "Aktualizator jest niedostępny")?;
    // Version from tauri.conf.json: test builds override it (X.Y.Z-test.N), Cargo does not.
    let installed = app.package_info().version.to_string();
    let update = updater.check().await.map_err(|_| "Nie udało się sprawdzić aktualizacji Windows")?;
    Ok(update.and_then(|row| {
        let candidate = desktop_update_policy::accept_candidate(
            &installed, &row.version, &row.target,
            row.download_url.as_str(), &row.signature, row.body.as_deref(), channel,
        )?;
        Some((row, candidate))
    }))
}

// Check only. Never downloads or installs; no URL or signature reaches JS.
#[tauri::command]
async fn check_windows_update(app: tauri::AppHandle, channel: String) -> Result<WindowsUpdateStatus, String> {
    let off = WindowsUpdateStatus {
        updater: "not_configured", update_available: false, version: None, notes: None, install_enabled: false,
    };
    #[cfg(any(target_os = "android", target_os = "ios"))]
    {
        let _ = (app, channel);
        Ok(off)
    }
    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    {
        let channel = desktop_update_policy::UpdateChannel::from_gui(&channel).ok_or("Nieznany kanał aktualizacji")?;
        let candidate = match checked_windows_update(&app, Duration::from_secs(20), channel).await {
            Err(reason) if reason == "not_configured" => return Ok(off),
            Err(reason) => return Err(reason),
            Ok(found) => found.map(|(_, candidate)| candidate),
        };
        Ok(WindowsUpdateStatus {
            updater: "configured",
            update_available: candidate.is_some(),
            install_enabled: candidate.is_some(),
            version: candidate.as_ref().map(|row| row.version.clone()),
            notes: candidate.and_then(|row| row.notes),
        })
    }
}

// Issue #724 stage 3: download, verify and install ONE version the user approved, by a
// click or by choosing the "install automatically" mode. The plugin verifies the minisign
// signature (owner key from tauri.conf.json) and the signed version before it starts the
// NSIS installer; on success the app exits and the installer (passive mode) restarts it.
// JS passes only the version and the channel name, never a URL.
#[tauri::command]
async fn install_windows_update(app: tauri::AppHandle, version: String, channel: String) -> Result<(), String> {
    #[cfg(any(target_os = "android", target_os = "ios"))]
    {
        let _ = (app, version, channel);
        Err("Aktualizacja Windows jest dostępna tylko w aplikacji Windows".into())
    }
    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    {
        use std::sync::atomic::Ordering;
        let channel = desktop_update_policy::UpdateChannel::from_gui(&channel).ok_or("Nieznany kanał aktualizacji")?;
        if WINDOWS_UPDATE_INSTALLING.swap(true, Ordering::SeqCst) {
            return Err("Aktualizacja Windows już trwa".into());
        }
        let result = async {
            let found = match checked_windows_update(&app, Duration::from_secs(600), channel).await {
                Err(reason) if reason == "not_configured" => return Err("Aktualizator Windows nie jest skonfigurowany".to_owned()),
                other => other?,
            };
            if !desktop_update_policy::install_matches_consent(found.as_ref().map(|(_, c)| c), &version) {
                return Err("Oferowana wersja się zmieniła. Sprawdź aktualizację ponownie.".to_owned());
            }
            let (update, _) = found.ok_or("Brak aktualizacji")?;
            let bytes = update.download(|_, _| {}, || {}).await
                .map_err(|_| "Pobieranie lub weryfikacja podpisu aktualizacji nie powiodła się".to_owned())?;
            if bytes.len() > desktop_update_policy::MAX_INSTALLER_BYTES {
                return Err("Instalator aktualizacji jest za duży".to_owned());
            }
            // install() verifies the bytes again, starts the installer and exits the app.
            update.install(&bytes)
                .map_err(|_| "Nie udało się uruchomić instalatora aktualizacji".to_owned())
        }.await;
        WINDOWS_UPDATE_INSTALLING.store(false, Ordering::SeqCst);
        result
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tls::ensure_provider();
    tauri::Builder::default()
        .setup(|app| {
            #[cfg(not(any(target_os = "android", target_os = "ios")))]
            {
                use tauri::Manager;
                // Fail closed: without a valid key and the reviewed endpoint the plugin is
                // never registered. Only Windows is in scope (Linux paused, macOS planned).
                let state = if cfg!(target_os = "windows") {
                    desktop_update_policy::updater_state(app.config().plugins.0.get("updater"))
                } else {
                    desktop_update_policy::UpdaterState::NotConfigured
                };
                if state == desktop_update_policy::UpdaterState::Configured {
                    app.handle().plugin(tauri_plugin_updater::Builder::new().build())?;
                }
                app.manage(DesktopUpdaterRegistration(state));
            }
            #[cfg(any(target_os = "android", target_os = "ios"))]
            let _ = app;
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![check_windows_update, install_windows_update, open_update_page, open_release_page, worker_version, worker_status, inspect_phone_model_storage, inspect_embedded_llama_engine, prepare_reserved_phone_gguf, downloaded_phone_models, list_phone_models, download_phone_model, nord_experiment_status, list_worker_engines, set_worker_engine_enabled, nord_experiment_download, nord_experiment_cancel, nord_experiment_notifications, nord_experiment_remove, nord_experiment_test, engine_comparison_status, engine_comparison_start, engine_comparison_pause, engine_comparison_results, engine_comparison_reset, speed_benchmark_status, speed_benchmark_start, speed_benchmark_stop, speed_benchmark_clear, test_app_update_check, test_app_update_install, background_mode, background_battery, background_status, suspend_background_for_update, open_autostart_settings, shared_model_folder, benchmark_reserved_phone_gguf, inspect_phone_quic_protocol, inspect_android_hardware_profile, read_local_resource_preferences, initialize_local_resource_preferences, save_local_resource_preferences, set_local_resource_monitoring, inspect_android_resource_snapshot, set_telemetry_sharing, sync_worker_telemetry, reconcile_telemetry_consent, pause_worker_telemetry, store_worker_token, has_saved_worker_token, worker_token_state, forget_worker_token, verify_worker_connection, report_worker_version, preview_worker_job, poll_panel_command, report_panel_command, register_panel_push, network_is_metered, remove_phone_model, check_worker_release, read_worker_release_notes, download_worker_apk, verify_downloaded_worker_apk, check_update_safety, update_recovery_status, initialize_update_journals, inspect_update_hold, inspect_android_install_sessions, open_install_permission, poll_worker_update_pause, update_installation_readiness, install_downloaded_worker_apk, reconcile_installed_worker_update, inspect_android_install_result, inspect_worker_resume_readiness, get_my_worker_board, poll_my_inference_job, worker_notifications, mark_worker_notifications_read, mute_worker_notifications, clear_worker_notifications, worker_alerts, open_worker_alert_settings, execute_phone_inference_once, stop_phone_jobs, phone_inference_supported, reconcile_idle_phone_after_update, #[cfg(target_os = "android")] inspect_worker_credential_diagnostic])
        .run(tauri::generate_context!())
        .expect("failed to run remote worker GUI");
}

#[cfg(test)]
mod manual_benchmark_gate_tests {
    #[test]
    fn direct_command_denies_before_any_resource_or_engine_work() {
        assert!(!super::MANUAL_NATIVE_BENCHMARK_ENABLED);
        let result = tauri::async_runtime::block_on(
            super::benchmark_reserved_phone_gguf("invalid-origin".into(), "invalid-worker".into())
        );
        assert_eq!(result.unwrap_err(), "Benchmark natywny wyłączony");
    }
}

#[cfg(test)]
mod tls_provider_tests {
    #[test]
    fn ring_provider_installs_and_https_client_builds() {
        crate::tls::ensure_provider();
        assert!(rustls::crypto::CryptoProvider::get_default().is_some());
        crate::tls::client_builder().build().expect("https client with ring provider");
    }
}
