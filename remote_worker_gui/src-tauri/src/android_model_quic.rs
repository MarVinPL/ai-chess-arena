//! Android OS HttpEngine QUIC/HTTP3 bridge for a *trusted* Arena-approved GGUF.
//! Not a Tauri command and deliberately not invoked by automatic dispatch yet.
//! Caller must independently verify current lease/STOP before and after transfer.
//! Kotlin stages, hashes and publishes; Rust hashes exact bytes again and
//! refuses to trust protocol or filename as proof of model integrity.
#![cfg(target_os = "android")]

use crate::android_model_cache::{model_path, verify_model};
use crate::android_resource_gate::{Operation, platform::Gate};
use crate::android_model_source::{validate_model_source, ApprovedGguf};
use jni::objects::{JClass, JObject, JValue};
use jni::{Env, EnvUnowned, NativeMethod};
use std::sync::{Arc, Mutex};
use std::sync::atomic::{AtomicBool, AtomicI32, Ordering};
use std::fs::{self, File};
use std::path::PathBuf;

type PreparationCheck = Box<dyn FnMut(bool) -> Result<(), String> + Send>;
static PREPARATION: Mutex<Option<Arc<Mutex<PreparationCheck>>>> = Mutex::new(None);
static PREPARATION_REVOKED: AtomicBool = AtomicBool::new(true);
/// Why the check refused; Kotlin learns only "no".
static REFUSAL: Mutex<Option<String>> = Mutex::new(None);

unsafe extern "system" fn native_preparation_allowed(
    _env: EnvUnowned<'_>, _class: JClass<'_>,
    force: jni::sys::jboolean,
) -> jni::sys::jboolean {
    if PREPARATION_REVOKED.load(Ordering::Acquire) { return jni::sys::JNI_FALSE; }
    let allowed = std::panic::catch_unwind(|| {
        let callback = PREPARATION.lock().ok().and_then(|slot| slot.clone());
        callback.is_some_and(|check| check.lock().ok().is_some_and(|mut f| match f(force == jni::sys::JNI_TRUE) {
            Ok(()) => true,
            Err(error) => {
                *REFUSAL.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(error);
                false
            }
        }))
    }).unwrap_or(false);
    if !allowed { PREPARATION_REVOKED.store(true, Ordering::Release); }
    if allowed && !PREPARATION_REVOKED.load(Ordering::Acquire) { jni::sys::JNI_TRUE } else { jni::sys::JNI_FALSE }
}

type TransferProgress = Box<dyn FnMut(u64, u64) + Send>;
static PROGRESS: Mutex<Option<TransferProgress>> = Mutex::new(None);
/// Why Android paused the transfer (DownloadManager reason 1-4), 0 while it runs.
static WAITING: AtomicI32 = AtomicI32::new(0);

pub(crate) fn transfer_waiting() -> i32 { WAITING.load(Ordering::Relaxed) }

/// Display only: never authorizes, delays or fails the transfer.
unsafe extern "system" fn native_transfer_progress(
    _env: EnvUnowned<'_>, _class: JClass<'_>,
    received: jni::sys::jlong, total: jni::sys::jlong, waiting: jni::sys::jint,
) {
    let _ = std::panic::catch_unwind(|| {
        WAITING.store(waiting, Ordering::Relaxed);
        let (Ok(received), Ok(total)) = (u64::try_from(received), u64::try_from(total)) else { return };
        if let Ok(mut slot) = PROGRESS.lock() {
            if let Some(report) = slot.as_mut() { report(received, total); }
        }
    });
}

unsafe extern "system" fn native_verify_progress(
    _env: EnvUnowned<'_>, _class: JClass<'_>,
    checked: jni::sys::jlong, total: jni::sys::jlong,
) {
    let _ = std::panic::catch_unwind(|| {
        let (Ok(checked), Ok(total)) = (u64::try_from(checked), u64::try_from(total)) else { return };
        crate::android_model_cache::report_verify(checked, total);
    });
}

/// Issue #967: one notification about the model being checked. `permille` < 0
/// means no bar; `ongoing` = still running. Best effort, never an error.
pub(crate) fn notify_model(text: &str, permille: i32, ongoing: bool) {
    let _ = with_transport_class(|env, context, class| {
        let text = env.new_string(text).map_err(|_| "Błąd tekstu powiadomienia")?;
        env.call_static_method(class, jni::jni_str!("notifyModel"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;IZ)V"),
            &[JValue::Object(context), JValue::Object(&text), JValue::Int(permille), JValue::Bool(ongoing)])
            .map_err(|_| "Brak powiadomienia")?;
        Ok(())
    });
}

struct ProgressScope;
impl ProgressScope {
    fn enter(progress: impl FnMut(u64, u64) + Send + 'static) -> Self {
        // A panic in an earlier callback must not hide progress for good.
        *PROGRESS.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(Box::new(progress));
        PROGRESS.clear_poison();
        WAITING.store(0, Ordering::Relaxed);
        Self
    }
}
impl Drop for ProgressScope {
    fn drop(&mut self) {
        WAITING.store(0, Ordering::Relaxed);
        *PROGRESS.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = None;
    }
}

struct PreparationScope;
impl PreparationScope {
    fn enter(check: Arc<Mutex<PreparationCheck>>) -> Result<Self, String> {
        let mut slot = PREPARATION.lock().map_err(|_| "Nieustalona dzierżawa GGUF")?;
        if slot.is_some() { return Err("Transfer GGUF już trwa".into()); }
        *slot = Some(check);
        *REFUSAL.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = None;
        PREPARATION_REVOKED.store(false, Ordering::Release);
        Ok(Self)
    }
}
impl Drop for PreparationScope {
    fn drop(&mut self) {
        PREPARATION_REVOKED.store(true, Ordering::Release);
        if let Ok(mut slot) = PREPARATION.lock() { *slot = None; }
    }
}

fn with_android_files<T>(
    action: impl FnOnce(&mut Env<'_>, &JObject<'_>, &JObject<'_>) -> Result<T, String>,
) -> Result<T, String> {
    crate::jni_bridge::with_context_checked("Android JNI zgłosił błąd", |env, context| {
        let files = env.call_method(context, jni::jni_str!("getFilesDir"), jni::jni_sig!("()Ljava/io/File;"), &[])
            .map_err(|_| "Brak katalogu plików Android")?
            .l().map_err(|_| "Nieprawidłowy katalog aplikacji")?;
        if files.is_null() {
            return Err("Katalog prywatny Android jest niedostępny".into());
        }
        Ok(action(env, context, &files)?)
    }).map_err(|e| e.0)
}

/// ConnectivityManager.isActiveNetworkMetered; also true when there is no network.
pub(crate) fn active_network_is_metered() -> Result<bool, String> {
    with_android_files(|env, context, _| {
        let failed = "Nie można sprawdzić rodzaju sieci";
        let name = env.new_string("connectivity").map_err(|_| failed)?;
        let manager = env.call_method(context, jni::jni_str!("getSystemService"),
                jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Object;"), &[(&name).into()])
            .map_err(|_| failed)?.l().map_err(|_| failed)?;
        if manager.is_null() {
            return Err(failed.into());
        }
        env.call_method(&manager, jni::jni_str!("isActiveNetworkMetered"), jni::jni_sig!("()Z"), &[])
            .map_err(|_| failed)?.z().map_err(|_| failed.into())
    })
}

/// Read and clear the Java exception of a failed transfer. Left pending, jni replaces
/// our message with a generic bridge error and the real reason is lost.
fn transfer_failure(env: &mut Env<'_>) -> String {
    let base = "Android HttpEngine przerwał pobieranie GGUF";
    let caught = env.exception_catch();
    if let Some(reason) = REFUSAL.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).take() {
        return format!("Pobieranie modelu przerwane: {reason}");
    }
    match caught {
        Err(jni::errors::Error::CaughtJavaException { name, msg, .. }) => {
            // Never echo a signed URL query from a platform message.
            let detail: String = msg.split('?').next().unwrap_or("").chars().take(160).collect();
            format!("{base}: {} ({detail})", name.rsplit('.').next().unwrap_or("?"))
        }
        _ => base.to_owned(),
    }
}

/// Canonical app-private root shared with WorkerQuicTransport.kt.
/// Unlike Tauri app_data_dir(), this resolves exactly Context.filesDir.
pub(crate) fn android_gguf_cache_root() -> Result<PathBuf, String> {
    with_android_files(|env, _, files| {
        let path = env.call_method(files, jni::jni_str!("getAbsolutePath"), jni::jni_sig!("()Ljava/lang/String;"), &[])
            .map_err(|_| "Nie można odczytać katalogu GGUF")?
            .l().map_err(|_| "Nieprawidłowa ścieżka Android")?;
        if path.is_null() {
            return Err("Pusta ścieżka cache Android".into());
        }
        let root: String = crate::jni_bridge::object_to_string(env, path)
            .map_err(|_| "Nie można odczytać ścieżki aplikacji")?;
        if !root.starts_with('/') {
            return Err("Nieprawidłowy prywatny katalog aplikacji".into());
        }
        Ok(PathBuf::from(root).join("worker-gguf-models"))
    })
}

/// Synchronous JNI call: must run on a background worker thread, never the UI.
/// Return only after independent Rust GGUF magic/length/SHA-256 verification.
/// NO caller is wired yet, because the live lease/STOP boundary is pending.
#[allow(dead_code)]
fn download_verified_gguf_via_http3(
    approved: &ApprovedGguf,
    check: Arc<Mutex<PreparationCheck>>,
    reserve_bytes: u64,
) -> Result<(PathBuf, String), String> {
    validate_model_source(approved)?;
    let _scope = PreparationScope::enter(check)?;
    let root = android_gguf_cache_root()?;
    if !fs::symlink_metadata(&root)
        .map(|m| m.file_type().is_dir()).unwrap_or(false) && root.exists() {
        return Err("Katalog cache GGUF ma nieprawidłowy typ".into());
    }
    let target = model_path(&root, &approved.sha256)?;
    // The Kotlin transport refuses to overwrite any existing GGUF.
    let protocol = with_android_files(|env, context, _| {
        let url = env.new_string(&approved.source_url)
            .map_err(|_| "Błąd źródła GGUF Android")?;
        let sha = env.new_string(&approved.sha256)
            .map_err(|_| "Błąd identyfikatora GGUF Android")?;
        let loader = env.call_method(context, jni::jni_str!("getClassLoader"), jni::jni_sig!("()Ljava/lang/ClassLoader;"), &[])
            .map_err(|_| "Brak classloadera Android")?.l().map_err(|_| "Brak classloadera Android")?;
        let name = env.new_string("pl.marvin.aichessarena.worker.WorkerQuicTransport")
            .map_err(|_| "Brak nazwy mostu QUIC")?;
        let class = env.call_method(&loader, jni::jni_str!("loadClass"), jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Class;"),
            &[JValue::Object(name.as_ref())])
            .map_err(|_| "Brak mostu QUIC")?.l().map_err(|_| "Brak mostu QUIC")?;
        if class.is_null() { return Err("Brak mostu QUIC".into()); }
        let class = unsafe { JClass::from_raw(env, class.into_raw()) };
        // SAFETY: native_preparation_allowed matches the static `(Z)Z` signature
        // and the progress callbacks match their static `(JJI)V` and `(JJ)V` signatures.
        unsafe {
            env.register_native_methods(&class, &[NativeMethod::from_raw_parts(
                jni::jni_str!("nativePreparationAllowed"), jni::jni_str!("(Z)Z"),
                native_preparation_allowed as *mut std::ffi::c_void,
            ), NativeMethod::from_raw_parts(
                jni::jni_str!("nativeTransferProgress"), jni::jni_str!("(JJI)V"),
                native_transfer_progress as *mut std::ffi::c_void,
            ), NativeMethod::from_raw_parts(
                jni::jni_str!("nativeVerifyProgress"), jni::jni_str!("(JJ)V"),
                native_verify_progress as *mut std::ffi::c_void,
            )])
        }.map_err(|_| "Nie można zarejestrować kontroli dzierżawy")?;
        let result = env.call_static_method(
            &class,
            jni::jni_str!("downloadApproved"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;JJ)Ljava/lang/String;"),
            &[
                JValue::Object(context),
                JValue::Object(&url),
                JValue::Object(&sha),
                JValue::Long(i64::try_from(approved.size_bytes)
                    .map_err(|_| "GGUF przekracza limit Android")?),
                JValue::Long(i64::try_from(reserve_bytes)
                    .map_err(|_| "Nieprawidłowa rezerwa pamięci")?),
            ],
        ).map_err(|_| transfer_failure(env))?
            .l().map_err(|_| "Android zwrócił błędny wynik transferu")?;
        if result.is_null() {
            return Err("Brak protokołu odpowiedzi transferu".into());
        }
        let protocol: String = crate::jni_bridge::object_to_string(env, result)
            .map_err(|_| "Nie można odczytać użytego protokołu")?;
        if protocol != "download-manager" {
            return Err("Nieznany protokół pobierania GGUF".into());
        }
        Ok(protocol)
    })?;
    let (mut file, _) = crate::android_model_cache::open_cached(&root, &approved.sha256)
        .map_err(|_| "Nie można odczytać GGUF po transferze")?
        .ok_or("Android nie zapisał zatwierdzonego GGUF")?;
    if !file.metadata().is_ok_and(|m| m.is_file() && m.len() == approved.size_bytes) {
        return Err("Nieprawidłowy plik GGUF po transferze Android".into());
    }
    if !verify_model(&mut file, approved.size_bytes, &approved.sha256)
        .map_err(|_| "Nie udało się przeliczyć SHA-256 GGUF")? {
        return Err("GGUF po transferze nie przeszedł weryfikacji Rust".into());
    }
    Ok((target, protocol))
}

/// Internal transport selection. A separate verified preparation lease is mandatory.
/// HttpEngine negotiates HTTPS itself on supported OS versions. On older OS
/// versions use the Rust HTTPS implementation; never retry an uncertain transfer.
#[allow(dead_code)]
async fn download_with_controlled_fallback<P, L>(
    approved: &ApprovedGguf, progress: P, mut check_preparation_lease: L,
    reserve_bytes: u64,
) -> Result<(PathBuf, String), String>
where P: FnMut(u64, u64) + Send + 'static, L: FnMut(bool) -> Result<(), String> + Send + 'static {
    validate_model_source(approved)?;
    check_preparation_lease(true)?;
    if crate::android_update_recovery::load_pending()?.is_some()
        || crate::android_update_install_journal::load()?.is_some() {
        return Err("Aktualizacja blokuje transfer GGUF".into());
    }
    let sdk = with_android_files(|env, _, _| {
        env.get_static_field(jni::jni_str!("android/os/Build$VERSION"), jni::jni_str!("SDK_INT"), jni::jni_sig!("I"))
            .map_err(|_| "Brak wersji Android")?.i().map_err(|_| "Brak wersji Android".into())
    })?;
    // Already in the private cache: nothing to transfer. The caller reads it back
    // and verifies the full SHA-256 before reporting it prepared.
    let cached = model_path(&android_gguf_cache_root()?, &approved.sha256)?;
    if fs::symlink_metadata(&cached).is_ok_and(|meta| meta.file_type().is_file()) {
        check_preparation_lease(true)?;
        return Ok((cached, "cache".into()));
    }
    if sdk >= 34 {
        let check: Arc<Mutex<PreparationCheck>> = Arc::new(Mutex::new(Box::new(move |force| {
            if crate::android_update_recovery::load_pending()?.is_some()
                || crate::android_update_install_journal::load()?.is_some() {
                return Err("Aktualizacja blokuje transfer GGUF".into());
            }
            check_preparation_lease(force)
        })));
        let _progress = ProgressScope::enter(progress);
        // Caller must execute on a background worker; no automatic retry
        // after any HttpEngine failure (including revoked lease or bad bytes).
        let result = download_verified_gguf_via_http3(approved, check.clone(), reserve_bytes)?;
        check.lock().map_err(|_| "Nieustalona dzierżawa GGUF")?(true)?;
        return Ok(result);
    }
    let root = android_gguf_cache_root()?;
    match fs::create_dir(&root) {
        Ok(()) => (),
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => (),
        Err(_) => return Err("Nie można utworzyć cache GGUF".into()),
    }
    let path = crate::android_model_download::download_approved_model(
        &root, approved, reserve_bytes,
        crate::android_model_cache::android_private_free_bytes, progress,
        |force| {
            if crate::android_update_recovery::load_pending()?.is_some()
                || crate::android_update_install_journal::load()?.is_some() {
                return Err("Aktualizacja blokuje transfer GGUF".into());
            }
            check_preparation_lease(force)
        },
    ).await?;
    check_preparation_lease(true)?;
    Ok((path, "https".into()))
}

// Only called with the common local operation permit held. The coordinator
// resource snapshot independently checks durable assignment blockers.
pub(crate) fn check_local_resource_clearance() -> Result<(), String> {
    if crate::android_native_stop_outbox::StopOutbox.load()
        .map_err(|_| "STOP journal unavailable")?.is_some()
        || crate::android_local_llama::generation_active()
        || crate::android_update_recovery::load_pending()?.is_some()
        || crate::android_update_install_journal::load()?.is_some() {
        return Err("Pending local operation blocks resource reservation".into());
    }
    Ok(())
}

/// Native preparation entrypoint. Coordinator resource authority and local
/// journals are checked here, never supplied by WebView. Keep the local operation and
/// credential permits until both transport paths have returned.
pub(crate) async fn download_reserved_preparation<P>(
    base: String, worker_id: String, progress: P,
) -> Result<(PathBuf, String, crate::android_model_lifecycle::PreparationCleanupEvidence,
    crate::android_memory_estimate::MemoryEstimate), String>
where
    P: FnMut(u64, u64) + Send + 'static,
{
    use crate::android_model_lifecycle::PreparationReauthorization;
    use crate::android_update_coordinator::{fetch_resource_reservation, system_unix_ms};
    let _operation = crate::android_local_llama::acquire_local_operation()?;
    _operation.name("pobieranie modelu");
    let mut preparation_revision = crate::android_runtime_observation::PreparationRevisionScope::begin(&_operation);
    let _credential = crate::credential_use_permit()?;
    let hold = fetch_resource_reservation(&base, &worker_id, None).await?
        .ok_or("Missing preparation reservation")?;
    check_local_resource_clearance()?;
    let approved = hold.reserved_operation_gate("prepare_gguf", system_unix_ms()?, true)?;
    let preparation_owner = preparation_revision.identity(&approved);
    let mut gate = Gate::new()?;
    let reserve_bytes = gate.reserve()?;
    let target = model_path(&android_gguf_cache_root()?, &approved.sha256)?;
    let operation = match fs::symlink_metadata(&target) {
        Ok(meta) if meta.file_type().is_file() => Operation::Reuse,
        Ok(_) => return Err("Invalid cache target".into()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            if open_shared_model(&approved.sha256).is_some() { Operation::Reuse } else { Operation::Prepare }
        }
        Err(_) => return Err("Cache target unavailable".into()),
    };
    gate.verify(operation, true)?;
    // Existing verified-cache reuse is only possible on the Rust HTTPS path.
    // HttpEngine still refuses an existing target; never overwrite it.
    let mut authorization = PreparationReauthorization::new(hold.clone());
    let handle = tokio::runtime::Handle::try_current()
        .map_err(|_| "Missing native async runtime")?;
    let callback_runtime = handle.clone();
    // JNI callbacks and Rust HTTPS callbacks are synchronous. Execute the
    // async HTTPS authorization on a separate joined thread, avoiding nested
    // block_on in either callback. No token is captured in the callback.
    let check = move |force, disk: Option<crate::android_resource_gate::DiskCheck>| {
        authorization.check_reserved(
            "prepare_gguf", force, std::time::Instant::now(),
            |expected| std::thread::scope(|scope| {
                scope.spawn(|| callback_runtime.block_on(async {
                    fetch_resource_reservation(&base, &worker_id, Some(expected)).await?
                        .ok_or_else(|| "Preparation reservation absent".to_owned())
                })).join().map_err(|_| "Preparation authorization thread failed".to_owned())?
            }),
            || {
                check_local_resource_clearance()?;
                gate.verify(operation, force)
            },
            system_unix_ms,
        )?;
        let evidence = if force && disk.is_some() {
            gate.checked_preparation(operation, preparation_owner.as_ref(), disk)
        } else { None };
        Ok::<_, String>(evidence)
    };
    // Move permits into the blocking task so cancelling the outer future
    // cannot allow token rotation or local operations while JNI still runs.
    tauri::async_runtime::spawn_blocking(move || {
        let _operation = _operation;
        let _credential = _credential;
        let _gate = crate::android_model_runtime_guard::begin_exclusive_update()?;
        let check = Arc::new(Mutex::new(check));
        let transfer_check = check.clone();
        let (path, protocol) = handle.block_on(download_with_controlled_fallback(&approved, progress,
            move |force| transfer_check.lock().map_err(|_| "Preparation gate unavailable")?(force, None).map(|_| ()),
            reserve_bytes))?;
        let root = android_gguf_cache_root()?;
        let (proof, memory_estimate, observation) = crate::android_model_lifecycle::PreparationCleanupEvidence::after_joined_success(&hold, &root, &_gate)?;
        if !proof.matches(&hold) { return Err("Cleanup binding mismatch".into()); }
        let usable_bytes = crate::android_model_cache::android_private_free_bytes()?;
        if usable_bytes < reserve_bytes {
            return Err("insufficient_storage: operator reserve".into());
        }
        let disk = crate::android_resource_gate::DiskCheck::observe(usable_bytes, reserve_bytes, 0);
        let checked = check.lock().map_err(|_| "Preparation gate unavailable")?(true, disk)?;
        preparation_revision.complete(checked);
        // Publish only after joined readback, final resource/lease authorization
        // and while the existing exclusive mutation window is still held.
        if let Some(observation) = observation { observation.publish(_gate.cache_mutation()); }
        Ok((path, protocol, proof, memory_estimate))
    }).await.map_err(|_| "Preparation transport task failed".to_owned())?
}

fn with_transport_class<T>(
    action: impl FnOnce(&mut Env<'_>, &JObject<'_>, &JClass<'_>) -> Result<T, String>,
) -> Result<T, String> {
    with_android_files(move |env, context, _| {
        let loader = env.call_method(context, jni::jni_str!("getClassLoader"), jni::jni_sig!("()Ljava/lang/ClassLoader;"), &[])
            .map_err(|_| "Brak classloadera")?.l().map_err(|_| "Brak classloadera")?;
        let name = env.new_string("pl.marvin.aichessarena.worker.WorkerQuicTransport")
            .map_err(|_| "Brak nazwy mostu")?;
        let class = env.call_method(&loader, jni::jni_str!("loadClass"), jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Class;"),
            &[JValue::Object(name.as_ref())])
            .map_err(|_| "Brak mostu Android")?.l().map_err(|_| "Brak mostu Android")?;
        if class.is_null() { return Err("Brak mostu Android".into()); }
        let class = unsafe { JClass::from_raw(env, class.into_raw()) };
        action(env, context, &class)
    })
}

/// The GGUF of this digest from the shared folder, if the person picked it (#959).
pub(crate) fn open_shared_model(digest: &str) -> Option<File> {
    use std::os::fd::FromRawFd;
    if !crate::android_model_cache::valid_digest(digest) { return None; }
    let fd = with_transport_class(|env, context, class| {
        let sha = env.new_string(digest).map_err(|_| "Błąd identyfikatora GGUF")?;
        env.call_static_method(class, jni::jni_str!("openSharedModel"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)I"),
            &[JValue::Object(context), JValue::Object(&sha)])
            .map_err(|_| "Brak dostępu do wspólnego folderu")?
            .i().map_err(|_| "Błędna odpowiedź Android".into())
    }).ok()?;
    // SAFETY: Kotlin detached this descriptor, so it now has exactly one owner.
    (fd >= 0).then(|| unsafe { File::from_raw_fd(fd) })
}

pub(crate) fn shared_model_digests() -> Vec<String> {
    with_transport_class(|env, context, class| {
        let result = env.call_static_method(class, jni::jni_str!("sharedModelDigests"),
            jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"), &[JValue::Object(context)])
            .map_err(|_| "Brak dostępu do wspólnego folderu")?
            .l().map_err(|_| "Błędna odpowiedź Android")?;
        crate::jni_bridge::object_to_string(env, result).map_err(|_| "Błędna odpowiedź Android".into())
    }).map(|text: String| text.lines().filter(|d| crate::android_model_cache::valid_digest(d))
        .map(str::to_owned).collect()).unwrap_or_default()
}

pub(crate) fn remove_shared_model(digest: &str) -> Result<bool, String> {
    with_transport_class(|env, context, class| {
        let sha = env.new_string(digest).map_err(|_| "Błąd identyfikatora GGUF")?;
        env.call_static_method(class, jni::jni_str!("removeSharedModel"),
            jni::jni_sig!("(Landroid/content/Context;Ljava/lang/String;)Z"),
            &[JValue::Object(context), JValue::Object(&sha)])
            .map_err(|_| "Brak dostępu do wspólnego folderu")?
            .z().map_err(|_| "Błędna odpowiedź Android".into())
    })
}

pub(crate) fn shared_folder_ready() -> Result<bool, String> {
    with_transport_class(|env, context, class| {
        env.call_static_method(class, jni::jni_str!("sharedFolderReady"),
            jni::jni_sig!("(Landroid/content/Context;)Z"), &[JValue::Object(context)])
            .map_err(|_| "Brak dostępu do wspólnego folderu")?
            .z().map_err(|_| "Błędna odpowiedź Android".into())
    })
}

pub(crate) fn pick_probe_folder() -> Result<String, String> {
    call_folder_probe(jni::jni_str!("pickProbeFolder"))
}

fn call_folder_probe(method: &'static jni::strings::JNIStr) -> Result<String, String> {
    with_android_files(move |env, context, _| {
        let loader = env.call_method(context, jni::jni_str!("getClassLoader"), jni::jni_sig!("()Ljava/lang/ClassLoader;"), &[])
            .map_err(|_| "Brak classloadera")?.l().map_err(|_| "Brak classloadera")?;
        let name = env.new_string("pl.marvin.aichessarena.worker.WorkerQuicTransport")
            .map_err(|_| "Brak nazwy mostu")?;
        let class = env.call_method(&loader, jni::jni_str!("loadClass"), jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Class;"),
            &[JValue::Object(name.as_ref())])
            .map_err(|_| "Brak mostu")?.l().map_err(|_| "Brak mostu")?;
        if class.is_null() { return Err("Brak mostu".into()); }
        let result = env.call_static_method(unsafe { JClass::from_raw(env, class.into_raw()) }, method,
            jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"), &[JValue::Object(context)])
            .map_err(|_| "Wybór folderu nie ruszył")?.l().map_err(|_| "Brak odpowiedzi Android")?;
        if result.is_null() { return Err("Brak odpowiedzi Android".into()); }
        Ok(crate::jni_bridge::object_to_string(env, result).map_err(|_| "Błędna odpowiedź Android")?)
    })
}

/// Explicit fixed-host HEAD diagnostic, independent of model transfer.
pub(crate) fn probe_protocol() -> Result<String, String> {
    with_android_files(|env, context, _| {
        let loader = env.call_method(context, jni::jni_str!("getClassLoader"), jni::jni_sig!("()Ljava/lang/ClassLoader;"), &[])
            .map_err(|_| "Brak classloadera")?.l().map_err(|_| "Brak classloadera")?;
        let name = env.new_string("pl.marvin.aichessarena.worker.WorkerQuicTransport")
            .map_err(|_| "Brak nazwy mostu")?;
        let class = env.call_method(&loader, jni::jni_str!("loadClass"), jni::jni_sig!("(Ljava/lang/String;)Ljava/lang/Class;"),
            &[JValue::Object(name.as_ref())])
            .map_err(|_| "Brak mostu QUIC")?.l().map_err(|_| "Brak mostu QUIC")?;
        if class.is_null() { return Err("Brak mostu QUIC".into()); }
        let result = env.call_static_method(unsafe { JClass::from_raw(env, class.into_raw()) }, jni::jni_str!("probeProtocol"),
            jni::jni_sig!("(Landroid/content/Context;)Ljava/lang/String;"), &[JValue::Object(context)])
            .map_err(|_| "HttpEngine niedostępny")?.l().map_err(|_| "Brak odpowiedzi HTTP")?;
        if result.is_null() { return Err("Brak protokołu".into()); }
        let protocol: String = crate::jni_bridge::object_to_string(env, result)
            .map_err(|_| "Nieprawidłowy protokół")?;
        if !matches!(protocol.as_str(), "h3" | "h2" | "http/1.1") {
            return Err("Nieznany protokół".into());
        }
        Ok(protocol)
    })
}
